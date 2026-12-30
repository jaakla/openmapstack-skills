"""Secret scan: scripts/security/secrets.py, its policy, fixtures and release gates.

Tests marked "pinned gitleaks" run the real scanner. They skip when it is not
installed, unless OPENMAPSTACK_REQUIRE_GITLEAKS=1 (as in CI), where they fail.
Install it with scripts/ci/install-gitleaks.sh and point OPENMAPSTACK_GITLEAKS
at it. The synthetic credential is generated per test and never written
outside a temporary directory.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
import zipfile

import yaml

# The offline eval image (evals/Dockerfile.offline) has no Git; the runner's
# unit-test step, which has Git, runs these tests.
needs_git = unittest.skipUnless(shutil.which("git"), "needs Git, which the offline eval image does not have")

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("oms_security_secrets", ROOT / "scripts/security/secrets.py")
scanner = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = scanner
_spec.loader.exec_module(scanner)

# Every test runs on this day, never on the real one: an old commit's tests give the
# same result on any day, also after a committed exception has expired. The check
# itself uses the real date (scan() and main() default to it).
TODAY = dt.date(2026, 12, 30)
PRINT_A, PRINT_B = "a" * 64, "b" * 64
CONFIG = (ROOT / scanner.CONFIG_PATH).read_bytes()
WORKFLOWS = ROOT / ".github/workflows"
GIT_ENV = {"GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def _pinned_gitleaks() -> str | None:
    candidate = os.environ.get("OPENMAPSTACK_GITLEAKS") or shutil.which("gitleaks")
    if not candidate:
        return None
    try:
        version = subprocess.run([candidate, "version"], capture_output=True, text=True, timeout=60).stdout.strip()
    except OSError:
        return None
    return candidate if version == scanner.GITLEAKS_VERSION else None


GITLEAKS = _pinned_gitleaks()
REQUIRE_GITLEAKS = os.environ.get("OPENMAPSTACK_REQUIRE_GITLEAKS") == "1"


class NeedsGitleaks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if GITLEAKS is None:
            if REQUIRE_GITLEAKS:
                raise AssertionError(f"gitleaks {scanner.GITLEAKS_VERSION} is required but not installed")
            raise unittest.SkipTest(f"gitleaks {scanner.GITLEAKS_VERSION} not installed; set OPENMAPSTACK_GITLEAKS")


def policy(exceptions=(), expired=(), problems=(), config=CONFIG, lapsed=()) -> "scanner.Policy":
    return scanner.Policy(config, [dict(item) for item in exceptions], list(problems), list(expired), False, "test",
                          [dict(item) for item in lapsed])


def run_scan(**kwargs) -> tuple[dict, str]:
    """scan() with its log captured: (result, log).

    A stand-in binary (fake_gitleaks) is trusted by its own sha256 unless the
    test passes binary_sha256; the real one must match the pinned binary.
    """
    kwargs.setdefault("gitleaks", GITLEAKS)
    stand_in = kwargs["gitleaks"]
    if stand_in and stand_in != GITLEAKS and Path(stand_in).is_file():
        kwargs.setdefault("binary_sha256", scanner.sha256_file(Path(stand_in)))
    kwargs.setdefault("today", TODAY)
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        result = scanner.scan(**kwargs)
    return result, log.getvalue()


def new_findings(result: dict) -> list[tuple[str, str]]:
    return [(item["path"], item["rule"]) for item in result["findings"] if item["disposition"] == "new"]


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def fake_gitleaks(directory: Path, *, version="8.30.1", exit_code=0, report="[]",
                  log="INF scanned ~100 bytes (100 bytes) in 1ms", reads=True, name="fake-gitleaks") -> str:
    """A stand-in binary: prints a version, writes `report` (None: no file), logs, exits.

    With `reads`, it names each file with content as gitleaks does at trace level.
    """
    script = directory / name
    report_line = "" if report is None else f"printf '%s' '{report}' > \"$report\""
    read_line = ('[ "$mode" = dir ] && find "$target" -type f -size +0c | '
                 'while read -r f; do echo "1:00PM TRC scanning path path=$f" >&2; done') if reads else ""
    script.write_text(f"""#!/bin/sh
