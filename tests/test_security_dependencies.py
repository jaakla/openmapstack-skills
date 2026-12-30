"""The dependency advisory check (issue #289): inventory, gate, exceptions, copies, issue, workflow.

The scanner is replaced by a small fake that answers from a table of advisories, so these tests
need no network and no osv-scanner binary. The real scanner runs on the two fixtures in the
security-dependencies workflow (`dependencies.py selftest`).
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path

# The offline eval image (evals/Dockerfile.offline) has no Git; the runner's
# unit-test step, which has Git, runs these tests.
needs_git = unittest.skipUnless(shutil.which("git"), "needs Git, which the offline eval image does not have")

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


deps = load("security_dependencies", ROOT / "scripts/security/dependencies.py")
TODAY = dt.date(2026, 12, 30)

# A table of advisories for the fake scanner: (package, version) -> groups.
CRITICAL_WITH_FIX = {"ids": ["GHSA-aaaa-bbbb-cccc"], "aliases": ["CVE-2020-0001", "PYSEC-2020-1"], "max_severity": "9.8", "fixed": True}
HIGH_WITHOUT_FIX = {"ids": ["GHSA-dddd-eeee-ffff"], "aliases": [], "max_severity": "7.5", "fixed": False}
UNSCORED = {"ids": ["PYSEC-2021-7"], "aliases": [], "max_severity": "", "fixed": True}
MODERATE_LABEL = {"ids": ["GHSA-gggg-hhhh-iiii"], "aliases": [], "max_severity": "", "label": "MODERATE", "fixed": True}
ADVISORIES = {
    ("vulnpkg", "1.0"): [CRITICAL_WITH_FIX],
    ("nofixpkg", "2.0"): [HIGH_WITHOUT_FIX],
    ("unscored", "3.0"): [UNSCORED],
    ("moderate", "4.0"): [MODERATE_LABEL],
    # The two advisories of the flagged fixture, so that selftest can run on the fake scanner.
    ("pyyaml", "5.3"): [{"ids": ["GHSA-8q59-q68h-6hv4"], "aliases": [], "max_severity": "9.8", "fixed": True},
                        {"ids": ["GHSA-6757-jp84-gxfx"], "aliases": [], "max_severity": "9.8", "fixed": True}],
}


def osv_package(name: str, version: str) -> dict:
    groups, vulns = [], []
    for spec in ADVISORIES.get((name, version), []):
        groups.append({"ids": spec["ids"], "aliases": spec["aliases"], "max_severity": spec["max_severity"]})
        events = [{"introduced": "0"}] + ([{"fixed": "99"}] if spec["fixed"] else [])
        vulns.append({"id": spec["ids"][0], "database_specific": {"severity": spec.get("label")},
                      "affected": [{"package": {"name": name, "ecosystem": "PyPI"}, "ranges": [{"type": "ECOSYSTEM", "events": events}]}]})
    return {"package": {"name": name, "version": version, "ecosystem": "PyPI"}, "groups": groups, "vulnerabilities": vulns}


class FakeOsv:
    """Stands in for osv-scanner: reads each --lockfile, answers from ADVISORIES."""

    def __init__(self, returncode=None, output=None, drop=0, blind=False):
        self.returncode, self.output, self.drop, self.blind = returncode, output, drop, blind
        self.commands = []

    def __call__(self, command, capture_output=True, text=True, cwd=None):
        self.commands.append(command)
        out = Path(command[command.index("--output-file") + 1])
        files = [command[i + 1] for i, part in enumerate(command) if part == "--lockfile"]
        results = []
        for name in files[self.drop:]:
            packages = []
            # Like osv-scanner: without --config, an osv-scanner.toml beside the file applies.
            beside = Path(name).parent / "osv-scanner.toml"
            ignored = set(re.findall(r'id = "([^"]+)"', beside.read_text())) if "--config" not in command and beside.is_file() else set()
            for line in Path(name).read_text().splitlines():
                if "==" in line:
                    package, version = line.split("==", 1)
                    item = osv_package(package, version) if not self.blind else {"package": {"name": package, "version": version, "ecosystem": "PyPI"}}
                    if ignored:
                        item["groups"] = [group for group in item.get("groups", []) if not set(group["ids"]) & ignored]
                    packages.append(item)
            results.append({"source": {"path": name, "type": "lockfile"}, "packages": packages})
        out.write_text(self.output if self.output is not None else json.dumps({"results": results}))
        code = self.returncode if self.returncode is not None else (1 if any(p.get("groups") for r in results for p in r["packages"]) else 0)
        return subprocess.CompletedProcess(command, code, "", "simulated scanner message")


def write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)


def inventory(rows: list[dict]) -> str:
    return json.dumps({"schema": deps.INVENTORY_SCHEMA, "manifests": rows})


ROWS = [
    {"path": "examples/demo/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact"},
    {"path": "skills/one/examples/demo/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact",
     "copy_of": "examples/demo/requirements.txt"},
    {"path": "skills/two/examples/demo/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact",
     "copy_of": "examples/demo/requirements.txt"},
    {"path": "skills/three/examples/demo/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact",
     "copy_of": "examples/demo/requirements.txt"},
    {"path": "examples/other/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact"},
    {"path": "evals/requirements.txt", "kind": "requirements", "audience": "eval-only", "pins": "exact"},
]


def exceptions_text(*entries: dict) -> str:
    return json.dumps({"schema": deps.EXCEPTIONS_SCHEMA, "check": "dependencies", "exceptions": list(entries)})


def exception(**changes) -> dict:
    entry = {"id": "dep-vulnpkg", "path": "examples/demo/requirements.txt", "package": "vulnpkg",
             "rules": ["GHSA-aaaa-bbbb-cccc"], "reason": "Reviewed: the vulnerable code path is not used here.",
             "expires": "2027-03-31"}
    entry.update(changes)
    return entry


class Tree:
    """A temporary repository tree with the demo layout: a source, three copies, another source, evals."""

    def __init__(self, demo="okpkg==1.0\n", other="okpkg==1.0\n", evals="okpkg==1.0\n", rows=None, exceptions=None, copies=None):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name).resolve()
        files = {"examples/demo/requirements.txt": demo, "examples/other/requirements.txt": other,
                 "evals/requirements.txt": evals, deps.INVENTORY: inventory(rows if rows is not None else ROWS)}
        for copy in ("one", "two", "three"):
            files[f"skills/{copy}/examples/demo/requirements.txt"] = (copies or {}).get(copy, demo)
        if exceptions is not None:
            files[deps.EXCEPTIONS] = exceptions
        write(self.root, files)

    def tracked(self) -> list[str]:
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file() and ".git" not in path.parts)

    def full_scan(self, runner=None, today=TODAY) -> dict:
        scan = deps.build_scan(self.root, "schedule", None, today, tracked=self.tracked())
        with tempfile.TemporaryDirectory() as work:
            return deps.scan_repository(self.root, Path("/fake/osv"), scan, "schedule", Path(work).resolve(),
                                        runner or FakeOsv(), check_binary=False)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.email=test@example.invalid", "-c", "user.name=test", *args],
                       cwd=self.root, check=True, capture_output=True)

    def commit_base(self) -> None:
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")

    def pr_scan(self, changes: dict[str, str | None], runner=None, today=TODAY) -> dict:
        for path, text in changes.items():
            if text is None:
                (self.root / path).unlink()
            else:
                write(self.root, {path: text})
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")
        scan = deps.build_scan(self.root, "pull_request", "HEAD~1", today)
        with tempfile.TemporaryDirectory() as work:
            return deps.scan_repository(self.root, Path("/fake/osv"), scan, "pull_request", Path(work).resolve(),
                                        runner or FakeOsv(), check_binary=False)

    def close(self):
        self.folder.cleanup()


def demo_everywhere(text: str) -> dict[str, str]:
    """A change to the demo source together with its three generated copies."""
    return {"examples/demo/requirements.txt": text,
            **{f"skills/{name}/examples/demo/requirements.txt": text for name in ("one", "two", "three")}}


def primary(result: dict) -> list[dict]:
    return [item for item in result["findings"] if not item["disposition"].startswith("copy-of:")]


@needs_git
class RepositoryInventoryTests(unittest.TestCase):
    """The committed inventory lists every manifest, and every row is a real file."""

    @classmethod
    def setUpClass(cls):
        cls.tracked = deps.tracked_files(ROOT)
        cls.inventory = deps.parse_inventory((ROOT / deps.INVENTORY).read_text())

    def test_every_tracked_manifest_has_a_row_and_every_row_is_a_file(self):
        self.assertEqual(deps.inventory_problems(self.inventory, self.tracked, ROOT), [])

    def test_a_manifest_without_a_row_fails(self):
        rows = [row for row in self.inventory["manifests"] if row["path"] != "examples/raster-access/requirements.txt"]
        problems = deps.inventory_problems({**self.inventory, "manifests": rows}, self.tracked, ROOT)
        self.assertIn("examples/raster-access/requirements.txt: dependency manifest without an inventory row", problems)

    def test_a_new_manifest_without_a_row_fails(self):
        problems = deps.inventory_problems(self.inventory, self.tracked + ["examples/new/package-lock.json"], ROOT)
        self.assertIn("examples/new/package-lock.json: dependency manifest without an inventory row", problems)

    def test_a_row_for_a_file_that_does_not_exist_fails(self):
        rows = self.inventory["manifests"] + [{"path": "examples/gone/requirements.txt", "kind": "requirements",
                                               "audience": "shipped", "pins": "exact"}]
        problems = deps.inventory_problems({**self.inventory, "manifests": rows}, self.tracked, ROOT)
        self.assertIn("examples/gone/requirements.txt: has a row but is not a tracked file", problems)

    def test_the_pins_column_is_what_the_scan_computes(self):
        with tempfile.TemporaryDirectory() as work:
            for index, row in enumerate(self.inventory["manifests"]):
                with self.subTest(path=row["path"]):
                    pins, _ = deps.pins_and_target(row, ROOT, Path(work), index)
                    self.assertEqual(pins, row["pins"])

    def test_the_runtime_environment_route_is_counted(self):
        # `openmapstack run` installs what runtime.environment pins: every tracked project.yaml has
        # a row, and the scan reads it through the translation `run` uses.
        projects = [path for path in self.tracked if path.endswith("/project.yaml") or path == "project.yaml"]
        rows = {row["path"]: row for row in self.inventory["manifests"]}
        self.assertTrue(projects)
        for path in projects:
            self.assertEqual(rows[path]["kind"], "project-runtime-environment")
        with tempfile.TemporaryDirectory() as work:
            pins, target = deps.pins_and_target(rows["examples/tartu-development/project.yaml"], ROOT, Path(work), 0)
            self.assertIsNotNone(target)
            self.assertIn("duckdb==", target.scanned.read_text())
            pins, target = deps.pins_and_target(rows["templates/project.yaml"], ROOT, Path(work), 1)
            self.assertEqual((pins, target), ("placeholder", None))

    def test_copy_rows_are_the_generated_copies_of_their_sources(self):
        spec = importlib.util.spec_from_file_location("sync_skill_assets", ROOT / "scripts/sync_skill_assets.py")
        sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sync)
        generated = {str(path.relative_to(ROOT)) for path in sync.expected_assets(ROOT)}
        for row in self.inventory["manifests"]:
            if row["path"].startswith("skills/"):
                with self.subTest(path=row["path"]):
                    self.assertIn(row["path"], generated)
                    self.assertEqual(row.get("copy_of"), "/".join(row["path"].split("/")[2:]))

    def test_shipped_and_eval_only_follow_the_location_and_copies_follow_the_source(self):
        rows = [dict(row) for row in self.inventory["manifests"]]
        for row in rows:
            if row["path"] == "skills/open-map-stack/examples/raster-access/requirements.txt":
                row["audience"] = "eval-only"
        problems = deps.inventory_problems({**self.inventory, "manifests": rows}, self.tracked, ROOT)
        self.assertIn("skills/open-map-stack/examples/raster-access/requirements.txt: only CI and eval tooling "
                      "(evals/, scripts/, tests/, .github/) can be eval-only; the package, skills, examples and templates are shipped",
                      problems)

    def test_an_example_or_template_cannot_be_eval_only(self):
        for path in ("examples/tartu-development/requirements.txt", "templates/project.yaml", "pyproject.toml"):
            with self.subTest(path=path):
                rows = [dict(row, audience="eval-only") if row["path"] == path else row for row in self.inventory["manifests"]]
                problems = deps.inventory_problems({**self.inventory, "manifests": rows}, self.tracked, ROOT)
                self.assertTrue(any(problem.startswith(f"{path}: only CI and eval tooling") for problem in problems), problems)

    def test_common_requirements_layouts_are_manifests(self):
        for path in ("examples/x/dev-requirements.txt", "examples/x/requirements/prod.txt", "examples/x/requirements/base.in",
                     "examples/x/test_requirements.in", "examples/x/constraints.txt"):
            with self.subTest(path=path):
                self.assertTrue(deps.is_manifest(path))
                self.assertEqual(deps.kind_of(path), "requirements")
                problems = deps.inventory_problems(self.inventory, self.tracked + [path], ROOT)
                self.assertIn(f"{path}: dependency manifest without an inventory row", problems)
        for path in ("docs/notes.txt", "examples/x/data/requirements.csv", "LICENSE.txt"):
            self.assertFalse(deps.is_manifest(path), path)

    def test_an_included_requirements_file_needs_its_own_row(self):
        rows = [row for row in self.inventory["manifests"] if row["path"] != "examples/established-stack/requirements-base.txt"]
        problems = deps.inventory_problems({**self.inventory, "manifests": rows}, self.tracked, ROOT)
        self.assertIn("examples/established-stack/requirements-dbt.txt: includes examples/established-stack/requirements-base.txt, which has no row", problems)

    def test_the_committed_exceptions_are_valid_and_not_expired(self):
        sources = {row["path"] for row in self.inventory["manifests"] if not row.get("copy_of")}
        parsed = deps.parse_exceptions((ROOT / deps.EXCEPTIONS).read_text(), dt.date.today(), sources)
        self.assertEqual(parsed.problems, [])
        self.assertEqual(parsed.expired, [], "an expired exception fails the scan: renew it with a reason or remove it")
        self.assertTrue(parsed.entries)


class ManifestReadingTests(unittest.TestCase):
    def test_includes_are_read_the_way_pip_reads_them(self):
        # pip parses -r/-c with optparse: the value may be attached to the short option, and a long
        # option may be abbreviated. None of these lines is a requirement of the file itself.
        text = ("-rextra.txt\n-r  a.txt\n--requirement=b.txt\n--requirement c.txt  # why\n-c d.txt\n-cconstraints-x.txt\n"
                "--constr e.txt\n--req=f.txt\n-r=g.txt\n--pre -rh.txt\n--require-hashes\n"
                "--index-url https://example.invalid/simple\n-e .\nokpkg==1.0\nother==1.0 -r ignored.txt\n")
        # pip 25.0.1 reads the same files (evidence.md): `-r=g.txt` names the file `=g.txt`.
        self.assertEqual(deps.includes(text), ["extra.txt", "a.txt", "b.txt", "c.txt", "d.txt", "constraints-x.txt",
                                               "e.txt", "f.txt", "=g.txt", "h.txt"])
        self.assertEqual(deps.requirement_lines(text), ["okpkg==1.0", "other==1.0 -r ignored.txt"])

    def test_an_include_outside_the_repository_cannot_be_scanned(self):
        self.assertEqual(deps.include_target("examples/a/requirements.txt", "../b/extra.txt"), "examples/b/extra.txt")
        for value in ("https://example.invalid/r.txt", "/etc/r.txt", "../../../r.txt", "", "~/r.txt"):
            with self.subTest(value=value):
                self.assertIsNone(deps.include_target("examples/a/requirements.txt", value))

    def test_pin_styles(self):
        self.assertEqual(deps.pin_style_of(["a==1", "b===2"]), "exact")
        self.assertEqual(deps.pin_style_of(["a>=1", "b"]), "ranges")
        self.assertEqual(deps.pin_style_of(["a==1", "b==2.*"]), "mixed")
        self.assertEqual(deps.pin_style_of([]), "none")

    def test_hashes_and_continuations_and_includes_are_not_pins(self):
        text = "-r base.txt\n# comment\nattrs==26.1.0 \\\n    --hash=sha256:00\nrich==1.0  # why\n--index-url https://example.invalid\n"
        self.assertEqual(deps.requirement_lines(text), ["attrs==26.1.0", "rich==1.0"])
        self.assertEqual(deps.includes(text), ["base.txt"])

    def test_pyproject_extras_that_name_the_package_itself_are_left_out(self):
        text = '[project]\nname = "demo"\ndependencies = ["a>=1"]\n[project.optional-dependencies]\nall = ["demo[x]"]\nx = ["b==2"]\n'
        self.assertEqual(deps.pyproject_requirements(text), ["a>=1", "b==2"])


class GateTests(unittest.TestCase):
    def tree(self, **kwargs) -> Tree:
        tree = Tree(**kwargs)
        self.addCleanup(tree.close)
        return tree

    @needs_git
    def test_the_clean_tree_passes_and_names_what_was_scanned(self):
        result = self.tree().full_scan()
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["scanned"]["paths"], 6)
        self.assertTrue(result["scanned"]["digest"].startswith("sha256:"))
        self.assertIn("6 given to osv-scanner", result["scanned"]["description"])

    @needs_git
    def test_a_critical_pin_with_a_fix_in_a_shipped_source_fails_once_at_the_source(self):
        result = self.tree(demo="vulnpkg==1.0\n").full_scan()
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("examples/demo/requirements.txt GHSA-aaaa-bbbb-cccc", result["reason"])
        [finding] = primary(result)
        self.assertEqual((finding["path"], finding["rule"], finding["disposition"], finding["gated"]),
                         ("examples/demo/requirements.txt", "GHSA-aaaa-bbbb-cccc", "new", True))
        copies = sorted(item["path"] for item in result["findings"] if item["disposition"] == "copy-of:examples/demo/requirements.txt")
        self.assertEqual(copies, [f"skills/{name}/examples/demo/requirements.txt" for name in ("one", "three", "two")])

    @needs_git
    def test_a_copy_that_drifted_from_its_source_is_reported_on_its_own(self):
        result = self.tree(copies={"two": "vulnpkg==1.0\n"}).full_scan()
        self.assertEqual([(item["path"], item["disposition"]) for item in primary(result)],
                         [("skills/two/examples/demo/requirements.txt", "new")])

    @needs_git
    def test_eval_only_tooling_is_reported_not_gated(self):
        result = self.tree(evals="vulnpkg==1.0\n").full_scan()
        self.assertEqual(result["verdict"], "passed")
        [finding] = primary(result)
        self.assertEqual((finding["audience"], finding["disposition"], finding["gated"]), ("eval-only", "new", False))
        self.assertEqual(result["summary"]["new_reported"], 1)

    @needs_git
    def test_unknown_severity_with_a_fix_is_gated_and_moderate_or_unfixed_is_reported(self):
        self.assertEqual(self.tree(demo="unscored==3.0\n").full_scan()["verdict"], "failed")
        for pin, severity in (("moderate==4.0\n", "MEDIUM"), ("nofixpkg==2.0\n", "HIGH")):
            with self.subTest(pin=pin):
                result = self.tree(demo=pin).full_scan()
                self.assertEqual(result["verdict"], "passed")
                self.assertEqual([(item["severity"], item["gated"]) for item in primary(result)], [(severity, False)])

    @needs_git
    def test_a_baseline_or_excepted_advisory_passes_and_says_which(self):
        for baseline, disposition in ((True, "baseline"), (False, "excepted")):
            with self.subTest(disposition=disposition):
                result = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(baseline=baseline))).full_scan()
                self.assertEqual(result["verdict"], "passed", result["reason"])
                self.assertEqual([(item["disposition"], item.get("exception_id")) for item in primary(result)],
                                 [(disposition, "dep-vulnpkg")])

    @needs_git
    def test_an_exception_matches_an_alias_of_the_advisory(self):
        result = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(rules=["CVE-2020-0001"]))).full_scan()
        self.assertEqual(primary(result)[0]["disposition"], "excepted")

    @needs_git
    def test_an_exception_for_another_advisory_does_not_hide_this_one(self):
        result = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(rules=["GHSA-zzzz-zzzz-zzzz"]))).full_scan()
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["summary"]["unused_exceptions"], ["dep-vulnpkg"])

    @needs_git
    def test_an_expired_exception_fails_and_no_longer_hides_the_finding(self):
        result = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(expires="2026-12-29"))).full_scan()
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["expired"], ["dep-vulnpkg"])
        self.assertIn("expired exception(s): dep-vulnpkg", result["reason"])
        self.assertEqual(primary(result)[0]["disposition"], "new")
        # Without the finding, the expired entry alone still fails.
        alone = self.tree(exceptions=exceptions_text(exception(expires="2026-12-29"))).full_scan()
        self.assertEqual(alone["verdict"], "failed")

    @needs_git
    def test_an_exception_that_expires_soon_is_listed_and_still_applies(self):
        result = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(expires="2027-01-10"))).full_scan()
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["exceptions"]["expiring_soon"], ["dep-vulnpkg"])
        later = self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(expires="2027-01-20"))).full_scan()
        self.assertEqual(later["exceptions"]["expiring_soon"], [])

    def test_exception_entries_must_be_reviewable(self):
        sources = {"examples/demo/requirements.txt"}
        cases = {
            "rules must list advisory ids one by one": exception(rules=["GHSA-*"]),
            "needs a reason": exception(reason="ok"),
            "more than six months ahead": exception(expires="2027-12-31"),
            "must be a source manifest": exception(path="skills/one/examples/demo/requirements.txt"),
            "expires must be a date": exception(expires="soon"),
        }
        for expected, entry in cases.items():
            with self.subTest(expected=expected):
                problems = deps.parse_exceptions(exceptions_text(entry), TODAY, sources).problems
                self.assertTrue(any(expected in problem for problem in problems), problems)
        self.assertEqual(deps.parse_exceptions(exceptions_text(exception()), TODAY, sources).problems, [])


@needs_git
class IncludeTests(unittest.TestCase):
    """A requirements file cannot pull in an unscanned file through -r or -c (issue #289 review F1)."""

    def tree(self, demo, rows=None, extra="vulnpkg==1.0\n"):
        # The copies stay as they were: only the source includes extra.txt.
        tree = Tree(demo=demo, copies={"one": "okpkg==1.0\n", "two": "okpkg==1.0\n", "three": "okpkg==1.0\n"}, rows=rows)
        write(tree.root, {"examples/demo/extra.txt": extra})
        self.addCleanup(tree.close)
        return tree

    def test_an_attached_include_without_a_row_fails(self):
        for line in ("-rextra.txt", "-r extra.txt", "--requirement=extra.txt", "-cextra.txt"):
            with self.subTest(line=line):
                result = self.tree(f"{line}\nokpkg==1.0\n").full_scan()
                self.assertEqual(result["verdict"], "failed")
                self.assertIn("examples/demo/requirements.txt: includes examples/demo/extra.txt, which has no row",
                              result["inventory"]["problems"])

    def test_an_included_file_of_any_name_is_scanned_at_its_own_row(self):
        rows = ROWS + [{"path": "examples/demo/extra.txt", "kind": "requirements", "audience": "shipped", "pins": "exact"}]
        result = self.tree("-rextra.txt\nokpkg==1.0\n", rows=rows).full_scan()
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["inventory"]["problems"], [])
        self.assertEqual([(item["path"], item["rule"], item["gated"]) for item in primary(result)],
                         [("examples/demo/extra.txt", "GHSA-aaaa-bbbb-cccc", True)])

    def test_a_url_include_fails(self):
        result = self.tree("-rhttps://example.invalid/extra.txt\nokpkg==1.0\n").full_scan()
        self.assertIn("examples/demo/requirements.txt: includes https://example.invalid/extra.txt, which is not a file in "
                      "this repository and cannot be scanned", result["inventory"]["problems"])
        self.assertEqual(result["verdict"], "failed")


