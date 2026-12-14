"""docs/maintainers/release.md names only workflows, scripts and tests that exist."""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
import re
import shlex
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs/maintainers/release.md"


def named_paths(text):
    """Workflow files, repository scripts and test modules the checklist names."""
    workflows = {f".github/workflows/{name}" for name in re.findall(r"`([\w-]+\.yml)`", text)}
    files = set(re.findall(r"\b((?:scripts|evals|openmapstack)/[\w./-]+\.(?:py|sh))\b", text))
    modules = {name.replace(".", "/") + ".py" for name in re.findall(r"\b(tests\.test_\w+)\b", text)}
    return workflows | files | modules


def bump_step(text):
    return text.split("2. **Version bump.**", 1)[1].split("\n3. ", 1)[0]


def bump_sites(text):
    """File patterns that step 2 tells the release to edit."""
    return re.findall(r"`([\w.*/-]+\.(?:toml|py|json|md|html))`", bump_step(text).split("Then:", 1)[0])


def old_version_command(text, version):
    """Step 2's old-version `git grep`, with `P` replaced by `version`."""
    command = re.search(r"`(git grep -nE '[^`]+)`", bump_step(text)).group(1)
    pattern = re.escape(version)
    return [arg.replace("P", pattern) if arg.startswith("\\b") else arg for arg in shlex.split(command)]


def unlisted(paths, sites):
    return sorted(path for path in paths if not any(fnmatch(path, site) for site in sites))


def in_git_work_tree():
    """False where the suite runs from a copy without git, as in the offline eval image."""
    try:
        return subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT,
                              capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


def current_version():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


class ReleaseChecklistTests(unittest.TestCase):
    def test_every_named_workflow_script_and_test_exists(self):
        paths = named_paths(CHECKLIST.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(paths), 8)
        for path in sorted(paths):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file(), f"release.md names {path}, which does not exist")

    def test_every_non_blocking_red_check_links_its_issue(self):
        text = CHECKLIST.read_text(encoding="utf-8")
        section = text.split("## What does not block a release", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in section.splitlines() if line.startswith("| `")]
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(row=row[:40]):
                self.assertRegex(row, r"\[#\d+\]\(https://github\.com/jaakla/openmapstack-skills/issues/\d+\) \|$")

    def test_old_version_grep_matches_only_the_listed_bump_sites(self):
        if not in_git_work_tree():
            self.skipTest("needs git and a git work tree")
        text = CHECKLIST.read_text(encoding="utf-8")
        sites = bump_sites(text)
        self.assertGreaterEqual(len(sites), 8, sites)
        result = subprocess.run(old_version_command(text, current_version()),
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        files = {line.split(":", 1)[0] for line in result.stdout.splitlines()}
        self.assertEqual(unlisted(files, sites), [], "these files hold the current version but step 2 does not name them")
        for site in sites:
            with self.subTest(site=site):
                self.assertTrue(any(fnmatch(path, site) for path in files), f"step 2 names {site}, which does not hold the version")

    def test_the_command_is_read_as_written(self):
        text = CHECKLIST.read_text(encoding="utf-8")
        command = old_version_command(text, "1.2.3")
        self.assertEqual(command[:3], ["git", "grep", "-nE"])
        self.assertEqual(command[3], r"\bv?1\.2\.3\b")
        self.assertIn(":!docs/maintainers/", command)
        self.assertIn("skills/*/SKILL.md", bump_sites(text))
        self.assertNotIn("metadata.version", bump_sites(text))
        self.assertEqual(unlisted(["README.md", "skills/spatial-sql/SKILL.md", "docs/x.md"], bump_sites(text)), ["docs/x.md"])

    def test_a_missing_name_is_caught(self):
        self.assertIn(".github/workflows/no-such.yml", named_paths("run `no-such.yml` then `tests.test_release`"))
        self.assertIn("scripts/no_such.py", named_paths("python scripts/no_such.py --check"))


if __name__ == "__main__":
    unittest.main()