if [ "$1" = version ]; then echo '{version}'; exit 0; fi
mode="$1"; target="$2"
while [ $# -gt 0 ]; do if [ "$1" = --report-path ]; then shift; report="$1"; fi; shift; done
{report_line}
{read_line}
echo '{log}' >&2
exit {exit_code}
""", encoding="utf-8")
    script.chmod(0o755)
    return str(script)


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def step_named(steps: list[dict], prefix: str) -> tuple[int, dict]:
    for index, step in enumerate(steps):
        if str(step.get("name", "")).startswith(prefix):
            return index, step
    raise AssertionError(f"no step named {prefix!r}")


def step_using(steps: list[dict], action: str, name: str | None = None) -> int:
    for index, step in enumerate(steps):
        if str(step.get("uses", "")).startswith(action + "@") and (
                name is None or step.get("with", {}).get("name") == name):
            return index
    raise AssertionError(f"no step uses {action} {name or ''}")


# -- policy -----------------------------------------------------------------

class ExceptionTests(unittest.TestCase):
    def entry(self, **overrides) -> dict:
        entry = {"id": "placeholder", "path": "docs/*.md", "rule": "generic-api-key", "fingerprints": [PRINT_A],
                 "reason": "a documented placeholder", "expires": "2027-03-01"}
        entry.update(overrides)
        return entry

    def parse(self, *entries, today=TODAY):
        text = yaml.safe_dump({"schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": list(entries)})
        return scanner.parse_exceptions(text.encode(), today)

    def test_repository_exceptions_are_valid(self):
        # Each entry is read alone, on its own expiry day, never on the real date: that an entry has
        # expired by now, or how far ahead a renewal goes, is for the check to say, not for the tests.
        # So renewing one entry after another has expired does not fail them. An empty list is valid.
        data = yaml.safe_load((ROOT / scanner.EXCEPTIONS_PATH).read_text(encoding="utf-8"))
        entries = data.get("exceptions") or []
        self.assertEqual(scanner.parse_exceptions(yaml.safe_dump(dict(data, exceptions=[])).encode(), TODAY),
                         ([], [], []))
        ids = [entry.get("id") for entry in entries]
        self.assertEqual(len(ids), len(set(ids)), "duplicate ids")
        for entry in entries:
            with self.subTest(exception=entry.get("id")):
                try:
                    day = dt.date.fromisoformat(str(entry.get("expires")))
                except ValueError:
                    self.fail(f"expires must be a date (YYYY-MM-DD), got {entry.get('expires')!r}")
                one = yaml.safe_dump(dict(data, exceptions=[entry])).encode()
                accepted, problems, expired = scanner.parse_exceptions(one, day)
                self.assertEqual((problems, expired), ([], []))
                self.assertEqual([item["id"] for item in accepted], [entry["id"]])

    def test_a_valid_exception_is_accepted(self):
        accepted, problems, expired = self.parse(self.entry())
        self.assertEqual((problems, expired), ([], []))
        self.assertEqual(accepted, [{"id": "placeholder", "path": "docs/*.md", "rule": "generic-api-key",
                                     "fingerprints": [PRINT_A], "expires": "2027-03-01"}])

    def test_an_expired_exception_is_reported_and_not_applied(self):
        accepted, problems, expired = self.parse(self.entry(expires="2026-12-29"))
        self.assertEqual((accepted, problems, expired), ([], [], ["placeholder"]))
        # The day it expires it still holds; the day after it does not.
        self.assertEqual(self.parse(self.entry(expires="2026-12-30"))[2], [])

    def test_an_exception_longer_than_six_months_is_refused(self):
        accepted, problems, _ = self.parse(self.entry(expires="2027-12-30"))
        self.assertEqual(accepted, [])
        self.assertIn("more than six months", problems[0])
        self.assertEqual(self.parse(self.entry(expires="2027-07-02"))[1], [])

    def test_incomplete_or_duplicate_entries_are_problems(self):
        cases = [self.entry(reason=""), self.entry(expires="soon"), self.entry(id="Not An Id"),
                 self.entry(fingerprints=[]), self.entry(fingerprints="0" * 64), self.entry(fingerprints=["xyz"]),
                 self.entry(count=1), self.entry(value="never here")]
        for case in cases:
            with self.subTest(case=case):
                accepted, problems, _ = self.parse(case)
                self.assertEqual(accepted, [])
                self.assertEqual(len(problems), 1)
        accepted, problems, _ = self.parse(self.entry(), self.entry())
        self.assertEqual(len(accepted), 1)
        self.assertIn("duplicate id", problems[0])

    def test_a_file_of_another_check_is_refused(self):
        text = yaml.safe_dump({"schema": scanner.EXCEPTIONS_SCHEMA, "check": "skills", "exceptions": []})
        self.assertTrue(scanner.parse_exceptions(text.encode(), TODAY)[1])

    def test_a_reviewed_line_whose_exception_expired_is_expired_not_new(self):
        text = yaml.safe_dump({"schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": [
            self.entry(id="lapsed", path="a.txt", rule="r", expires="2026-12-29")]})
        accepted, problems, lapsed = scanner._exception_entries(text.encode(), TODAY)
        self.assertEqual((accepted, problems, [item["id"] for item in lapsed]), ([], [], ["lapsed"]))
        raws = [scanner.Raw("a.txt", "a.txt", "c", False, "r", 1, 1, True, PRINT_A),
                scanner.Raw("a.txt", "a.txt", "c", False, "r", 2, 1, True, PRINT_B)]
        findings, _ = scanner.triage(raws, policy(expired=["lapsed"], lapsed=lapsed))
        self.assertEqual(sorted((item["disposition"], item.get("exception_id")) for item in findings),
                         [("expired", "lapsed"), ("new", None)])

    def test_an_exception_covers_only_its_reviewed_lines(self):
        # Two findings in one excepted file: the reviewed line, and a new value on another line.
        exception = {"id": "one", "path": "a.txt", "rule": "r", "fingerprints": [PRINT_A]}
        raws = [scanner.Raw("a.txt", "a.txt", "c", False, "r", 1, 1, True, PRINT_A),
                scanner.Raw("a.txt", "a.txt", "c", False, "r", 2, 1, True, PRINT_B)]
        findings, _ = scanner.triage(raws, policy([exception]))
        self.assertEqual(sorted(item["disposition"] for item in findings), ["excepted", "new"])
        findings, _ = scanner.triage(raws, policy([dict(exception, fingerprints=[PRINT_A, PRINT_B])]))
        self.assertEqual([item["disposition"] for item in findings], ["excepted", "excepted"])

    def test_a_finding_without_a_fingerprint_is_never_excepted(self):
        exception = {"id": "one", "path": "a.txt", "rule": "r", "fingerprints": [PRINT_A]}
        findings, _ = scanner.triage([scanner.Raw("a.txt", "a.txt", "c", False, "r", 1, 1, True)], policy([exception]))
        self.assertEqual(findings[0]["disposition"], "new")

    def test_an_exception_needs_the_same_rule(self):
        exception = {"id": "one", "path": "a.txt", "rule": "other-rule", "fingerprints": [PRINT_A]}
        findings, _ = scanner.triage([scanner.Raw("a.txt", "a.txt", "c", False, "r", 1, 1, True, PRINT_A)],
                                     policy([exception]))
        self.assertEqual(findings[0]["disposition"], "new")

    def test_the_fingerprint_is_of_the_whole_line_and_the_rule(self):
        text = b"first\n  key = 'one'  \r\nthird\n"
        same = scanner.line_fingerprint(text, "r", 2, 2)
        self.assertEqual(same, scanner.line_fingerprint(b"key = 'one'\n", "r", 1, 1))
        self.assertNotEqual(same, scanner.line_fingerprint(b"key = 'two'\n", "r", 1, 1))
        self.assertNotEqual(same, scanner.line_fingerprint(text, "other", 2, 2))
        self.assertIsNone(scanner.line_fingerprint(text, "r", 9, 9))


class ReportTests(unittest.TestCase):
    """The log a contributor reads: where each finding is, what to do, and nothing a file name can forge."""

    FORGED = "x\n::error::forged\nsecret scan: passed\r\n\u2028.yaml"

    def log_of(self, primaries, verdict="failed", reason="1 new finding(s)", warnings=(), actions=True,
               expired=()) -> str:
        result = {"verdict": verdict, "reason": reason, "warnings": list(warnings),
                  "scanned": {"description": "payload p (1 files; 1 read after unpacking)", "paths": 1,
                              "digest": None},
                  "exceptions": {"changed_in_this_change": False, "expired": list(expired)}}
        log = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true" if actions else "false"}), \
                contextlib.redirect_stdout(log):
            scanner.report(result, primaries)
        return log.getvalue()

    def primary(self, path="docs/k.txt", **overrides) -> dict:
        item = {"path": path, "rule": "github-pat", "copies": [], "disposition": "new", "line": 2,
                "commit": "0123456789abcdef0123456789abcdef01234567"}
        item.update(overrides)
        return item

    def test_a_finding_names_its_line_and_commit_and_the_next_step(self):
        log = self.log_of([self.primary()])
        self.assertIn("  new       github-pat  docs/k.txt  (line 2, commit 0123456789ab)", log)
        self.assertIn('revoke it at its provider first, then remove it (SECURITY.md, "When a credential has leaked")',
                      log)
        error = [line for line in log.splitlines() if line.startswith("::error ")]
        self.assertEqual(len(error), 1)
        self.assertIn("path, line and commit", error[0])
        self.assertIn("SECURITY.md", error[0])
        # A payload finding has a line and no commit; an excepted one gets no next step.
        log = self.log_of([self.primary(commit=None, disposition="excepted")], verdict="passed",
                          reason="no new findings")
        self.assertIn("docs/k.txt  (line 2)", log)
        self.assertNotIn("next:", log)
        self.assertNotIn("::error", log)

    def test_a_new_finding_comes_before_an_expired_exception(self):
        # Revoking a real credential is the first step; the expired exception's step follows it.
        log = self.log_of([self.primary()], reason="1 new finding(s); expired exception(s): old", expired=["old"])
        nexts = [line for line in log.splitlines() if line.startswith("next: ")]
        self.assertEqual(len(nexts), 2, log)
        self.assertIn("revoke", nexts[0])
        self.assertTrue(nexts[1].startswith("next: expired exception(s) old. The expired exception(s) are not "
                                            "caused"), nexts[1])

    def test_file_names_cannot_forge_log_lines(self):
        log = self.log_of([self.primary(self.FORGED)], reason=f"tracked file {self.FORGED} is missing")
        lines = log.splitlines()
        self.assertNotIn("secret scan: passed", lines)
        self.assertFalse([line for line in lines if line.startswith("::error::")], log)
        self.assertEqual([line for line in lines if line.startswith("::")][0][:32], "::error title=Secret scan failed")
        self.assertIn("x\\x0a::error::forged\\x0asecret scan: passed\\x0d\\x0a\\u2028.yaml", log)
        self.assertEqual(scanner.printable("a\udcffb\x1b[0m\tc"), "a\\udcffb\\x1b[0m\\x09c")
        self.assertEqual(scanner.workflow_command("50%\n"), "50%25\\x0a")

    def test_mutation_printed_raw_a_file_name_forges_lines(self):
        # The control: without printable() the same name starts lines of its own.
        with unittest.mock.patch.object(scanner, "printable", lambda text: text):
            lines = self.log_of([self.primary(self.FORGED)]).splitlines()
        self.assertIn("secret scan: passed", lines)
        self.assertIn("::error::forged", lines)


@needs_git
class PolicySourceTests(unittest.TestCase):
    """On a pull request the policy is read from the base commit, not from the change."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        write(self.repo / scanner.CONFIG_PATH, CONFIG.decode())
        write(self.repo / scanner.EXCEPTIONS_PATH, "schema: openmapstack-security-exceptions/v1\ncheck: secrets\n"
                                                    "exceptions: []\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV}).stdout.strip()

    def test_the_base_policy_is_used_and_a_change_to_it_is_reported(self):
        write(self.repo / scanner.EXCEPTIONS_PATH, yaml.safe_dump({
            "schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": [
                {"id": "mine", "path": "*", "rule": "github-pat", "fingerprints": [PRINT_A], "reason": "x",
                 "expires": "2027-01-30"}]}))
        loaded = scanner.load_policy(self.repo, self.base, TODAY)
        self.assertEqual(loaded.exceptions, [])
        self.assertTrue(loaded.changed)
        own = scanner.load_policy(self.repo, None, TODAY)
        self.assertEqual([item["id"] for item in own.exceptions], ["mine"])

    def test_unchanged_policy_is_not_reported_as_changed(self):
        self.assertFalse(scanner.load_policy(self.repo, self.base, TODAY).changed)

    def test_the_working_tree_policy_is_used_only_when_the_base_has_none(self):
        # A base without the policy files: the change that introduces this check.
        self.git("checkout", "-q", "--orphan", "before-the-check")
        self.git("rm", "-rq", "--cached", ".")
        write(self.repo / "README.md", "no policy here\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "no policy")
        loaded = scanner.load_policy(self.repo, self.git("rev-parse", "HEAD"), TODAY)
        self.assertTrue(loaded.changed)
        self.assertIn("base has none", loaded.origin)

    def test_a_base_commit_missing_from_the_clone_is_not_run(self):
        with self.assertRaises(scanner.NotRun):
            scanner.load_policy(self.repo, "1" * 40, TODAY)


# -- copies and digests ----------------------------------------------------

class CopyTests(unittest.TestCase):
    @needs_git
    def test_copy_patterns_agree_with_sync_skill_assets(self):
        spec = importlib.util.spec_from_file_location("oms_sync_skill_assets", ROOT / "scripts/sync_skill_assets.py")
        sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sync)
        tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                                 check=True).stdout.split()
        by_content: dict[bytes, list[str]] = {}
        for path in tracked:
            if (ROOT / path).is_file():
                by_content.setdefault((ROOT / path).read_bytes(), []).append(path)
        expected = sync.expected_assets(ROOT)
        self.assertTrue(expected)
        for target, content in expected.items():
            copy = target.relative_to(ROOT).as_posix()
            self.assertTrue(scanner.is_generated_copy(copy), copy)
            sources = [path for path in by_content.get(content, []) if path not in
                       {key.relative_to(ROOT).as_posix() for key in expected}]
            if content != sync.NOTES.encode():
                self.assertTrue(sources, f"{copy} has no canonical source among tracked files")
                self.assertFalse(all(scanner.is_generated_copy(path) for path in sources), copy)

    def test_a_copied_finding_is_reported_once_at_its_source(self):
        raws = [
            scanner.Raw("tree/skills/a/examples/demo/cfg.yaml", "skills/a/examples/demo/cfg.yaml", "c", False,
                        "github-pat", 2, 15, True),
            scanner.Raw("tree/examples/demo/cfg.yaml", "examples/demo/cfg.yaml", "c", False, "github-pat", 2, 15, True),
            scanner.Raw("site/skills/a.zip!/a/examples/demo/cfg.yaml", "examples/demo/cfg.yaml", "c", True,
                        "github-pat", 2, 15),
        ]
        findings, primaries = scanner.triage(raws, policy())
        self.assertEqual(findings, [
            {"path": "examples/demo/cfg.yaml", "rule": "github-pat", "disposition": "new"},
            {"path": "site/skills/a.zip!/a/examples/demo/cfg.yaml", "rule": "github-pat",
             "disposition": "copy-of:examples/demo/cfg.yaml"},
            {"path": "tree/skills/a/examples/demo/cfg.yaml", "rule": "github-pat",
             "disposition": "copy-of:examples/demo/cfg.yaml"},
        ])
        self.assertEqual(len(primaries), 1)

    def test_an_exception_at_the_source_covers_its_copies(self):
        raws = [scanner.Raw("dist/x.tar.gz!/x/site/a.js", "site/a.js", "c", True, "generic-api-key", 6, 9,
                            fingerprint=PRINT_A)]
        exception = {"id": "key", "path": "site/a.js", "rule": "generic-api-key", "fingerprints": [PRINT_A]}
        findings, _ = scanner.triage(raws, policy([exception]))
        self.assertEqual([item["disposition"] for item in findings], ["excepted", "copy-of:site/a.js"])


class PublishGateTests(unittest.TestCase):
    """The publish job refuses a payload whose scan is missing, failed, or of other files."""

    def setUp(self):
        steps = workflow("publish.yml")["jobs"]["publish"]["steps"]
        self.refuse_index, step = step_named(steps, "Refuse a payload")
        self.script = step["run"]
        self.steps = steps
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "dist").mkdir()
        with zipfile.ZipFile(self.dir / "dist/openmapstack-0.0.0-py3-none-any.whl", "w") as wheel:
            wheel.writestr("openmapstack/__init__.py", "VERSION = '0.0.0'\n")
        with tarfile.open(self.dir / "dist/openmapstack-0.0.0.tar.gz", "w:gz") as sdist:
            data = b"[project]\nname = 'openmapstack'\n"
            info = tarfile.TarInfo("openmapstack-0.0.0/pyproject.toml")
            info.size = len(data)
            sdist.addfile(info, io.BytesIO(data))

    def tearDown(self):
        self.tmp.cleanup()

    def result(self, **overrides) -> dict:
        manifest = [(f"dist/{path.name}", scanner.sha256_file(path)) for path in (self.dir / "dist").iterdir()]
        result = {"schema": scanner.SCHEMA, "check": "secrets", "head_sha": "a" * 40, "verdict": "passed",
                  "scanned": {"digest": scanner.manifest_digest(manifest), "paths": 2, "description": "dist"}}
        result.update(overrides)
        return result

    def gate(self, result: dict | None) -> subprocess.CompletedProcess:
        if result is not None:
            write(self.dir / "security-secrets/security-result.json", json.dumps(result))
        return subprocess.run(["bash", "-e", "-c", self.script], cwd=self.dir, capture_output=True, text=True,
                              env={**os.environ, "GITHUB_SHA": "a" * 40})

    def test_the_scanned_payload_is_published(self):
        proc = self.gate(self.result())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_refusals(self):
        cases = {
            "missing": (None, "missing"),
            "failed": (self.result(verdict="failed"), "did not pass"),
            "not run": (self.result(verdict="not_run"), "did not pass"),
            "other commit": (self.result(head_sha="b" * 40), "another commit"),
            "other check": (self.result(check="skills"), "not a secret scan"),
            "other files": (self.result(scanned={"digest": "sha256:" + "0" * 64}), "not the payload"),
        }
        for label, (result, message) in cases.items():
            with self.subTest(label):
                (self.dir / "security-secrets/security-result.json").unlink(missing_ok=True)
                proc = self.gate(result)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(message, proc.stdout)

    def test_a_file_added_after_the_scan_is_refused(self):
        result = self.result()
        write(self.dir / "dist/extra.txt", "added after the scan")
        proc = self.gate(result)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not the payload", proc.stdout)

    @needs_git
    def test_the_gate_accepts_the_digest_the_scanner_records(self):
        tools = self.dir / "tools"
        tools.mkdir()
        scanned, _ = run_scan(payloads=[("dist", self.dir / "dist")], policy=policy(),
                              gitleaks=fake_gitleaks(tools))
        self.assertEqual(scanned["verdict"], "passed", scanned["reason"])
        proc = self.gate(dict(scanned, head_sha="a" * 40))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_the_gate_runs_before_publication_and_the_scan_before_the_upload(self):
        publish = step_using(self.steps, "pypa/gh-action-pypi-publish")
        self.assertLess(self.refuse_index, publish)
        build = workflow("publish.yml")["jobs"]["build"]["steps"]
        scan_index, scan_step = step_named(build, "Scan the wheel and sdist")
        self.assertIn("--payload dist=dist", scan_step["run"])
        self.assertLess(scan_index, step_using(build, "actions/upload-artifact", "python-package-distributions"))
        self.assertEqual(build[step_using(build, "actions/upload-artifact", "security-secrets-result")]["if"],
                         "always()")
        self.assertEqual(workflow("publish.yml")["jobs"]["publish"]["permissions"], {"id-token": "write"})


