"""docs/maintainers/release.md names only workflows, scripts and tests that exist."""

from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs/maintainers/release.md"


def named_paths(text):
    """Workflow files, repository scripts and test modules the checklist names."""
    workflows = {f".github/workflows/{name}" for name in re.findall(r"`([\w-]+\.yml)`", text)}
    files = set(re.findall(r"\b((?:scripts|evals|openmapstack)/[\w./-]+\.(?:py|sh))\b", text))
    modules = {name.replace(".", "/") + ".py" for name in re.findall(r"\b(tests\.test_\w+)\b", text)}
    return workflows | files | modules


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

    def test_a_missing_name_is_caught(self):
        self.assertIn(".github/workflows/no-such.yml", named_paths("run `no-such.yml` then `tests.test_release`"))
        self.assertIn("scripts/no_such.py", named_paths("python scripts/no_such.py --check"))


if __name__ == "__main__":
    unittest.main()