@needs_git
class NotRunTests(unittest.TestCase):
    def setUp(self):
        self.tree = Tree()
        self.addCleanup(self.tree.close)

    def test_a_missing_or_foreign_binary_is_not_run(self):
        scan = deps.build_scan(self.tree.root, "schedule", None, TODAY, tracked=self.tree.tracked())
        with tempfile.TemporaryDirectory() as work:
            missing = deps.scan_repository(self.tree.root, Path(work) / "absent", scan, "schedule", Path(work), FakeOsv())
            foreign = Path(work) / "osv-scanner"
            foreign.write_text("#!/bin/sh\necho 'osv-scanner version: 2.8.1'\n")
            foreign.chmod(0o755)
            other = deps.scan_repository(self.tree.root, foreign, scan, "schedule", Path(work), FakeOsv())
        self.assertEqual((missing["verdict"], other["verdict"]), ("not_run", "not_run"))
        self.assertIn("the scanner is missing", missing["reason"])
        self.assertIn("not the pinned one", other["reason"])

    def test_a_crash_an_unreadable_result_and_a_skipped_file_are_not_run(self):
        cases = {"osv-scanner exited 127: simulated scanner message": FakeOsv(returncode=127),
                 "wrote no readable JSON result": FakeOsv(output="{not json"),
                 "returned nothing for 1 file(s)": FakeOsv(drop=1)}
        for expected, runner in cases.items():
            with self.subTest(expected=expected):
                result = self.tree.full_scan(runner)
                self.assertEqual(result["verdict"], "not_run")
                self.assertIn(expected, result["reason"])

    def test_nothing_to_scan_is_not_run(self):
        tree = Tree(rows=[])
        self.addCleanup(tree.close)
        for path in ("examples/demo/requirements.txt", "examples/other/requirements.txt", "evals/requirements.txt",
                     "skills/one/examples/demo/requirements.txt", "skills/two/examples/demo/requirements.txt",
                     "skills/three/examples/demo/requirements.txt"):
            (tree.root / path).unlink()
        result = tree.full_scan()
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn("nothing to scan", result["reason"])

    def test_the_scanner_is_told_to_ignore_planted_config_and_not_to_resolve(self):
        runner = FakeOsv()
        write(self.tree.root, {"examples/demo/osv-scanner.toml": '[[IgnoredVulns]]\nid = "GHSA-aaaa-bbbb-cccc"\n'})
        self.tree.full_scan(runner)
        command = runner.commands[0]
        self.assertIn("--no-resolve", command)
        config = Path(command[command.index("--config") + 1])
        self.assertNotIn(str(self.tree.root), str(config))
        for index, part in enumerate(command):
            if part == "--lockfile":
                self.assertNotIn(str(self.tree.root), command[index + 1], "the scanner reads copies outside the tree")

    def test_the_selftest_fails_when_the_scan_stops_passing_an_empty_config(self):
        # The flagged fixture writes a config that ignores both advisories beside every file the
        # scanner reads; only --config keeps it from applying.
        from unittest import mock

        lines = []
        self.assertEqual(deps.selftest(Path("/fake"), ROOT, TODAY, FakeOsv(), check_binary=False, out=lines.append), 0, lines)
        original = deps.osv_command

        def without_config(*args):
            command = original(*args)
            index = command.index("--config")
            return command[:index] + command[index + 2:]

        lines = []
        with mock.patch.object(deps, "osv_command", without_config):
            self.assertEqual(deps.selftest(Path("/fake"), ROOT, TODAY, FakeOsv(), check_binary=False, out=lines.append), 1)
        self.assertTrue(any("flagged: verdict passed, expected failed" in line for line in lines), lines)

    def test_the_selftest_fails_when_the_scanner_stops_detecting(self):
        lines = []
        self.assertEqual(deps.selftest(Path("/fake"), ROOT, TODAY, FakeOsv(blind=True), check_binary=False, out=lines.append), 1)
        self.assertTrue(any("flagged: verdict passed, expected failed" in line for line in lines), lines)


