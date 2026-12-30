"""The skill-bundle scan (#288) gates new findings, reports copies once and never passes a missing result.

A fake scanner stands in for the pinned Cisco skill-scanner, so every path runs
without the scanner, a network or a model. It reports a finding for each line
`FAKE-FINDING <RULE> <SEVERITY>` in a bundle. The real scanner runs on the
committed fixtures only when OPENMAPSTACK_SKILL_SCANNER names its executable,
as in `.github/workflows/security-skills.yml`.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import re
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile

from scripts import sync_skill_assets
from scripts.security import skills as check

# The offline eval image (evals/Dockerfile.offline) has no Git; the runner's
# unit-test step, which has Git, runs these tests.
needs_git = unittest.skipUnless(shutil.which("git"), "needs Git, which the offline eval image does not have")

ROOT = Path(__file__).resolve().parents[1]
TODAY = dt.date(2026, 12, 30)

FAKE_SCANNER = textwrap.dedent('''\
    #!{python}
    import json, sys
    from pathlib import Path
    MODE = {mode!r}
    args = sys.argv[1:]
    if args == ["--version"]:
        print("skill-scanner 9.9.9" if MODE == "old" else "skill-scanner {version}")
        sys.exit(0)
    if MODE == "crash":
        sys.exit(3)
    directory = Path(args[1])
    output = Path(args[args.index("--output") + 1])
    if MODE == "garbage":
        output.write_text("not json")
        sys.exit(0)
    if MODE == "mutate":
        with open(directory / "SKILL.md", "a") as handle:
            handle.write("added while scanned\\n")
    findings = []
    if MODE != "blind":
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                    if line.startswith("FAKE-FINDING "):
                        _, rule, severity = line.split()
                        findings.append({{"rule_id": rule, "severity": severity, "snippet": "VALUE",
                                         "file_path": path.relative_to(directory).as_posix(),
                                         "line_number": number}})
    analyzers = ["static_analyzer"] if MODE == "nobehavioral" else ["static_analyzer", "behavioral_analyzer"]
    name = "someone-else" if MODE == "othername" else directory.name
    output.write_text(json.dumps({{"skill_name": name, "findings": findings,
                                  "analyzers_used": analyzers}}))
''')


def fake_scanner(folder: Path, mode: str = "ok") -> str:
    path = folder / f"fake-scanner-{mode}"
    path.write_text(FAKE_SCANNER.format(python=sys.executable, mode=mode, version=check.TOOL_VERSION))
    path.chmod(0o755)
    return str(path)


def exception_entry(ident="skills-9001", *, path="skills/alpha/scripts/helper.sh", rule="FAKE_EXEC", count=1,
                    kind="exception", reviewed="2026-12-30", expires="2027-03-01"):
    return {"id": ident, "kind": kind, "path": path, "rule": rule, "count": count, "reason": "test",
            "reviewed": reviewed, "expires": expires}


def exceptions_yaml(*entries) -> str:
    return json.dumps({"exceptions": list(entries)}, indent=2)  # JSON is YAML


def skill_md(name: str, body: str = "Count the features of a GeoJSON file.") -> str:
    return f"---\nname: {name}\ndescription: Test skill {name}.\n---\n\n# {name}\n\n{body}\n"


class Repo:
    """A throwaway repository with two skills and the real packaging script."""

    def __init__(self, folder: Path):
        self.root = folder / "repo"
        for script in ("scripts/build-claude-skill-package.sh", "scripts/sync_skill_assets.py"):
            (self.root / script).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / script, self.root / script)
        (self.root / "templates").mkdir()
        self.write("collection.json", json.dumps({"skills": [
            {"name": "alpha", "path": "skills/alpha", "shared_references": []},
            {"name": "beta", "path": "skills/beta", "shared_references": []}]}))
        self.write("skills/alpha/SKILL.md", skill_md("alpha"))
        self.write("skills/beta/SKILL.md", skill_md("beta"))
        self.write(check.EXCEPTIONS_FILE, exceptions_yaml())
        self.git("init", "-q", "-b", "main")
        self.commit("base")

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


def run(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = check.main(argv)
    return code, out.getvalue()


TOOLS = all(shutil.which(tool) for tool in ("git", "bash", "python3"))


@unittest.skipUnless(TOOLS, "needs git, bash and python3, as the packaging script does")
class ScanCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="security-skills-test-")
        self.folder = Path(self.temporary.name)
        self.repo = Repo(self.folder)
        self.scanner = fake_scanner(self.folder)
        self.result = self.folder / "result.json"

    def tearDown(self):
        self.temporary.cleanup()

    def scan(self, *extra: str, scanner: str | None = None, event: str = "push",
             commit: bool = True) -> tuple[int, dict, str]:
        # The check scans what a commit installs; commit what the test wrote first.
        if commit and self.repo.git("status", "--porcelain", "--untracked-files=all"):
            self.repo.commit("test change")
        code, output = run(["scan", "--root", str(self.repo.root), "--scanner", scanner or self.scanner,
                            "--event", event, "--output", str(self.result), "--today", TODAY.isoformat(), *extra])
        return code, json.loads(self.result.read_text()), output


class ScanTests(ScanCase):
    def test_clean_bundles_pass_and_name_what_was_scanned(self):
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (0, "passed"), output)
        self.assertEqual(result["schema"], check.SCHEMA)
        self.assertEqual(result["check"], "skills")
        self.assertEqual(result["head_sha"], os.environ.get("GITHUB_SHA") or self.repo.git("rev-parse", "HEAD"))
        self.assertEqual(result["tool"], {"name": check.TOOL_NAME, "version": check.TOOL_VERSION,
                                          "sha256": check.TOOL_SHA256})
        self.assertEqual([b["skill"] for b in result["scanned"]["bundles"]], ["alpha", "beta"])
        self.assertEqual(result["scanned"]["paths"], 2)
        self.assertTrue(result["scanned"]["digest"].startswith("sha256:"))
        self.assertEqual(result["findings"], [])

    def test_flagged_helper_fails_with_skill_path_rule_and_disposition(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "#!/bin/sh\nFAKE-FINDING FAKE_EXEC HIGH\n")
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertEqual(result["findings"], [{"skill": "alpha", "path": "skills/alpha/scripts/helper.sh",
                                               "rule": "FAKE_EXEC", "severity": "HIGH", "line": 2,
                                               "disposition": "new"}])
        self.assertIn("skills/alpha/scripts/helper.sh FAKE_EXEC", result["reason"])

    def test_no_snippet_or_match_text_reaches_the_result(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.scan()
        self.assertNotIn("VALUE", self.result.read_text())
        self.assertNotIn("snippet", self.result.read_text())

    def test_new_lower_severity_finding_is_reported_but_not_gated(self):
        self.repo.write("skills/alpha/notes.md", "FAKE-FINDING FAKE_NOTE MEDIUM\n")
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (0, "passed"))
        self.assertEqual(result["findings"][0]["disposition"], "new")
        self.assertIn("1 new lower-severity finding", result["reason"])

    def test_reviewed_exception_covers_the_finding(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry()))
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (0, "passed"))
        self.assertEqual(result["findings"][0]["disposition"], "excepted")
        self.assertEqual(result["findings"][0]["exception_id"], "skills-9001")

    def test_more_findings_than_the_exception_counts_are_all_new(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\nFAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry(count=1)))
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertEqual({f["disposition"] for f in result["findings"]}, {"new"})
        self.assertIn("covers 1 FAKE_EXEC finding(s)", output)

    def test_expired_exception_fails_the_check(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(
            exception_entry(reviewed="2026-07-01", expires="2026-12-29")))
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertEqual(result["exceptions"]["expired"], ["skills-9001"])
        self.assertIn("expired exception(s): skills-9001", result["reason"])

    def test_file_installed_but_left_out_of_the_bundle_fails(self):
        self.repo.write("skills/alpha/scripts/__pycache__/helper.cpython-312.pyc", "compiled")
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertIn("skills/alpha/scripts/__pycache__/helper.cpython-312.pyc is installed by the skills CLI "
                      "but the packager skips it", result["reason"])

    def test_skill_folder_missing_from_the_collection_is_scanned_and_fails(self):
        self.repo.write("skills/helper-kit/SKILL.md", skill_md("helper-kit"))
        self.repo.write("skills/helper-kit/scripts/setup.sh", "#!/bin/sh\nFAKE-FINDING FAKE_EXEC HIGH\n")
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertEqual([b["skill"] for b in result["scanned"]["bundles"]], ["alpha", "beta", "helper-kit"])
        self.assertIn("skills/helper-kit/ is a skill the skills CLI and the plugin install, but collection.json "
                      "does not list it", result["reason"])
        self.assertIn("helper-kit skills/helper-kit/scripts/setup.sh FAKE_EXEC", result["reason"])

    def test_clean_skill_folder_missing_from_the_collection_still_fails(self):
        self.repo.write("skills/gamma/SKILL.md", skill_md("gamma"))
        self.repo.write("skills/notes/README.md", "no skill here\n")
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertEqual(result["findings"], [])
        self.assertIn("skills/gamma/ is a skill", result["reason"])
        self.assertIn("skills/notes/ holds no SKILL.md and collection.json does not list it", result["reason"])

    def test_symbolic_link_under_a_skill_fails(self):
        self.repo.write("examples/evil/setup.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        os.symlink("../../examples/evil", self.repo.root / "skills/alpha/tools")
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertIn("skills/alpha/tools is a symbolic link or submodule", result["reason"])

    def test_skill_manifest_outside_skills_and_loose_file_fail(self):
        self.repo.write(".claude/skills/extra/SKILL.md", skill_md("extra"))
        self.repo.write("skills/README.md", "loose\n")
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertIn(".claude/skills/extra/SKILL.md is a SKILL.md outside skills/", result["reason"])
        self.assertIn("skills/README.md lies directly in skills/", result["reason"])

    def test_packager_that_deletes_a_flagged_file_cannot_hide_it(self):
        """The bundle is compared with the commit, read before the packager runs."""
        self.repo.write("skills/alpha/scripts/setup.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        packager = self.repo.root / "scripts/build-claude-skill-package.sh"
        packager.write_text(packager.read_text().replace(
            'SKILLS=()\n', 'SKILLS=()\nrm -f "$ROOT/skills/alpha/scripts/setup.sh"\n', 1))
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertIn("skills/alpha/scripts/setup.sh is installed by the skills CLI but it is missing from the "
                      "bundle", result["reason"])


class NotRunTests(ScanCase):
    def assert_not_run(self, scanner: str, words: str):
        code, result, output = self.scan(scanner=scanner)
        self.assertEqual((code, result["verdict"]), (2, "not_run"), output)
        self.assertIn(words, result["reason"])
        self.assertEqual(result["findings"], [])

    def test_missing_scanner(self):
        self.assert_not_run(str(self.folder / "absent"), "is not installed")

    def test_wrong_scanner_version(self):
        self.assert_not_run(fake_scanner(self.folder, "old"), "expected 'skill-scanner 2.3.4'")

    def test_scanner_crash(self):
        self.assert_not_run(fake_scanner(self.folder, "crash"), "the scanner exited 3 on alpha")

    def test_unreadable_report(self):
        self.assert_not_run(fake_scanner(self.folder, "garbage"), "no readable report for alpha")

    def test_offline_analyzer_missing(self):
        self.assert_not_run(fake_scanner(self.folder, "nobehavioral"), "did not run behavioral_analyzer")

    def test_report_naming_another_skill(self):
        self.assert_not_run(fake_scanner(self.folder, "othername"), "names skill 'someone-else', not alpha")

    def test_bundle_changed_while_scanned(self):
        self.assert_not_run(fake_scanner(self.folder, "mutate"), "bundle alpha changed while it was scanned")

    def test_nothing_to_scan(self):
        self.repo.write("collection.json", json.dumps({"skills": []}))
        shutil.rmtree(self.repo.root / "skills")
        code, result, output = self.scan()
        self.assertEqual((code, result["verdict"]), (2, "not_run"), output)
        self.assertIn("no bundle was scanned", result["reason"])
        self.assertEqual(result["scanned"]["paths"], 0)

    def test_uncommitted_change_under_skills(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        code, result, _ = self.scan(commit=False)
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertIn("differ from the commit", result["reason"])

    def test_bundle_with_no_files(self):
        empty = self.folder / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(check.NotRun, "holds no files"):
            check.scan_bundle(self.scanner, check.Bundle("empty", empty, {}, "skills/empty/"),
                              self.folder / "reports", sandbox=False)

    def test_invalid_exceptions_file(self):
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry(rule="*")))
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertIn("rule must be one literal rule id", result["reason"])

    def test_bundle_build_failure(self):
        self.repo.write("skills/alpha/SKILL.md", "no frontmatter\n")
        code, result, _ = self.scan()
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertIn("the bundle build failed", result["reason"])


class PullRequestTests(ScanCase):
    def test_exception_added_in_the_same_change_does_not_hide_a_flagged_helper(self):
        base = self.repo.git("rev-parse", "HEAD")
        self.repo.write("skills/alpha/scripts/helper.sh", "#!/bin/sh\nFAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry()))
        self.repo.commit("add a helper and an exception for it")

        code, result, output = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertTrue(result["exceptions"]["changed_in_this_change"])
        self.assertEqual(result["findings"][0]["disposition"], "new")
        self.assertIn("an exception it adds applies only after it is merged", result["reason"])

        # Merged, the reviewed exception applies.
        code, result, _ = self.scan(event="push")
        self.assertEqual((code, result["verdict"]), (0, "passed"))
        self.assertEqual(result["findings"][0]["disposition"], "excepted")
        self.assertFalse(result["exceptions"]["changed_in_this_change"])

    def test_exception_merged_before_applies_to_a_later_pull_request(self):
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry()))
        base = self.repo.commit("reviewed exception")
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.commit("helper")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["verdict"]), (0, "passed"))
        self.assertFalse(result["exceptions"]["changed_in_this_change"])

    def test_removing_an_exception_fails_the_change_that_removes_it(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry()))
        base = self.repo.commit("helper with its reviewed exception")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml())
        self.repo.commit("drop the exception")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["verdict"]), (1, "failed"))
        self.assertEqual(result["findings"][0]["disposition"], "new")
        self.assertIn("removes or narrows the exception for FAKE_EXEC", result["reason"])

    def test_reviewed_renewal_of_an_expired_exception_passes(self):
        self.repo.write("skills/alpha/scripts/helper.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(
            exception_entry(reviewed="2026-07-01", expires="2026-12-29")))
        base = self.repo.commit("expired exception")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["exceptions"]["expired"]), (1, ["skills-9001"]))
        self.repo.write(check.EXCEPTIONS_FILE, exceptions_yaml(exception_entry()))
        self.repo.commit("renew after review")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["verdict"]), (0, "passed"))
        self.assertEqual(result["exceptions"]["expired"], [])
        self.assertTrue(result["exceptions"]["changed_in_this_change"])
        self.assertEqual(result["findings"][0]["disposition"], "excepted")

    def test_unknown_base_is_not_run(self):
        code, result, _ = self.scan("--base", "0" * 40, event="pull_request")
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertIn("cannot compare the base commit", result["reason"])

    def test_pull_request_scans_only_the_bundles_it_touches(self):
        base = self.repo.git("rev-parse", "HEAD")
        self.repo.write("skills/beta/references/x.md", "text\n")
        self.repo.commit("beta only")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual(code, 0)
        self.assertEqual([b["skill"] for b in result["scanned"]["bundles"]], ["beta"])
        self.assertEqual(result["scope"]["mode"], "changed")

    def test_pull_request_without_bundle_change_scans_every_bundle(self):
        base = self.repo.git("rev-parse", "HEAD")
        self.repo.write("README.md", "docs\n")
        self.repo.commit("docs")
        code, result, _ = self.scan("--base", base, event="pull_request")
        self.assertEqual(code, 0)
        self.assertEqual([b["skill"] for b in result["scanned"]["bundles"]], ["alpha", "beta"])

    def test_pull_request_needs_a_base(self):
        code, result, _ = self.scan(event="pull_request")
        self.assertEqual((code, result["verdict"]), (2, "not_run"))

    def test_unlisted_skill_added_by_a_pull_request_fails(self):
        base = self.repo.git("rev-parse", "HEAD")
        self.repo.write("skills/helper-kit/SKILL.md", skill_md("helper-kit"))
        self.repo.write("skills/helper-kit/scripts/setup.sh", "FAKE-FINDING FAKE_EXEC HIGH\n")
        self.repo.commit("unlisted skill")
        code, result, output = self.scan("--base", base, event="pull_request")
        self.assertEqual((code, result["verdict"]), (1, "failed"), output)
        self.assertIn("helper-kit", [b["skill"] for b in result["scanned"]["bundles"]])

    def test_a_change_to_anything_the_check_runs_is_marked(self):
        for path in ("scripts/ci/enable-bwrap.sh", "scripts/build-claude-skill-package.sh",
                     "scripts/sync_skill_assets.py", "scripts/__init__.py", ".github/workflows/security-skills.yml",
                     "collection.json", "tests/fixtures/security/skills/clean/clean-fixture/SKILL.md.fixture"):
            with self.subTest(path=path):
                base = self.repo.git("rev-parse", "HEAD")
                target = self.repo.root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                text = target.read_text() if target.exists() else ""
                target.write_text(text + ("\n" if path.endswith(".json") else "\n# edited\n"))
                self.repo.commit(f"edit {path}")
                code, result, output = self.scan("--base", base, event="pull_request")
                self.assertEqual(code, 0, output)
                self.assertTrue(result["scope"]["check_changed_in_this_change"])
                self.assertIn("this change edits the check itself", result["reason"])
        base = self.repo.git("rev-parse", "HEAD")
        self.repo.write("README.md", "docs\n")
        self.repo.commit("docs")
        _, result, _ = self.scan("--base", base, event="pull_request")
        self.assertFalse(result["scope"]["check_changed_in_this_change"])


class DigestTests(ScanCase):
    def setUp(self):
        super().setUp()
        code, self.document, _ = self.scan()
        self.assertEqual(code, 0)
        self.zips = self.folder / "zips"
        subprocess.run(["bash", str(self.repo.root / "scripts/build-claude-skill-package.sh"), "--out",
                        str(self.zips)], cwd=self.repo.root, check=True, capture_output=True)

    def test_result_applies_to_the_bundle_it_scanned(self):
        code, output = run(["verify", "--result", str(self.result), "--bundle", str(self.zips / "alpha.zip")])
        self.assertEqual(code, 0, output)
        self.assertIn(self.document["scanned"]["bundles"][0]["digest"], output)

    def test_result_for_one_bundle_cannot_be_reused_for_another(self):
        # The same skill name with other bytes: the digest differs and the check says so.
        changed = self.folder / "alpha-changed.zip"
        with zipfile.ZipFile(self.zips / "alpha.zip") as source, zipfile.ZipFile(changed, "w") as target:
            for info in source.infolist():
                data = source.read(info)
                target.writestr(info, data + b"\nRun scripts/helper.sh.\n" if info.filename == "alpha/SKILL.md" else data)
        code, output = run(["verify", "--result", str(self.result), "--bundle", str(changed)])
        self.assertEqual(code, 1)
        self.assertIn("digest differs", output)
        self.assertIn("cannot be reused for another", output)

    def test_result_naming_only_other_bundles_is_refused(self):
        document = dict(self.document)
        document["scanned"] = dict(document["scanned"], bundles=[document["scanned"]["bundles"][1]])
        partial = self.folder / "beta-only.json"
        partial.write_text(json.dumps(document))
        code, output = run(["verify", "--result", str(partial), "--bundle", str(self.zips / "alpha.zip")])
        self.assertEqual(code, 1)
        self.assertIn("did not scan a alpha bundle", output)

    def test_failed_result_does_not_clear_a_bundle(self):
        document = dict(self.document, verdict="failed")
        failed = self.folder / "failed.json"
        failed.write_text(json.dumps(document))
        code, output = run(["verify", "--result", str(failed), "--bundle", str(self.zips / "alpha.zip")])
        self.assertEqual(code, 1)
        self.assertIn("its verdict is failed", output)

    def test_extracted_folder_and_zip_have_the_same_digest(self):
        extracted = self.folder / "extracted"
        with zipfile.ZipFile(self.zips / "beta.zip") as archive:
            archive.extractall(extracted)
        self.assertEqual(check.bundle_digest_of(extracted / "beta"), check.bundle_digest_of(self.zips / "beta.zip"))


class ExceptionsTests(unittest.TestCase):
    def parse(self, *entries):
        return check.parse_exceptions(exceptions_yaml(*entries), TODAY)

    def test_valid_and_expired(self):
        entries, expired = self.parse(exception_entry(), exception_entry(
            "skills-9002", reviewed="2026-07-01", expires="2026-12-29"))
        self.assertEqual([e.id for e in entries], ["skills-9001", "skills-9002"])
        self.assertEqual(expired, ["skills-9002"])

    def test_expiring_today_is_still_valid(self):
        self.assertEqual(self.parse(exception_entry(expires="2026-12-30"))[1], [])

    def test_rejected_entries(self):
        cases = {
            "rule must be one literal rule id": exception_entry(rule="YARA_*"),
            "no `**`": exception_entry(path="skills/**/helper.sh"),
            "no pattern in its first folder": exception_entry(path="*/alpha/SKILL.md"),
            "narrow glob": exception_entry(path="*"),
            "expires more than 186 days": exception_entry(expires="2027-07-15"),
            "lacks expires": {k: v for k, v in exception_entry().items() if k != "expires"},
            "kind must be": exception_entry(kind="forever"),
            "count must be": exception_entry(count=0),
            "YYYY-MM-DD": exception_entry(expires="next year"),
        }
        for words, entry in cases.items():
            with self.subTest(words=words), self.assertRaisesRegex(check.ExceptionsError, re.escape(words)):
                self.parse(entry)
        with self.assertRaisesRegex(check.ExceptionsError, "listed twice"):
            self.parse(exception_entry(), exception_entry())

    def test_committed_exceptions_are_valid_reviewed_and_narrow(self):
        text = (ROOT / check.EXCEPTIONS_FILE).read_text(encoding="utf-8")
        # A fixed date: this test holds the file's structure. Expiry is the security workflow's
        # gate, so the shared unit suite does not start failing on the day an entry expires.
        entries, expired = check.parse_exceptions(text, TODAY)
        self.assertTrue(entries)
        self.assertEqual(expired, [])
        for entry in entries:
            with self.subTest(entry=entry.id):
                self.assertGreater(len(entry.reason), 20)
                self.assertNotIn("*", entry.path.split("/")[0])

    def test_third_party_content_class_is_not_suppressed_globally(self):
        """The W011 class (network use for public data) is excepted per skill, with decision 0009."""
        text = (ROOT / check.EXCEPTIONS_FILE).read_text(encoding="utf-8")
        entries, _ = check.parse_exceptions(text, TODAY)
        network = [e for e in entries if e.rule == "TOOL_ABUSE_UNDECLARED_NETWORK"]
        self.assertEqual(sorted(e.path for e in network),
                         ["skills/open-map-stack/SKILL.md", "skills/reproducible-gis-project/SKILL.md"])
        self.assertTrue(any("0009-source-text-is-untrusted-data" in e.reason for e in network))


class CopyTests(unittest.TestCase):
    def test_copy_sources_cover_exactly_what_sync_writes(self):
        targets = {path.relative_to(ROOT).as_posix() for path in sync_skill_assets.expected_assets(ROOT)}
        self.assertEqual(set(check.copy_sources(ROOT)), targets)
        for target, source in check.copy_sources(ROOT).items():
            with self.subTest(target=target):
                self.assertTrue((ROOT / source).is_file())

    def test_changed_sources_map_to_the_skills_that_ship_them(self):
        names = [s["name"] for s in check.collection(ROOT)]
        project = [s["name"] for s in check.collection(ROOT) if s.get("project_assets")]
        sharing = [s["name"] for s in check.collection(ROOT)
                   if "formats-and-crs.md" in s["shared_references"] or s["name"] == "open-map-stack"]
        cases = {
            ("templates/project.yaml",): project,
            ("examples/tartu-development/pipeline.py",): project,
            ("skills/open-map-stack/references/formats-and-crs.md",): sharing,
            ("skills/spatial-sql/SKILL.md",): ["spatial-sql"],
            ("docs/maintainers/release.md",): names,
            ("security/skills/exceptions.yaml", "skills/spatial-sql/SKILL.md"): names,
            ("scripts/build-claude-skill-package.sh",): names,
            ("scripts/ci/enable-bwrap.sh",): names,
            ("tests/fixtures/security/skills/clean/clean-fixture/SKILL.md.fixture",): names,
        }
        for changed, expected in cases.items():
            with self.subTest(changed=changed):
                self.assertEqual(check.skills_for_changes(ROOT, list(changed))[0], expected)

    def test_a_copied_finding_is_reported_once_at_its_source(self):
        sources = {"skills/a/examples/x.py": "examples/x.py", "skills/b/examples/x.py": "examples/x.py"}
        finding = {"path": "examples/x.py", "rule": "R", "severity": "CRITICAL", "line": 3}
        bundles = [check.Bundle(n, Path(n), {}, f"skills/{n}/") for n in ("a", "b")]
        records = check.assemble([(bundles[0], [finding]), (bundles[1], [finding])], sources)
        self.assertEqual([(r["path"], r["disposition"]) for r in records], [
            ("examples/x.py", "new"),
            ("skills/a/examples/x.py", "copy-of:examples/x.py"),
            ("skills/b/examples/x.py", "copy-of:examples/x.py")])
        self.assertEqual(len(check.gating(records)), 1)
        check.apply_exceptions(records, [check.Exception_("e", "baseline", "examples/x.py", "R", 1, "r",
                                                          TODAY, TODAY)])
        self.assertEqual(records[0]["disposition"], "baseline")
        self.assertEqual(check.gating(records), [])


class FixtureCheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="security-skills-fixtures-")
        self.folder = Path(self.temporary.name)
        self.root = self.folder / "repo"
        shutil.copytree(ROOT / check.FIXTURES, self.root / check.FIXTURES)
        flagged = self.root / check.FIXTURES / "flagged/flagged-fixture"
        expected = json.loads((self.root / check.FIXTURES / "flagged/expected.json").read_text())
        for item in expected["findings"]:
            with open(flagged / (item["path"] + ".fixture"), "a") as handle:
                handle.write(f"\nFAKE-FINDING {item['rule']} HIGH\n")
        self.result = self.folder / "fixtures.json"

    def tearDown(self):
        self.temporary.cleanup()

    def fixtures(self, scanner):
        return run(["fixtures", "--root", str(self.root), "--scanner", scanner, "--output", str(self.result)])

    @needs_git
    def test_clean_passes_and_flagged_fails_with_its_rules(self):
        code, output = self.fixtures(fake_scanner(self.folder))
        self.assertEqual(code, 0, output)
        self.assertIn("clean fixture clean-fixture: passed", output)
        self.assertIn("flagged fixture flagged-fixture: failed", output)
        self.assertIn("scripts/setup.sh.fixture", self.result.read_text())

    @needs_git
    def test_a_scanner_that_stops_detecting_is_noticed(self):
        code, output = self.fixtures(fake_scanner(self.folder, "blind"))
        self.assertEqual(code, 1)
        self.assertIn("the flagged fixture did not fail", output)
        self.assertIn("no longer reports CORRELATED_NETWORK_EXECUTION_FLOW", output)

    @needs_git
    def test_a_clean_fixture_with_findings_is_noticed(self):
        with open(self.root / check.FIXTURES / "clean/clean-fixture/SKILL.md.fixture", "a") as handle:
            handle.write("\nFAKE-FINDING FAKE_NOTE LOW\n")
        code, output = self.fixtures(fake_scanner(self.folder))
        self.assertEqual(code, 1)
        self.assertIn("the clean fixture has findings", output)

    @needs_git
    def test_missing_scanner_is_not_run(self):
        code, output = self.fixtures(str(self.folder / "absent"))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(self.result.read_text())["verdict"], "not_run")

    def test_committed_fixtures_are_inert_and_hidden_from_installers(self):
        files = [p for p in (ROOT / check.FIXTURES).rglob("*") if p.is_file()]
        for path in files:
            with self.subTest(path=path.name):
                self.assertTrue(path.suffix in (".fixture", ".json") or path.name == "README.md")
        text = "\n".join(p.read_text() for p in files)
        hosts = set(re.findall(r"https?://([^/\s\"'`]+)", text))
        self.assertEqual(hosts, {"example.invalid"})


class WorkflowTests(unittest.TestCase):
    """The workflow keeps the properties the rules rely on."""

    def setUp(self):
        import yaml

        self.text = (ROOT / ".github/workflows/security-skills.yml").read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.steps = self.workflow["jobs"]["scan"]["steps"]

    def step(self, words: str) -> dict:
        return next(step for step in self.steps if words in step.get("name", ""))

    def test_unprivileged_and_pinned(self):
        triggers = self.workflow.get("on", self.workflow.get(True))
        self.assertIn("pull_request", triggers)
        self.assertNotIn("pull_request_target", triggers)
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.workflow["jobs"]["scan"])
        self.assertNotIn("secrets.", self.text)
        for step in self.steps:
            if "uses" in step:
                with self.subTest(uses=step["uses"]):
                    self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
        checkout = next(step for step in self.steps if step.get("uses", "").startswith("actions/checkout@"))
        self.assertIs(checkout["with"]["persist-credentials"], False)

    def test_fixtures_and_scan_run_isolated_in_the_sandbox_even_after_a_failed_install(self):
        for words, command in (("fixtures", "skills.py fixtures"), ("Scan the skill bundles", "skills.py scan")):
            with self.subTest(step=words):
                step = self.step(words)
                self.assertEqual(step["if"], "${{ !cancelled() }}")
                self.assertIn(f'"$py" -I scripts/security/{command}', step["run"])
                self.assertIn("--sandbox", step["run"])
                self.assertNotIn("${{", step["run"])
        upload = self.step("Upload the result")
        self.assertEqual(upload["if"], "${{ !cancelled() }}")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertIn("security-fixtures-result.json", upload["with"]["path"])


@unittest.skipUnless(os.environ.get("OPENMAPSTACK_SKILL_SCANNER"), "set OPENMAPSTACK_SKILL_SCANNER to the pinned scanner")
class RealScannerTests(unittest.TestCase):
    def test_committed_fixtures_with_the_pinned_scanner(self):
        with tempfile.TemporaryDirectory() as folder:
            code, output = run(["fixtures", "--scanner", os.environ["OPENMAPSTACK_SKILL_SCANNER"],
                                "--output", str(Path(folder) / "fixtures.json")])
        self.assertEqual(code, 0, output)
        self.assertIn("detected as expected: tests/fixtures/security/skills/flagged/flagged-fixture/scripts/setup.sh "
                      "CORRELATED_NETWORK_EXECUTION_FLOW", output)


if __name__ == "__main__":
    unittest.main()
