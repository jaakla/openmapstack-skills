"""The reviewed-tool registry must stay tied to the shipped skill text.

Tool guidance in `references/` is only as good as the review behind it. The
registry records that review; these tests keep each entry and the prose that
names the tool pointing at each other, and prove the checker reports each kind
of drift rather than passing silently.
"""

from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import tool_registry  # noqa: E402

REVIEWED = {
    "id": "fasttool", "name": "FastTool", "kind": "python-package", "homepage": "https://example.org/fasttool",
    "purpose": "Clips large extracts quickly for the tests.", "verdict": "recommended",
    "aliases": ["fasttool"], "modules": ["fasttool"], "guidance": ["skills/x/references/a.md"],
    "upstream": {"checked": "2026-01-10", "latest_version": "v1.0", "latest_release": "2025-12-01", "last_commit": "2026-01-05"},
    "review": {"date": "2026-01-10", "version": "1.0", "tested": "Clipped a regional extract and compared outputs.",
               "evidence": ["tests/test_fast.py"], "next_review": "2026-07-10"},
}
UNREVIEWED = {
    "id": "slowtool", "name": "SlowTool", "kind": "cli", "homepage": "https://example.org/slowtool",
    "purpose": "Listed in the skills but never assessed.", "verdict": "unreviewed", "aliases": ["slowtool"], "guidance": [],
}
PROSE = {"skills/x/references/a.md": "Use fasttool for clips.\n```python\nimport fasttool\nimport json\n```\n"}


class RegistryFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "registry/tools").mkdir(parents=True)
        (self.root / "registry/tool.schema.json").write_bytes((REPO_ROOT / "registry/tool.schema.json").read_bytes())
        (self.root / "registry/unregistered-modules.txt").write_text("# none\n")
        (self.root / "tests").mkdir()
        (self.root / "tests/test_fast.py").write_text("")
        self.write(REVIEWED)
        self.write(UNREVIEWED)

    def write(self, entry, **changes):
        entry = {**entry, **changes}
        (self.root / f"registry/tools/{entry['id']}.yaml").write_text(yaml.safe_dump(entry))

    def problems(self, prose=PROSE):
        return tool_registry.check(self.root, files=dict(prose))

    def assert_one_problem(self, fragment, prose=PROSE):
        problems = self.problems(prose)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(fragment, problems[0])