@needs_git
class PullRequestTests(unittest.TestCase):
    """A pull request cannot accept its own advisory or drop a shipped manifest from the inventory."""

    def tree(self, **kwargs) -> Tree:
        tree = Tree(**kwargs)
        self.addCleanup(tree.close)
        tree.commit_base()
        return tree

    def test_an_exception_added_with_the_vulnerable_pin_is_not_applied(self):
        result = self.tree().pr_scan({"examples/demo/requirements.txt": "vulnpkg==1.0\n",
                                      deps.EXCEPTIONS: exceptions_text(exception())})
        self.assertEqual(result["verdict"], "failed")
        [finding] = primary(result)
        self.assertEqual((finding["disposition"], finding["exception_id"], finding["gated"]), ("new", "dep-vulnpkg", True))
        self.assertIn("not applied", finding["note"])
        self.assertTrue(result["exceptions"]["changed_in_this_change"])
        self.assertEqual(result["exceptions"]["proposed"], ["dep-vulnpkg"])

    def test_an_exception_already_on_the_base_branch_is_applied(self):
        result = self.tree(exceptions=exceptions_text(exception())).pr_scan({"examples/demo/requirements.txt": "vulnpkg==1.0\n"})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(primary(result)[0]["disposition"], "excepted")
        self.assertFalse(result["exceptions"]["changed_in_this_change"])

    def expired_base(self) -> Tree:
        return self.tree(demo="vulnpkg==1.0\n", exceptions=exceptions_text(exception(expires="2026-12-01")))

    def test_an_expired_base_exception_fails_a_change_that_keeps_it(self):
        result = self.expired_base().pr_scan({"README.md": "unrelated\n"})
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["expired"], ["dep-vulnpkg"])
        self.assertIn("expired exception(s): dep-vulnpkg", result["reason"])

    def test_renewing_an_expired_exception_is_not_failed_for_the_expiry_but_is_not_applied(self):
        result = self.expired_base().pr_scan({deps.EXCEPTIONS: exceptions_text(exception(expires="2027-03-01"))})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["exceptions"]["expired"], [])
        self.assertEqual(result["exceptions"]["expired_on_base_and_resolved"], ["dep-vulnpkg"])
        self.assertEqual(result["exceptions"]["proposed"], ["dep-vulnpkg"])
        # The renewal is proposed, not applied: the finding is new, reported, and not gated
        # because the change does not touch the manifest.
        self.assertEqual([(item["disposition"], item["gated"]) for item in primary(result)], [("new", False)])

    def test_renewing_an_expired_exception_with_the_vulnerable_manifest_changed_is_gated(self):
        result = self.expired_base().pr_scan({deps.EXCEPTIONS: exceptions_text(exception(expires="2027-03-01")),
                                              **demo_everywhere("vulnpkg==1.0\nokpkg==1.0\n")})
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["expired"], [])
        self.assertEqual([(item["disposition"], item["gated"]) for item in primary(result)], [("new", True)])

    def test_fixing_the_pin_and_removing_the_expired_exception_passes(self):
        result = self.expired_base().pr_scan({deps.EXCEPTIONS: exceptions_text(),
                                              **demo_everywhere("okpkg==1.0\n")})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["exceptions"]["expired_on_base_and_resolved"], ["dep-vulnpkg"])

    def test_an_exception_added_already_expired_fails(self):
        result = self.tree().pr_scan({deps.EXCEPTIONS: exceptions_text(exception(expires="2026-12-01"))})
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["expired"], ["dep-vulnpkg"])

    def test_widening_an_exception_in_the_same_change_does_not_count(self):
        tree = self.tree(exceptions=exceptions_text(exception(rules=["GHSA-zzzz-zzzz-zzzz"])))
        result = tree.pr_scan({"examples/demo/requirements.txt": "vulnpkg==1.0\n",
                               deps.EXCEPTIONS: exceptions_text(exception(rules=["GHSA-zzzz-zzzz-zzzz", "GHSA-aaaa-bbbb-cccc"]))})
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["proposed"], ["dep-vulnpkg"])

    def test_a_change_to_a_copy_gates_the_findings_of_its_source(self):
        result = self.tree(demo="vulnpkg==1.0\n").pr_scan({"skills/one/examples/demo/requirements.txt": "vulnpkg==1.0\nokpkg==1.0\n"})
        gated = [(item["path"], item["gated"]) for item in primary(result)]
        self.assertIn(("examples/demo/requirements.txt", True), gated)

    def test_an_advisory_in_a_manifest_the_change_does_not_touch_is_reported_not_gated(self):
        result = self.tree(demo="vulnpkg==1.0\n").pr_scan({"examples/other/requirements.txt": "okpkg==1.0\nanother==1.0\n"})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual([(item["disposition"], item["gated"]) for item in primary(result)], [("new", False)])

    def test_dropping_or_reclassifying_a_shipped_manifest_fails(self):
        dropped = [row for row in ROWS if row["path"] != "examples/other/requirements.txt"]
        result = self.tree().pr_scan({deps.INVENTORY: inventory(dropped)})
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("examples/other/requirements.txt: a shipped manifest is still in the tree but this change drops its inventory row",
                      result["inventory"]["problems"])
        reclassified = [dict(row, audience="eval-only") if row["path"] == "examples/other/requirements.txt" else row for row in ROWS]
        result = self.tree().pr_scan({deps.INVENTORY: inventory(reclassified)})
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("examples/other/requirements.txt: this change reclassifies a shipped manifest as eval-only",
                      result["inventory"]["problems"])

    def test_removing_a_manifest_with_its_row_passes(self):
        kept = [row for row in ROWS if row["path"] != "examples/other/requirements.txt"]
        result = self.tree().pr_scan({deps.INVENTORY: inventory(kept), "examples/other/requirements.txt": None})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["inventory"]["rows_removed"], ["examples/other/requirements.txt"])

    def test_removing_a_manifest_with_its_row_and_its_exception_passes(self):
        other = exception(id="dep-other", path="examples/other/requirements.txt")
        tree = self.tree(other="vulnpkg==1.0\n", exceptions=exceptions_text(exception(), other))
        kept = [row for row in ROWS if row["path"] != "examples/other/requirements.txt"]
        result = tree.pr_scan({deps.INVENTORY: inventory(kept), "examples/other/requirements.txt": None,
                               deps.EXCEPTIONS: exceptions_text(exception())})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertIn("dep-other", result["summary"]["unused_exceptions"])

    def test_keeping_the_exception_of_a_removed_manifest_fails(self):
        other = exception(id="dep-other", path="examples/other/requirements.txt")
        tree = self.tree(other="vulnpkg==1.0\n", exceptions=exceptions_text(other))
        kept = [row for row in ROWS if row["path"] != "examples/other/requirements.txt"]
        result = tree.pr_scan({deps.INVENTORY: inventory(kept), "examples/other/requirements.txt": None})
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("dep-other: path must be a source manifest in the inventory (copies follow their source)",
                      result["inventory"]["problems"])

    NEW_ROW = {"path": "examples/newdemo/requirements.txt", "kind": "requirements", "audience": "shipped", "pins": "exact"}

    def test_a_not_dependencies_entry_added_in_the_change_does_not_hide_a_manifest(self):
        data = {"schema": deps.INVENTORY_SCHEMA, "manifests": ROWS,
                "not_dependencies": [{"path": "examples/newdemo/*", "reason": "Planted: hides the new manifest."}]}
        result = self.tree().pr_scan({"examples/newdemo/requirements.txt": "vulnpkg==1.0\n", deps.INVENTORY: json.dumps(data)})
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("examples/newdemo/requirements.txt: dependency manifest without an inventory row (the not_dependencies "
                      "entry examples/newdemo/* that would cover it is added in this change and applies only once it is on "
                      "the base branch)", result["inventory"]["problems"])
        self.assertTrue(result["inventory"]["changed_in_this_change"])
        self.assertEqual(result["inventory"]["not_dependencies_added"], ["examples/newdemo/*"])

    def test_a_not_dependencies_entry_on_the_base_branch_applies(self):
        data = {"schema": deps.INVENTORY_SCHEMA, "manifests": ROWS,
                "not_dependencies": [{"path": "examples/newdemo/*", "reason": "Reviewed: sample data named like a manifest."}]}
        tree = self.tree()
        write(tree.root, {deps.INVENTORY: json.dumps(data)})
        tree.git("add", "-A")
        tree.git("commit", "-q", "-m", "ignore entry")
        result = tree.pr_scan({"examples/newdemo/requirements.txt": "okpkg==1.0\n"})
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertFalse(result["inventory"]["changed_in_this_change"])

    def test_a_new_example_manifest_cannot_be_eval_only(self):
        rows = ROWS + [dict(self.NEW_ROW, audience="eval-only")]
        result = self.tree().pr_scan({"examples/newdemo/requirements.txt": "vulnpkg==1.0\n", deps.INVENTORY: inventory(rows)})
        self.assertEqual(result["verdict"], "failed")
        self.assertTrue(any(problem.startswith("examples/newdemo/requirements.txt: only CI and eval tooling")
                            for problem in result["inventory"]["problems"]), result["inventory"]["problems"])
        self.assertEqual(result["inventory"]["eval_only_added"], ["examples/newdemo/requirements.txt"])

    def test_a_new_shipped_manifest_is_listed_and_gated(self):
        result = self.tree().pr_scan({"examples/newdemo/requirements.txt": "vulnpkg==1.0\n",
                                      deps.INVENTORY: inventory(ROWS + [self.NEW_ROW])})
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["inventory"]["rows_added"], ["examples/newdemo/requirements.txt"])
        self.assertEqual([(item["path"], item["gated"]) for item in primary(result)], [("examples/newdemo/requirements.txt", True)])
        self.assertIn("The inventory is changed in this change. rows added: `examples/newdemo/requirements.txt`",
                      deps.markdown(result))