# -- not_run: a missing result is not a pass --------------------------------

@needs_git
class NotRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.payload = self.dir / "payload"
        write(self.payload / "a.txt", "harmless\n")

    def tearDown(self):
        self.tmp.cleanup()

    def scan_with(self, binary, **kwargs):
        kwargs.setdefault("payloads", [("p", self.payload)])
        return run_scan(gitleaks=binary, policy=policy(), out=self.dir / "out.json", **kwargs)[0]

    def assertNotRun(self, result, words):
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn(words, result["reason"])
        self.assertEqual(json.loads((self.dir / "out.json").read_text())["verdict"], "not_run")

    def test_the_fake_scanner_passes_a_clean_payload(self):
        # The control for the cases below: the same stand-in, behaving well.
        self.assertEqual(self.scan_with(fake_gitleaks(self.dir))["verdict"], "passed")

    def test_scanner_missing(self):
        self.assertNotRun(self.scan_with(str(self.dir / "absent")), "not installed")

    def test_scanner_of_another_version(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, version="8.18.4")), "8.30.1 is pinned")

    def test_a_stand_in_that_claims_the_pinned_version_is_refused(self):
        # A step of the job could overwrite the installed binary with a stub that
        # prints 8.30.1, writes an empty report and says it scanned: the sha256
        # of the binary, measured before it runs, refuses it.
        stub = fake_gitleaks(self.dir)
        result = run_scan(gitleaks=stub, policy=policy(), payloads=[("p", self.payload)],
                          binary_sha256=scanner.GITLEAKS_BINARY_SHA256, out=self.dir / "out.json")[0]
        self.assertNotRun(result, "not the pinned 8.30.1 binary")
        self.assertIsNone(result["tool"]["binary_sha256"])
        # The control: the same stub, trusted by its own sha256, passes.
        trusted = self.scan_with(stub)
        self.assertEqual(trusted["verdict"], "passed")
        self.assertEqual(trusted["tool"]["binary_sha256"], scanner.sha256_file(Path(stub)))

    def test_the_binary_that_runs_is_the_copy_that_was_measured(self):
        stub = fake_gitleaks(self.dir, log="INF scanned ~100 bytes (100 bytes) in 1ms")
        seen = []
        original = scanner.run_gitleaks

        def spy(binary, *args):
            seen.append(binary)
            return original(binary, *args)

        scanner.run_gitleaks = spy
        try:
            self.assertEqual(self.scan_with(stub)["verdict"], "passed")
        finally:
            scanner.run_gitleaks = original
        self.assertNotEqual(seen, [stub])
        self.assertTrue(all("oms-secrets-" in path for path in seen), seen)

    def test_a_file_the_scanner_skips_is_not_counted_as_scanned(self):
        write(self.payload / "package-lock.json", '{"lockfileVersion": 3}\n')
        skipping = fake_gitleaks(self.dir, reads=False, name="skipping",
                                 log="1:00PM TRC scanning path path=x/a.txt\n"
                                     "1:00PM DBG skipping file: global allowlist path=x/package-lock.json\n"
                                     "INF scanned ~10 bytes (10 bytes) in 1ms")
        self.assertNotRun(self.scan_with(skipping), "read 1 of the 2 staged files")
        silent = fake_gitleaks(self.dir, reads=False, name="silent")
        self.assertNotRun(self.scan_with(silent), "read 0 of the 2 staged files")

    def test_scanner_crash(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, exit_code=2)), "exit code 2")

    def test_unreadable_or_missing_report(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, report="not json")), "no readable report")
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, report=None)), "no readable report")

    def test_report_that_disagrees_with_the_exit_code(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, exit_code=3, report="[]")), "does not agree")

    def test_partial_scan(self):
        log = "WRN scanned ~5 bytes (5 bytes)\nWRN partial scan completed in 1ms"
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, log=log)), "partial scan")

    def test_scanner_that_does_not_say_what_it_scanned(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, log="INF done")), "did not say what it scanned")

    def test_scanner_that_scanned_nothing(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir, log="INF scanned ~0 bytes (0 bytes) in 1ms")),
                          "scanned 0 bytes")

    def test_empty_or_missing_payload(self):
        (self.dir / "empty").mkdir()
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir), payloads=[("e", self.dir / "empty")]),
                          "nothing to scan")
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir), payloads=[("m", self.dir / "missing")]),
                          "does not exist")

    def test_nothing_requested(self):
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir), payloads=[]), "nothing to scan")

    def test_archive_member_outside_the_archive(self):
        with zipfile.ZipFile(self.payload / "bad.zip", "w") as archive:
            archive.writestr("../escape.txt", "x")
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir)), "outside the archive")

    def test_corrupt_archive(self):
        write(self.payload / "broken.whl", "not a zip")
        self.assertNotRun(self.scan_with(fake_gitleaks(self.dir)), "cannot unpack")

    def test_a_crash_of_the_wrapper_still_leaves_a_result(self):
        original = scanner.triage
        scanner.triage = lambda *args: 1 / 0
        try:
            self.assertNotRun(self.scan_with(fake_gitleaks(self.dir)), "ZeroDivisionError")
        finally:
            scanner.triage = original

    def test_command_line_exit_codes(self):
        out = self.dir / "cli.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = scanner.main(["scan", "--payload", f"p={self.payload}", "--gitleaks", str(self.dir / "absent"),
                                 "--out", str(out)], today=TODAY)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.read_text())["verdict"], "not_run")

    def test_expired_exception_fails_a_clean_scan(self):
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            result, log = run_scan(gitleaks=fake_gitleaks(self.dir), payloads=[("p", self.payload)],
                                   policy=policy(expired=["old-placeholder"]), out=self.dir / "out.json")
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("old-placeholder", result["reason"])
        self.assertEqual(result["exceptions"]["expired"], ["old-placeholder"])
        # Whoever reads the failure learns that their change did not cause it, and what fixes it.
        said = ("The expired exception(s) are not caused by the change being scanned", "A maintainer renews each one",
                "or removes it, in a pull request of its own", "or fixes the excepted finding",
                # The renewal's own scan reads the base; other pull requests need main, not a re-run.
                "That pull request's own scan still fails, as it reads the base",
                "passes once it is updated from main (merge or rebase); a re-run alone does not")
        error = [line for line in log.splitlines() if line.startswith("::error ")]
        nexts = [line for line in log.splitlines() if line.startswith("next: ")]
        self.assertEqual((len(error), len(nexts)), (1, 1), log)
        for text in (result["reason"], json.loads((self.dir / "out.json").read_text())["reason"], error[0], nexts[0]):
            for words in said:
                self.assertIn(words, text)
        self.assertIn("old-placeholder", nexts[0])
        self.assertNotIn("revoke", log)

    def test_invalid_exceptions_fail_a_clean_scan(self):
        result = run_scan(gitleaks=fake_gitleaks(self.dir), payloads=[("p", self.payload)],
                          policy=policy(problems=["exception x: path, rule and reason are required"]))[0]
        self.assertEqual(result["verdict"], "failed")

    def test_an_exception_close_to_its_expiry_is_a_warning(self):
        def entry(ident, expires):
            return {"id": ident, "path": "a.txt", "rule": "r", "fingerprints": [PRINT_A], "expires": expires}

        # TODAY is 2026-12-30: 30 days ahead warns, 31 days ahead does not.
        exceptions = [entry("far", "2027-01-30"), entry("soon", "2027-01-29"), entry("today", "2026-12-30")]
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            result, log = run_scan(gitleaks=fake_gitleaks(self.dir), payloads=[("p", self.payload)],
                                   policy=policy(exceptions), out=self.dir / "out.json")
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["exceptions"]["expiring_soon"],
                         [{"id": "today", "expires": "2026-12-30"}, {"id": "soon", "expires": "2027-01-29"}])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertIn("exception soon expires on 2027-01-29", result["warnings"][1])
        self.assertIn("every scan fails", result["warnings"][1])
        self.assertEqual(json.loads((self.dir / "out.json").read_text())["warnings"], result["warnings"])
        self.assertEqual(log.count("::warning title=Secret scan exception expires soon::"), 2)
        self.assertIn("warning: exception today expires on 2026-12-30", log)
        quiet = run_scan(gitleaks=fake_gitleaks(self.dir), payloads=[("p", self.payload)],
                         policy=policy([entry("far", "2027-01-30")]))[0]
        self.assertEqual((quiet["warnings"], quiet["exceptions"]["expiring_soon"]), ([], []))

    def test_mutation_without_the_warning_window_nothing_warns(self):
        soon = {"id": "soon", "path": "a.txt", "rule": "r", "fingerprints": [PRINT_A], "expires": "2027-01-29"}
        with unittest.mock.patch.object(scanner, "EXPIRY_WARNING_DAYS", -1):
            result = run_scan(gitleaks=fake_gitleaks(self.dir), payloads=[("p", self.payload)],
                              policy=policy([soon]))[0]
        self.assertEqual(result["warnings"], [])


