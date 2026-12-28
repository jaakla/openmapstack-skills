"""The scheduled worked-example run: its QGIS project comparison and the issue that tracks it (#164)."""
from __future__ import annotations

import importlib.util
import io
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "examples/tartu-development/project.qgz"


def script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare = script("compare_qgis_project")
tracker = script("scheduled_run_issue")


def archive(path: Path, members: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as out:
        for name, data in members.items():
            out.writestr(name, data)
    return path


def committed_qgs() -> str:
    with zipfile.ZipFile(COMMITTED) as source:
        return source.read("project.qgs").decode("utf-8")


class CompareQgisProjectTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def run_main(self, *paths) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = compare.main([str(path) for path in paths])
        return code, out.getvalue()

    def test_a_regeneration_that_differs_only_in_the_analysis_time_matches(self):
        # The case of every scheduled run since 2026-11-02: only this line differed.
        text = committed_qgs()
        line = next(line for line in text.splitlines() if "[clock:runs.latest.completed_at]" in line)
        later = text.replace(line, "Analysis made: 2027-01-04T05:30:00.000001+00:00 [clock:runs.latest.completed_at]")
        self.assertNotEqual(later, text)
        regenerated = archive(self.root / "regenerated.qgz", {"project.qgs": later})
        self.assertEqual(self.run_main(COMMITTED, regenerated)[0], 0)

    def test_any_other_change_is_a_difference_and_is_printed(self):
        text = committed_qgs()
        changed = text.replace("</qgis>", "<!-- a kindergarten opened -->\n</qgis>")
        self.assertNotEqual(changed, text)
        regenerated = archive(self.root / "regenerated.qgz", {"project.qgs": changed})
        code, out = self.run_main(COMMITTED, regenerated)
        self.assertEqual(code, 1)
        self.assertIn("+<!-- a kindergarten opened -->", out)

    def test_a_time_without_its_clock_marker_is_compared(self):
        committed = archive(self.root / "a.qgz", {"project.qgs": "<a>Analysis made: 2026-12-01T00:00:00+00:00</a>"})
        regenerated = archive(self.root / "b.qgz", {"project.qgs": "<a>Analysis made: 2026-12-02T00:00:00+00:00</a>"})
        self.assertEqual(self.run_main(committed, regenerated)[0], 1)

    def test_the_fallback_clock_is_left_out_too(self):
        def header(time):
            return f"Analysis made: {time} (project updated time; no canonical run yet) [clock:project.updated_at]"
        committed = archive(self.root / "a.qgz", {"project.qgs": header("2026-12-01T00:00:00+00:00")})
        regenerated = archive(self.root / "b.qgz", {"project.qgs": header("2026-12-02T00:00:00+00:00")})
        self.assertEqual(self.run_main(committed, regenerated)[0], 0)

    def test_a_member_in_one_archive_only_and_a_binary_member_differ(self):
        committed = archive(self.root / "a.qgz", {"project.qgs": "<a/>", "icon.png": b"\x89PNG\x00"})
        regenerated = archive(self.root / "b.qgz", {"project.qgs": "<a/>", "icon.png": b"\x89PNG\x01", "extra.qgd": b""})
        code, out = self.run_main(committed, regenerated)
        self.assertEqual(code, 1)
        self.assertIn("extra.qgd: only in the regenerated archive", out)
        self.assertIn("icon.png: binary member differs", out)

    def test_an_archive_that_cannot_be_read_is_exit_2(self):
        broken = self.root / "broken.qgz"
        broken.write_bytes(b"not a zip")
        self.assertEqual(self.run_main(COMMITTED, broken)[0], 2)
        self.assertEqual(self.run_main(COMMITTED)[0], 2)


class FakeGitHub:
    def __init__(self, issues=None, fail=None):
        self.issues = issues or []
        self.calls = []
        self.fail = fail or set()

    def __call__(self, method, url, body=None):
        self.calls.append((method, url.split("/repos/owner/repo", 1)[1], body))
        if method in self.fail:
            return 500, None
        if method == "GET":
            page = int(url.rsplit("page=", 1)[1])
            return 200, self.issues[(page - 1) * 100: page * 100]
        if method == "POST" and url.endswith("/issues"):
            return 201, {"number": 300}
        if method == "POST":
            return 201, {}
        return 200, {}


class ScheduledRunIssueTests(unittest.TestCase):
    RUN = "https://github.com/owner/repo/actions/runs/1"

    def report(self, github, status):
        return tracker.report(github, "owner/repo", "worked-example", status, self.RUN)

    def tracked(self, number=164, author="github-actions[bot]"):
        return {"number": number, "user": {"login": author}, "body": f"text\n{tracker.marker('worked-example')}\nmore"}

    def test_a_failure_opens_an_issue_with_the_marker_and_the_run(self):
        github = FakeGitHub([{"number": 5, "user": {"login": "github-actions[bot]"}, "body": "other"}])
        self.assertEqual(self.report(github, "failure"), "worked-example: opened #300")
        method, path, body = github.calls[-1]
        self.assertEqual((method, path), ("POST", "/issues"))
        self.assertIn(tracker.marker("worked-example"), body["body"])
        self.assertIn(self.RUN, body["body"])
        self.assertEqual(body["title"], "Scheduled worked-example run is failing")
        self.assertIn("ended `failure`", body["body"])

    def test_a_further_failure_comments_on_the_open_issue(self):
        github = FakeGitHub([self.tracked()])
        self.assertEqual(self.report(github, "failure"), "worked-example: commented on #164")
        self.assertEqual(github.calls[-1][:2], ("POST", "/issues/164/comments"))
        self.assertIn(self.RUN, github.calls[-1][2]["body"])

    def test_a_pass_comments_and_closes_the_open_issue(self):
        github = FakeGitHub([self.tracked()])
        self.assertEqual(self.report(github, "success"), "worked-example: closed #164")
        self.assertEqual([call[:2] for call in github.calls[1:]],
                         [("POST", "/issues/164/comments"), ("PATCH", "/issues/164")])
        self.assertEqual(github.calls[-1][2]["state"], "closed")

    def test_a_pass_without_an_issue_writes_nothing(self):
        github = FakeGitHub([])
        self.assertEqual(self.report(github, "success"), "worked-example: passed, no open issue")
        self.assertEqual([call[0] for call in github.calls], ["GET"])

    def test_every_result_but_success_is_reported_and_named(self):
        # A job stopped at its time limit is cancelled by GitHub, so it arrives as `cancelled`;
        # a skipped job, an empty value and a result GitHub may add later are reported too.
        for status, named in (("cancelled", "cancelled"), ("skipped", "skipped"), ("timed_out", "timed_out"),
                              ("", "unknown")):
            with self.subTest(status=status):
                github = FakeGitHub([])
                self.assertEqual(self.report(github, status), "worked-example: opened #300")
                self.assertIn(f"ended `{named}`", github.calls[-1][2]["body"])
                github = FakeGitHub([self.tracked()])
                self.assertEqual(self.report(github, status), "worked-example: commented on #164")
                self.assertIn(f"Ended `{named}` again", github.calls[-1][2]["body"])

    def test_only_an_issue_opened_by_the_workflow_counts(self):
        # Somebody else's issue that quotes the marker is neither commented on nor closed.
        github = FakeGitHub([self.tracked(number=8, author="someone")])
        self.assertEqual(self.report(github, "success"), "worked-example: passed, no open issue")
        self.assertEqual(self.report(github, "failure"), "worked-example: opened #300")
        self.assertNotIn("/issues/8", " ".join(call[1] for call in github.calls))

    def test_a_pull_request_with_the_marker_is_not_the_issue_and_pages_are_read(self):
        prs = [{"number": n, "user": {"login": "github-actions[bot]"}, "body": tracker.marker("worked-example"),
                "pull_request": {}} for n in range(100)]
        github = FakeGitHub(prs + [self.tracked(7)])
        self.assertEqual(self.report(github, "failure"), "worked-example: commented on #7")
        self.assertEqual([call[1] for call in github.calls if call[0] == "GET"],
                         ["/issues?state=open&per_page=100&page=1", "/issues?state=open&per_page=100&page=2"])

    def test_another_jobs_marker_does_not_count(self):
        github = FakeGitHub([{"number": 9, "user": {"login": "github-actions[bot]"}, "body": tracker.marker("terrain-example")}])
        self.assertEqual(self.report(github, "failure"), "worked-example: opened #300")

    def test_an_api_failure_exits_1_and_says_so(self):
        github = FakeGitHub([], fail={"POST"})
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                patch.dict("os.environ", {"GITHUB_REPOSITORY": "owner/repo"}):
            code = tracker.main(["--job", "worked-example", "--status", "failure", "--run-url", self.RUN], request=github)
        self.assertEqual(code, 1)
        self.assertIn("could not write the scheduled-run issue", err.getvalue())


class WorkflowPermissionsTests(unittest.TestCase):
    """Only the tracking job may write issues, and it runs nothing but the issue script."""

    def setUp(self):
        import yaml

        self.workflow = yaml.safe_load((ROOT / ".github/workflows/example.yml").read_text(encoding="utf-8"))

    def test_the_workflow_and_the_main_job_cannot_write_issues(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.workflow["jobs"]["worked-example"])

    def test_the_tracking_job_runs_after_any_result_on_the_schedule_only_and_installs_nothing(self):
        job = self.workflow["jobs"]["track-scheduled-run"]
        self.assertEqual(job["needs"], "worked-example")
        self.assertEqual(job["if"], "always() && github.event_name == 'schedule'")
        self.assertEqual(job["permissions"], {"contents": "read", "issues": "write"})
        checkout, track = job["steps"]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        self.assertIs(checkout["with"]["persist-credentials"], False)
        self.assertEqual(checkout["with"]["sparse-checkout"], "scripts/ci/scheduled_run_issue.py")
        self.assertEqual(len(job["steps"]), 2)
        self.assertNotIn("uses", track)
        self.assertTrue(track["run"].startswith("python3 scripts/ci/scheduled_run_issue.py --job worked-example"))
        self.assertEqual(track["env"]["RESULT"], "${{ needs.worked-example.result }}")
        self.assertNotIn("pip", track["run"])


if __name__ == "__main__":
    unittest.main()