class CheckerTests(RegistryFixture):
    def test_consistent_registry_has_no_problems(self):
        self.assertEqual(self.problems(), [])

    def test_schema_violation_is_reported(self):
        self.write(UNREVIEWED, verdict="fine")
        self.assert_one_problem("slowtool.yaml: verdict")

    def test_file_name_must_match_id(self):
        (self.root / "registry/tools/other.yaml").write_text(yaml.safe_dump(UNREVIEWED))
        self.assertTrue(any("must equal the file name" in problem for problem in self.problems()))

    def test_reviewed_verdict_needs_a_review(self):
        self.write(UNREVIEWED, verdict="situational")
        self.assert_one_problem("needs a review")

    def test_unreviewed_verdict_cannot_carry_a_review(self):
        self.write(REVIEWED, verdict="unreviewed")
        self.assert_one_problem("cannot carry a review")

    def test_missing_evidence_is_reported(self):
        (self.root / "tests/test_fast.py").unlink()
        self.assert_one_problem("evidence tests/test_fast.py does not exist")

    def test_re_review_must_be_scheduled_within_a_year(self):
        for next_review in ("2027-06-01", "2026-01-10"):
            with self.subTest(next_review=next_review):
                self.write(REVIEWED, review={**REVIEWED["review"], "next_review": next_review})
                self.assert_one_problem("within a year")

    def test_impossible_date_is_reported(self):
        self.write(REVIEWED, review={**REVIEWED["review"], "date": "2026-02-30"})
        self.assert_one_problem("not a calendar date")

    def test_unknown_overlap_is_reported(self):
        self.write(UNREVIEWED, overlaps=["nothing"])
        self.assert_one_problem("unknown tool 'nothing'")

    def test_superseded_needs_a_successor(self):
        self.write(REVIEWED, verdict="superseded")
        self.assert_one_problem("superseded_by is required")
        self.write(REVIEWED, verdict="superseded", superseded_by="slowtool")
        self.assertEqual(self.problems(), [])

    def test_reviewed_tool_needs_upstream_activity(self):
        entry = {key: value for key, value in REVIEWED.items() if key != "upstream"}
        self.write(entry)
        self.assert_one_problem("needs an upstream block")

    def test_upstream_dates_cannot_postdate_the_check(self):
        self.write(REVIEWED, upstream={**REVIEWED["upstream"], "last_commit": "2026-01-11"})
        self.assert_one_problem("upstream.last_commit is later than upstream.checked")

    def test_upstream_version_and_release_date_go_together(self):
        upstream = {key: value for key, value in REVIEWED["upstream"].items() if key != "latest_release"}
        self.write(REVIEWED, upstream=upstream)
        self.assert_one_problem("go together")

    def test_prose_naming_a_tool_must_be_declared(self):
        self.assert_one_problem("b.md names the tool but is missing from guidance",
                                {**PROSE, "skills/x/references/b.md": "Prefer SlowTool here."})

    def test_declared_guidance_must_name_the_tool(self):
        self.assert_one_problem("does not name the tool", {"skills/x/references/a.md": "Nothing."})

    def test_declared_guidance_must_be_a_shipped_file(self):
        self.write(UNREVIEWED, guidance=["docs/elsewhere.md"])
        self.assert_one_problem("not a canonical shipped file")

    def test_hosts_paths_and_longer_names_are_not_mentions(self):
        text = "See labs.slowtool.org, s3://slowtool-eu/x, data/slowtool/y and pyslowtool."
        self.assertEqual(self.problems({**PROSE, "skills/x/references/b.md": text}), [])

    def test_new_import_needs_an_entry(self):
        prose = {"skills/x/references/a.md": PROSE["skills/x/references/a.md"] + "```python\nfrom newlib.sub import thing\n```\n"}
        self.assert_one_problem("imports newlib, which has no registry entry", prose)

    def test_baseline_allows_known_unregistered_imports_and_only_shrinks(self):
        prose = {"skills/x/references/a.md": PROSE["skills/x/references/a.md"] + "```python\nimport newlib\n```\n"}
        (self.root / "registry/unregistered-modules.txt").write_text("newlib\n")
        self.assertEqual(self.problems(prose), [])
        self.assert_one_problem("newlib, which no shipped example imports")
        (self.root / "registry/unregistered-modules.txt").write_text("fasttool\n")
        self.assert_one_problem("fasttool, which now has an entry")

    def test_imports_outside_python_fences_are_ignored(self):
        prose = {"skills/x/references/a.md": PROSE["skills/x/references/a.md"] + "```bash\nimport newlib\n```\nimport otherlib\n"}
        self.assertEqual(self.problems(prose), [])


class DueTests(RegistryFixture):
    def test_due_lists_overdue_and_never_reviewed_tools(self):
        self.assertEqual(tool_registry.due(dt.date(2026, 7, 9), self.root), ([], ["slowtool"]))
        self.assertEqual(tool_registry.due(dt.date(2026, 7, 10), self.root), (["fasttool"], ["slowtool"]))


class UpstreamNoteTests(RegistryFixture):
    def test_current_active_tool_has_no_notes(self):
        self.assertEqual(tool_registry.upstream_notes(self.root), [])

    def test_newer_release_quiet_upstream_and_archive_are_noted(self):
        self.write(REVIEWED, upstream={**REVIEWED["upstream"], "latest_version": "1.2"})
        self.assertIn("reviewed at 1.0, latest 1.2", tool_registry.upstream_notes(self.root)[0])
        self.write(REVIEWED, upstream={**REVIEWED["upstream"], "last_commit": "2024-12-31"})
        self.assertIn("quiet for over a year", tool_registry.upstream_notes(self.root)[0])
        self.write(UNREVIEWED, upstream={"checked": "2026-01-10", "last_commit": "2026-01-01", "archived": True})
        self.assertIn("upstream archived: slowtool", tool_registry.upstream_notes(self.root))


class CommittedRegistryTests(unittest.TestCase):
    def test_committed_registry_matches_the_shipped_skills(self):
        self.assertEqual(tool_registry.check(), [])


if __name__ == "__main__":
    unittest.main()