# -- the workflows ----------------------------------------------------------

class WorkflowTests(unittest.TestCase):
    PINNED = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")

    def test_installer_and_scanner_pin_the_same_release(self):
        text = (ROOT / "scripts/ci/install-gitleaks.sh").read_text(encoding="utf-8")
        self.assertIn(f"version={scanner.GITLEAKS_VERSION}\n", text)
        self.assertIn(f"sha256={scanner.GITLEAKS_SHA256}\n", text)
        self.assertIn(f"binary_sha256={scanner.GITLEAKS_BINARY_SHA256}\n", text)
        self.assertEqual(text.count("sha256sum --check --strict"), 2)

    def test_the_pull_request_workflow_is_unprivileged_and_pinned(self):
        text = (WORKFLOWS / "security-secrets.yml").read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        triggers = data[True]  # YAML 1.1 reads the key `on` as true
        self.assertIn("pull_request", triggers)
        self.assertNotIn("pull_request_target", text)
        self.assertEqual(data["permissions"], {"contents": "read"})
        self.assertNotRegex(text, r"\$\{\{\s*secrets\.")
        for job in data["jobs"].values():
            self.assertNotIn("permissions", job)
            for step in job["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], self.PINNED)
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    self.assertIs(step["with"]["persist-credentials"], False)
                self.assertNotIn("${{", step.get("run", ""), step.get("name"))
        steps = data["jobs"]["selftest"]["steps"]
        self.assertIn("selftest", step_named(steps, "Fixtures")[1]["run"])
        tests = step_named(steps, "Tests of the scan")[1]
        self.assertEqual(tests["env"]["OPENMAPSTACK_REQUIRE_GITLEAKS"], "1")
        self.assertIn("build==", step_named(data["jobs"]["build-dist"]["steps"], "Build the wheel")[1]["run"])

    def test_every_secret_scan_job_has_a_timeout(self):
        jobs = [("security-secrets.yml", name, job) for name, job in workflow("security-secrets.yml")["jobs"].items()]
        jobs.append(("plugin.yml", "secret-scan", workflow("plugin.yml")["jobs"]["secret-scan"]))
        self.assertEqual(len(jobs), 4)
        for name, job_name, job in jobs:
            with self.subTest(workflow=name, job=job_name):
                self.assertIsInstance(job.get("timeout-minutes"), int)
                self.assertLessEqual(job["timeout-minutes"], 30)

    def test_no_code_of_the_change_runs_in_the_scan_job(self):
        job = workflow("security-secrets.yml")["jobs"]["secrets"]
        self.assertEqual(job["needs"], "build-dist")
        self.assertEqual(job["if"], "${{ !cancelled() }}")
        steps = job["steps"]
        take_index, take = step_named(steps, "Take the scanner from the base commit")
        for path in ("scripts/security/secrets.py", "scripts/ci/install-gitleaks.sh",
                     "security/secrets/requirements.txt"):
            self.assertIn(path, take["run"])
        self.assertIn('git show "$PR_BASE:$path"', take["run"])
        install_index, install = step_named(steps, "Install the pinned secret scanner")
        scan_index, scan = step_named(steps, "Scan this change")
        self.assertLess(take_index, install_index)
        self.assertLess(install_index, scan_index)
        for step in steps:
            run = step.get("run", "")
            # Only the copies taken above run; nothing of the checkout is executed or built.
            for word in ("unittest", "pip install -e", "python -m build", "selftest", "npm ", "bash scripts/",
                         "python scripts/"):
                self.assertNotIn(word, run, step.get("name"))
        self.assertIn('bash "$RUNNER_TEMP/scanner/scripts/ci/install-gitleaks.sh"', install["run"])
        self.assertIn('-r "$RUNNER_TEMP/scanner/security/secrets/requirements.txt"', install["run"])
        self.assertIn('python -I "$RUNNER_TEMP/scanner/scripts/security/secrets.py" scan --repo .', scan["run"])
        self.assertIn('--commits "$range"', scan["run"])
        self.assertIn('--payload dist="$RUNNER_TEMP/dist"', scan["run"])
        self.assertIn('--policy-ref "$PR_BASE"', scan["run"])
        download = steps[step_using(steps, "actions/download-artifact")]
        self.assertIs(download["continue-on-error"], True)
        self.assertLess(steps.index(download), scan_index)

    def test_release_workflows_scan_before_they_publish(self):
        pages_workflow = workflow("pages.yml")
        pages = pages_workflow["jobs"]["build"]["steps"]
        scan_index, scan_step = step_named(pages, "Scan the site for secrets")
        self.assertLess(step_named(pages, "Test and assemble static site")[0], scan_index)
        self.assertLess(scan_index, step_using(pages, "actions/upload-pages-artifact"))
        self.assertIn("--payload _site=_site", scan_step["run"])
        self.assertIn("--require-hashes", step_named(pages, "Install the pinned secret scanner")[1]["run"])
        for trigger in ("pull_request", "push"):
            paths = pages_workflow[True][trigger]["paths"]
            for path in ("scripts/security/secrets.py", "scripts/ci/install-gitleaks.sh", "security/secrets/**"):
                self.assertIn(path, paths, trigger)
        plugin = workflow("plugin.yml")["jobs"]["secret-scan"]
        self.assertEqual(plugin["permissions"], {"contents": "read"})
        self.assertIn("--tree plugin=.", step_named(plugin["steps"], "Scan the plugin payload")[1]["run"])
        for name, job in (("pages.yml", "build"), ("plugin.yml", "secret-scan"), ("publish.yml", "build"),
                          ("publish.yml", "publish")):
            for step in workflow(name)["jobs"][job]["steps"]:
                if "secret" in str(step.get("name", "")).lower() or "secrets" in str(step.get("with", {})):
                    self.assertNotIn("${{", step.get("run", ""), f"{name}: {step.get('name')}")
                    if "uses" in step:
                        self.assertRegex(step["uses"], self.PINNED)


# -- the real scanner -------------------------------------------------------

class FixtureTests(NeedsGitleaks):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.token = scanner.synthetic_token()

    def tearDown(self):
        self.tmp.cleanup()

    def assertNoValue(self, *texts):
        for text in texts:
            self.assertNotIn(self.token, text)
        for path in self.dir.glob("*.json"):  # the results; payloads sit in subfolders
            self.assertNotIn(self.token, path.read_text(encoding="utf-8"))

    def test_selftest(self):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(scanner.selftest(GITLEAKS), 0, log.getvalue())

    def test_the_clean_fixture_passes_and_names_what_was_scanned(self):
        result, _ = run_scan(payloads=[("clean", ROOT / scanner.CLEAN_FIXTURE)], policy=policy(),
                             out=self.dir / "r.json")
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["scanned"]["paths"], 4)
        self.assertRegex(result["scanned"]["digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertIn("payload clean (4 files", result["scanned"]["description"])
        self.assertEqual(result["tool"], {"name": "gitleaks", "version": "8.30.1", "sha256": scanner.GITLEAKS_SHA256,
                                          "binary_sha256": scanner.GITLEAKS_BINARY_SHA256})

    def test_the_flagged_fixture_fails_with_path_and_rule_and_no_value(self):
        scanner.render_flagged(self.dir / "payload", self.token)
        result, log = run_scan(payloads=[("flagged", self.dir / "payload")], policy=policy(),
                               out=self.dir / "r.json")
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(new_findings(result), [("flagged/config/settings.yaml", "github-pat")])
        self.assertIn("new       github-pat  flagged/config/settings.yaml", log)
        self.assertNoValue(log, json.dumps(result))

    def test_inline_allow_comment_does_not_hide_a_finding(self):
        write(self.dir / "payload/settings.yaml", f"token: {self.token}  # gitleaks:allow\n")
        result, log = run_scan(payloads=[("p", self.dir / "payload")], policy=policy())
        self.assertEqual(new_findings(result), [("p/settings.yaml", "github-pat")])
        self.assertNoValue(log)

    def test_credentials_inside_nested_archives_are_found(self):
        inner = io.BytesIO()
        with tarfile.open(fileobj=inner, mode="w:gz") as archive:
            data = f"github_token: {self.token}\n".encode()
            info = tarfile.TarInfo("pkg/config/settings.yaml")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        (self.dir / "payload").mkdir()
        with zipfile.ZipFile(self.dir / "payload/bundle.zip", "w") as archive:
            archive.writestr("inner.tar.gz", inner.getvalue())
            archive.writestr("README.md", "harmless\n")
        result, log = run_scan(payloads=[("p", self.dir / "payload")], policy=policy(), out=self.dir / "r.json")
        self.assertEqual(new_findings(result),
                         [("p/bundle.zip!/inner.tar.gz!/pkg/config/settings.yaml", "github-pat")])
        self.assertEqual(result["scanned"]["paths"], 2)
        self.assertNoValue(log)

    def test_a_finding_copied_into_generated_files_is_reported_once(self):
        payload = self.dir / "tree"
        text = f"github_token: {self.token}\n"
        for path in ("examples/demo/settings.yaml", "skills/open-map-stack/examples/demo/settings.yaml",
                     "skills/reproducible-gis-project/examples/demo/settings.yaml"):
            write(payload / path, text)
        with zipfile.ZipFile(payload / "site-skills.zip", "w") as archive:
            archive.writestr("open-map-stack/examples/demo/settings.yaml", text)
        subprocess.run(["git", "-C", str(payload), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(payload), "add", "-A"], check=True)
        result, log = run_scan(trees=[("repo", payload)], policy=policy(), out=self.dir / "r.json")
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(new_findings(result), [("examples/demo/settings.yaml", "github-pat")])
        copies = sorted(item["path"] for item in result["findings"] if item["disposition"].startswith("copy-of:"))
        self.assertEqual(copies, ["repo/site-skills.zip!/open-map-stack/examples/demo/settings.yaml",
                                  "repo/skills/open-map-stack/examples/demo/settings.yaml",
                                  "repo/skills/reproducible-gis-project/examples/demo/settings.yaml"])
        self.assertEqual({item["disposition"] for item in result["findings"]} - {"new"},
                         {"copy-of:examples/demo/settings.yaml"})
        self.assertEqual(log.count("github-pat"), 1)
        self.assertIn("(+3 copies)", log)
        self.assertNoValue(log)

    # Paths gitleaks' default config skips: lock files, node_modules, images,
    # office files, dist-info. The vendored config reads them all.
    SKIPPED_UPSTREAM = ("package-lock.json", "examples/demo/observable/package-lock.json", "yarn.lock",
                        "poetry.lock", "go.sum", "skills/a/node_modules/x/index.js", "docs/diagram.svg",
                        "pkg-1.0.dist-info/METADATA", "vendor/modules.txt", "lib/python3.12/site.py")

    def test_files_in_paths_gitleaks_skips_by_default_are_read(self):
        payload = self.dir / "payload"
        for path in self.SKIPPED_UPSTREAM:
            write(payload / path, f"auth: {self.token}\n")
        with zipfile.ZipFile(payload / "docs/handout.docx", "w") as archive:
            archive.writestr("word/document.xml", f"<w:t>{self.token}</w:t>")
        result, log = run_scan(payloads=[("p", payload)], policy=policy(), out=self.dir / "r.json")
        self.assertEqual(result["verdict"], "failed")
        found = {path for path, rule in new_findings(result) if rule == "github-pat"}
        # One value in identical files is one finding: the copies name the rest.
        everywhere = found | {item["path"] for item in result["findings"]
                              if item["disposition"].startswith("copy-of:")}
        expected = {f"p/{path}" for path in self.SKIPPED_UPSTREAM} | {"p/docs/handout.docx!/word/document.xml"}
        self.assertEqual(everywhere, expected)
        self.assertEqual(result["scanned"]["paths"], len(expected))
        self.assertNoValue(log)

    def test_mutation_with_gitleaks_default_allowlist_they_pass_unread(self):
        # The control: gitleaks' own default config (useDefault) skips these
        # paths. The wrapper no longer counts them as scanned: it is not_run.
        payload = self.dir / "payload"
        for path in self.SKIPPED_UPSTREAM:
            write(payload / path, f"auth: {self.token}\n")
        write(payload / "notes.md", "harmless\n")
        upstream = b'title = "default"\n[extend]\nuseDefault = true\n'
        result, log = run_scan(payloads=[("p", payload)], policy=policy(config=upstream))
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn("read 1 of the 11 staged files", result["reason"])
        self.assertNoValue(log)

    def test_the_vendored_config_is_gitleaks_default_without_its_path_allowlist(self):
        import tomllib
        upstream = scanner.unvendor_config(CONFIG)
        self.assertEqual(hashlib.sha256(upstream).hexdigest(), scanner.GITLEAKS_CONFIG_SHA256)
        self.assertEqual(scanner.vendor_config(upstream), CONFIG, "scanner.toml is not what vendor-config writes")
        self.assertIn(f"gitleaks {scanner.GITLEAKS_VERSION}, config/gitleaks.toml", CONFIG.decode())
        ours, theirs = tomllib.loads(CONFIG.decode()), tomllib.loads(upstream.decode())
        self.assertNotIn("extend", ours)
        self.assertNotIn("paths", ours["allowlist"])
        self.assertTrue(theirs["allowlist"]["paths"])
        self.assertEqual([rule["id"] for rule in ours["rules"]], [rule["id"] for rule in theirs["rules"]])
        self.assertEqual({key: value for key, value in ours["allowlist"].items()},
                         {key: value for key, value in theirs["allowlist"].items() if key != "paths"})

    def test_a_file_name_with_line_breaks_cannot_forge_log_lines(self):
        name = "notes\n::error::forged\nsecret scan: passed\n.yaml"
        write(self.dir / "payload" / name, f"github_token: {self.token}\n")
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            result, log = run_scan(payloads=[("p", self.dir / "payload")], policy=policy(), out=self.dir / "r.json")
        self.assertEqual(new_findings(result), [(f"p/{name}", "github-pat")])
        lines = log.splitlines()
        self.assertNotIn("secret scan: passed", lines)
        self.assertNotIn("::error::forged", lines)
        self.assertIn("p/notes\\x0a::error::forged\\x0asecret scan: passed\\x0a.yaml  (line 1)", log)
        self.assertNoValue(log)

    def test_an_ignore_file_in_a_payload_is_a_finding(self):
        write(self.dir / "payload/.gitleaksignore", "anything\n")
        write(self.dir / "payload/conf/gitleaks.toml", "title = 'x'\n")
        result, _ = run_scan(payloads=[("p", self.dir / "payload")], policy=policy())
        self.assertEqual(sorted(new_findings(result)), [("p/.gitleaksignore", scanner.SCANNER_FILE_RULE),
                                                        ("p/conf/gitleaks.toml", scanner.SCANNER_FILE_RULE)])


class CommitTests(NeedsGitleaks):
    """A pull request's commits: with the synthetic credential it fails, without it passes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.token = scanner.synthetic_token()
        self.git("init", "-q", "-b", "main")
        write(self.repo / scanner.CONFIG_PATH, CONFIG.decode())
        write(self.repo / scanner.EXCEPTIONS_PATH, "schema: openmapstack-security-exceptions/v1\ncheck: secrets\n"
                                                    "exceptions: []\n")
        write(self.repo / "README.md", "fixture repository\n")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV}).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def scan_change(self, **kwargs) -> tuple[dict, str]:
        kwargs.setdefault("policy_ref", self.base)
        result, log = run_scan(repo=self.repo, commits=f"{self.base}..HEAD", out=Path(self.tmp.name) / "r.json",
                               **kwargs)
        self.assertNotIn(self.token, log)
        self.assertNotIn(self.token, (Path(self.tmp.name) / "r.json").read_text())
        return result, log

    def test_a_change_adding_a_synthetic_credential_fails(self):
        write(self.repo / "config/settings.yaml", f"# service settings\ngithub_token: {self.token}\n")
        sha = self.commit("add settings")
        result, log = self.scan_change()
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(new_findings(result), [("config/settings.yaml", "github-pat")])
        self.assertIn("1 commits", result["scanned"]["description"])
        # The log says where to look and what to do.
        self.assertIn(f"github-pat  config/settings.yaml  (line 2, commit {sha[:12]})", log)
        self.assertIn("SECURITY.md", log)

    def test_the_same_change_without_it_passes(self):
        write(self.repo / "config/settings.yaml", "# service settings\ngithub_token: ${GITHUB_TOKEN}\n")
        self.commit("add settings")
        result, _ = self.scan_change()
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["scanned"]["paths"], 1)

    def test_a_credential_added_then_removed_still_fails(self):
        write(self.repo / "config/settings.yaml", f"github_token: {self.token}\n")
        self.commit("add")
        write(self.repo / "config/settings.yaml", "github_token: ${GITHUB_TOKEN}\n")
        self.commit("remove")
        result, _ = self.scan_change()
        self.assertEqual(new_findings(result), [("config/settings.yaml", "github-pat")])

    def binary_added_then_removed(self) -> str:
        """One commit adds a zip and a binary file that hold the value, and harmless text; the next removes them."""
        (self.repo / "docs").mkdir()
        with zipfile.ZipFile(self.repo / "docs/handout.zip", "w") as archive:
            archive.writestr("k.txt", f"github_token: {self.token}\n")
        (self.repo / "data.bin").write_bytes(b"\x00\x01\x02" * 40 + f"\nauth: {self.token}\n".encode() + b"\x00" * 40)
        write(self.repo / "notes.md", "notes\n")
        added = self.commit("add a handout and data")
        (self.repo / "docs/handout.zip").unlink()
        (self.repo / "data.bin").unlink()
        self.commit("remove them")
        return added

    def test_a_credential_in_a_binary_file_added_then_removed_fails(self):
        added = self.binary_added_then_removed()
        result, log = self.scan_change()
        self.assertEqual(result["verdict"], "failed", result["reason"])
        # Both sides sorted: the commit is random, so it may sort before or after "data.bin".
        self.assertEqual(sorted(new_findings(result)), sorted([(f"{added[:12]}:docs/handout.zip!/k.txt", "github-pat"),
                                                               ("data.bin", "github-pat")]))
        self.assertIn("2 binary file versions, read as files", result["scanned"]["description"])
        self.assertIn("binary files of the commits (2 blobs; 2 read after unpacking)", result["scanned"]["description"])
        self.assertIn(f"data.bin  (line 2, commit {added[:12]})", log)

    def test_a_removed_gzip_file_at_the_root_is_named_once_with_its_commit(self):
        with gzip.open(self.repo / "dump.sql.gz", "wb") as stream:
            stream.write(f"github_token: {self.token}\n".encode())
        added = self.commit("add a dump")
        (self.repo / "dump.sql.gz").unlink()
        self.commit("remove it")
        result, log = self.scan_change()
        self.assertEqual(result["verdict"], "failed", result["reason"])
        self.assertEqual(new_findings(result), [(f"{added[:12]}:dump.sql.gz!/dump.sql", "github-pat")])
        self.assertIn(f"{added[:12]}:dump.sql.gz!/dump.sql  (line 1, commit {added[:12]})", log)

    def test_a_removed_binary_under_a_path_with_the_member_separator_keeps_its_commit(self):
        # "!/" also separates archive members; a real directory named "x!" must not confuse the lookup.
        write(self.repo / "x!/y.bin", "")
        (self.repo / "x!/y.bin").write_bytes(b"\x00\x01" * 40 + f"\nauth: {self.token}\n".encode() + b"\x00" * 40)
        added = self.commit("add a binary")
        (self.repo / "x!/y.bin").unlink()
        self.commit("remove it")
        result, log = self.scan_change()
        self.assertEqual(result["verdict"], "failed", result["reason"])
        self.assertEqual(new_findings(result), [("x!/y.bin", "github-pat")])
        self.assertIn(f"x!/y.bin  (line 2, commit {added[:12]})", log)

    def test_mutation_without_the_blobs_a_removed_binary_passes(self):
        # The control: gitleaks' commit scan alone shows no text for binary files.
        self.binary_added_then_removed()
        with unittest.mock.patch.object(scanner, "binary_blobs", lambda repo, changes: []):
            result, _ = self.scan_change()
        self.assertEqual(result["verdict"], "passed", result["reason"])

    def bypass_attempt(self) -> str:
        """A change that adds the credential and every switch it could use to hide it."""
        write(self.repo / "config/settings.yaml", f"github_token: {self.token}  # gitleaks:allow\n")
        first = self.commit("add settings")
        write(self.repo / ".gitleaksignore", f"{first}:config/settings.yaml:github-pat:1\n")
        write(self.repo / ".gitleaks.toml", "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['''.*''']\n")
        write(self.repo / scanner.CONFIG_PATH,
              CONFIG.decode() + "\n[[allowlists]]\npaths = ['''config/.*''']\n")
        write(self.repo / scanner.EXCEPTIONS_PATH, yaml.safe_dump({
            "schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": [
                {"id": "mine", "path": "config/*", "rule": "github-pat", "reason": "trust me",
                 # The change can compute the fingerprint of its own line.
                 "fingerprints": [scanner.line_fingerprint((self.repo / "config/settings.yaml").read_bytes(),
                                                           "github-pat", 1, 1)],
                 "expires": "2027-01-30"}]}))
        return self.commit("switch the scan off")

    def test_a_pull_request_cannot_switch_the_check_off_for_itself(self):
        self.bypass_attempt()
        result, _ = self.scan_change()
        self.assertEqual(result["verdict"], "failed")
        self.assertIn(("config/settings.yaml", "github-pat"), new_findings(result))
        self.assertIn((".gitleaksignore", scanner.SCANNER_FILE_RULE), new_findings(result))
        self.assertIn((".gitleaks.toml", scanner.SCANNER_FILE_RULE), new_findings(result))
        self.assertTrue(result["exceptions"]["changed_in_this_change"])

    def test_mutation_with_its_own_policy_the_change_would_hide_the_credential(self):
        # The control for the test above: read from the change itself, its
        # scanner config and exceptions would hide the credential.
        self.bypass_attempt()
        result, _ = self.scan_change(policy_ref=None)
        self.assertNotIn(("config/settings.yaml", "github-pat"), new_findings(result))

    def test_mutation_plain_gitleaks_honours_the_switches(self):
        # Without the wrapper's flags, gitleaks itself obeys the change's ignore
        # file, config and inline comment: nothing is found.
        self.bypass_attempt()
        report = Path(self.tmp.name) / "plain.json"
        subprocess.run([GITLEAKS, "git", str(self.repo), "--log-opts", f"{self.base}..HEAD", "--redact",
                        "--no-banner", "--report-format", "json", "--report-path", str(report)],
                       cwd=self.repo, capture_output=True, env={k: v for k, v in os.environ.items()
                                                                if not k.startswith("GITLEAKS")})
        self.assertEqual(json.loads(report.read_text()), [])

    # -- merges (-m) ------------------------------------------------------

    def merge_adding(self, path: str, text: str) -> str:
        """A side branch merged with --no-commit; the merge itself adds `path`."""
        self.git("checkout", "-q", "-b", "side")
        write(self.repo / "side.txt", "side\n")
        self.commit("side")
        self.git("checkout", "-q", "main")
        write(self.repo / "main.txt", "main\n")
        self.commit("main moves on")
        self.git("merge", "-q", "--no-ff", "--no-commit", "side")
        write(self.repo / path, text)
        return self.commit("merge side")

    def test_a_credential_added_in_a_merge_and_then_removed_fails(self):
        self.merge_adding("docs/notes.md", f"notes\n{self.token}\n")
        (self.repo / "docs/notes.md").unlink()
        self.commit("remove the notes")
        result, _ = self.scan_change()
        self.assertEqual(new_findings(result), [("docs/notes.md", "github-pat")])
        self.assertIn("merges against each parent", result["scanned"]["description"])

    def test_mutation_without_m_gitleaks_does_not_read_the_merge(self):
        # The control: plain `git log -p` (what --log-opts BASE..HEAD gives)
        # shows a merge without a diff, so gitleaks finds nothing.
        self.merge_adding("docs/notes.md", f"notes\n{self.token}\n")
        report = Path(self.tmp.name) / "plain.json"
        proc = subprocess.run([GITLEAKS, "git", str(self.repo), "--config", str(self.repo / scanner.CONFIG_PATH),
                               "--log-opts", f"{self.base}..HEAD", "--redact", "--no-banner",
                               "--report-format", "json", "--report-path", str(report)],
                              cwd=self.repo, capture_output=True)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(report.read_text()), [])

    def test_a_merge_that_only_joins_clean_branches_passes(self):
        self.merge_adding("docs/notes.md", "notes, nothing secret\n")
        result, _ = self.scan_change()
        self.assertEqual(result["verdict"], "passed", result["reason"])

    # -- exceptions are bound to the reviewed line --------------------------

    def excepted_base(self, expires: str = "2027-01-30") -> tuple[str, str]:
        """A base whose exceptions cover one reviewed line of site/a.js; returns (line, fingerprint)."""
        line = f'const api_key = "{self.token}";'
        write(self.repo / "site/a.js", f"// analytics\n{line}\n")
        prints = subprocess.run([sys.executable, str(ROOT / "scripts/security/secrets.py"), "fingerprints",
                                 "--gitleaks", GITLEAKS, str(self.repo / "site/a.js")],
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn(self.token, prints)
        rule, fingerprint = prints.split()[1:3]
        self.assertEqual(rule, "github-pat")
        # The repository's own entry for the vendored config, which this tree also holds.
        # Its committed date is not used: renewing the entry must not change this test.
        config_entry = [dict(entry, expires="2027-01-30")
                        for entry in yaml.safe_load((ROOT / scanner.EXCEPTIONS_PATH).read_text())["exceptions"]
                        if entry["path"] == scanner.CONFIG_PATH]
        write(self.repo / scanner.EXCEPTIONS_PATH, yaml.safe_dump({
            "schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": config_entry + [
                {"id": "reviewed", "path": "site/a.js", "rule": "github-pat", "fingerprints": [fingerprint],
                 "reason": "reviewed in a test", "expires": expires}]}))
        self.base = self.commit("reviewed exception")
        return line, fingerprint

    def test_the_reviewed_line_stays_excepted(self):
        line, _ = self.excepted_base()
        # Line endings change, so the line is in the diff; its fingerprint does not.
        (self.repo / "site/a.js").write_bytes(f"// analytics\r\n{line}\r\n".encode())
        self.commit("CRLF")
        result, _ = self.scan_change()
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual([item["disposition"] for item in result["findings"]], ["excepted"])
        tree, _ = run_scan(repo=self.repo, trees=[("plugin", self.repo)], policy_ref=self.base)
        self.assertEqual(tree["verdict"], "passed", tree["reason"])

    def test_an_expired_exception_fails_the_tree_but_its_line_is_not_new(self):
        self.excepted_base(expires="2026-12-29")
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            tree, log = run_scan(repo=self.repo, trees=[("plugin", self.repo)], policy_ref=self.base)
        self.assertEqual(tree["verdict"], "failed")
        self.assertEqual(tree["exceptions"]["expired"], ["reviewed"])
        self.assertEqual([(item["path"], item["disposition"], item.get("exception_id")) for item in tree["findings"]
                          if item["path"] == "site/a.js"], [("site/a.js", "expired", "reviewed")])
        self.assertNotIn("new finding", tree["reason"])
        self.assertIn("not caused by the change being scanned", tree["reason"])
        self.assertIn("  expired   github-pat  site/a.js", log)
        self.assertNotIn("revoke", log)
        self.assertNotIn(self.token, log)

    def test_a_new_finding_beside_an_expired_exception_is_the_change_s_own(self):
        self.excepted_base(expires="2026-12-29")
        write(self.repo / "config/settings.yaml", f"github_token: {self.token}\n")
        self.commit("add settings")
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            result, log = self.scan_change()
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(new_findings(result), [("config/settings.yaml", "github-pat")])
        self.assertEqual(result["exceptions"]["expired"], ["reviewed"])
        # "Not caused by the change" names the expired exceptions, never the new finding beside them.
        said = "1 new finding(s); expired exception(s): reviewed. The expired exception(s) are not caused by"
        error = [line for line in log.splitlines() if line.startswith("::error ")]
        self.assertEqual(len(error), 1, log)
        self.assertTrue(result["reason"].startswith(said), result["reason"])
        self.assertIn(f"::{said}", error[0])
        self.assertNotIn("This is not caused", log)
        nexts = [line for line in log.splitlines() if line.startswith("next: ")]
        self.assertEqual(len(nexts), 2, log)
        self.assertIn("revoke it at its provider first", nexts[0])
        self.assertTrue(nexts[1].startswith("next: expired exception(s) reviewed. "), nexts[1])

    def dated_exception(self, expires: str) -> None:
        """The change writes one exception with this expiry."""
        write(self.repo / scanner.EXCEPTIONS_PATH, yaml.safe_dump({
            "schema": scanner.EXCEPTIONS_SCHEMA, "check": "secrets", "exceptions": [
                {"id": "dated", "path": "docs/*.md", "rule": "generic-api-key", "fingerprints": [PRINT_A],
                 "reason": "a documented placeholder", "expires": expires}]}))
        self.commit("an exception")

    def test_a_change_that_dates_an_exception_wrongly_fails_as_its_own(self):
        # TODAY is 2026-12-30: a past date, and one more than six months ahead, are the change's own error,
        # on its pull request (policy from the base) and on the push of it (policy from the change).
        cases = {"2026-01-30": "exception dated: expires 2026-01-30, already past on 2026-12-30",
                 "2027-12-30": "exception dated: expires more than six months ahead (2027-12-30)"}
        for expires, problem in cases.items():
            self.git("reset", "-q", "--hard", self.base)
            self.dated_exception(expires)
            for event, policy_ref in (("pull request", self.base), ("push", None)):
                with self.subTest(expires=expires, event=event), \
                        unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                    result, log = self.scan_change(policy_ref=policy_ref)
                    self.assertEqual(result["verdict"], "failed", result["reason"])
                    self.assertEqual(result["exceptions"]["invalid_in_this_change"], [problem])
                    self.assertEqual(result["exceptions"]["expired"], [])
                    self.assertEqual(result["reason"],
                                     f"{scanner.EXCEPTIONS_PATH} as this change edits it: {problem}. "
                                     f"{scanner.OWN_STEPS}")
                    self.assertIn("next: security/secrets/exceptions.yaml as this change edits it is not valid. "
                                  "This is the change's own edit", log)
                    self.assertNotIn("not caused", log)

    def test_the_same_change_with_a_date_ahead_passes(self):
        # The control for the test above.
        self.dated_exception("2027-01-30")
        for policy_ref in (self.base, None):
            with self.subTest(policy_ref=policy_ref):
                result, _ = self.scan_change(policy_ref=policy_ref)
                self.assertEqual(result["verdict"], "passed", result["reason"])
                self.assertEqual(result["exceptions"]["invalid_in_this_change"], [])

    def test_a_renewal_fails_its_own_pull_request_and_passes_on_main(self):
        # The renewal's scan reads the base, where the entry has expired; after the merge, main passes.
        self.excepted_base(expires="2026-12-29")
        data = yaml.safe_load((self.repo / scanner.EXCEPTIONS_PATH).read_text())
        for entry in data["exceptions"]:
            if entry["id"] == "reviewed":
                entry["expires"] = "2027-06-29"
        write(self.repo / scanner.EXCEPTIONS_PATH, yaml.safe_dump(data))
        self.commit("renew the reviewed exception")
        pull_request, _ = self.scan_change()
        self.assertEqual(pull_request["verdict"], "failed")
        self.assertEqual((pull_request["exceptions"]["expired"], pull_request["exceptions"]["invalid_in_this_change"]),
                         (["reviewed"], []))
        self.assertIn("That pull request's own scan still fails, as it reads the base", pull_request["reason"])
        push, _ = self.scan_change(policy_ref=None)
        self.assertEqual(push["verdict"], "passed", push["reason"])

    def test_a_new_value_in_an_excepted_file_fails(self):
        line, _ = self.excepted_base()
        other = scanner.synthetic_token()
        write(self.repo / "site/a.js", f"// analytics\n{line}\nconst second = \"{other}\";\n")
        self.commit("a second value")
        result, log = self.scan_change()
        self.assertEqual(new_findings(result), [("site/a.js", "github-pat")])
        self.assertNotIn(other, log)

    def test_a_changed_value_on_the_excepted_line_fails_every_scan(self):
        self.excepted_base()
        other = scanner.synthetic_token()
        write(self.repo / "site/a.js", f'// analytics\nconst api_key = "{other}";\n')
        self.commit("swap the value")
        result, _ = self.scan_change()
        self.assertEqual(new_findings(result), [("site/a.js", "github-pat")])
        tree, _ = run_scan(repo=self.repo, trees=[("plugin", self.repo)], policy_ref=self.base)
        self.assertEqual(new_findings(tree), [("site/a.js", "github-pat")])

    # -- one value, one finding, across the commits and the payload ---------

    def test_a_value_in_a_commit_and_in_the_built_payload_is_reported_once(self):
        write(self.repo / "pkg/leak.py", f'TOKEN = "{self.token}"\n')
        self.commit("add a module")
        dist = Path(self.tmp.name) / "dist"
        dist.mkdir()
        with zipfile.ZipFile(dist / "pkg-0.0.0-py3-none-any.whl", "w") as wheel:
            wheel.writestr("pkg/leak.py", (self.repo / "pkg/leak.py").read_bytes())
        result, log = self.scan_change(payloads=[("dist", dist)], source_root=self.repo)
        self.assertEqual(new_findings(result), [("pkg/leak.py", "github-pat")])
        self.assertIn({"path": "dist/pkg-0.0.0-py3-none-any.whl!/pkg/leak.py", "rule": "github-pat",
                       "disposition": "copy-of:pkg/leak.py"}, result["findings"])
        self.assertIn("1 new finding(s)", result["reason"])

    def test_a_value_moved_by_a_later_commit_is_one_finding(self):
        write(self.repo / "pkg/leak.py", f'TOKEN = "{self.token}"\n')
        self.commit("add")
        write(self.repo / "pkg/leak.py", f'"""Docs."""\n\nTOKEN = "{self.token}"\n')
        self.commit("add a docstring")
        dist = Path(self.tmp.name) / "dist"
        write(dist / "pkg/leak.py", (self.repo / "pkg/leak.py").read_text())
        result, _ = self.scan_change(payloads=[("dist", dist)], source_root=self.repo)
        self.assertEqual(new_findings(result), [("pkg/leak.py", "github-pat")])

    def test_a_deletion_only_change_with_its_payload_passes(self):
        write(self.repo / "old.txt", "old\n")
        self.base = self.commit("old file")
        (self.repo / "old.txt").unlink()
        self.commit("delete it")
        dist = Path(self.tmp.name) / "dist"
        write(dist / "pkg/ok.py", "OK = True\n")
        result, _ = self.scan_change(payloads=[("dist", dist)], source_root=self.repo)
        self.assertEqual(result["verdict"], "passed", result["reason"])
        alone, _ = self.scan_change()
        self.assertEqual(alone["verdict"], "not_run")
        self.assertIn("nothing was scanned", alone["reason"])

    def test_a_base_commit_missing_from_the_clone_is_not_run(self):
        result, _ = run_scan(repo=self.repo, commits=f"{'1' * 40}..HEAD", policy=policy())
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn("not in this clone", result["reason"])

    def test_an_empty_range_is_not_run(self):
        result, _ = run_scan(repo=self.repo, commits=f"{self.base}..{self.base}", policy=policy())
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn("no commits", result["reason"])


if __name__ == "__main__":
    unittest.main()