class FakeGitHub:
    def __init__(self, issues=None, fail=None):
        self.issues, self.calls, self.fail = issues or [], [], fail or set()

    def __call__(self, method, url, body=None):
        self.calls.append((method, url.split("/repos/owner/repo", 1)[1], body))
        if method in self.fail:
            return 500, None
        if method == "GET":
            page = int(url.rsplit("page=", 1)[1])
            return 200, self.issues[(page - 1) * 100: page * 100]
        if method == "POST" and url.endswith("/issues"):
            return 201, {"number": 300}
        return (201, {}) if method == "POST" else (200, {})


class WeeklyIssueTests(unittest.TestCase):
    RUN = "https://github.com/owner/repo/actions/runs/1"

    def setUp(self):
        self.tracker = deps.scheduled_run_issue(ROOT)

    def report(self, github, result, status="success"):
        return deps.issue_report(github, "owner/repo", result, status, self.RUN, tracker=self.tracker)

    def result(self, verdict="passed", findings=(), expired=()):
        return {"verdict": verdict, "reason": "r", "scanned": {"description": "d", "digest": "sha256:0", "paths": 1},
                "tool": {"name": "osv-scanner", "version": "2.8.1"}, "findings": list(findings),
                "exceptions": {"expired": list(expired)}, "inventory": {"problems": []}}

    def tracked(self, number=41, author="github-actions[bot]"):
        return {"number": number, "user": {"login": author}, "body": f"x\n{self.tracker.marker(deps.ISSUE_JOB)}"}

    NEW = {"path": "evals/requirements.txt", "rule": "GHSA-aaaa-bbbb-cccc", "package": "vulnpkg@1.0", "severity": "CRITICAL",
           "audience": "eval-only", "disposition": "new", "gated": False}

    def test_a_new_finding_opens_one_issue_with_the_marker_and_the_list(self):
        github = FakeGitHub([])
        old = dict(self.NEW, rule="GHSA-old0-old0-old0", disposition="baseline")
        self.assertEqual(self.report(github, self.result(findings=[self.NEW, old])), "dependency-advisories: opened #300")
        method, path, body = github.calls[-1]
        self.assertNotIn("GHSA-old0-old0-old0", body["body"])
        self.assertEqual((method, path), ("POST", "/issues"))
        self.assertIn(self.tracker.marker("dependency-advisories"), body["body"])
        self.assertIn("GHSA-aaaa-bbbb-cccc", body["body"])
        self.assertIn(self.RUN, body["body"])

    def test_a_further_run_rewrites_the_open_issue_and_comments(self):
        github = FakeGitHub([self.tracked()])
        self.assertEqual(self.report(github, self.result("failed", [self.NEW])), "dependency-advisories: updated #41")
        self.assertEqual([call[:2] for call in github.calls[1:]], [("PATCH", "/issues/41"), ("POST", "/issues/41/comments")])
        self.assertNotIn("state", github.calls[1][2])

    def test_nothing_to_report_closes_the_issue_or_writes_nothing(self):
        github = FakeGitHub([self.tracked()])
        self.assertEqual(self.report(github, self.result()), "dependency-advisories: closed #41")
        self.assertEqual(github.calls[-1][2]["state"], "closed")
        github = FakeGitHub([])
        self.assertEqual(self.report(github, self.result()), "dependency-advisories: nothing to report, no open issue")
        self.assertEqual([call[0] for call in github.calls], ["GET"])

    def test_an_exception_that_expires_soon_opens_the_issue(self):
        result = dict(self.result(), exceptions={"expired": [], "expiring_soon": ["dep-x"]})
        github = FakeGitHub([])
        self.assertEqual(self.report(github, result), "dependency-advisories: opened #300")
        self.assertIn("`dep-x`", github.calls[-1][2]["body"])

    def test_a_missing_result_a_failed_job_or_an_expired_exception_is_reported(self):
        for result, status in ((None, "failure"), (self.result(), "cancelled"), (self.result("not_run"), "failure"),
                               (self.result(expired=["dep-x"]), "failure")):
            with self.subTest(status=status, result=bool(result)):
                github = FakeGitHub([])
                self.assertEqual(self.report(github, result, status), "dependency-advisories: opened #300")

    def test_only_the_workflows_own_issue_counts(self):
        github = FakeGitHub([self.tracked(number=8, author="someone")])
        self.assertEqual(self.report(github, self.result()), "dependency-advisories: nothing to report, no open issue")

    def test_an_api_failure_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.report(FakeGitHub([], fail={"POST"}), self.result(findings=[self.NEW]))

    def test_the_issue_command_needs_only_the_standard_library(self):
        import ast

        tree = ast.parse((ROOT / "scripts/security/dependencies.py").read_text())
        top_level = {alias.name.split(".")[0] for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
        top_level |= {node.module.split(".")[0] for node in tree.body if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(top_level, set(sys.stdlib_module_names) | {"__future__"})


class WorkflowTests(unittest.TestCase):
    """The workflow is unprivileged, pinned, and only its scheduled tracking job writes issues."""

    def setUp(self):
        import yaml

        self.text = (ROOT / ".github/workflows/security-dependencies.yml").read_text()
        self.workflow = yaml.safe_load(self.text)

    def test_triggers_and_top_level_permissions(self):
        triggers = self.workflow[True]  # PyYAML reads the key `on` as True
        self.assertEqual(set(triggers), {"pull_request", "schedule", "workflow_dispatch"})
        self.assertNotIn("pull_request_target", self.text)
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.workflow["jobs"]["scan"])
        self.assertNotIn("secrets.", self.text)

    def test_actions_are_pinned_by_commit_and_checkouts_keep_no_token(self):
        for job in self.workflow["jobs"].values():
            for step in job["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], r"^[\w-]+/[\w-]+@[0-9a-f]{40}$")
                if step.get("uses", "").startswith("actions/checkout@"):
                    self.assertIs(step["with"]["persist-credentials"], False)
        self.assertEqual(len(re.findall(r"uses: \S+@[0-9a-f]{40} # v\d", self.text)), 5)

    def test_no_expression_is_expanded_inside_a_script(self):
        for job in self.workflow["jobs"].values():
            for step in job["steps"]:
                self.assertNotIn("${{", step.get("run", ""))

    def test_the_scan_installs_pinned_tools_and_runs_the_fixtures_first(self):
        runs = [step.get("run", "") for step in self.workflow["jobs"]["scan"]["steps"]]
        install = next(run for run in runs if "install-osv-scanner.sh" in run)
        self.assertIn("--require-hashes", install)
        self.assertIn("--only-binary :all:", install)
        selftest = next(i for i, run in enumerate(runs) if "dependencies.py selftest" in run)
        scan = next(i for i, run in enumerate(runs) if "dependencies.py scan" in run)
        self.assertLess(selftest, scan)
        upload = self.workflow["jobs"]["scan"]["steps"][-1]
        self.assertEqual((upload["if"], upload["with"]["name"]), ("always()", "security-dependencies-result"))

    def test_only_the_tracking_job_writes_issues_and_it_installs_nothing(self):
        job = self.workflow["jobs"]["track-weekly-scan"]
        # On the schedule, or by hand with track_issue ticked (default off), never on a pull request.
        self.assertEqual(job["if"], "always() && (github.event_name == 'schedule' || "
                                    "(github.event_name == 'workflow_dispatch' && inputs.track_issue))")
        track = self.workflow[True]["workflow_dispatch"]["inputs"]["track_issue"]
        self.assertEqual((track["type"], track["default"]), ("boolean", False))
        self.assertEqual(job["permissions"], {"contents": "read", "issues": "write"})
        self.assertEqual(job["steps"][0]["with"]["sparse-checkout"].split(),
                         ["scripts/ci/scheduled_run_issue.py", "scripts/security/dependencies.py"])
        run = job["steps"][-1]["run"]
        self.assertTrue(run.startswith("python3 scripts/security/dependencies.py issue"))
        self.assertNotIn("pip", run)
        self.assertEqual(job["steps"][-1]["env"]["RESULT"], "${{ needs.scan.result }}")

    def test_the_installer_and_the_script_pin_the_same_release(self):
        installer = (ROOT / "scripts/ci/install-osv-scanner.sh").read_text()
        self.assertIn(f"version={deps.TOOL_VERSION}\n", installer)
        self.assertIn(f"sha256={deps.TOOL_SHA256}\n", installer)


class FixtureTests(unittest.TestCase):
    def test_no_committed_fixture_file_is_a_manifest(self):
        folder = ROOT / deps.FIXTURES
        files = [path for path in folder.rglob("*") if path.is_file()]
        self.assertEqual(sorted(path.name for path in files), ["fixture.json", "fixture.json"])

    def test_the_flagged_fixture_lays_out_a_source_and_three_copies(self):
        spec = json.loads((ROOT / deps.FIXTURES / "flagged/fixture.json").read_text())
        source = spec["expect"]["source"]
        self.assertEqual(len(spec["copies"][source]), 3)
        self.assertEqual(spec["expect"]["verdict"], "failed")
        with tempfile.TemporaryDirectory() as folder:
            files = deps.build_fixture(spec, Path(folder))
            self.assertIn(source, files)
            texts = {(Path(folder) / path).read_text() for path in [source, *spec["copies"][source]]}
            self.assertEqual(len(texts), 1)


if __name__ == "__main__":
    unittest.main()
