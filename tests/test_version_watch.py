"""scripts/version_watch.py against recorded responses; no test touches the network."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import version_watch as vw  # noqa: E402

RECORDED = ROOT / "tests/fixtures/version_watch"
REPO = "jaakla/openmapstack-skills"
ISSUES = f"https://api.github.com/repos/{REPO}/issues"


def recorded(name):
    data = json.loads((RECORDED / f"{name}.json").read_text(encoding="utf-8"))
    body = data["body"] if isinstance(data["body"], str) else json.dumps(data["body"])
    return data["url"], vw.Response(data["status"], data["headers"], body.encode(), data["final_url"])


def reply(url, payload, status=200, headers=None, final=None):
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return vw.Response(status, headers or {}, body.encode(), final or url)


class FakeFetch:
    """Serves canned responses by (method, URL) and records every call."""

    def __init__(self, routes=None):
        self.routes, self.calls = dict(routes or {}), []

    def add(self, url, response, method="GET"):
        self.routes[(method, url)] = response
        return self

    def __call__(self, url, *, method="GET", headers=None, data=None, timeout=30):
        self.calls.append((method, url, json.loads(data) if data else None))
        try:
            response = self.routes[(method, url)]
        except KeyError:
            raise AssertionError(f"unexpected {method} {url}") from None
        if isinstance(response, BaseException):
            raise response
        response = response(url, data) if callable(response) else response
        # A canned reply without its own final URL was served from the URL asked for.
        return response if response.url else vw.Response(response.status, response.headers, response.body, url)

    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


def entry(tool_id, kind="python-package", homepage=None, reviewed="1.0.0", latest=None, evidence=("tests/test_x.py",)):
    item = {"id": tool_id, "name": tool_id.title(), "kind": kind,
            "homepage": homepage or f"https://github.com/example/{tool_id}"}
    if reviewed:
        item["review"] = {"date": "2026-12-01", "version": reviewed, "evidence": list(evidence)}
    item["upstream"] = {"checked": "2026-12-01", "last_commit": "2026-12-01", "latest_version": latest or reviewed or "1.0.0"}
    return item


def pypi(fetch, name, version, date="2026-12-01T10:00:00Z"):
    return fetch.add(f"https://pypi.org/pypi/{name}/json", reply("", {
        "info": {"name": name, "version": version, "project_urls": {"Changelog": f"https://example.org/{name}/changes"}},
        "releases": {version: [{"upload_time_iso_8601": date}]}}))


class VersionTests(unittest.TestCase):
    def test_release_versions_only(self):
        self.assertEqual(str(vw.stable_version("v3.13.4")), "3.13.4")
        self.assertEqual(str(vw.stable_version("0.3.2 (also 1.0.0rc2)")), "0.3.2")
        self.assertIsNone(vw.stable_version("1.0.0rc2"))
        self.assertIsNone(vw.stable_version("test-eb72311"))
        self.assertIsNone(vw.stable_version(None))

    def test_source_from_kind_homepage_or_override(self):
        self.assertEqual(vw.source_for(entry("rasterio"), {}), "pypi:rasterio")
        self.assertEqual(vw.source_for(entry("manby", "cli", "https://github.com/birkskyum/manby"), {}), "github:birkskyum/manby")
        self.assertEqual(vw.source_for(entry("x", "cli", "https://github.com/a/b.git"), {}), "github:a/b")
        self.assertEqual(vw.source_for(entry("pyosmium"), {"pyosmium": "pypi:osmium"}), "pypi:osmium")
        self.assertIsNone(vw.source_for(entry("titiler", "service", "https://developmentseed.org/titiler/"), {}))


class LookupTests(unittest.TestCase):
    def test_recorded_pypi_response(self):
        url, response = recorded("pypi-rasterio")
        latest = vw.latest_pypi(FakeFetch().add(url, response), "rasterio")
        self.assertEqual((str(latest.version), latest.date), ("1.5.2", "2026-09-30"))
        self.assertIn("rasterio", latest.link)

    def test_recorded_github_release_and_tags(self):
        fetch = FakeFetch()
        for name in ("github-tippecanoe-release", "github-tippecanoe-tags"):
            fetch.add(*recorded(name))
        latest = vw.latest_github(fetch, "felt/tippecanoe")
        # 190 tags, test-* tags among them; the highest release version is 2.79.0
        # and the release record supplies its date.
        self.assertEqual((latest.label, latest.date), ("2.79.0", "2025-07-24"))

    def test_tags_newer_than_the_latest_release_win_and_pages_are_followed(self):
        api = "https://api.github.com/repos/a/b"
        fetch = FakeFetch().add(f"{api}/releases/latest", reply("", {"tag_name": "v1.0.0", "published_at": "2025-01-01T00:00:00Z", "html_url": "https://github.com/a/b/releases/tag/v1.0.0"}))
        fetch.add(f"{api}/git/matching-refs/tags", reply("", [{"ref": "refs/tags/v1.0.0"}, {"ref": "refs/tags/nightly"}],
                                                         headers={"Link": f'<{api}/tags-page-2>; rel="next"'}))
        fetch.add(f"{api}/tags-page-2", reply("", [{"ref": "refs/tags/v1.2.0"}, {"ref": "refs/tags/v2.0.0rc1"}]))
        latest = vw.latest_github(fetch, "a/b", token="t")
        self.assertEqual((latest.label, latest.date), ("v1.2.0", None))
        self.assertTrue(latest.link.endswith("/releases/tag/v1.2.0"))

    def test_a_repository_without_releases_uses_tags(self):
        api = "https://api.github.com/repos/a/b"
        fetch = FakeFetch().add(f"{api}/releases/latest", reply("", {"message": "Not Found"}, 404))
        fetch.add(f"{api}/git/matching-refs/tags", reply("", [{"ref": "refs/tags/osmium-tool-1.19.1"}]))
        self.assertEqual(str(vw.latest_github(fetch, "a/b").version), "1.19.1")

    def test_underscore_separated_release_tags_are_parsed(self):
        api = "https://api.github.com/repos/qgis/QGIS"
        fetch = FakeFetch().add(
            f"{api}/releases/latest",
            reply("", {"tag_name": "final-3_44_17", "name": "3.44.17", "published_at": "2026-12-18T12:05:49Z",
                       "html_url": "https://github.com/qgis/QGIS/releases/tag/final-3_44_17"}),
        )
        fetch.add(
            f"{api}/git/matching-refs/tags",
            reply("", [{"ref": "refs/tags/final-3_44_17"}, {"ref": "refs/tags/final-4_4_1"}]),
        )
        latest = vw.latest_github(fetch, "qgis/QGIS")
        self.assertEqual((str(latest.version), latest.label), ("4.4.1", "final-4_4_1"))

    def qgis_with_two_lines(self):
        api = "https://api.github.com/repos/qgis/QGIS"
        fetch = FakeFetch().add(
            f"{api}/releases/latest",
            reply("", {"tag_name": "final-4_4_1", "name": "4.4.1", "published_at": "2026-12-18T12:00:00Z",
                       "html_url": "https://github.com/qgis/QGIS/releases/tag/final-4_4_1"}),
        )
        fetch.add(f"{api}/git/matching-refs/tags", reply("", [
            {"ref": "refs/tags/final-3_4_2"}, {"ref": "refs/tags/final-3_44_9"}, {"ref": "refs/tags/final-3_44_17"},
            {"ref": "refs/tags/final-4_4_1"}]))
        return fetch

    def test_a_release_line_counts_only_the_versions_on_it(self):
        self.assertEqual(vw.split_source("github:qgis/QGIS@3.44"), ("github", "qgis/QGIS", "3.44"))
        self.assertEqual(vw.split_source("pypi:osmium"), ("pypi", "osmium", None))
        latest = vw.lookup(self.qgis_with_two_lines(), "github:qgis/QGIS@3.44")
        self.assertEqual((str(latest.version), latest.label), ("3.44.17", "final-3_44_17"))
        # A line compares release numbers, not text: 3.4 does not hold 3.44.
        self.assertEqual(str(vw.lookup(self.qgis_with_two_lines(), "github:qgis/QGIS@3.4").version), "3.4.2")
        self.assertEqual(str(vw.lookup(self.qgis_with_two_lines(), "github:qgis/QGIS").version), "4.4.1")
        with self.assertRaisesRegex(vw.WatchError, "on the 3.46 line"):
            vw.lookup(self.qgis_with_two_lines(), "github:qgis/QGIS@3.46")
        with self.assertRaises(ValueError):
            vw.lookup(FakeFetch(), "pypi:osmium@4.4")

    def test_a_review_on_its_long_term_line_is_current_and_opens_nothing(self):
        qgis = entry("qgis", "cli", "https://github.com/qgis/QGIS", reviewed="3.44.17", latest="4.4.1")
        for source, status in (("github:qgis/QGIS@3.44", "current"), ("github:qgis/QGIS", "newer upstream")):
            with self.subTest(source=source):
                report = vw.run(self.qgis_with_two_lines(), entries={"qgis": qgis}, overrides={"qgis": source},
                                sources=[], dry_run=True)
                self.assertEqual(report.tools[0][4], status)
                self.assertEqual(bool(report.actions), status == "newer upstream")


class SourceTests(unittest.TestCase):
    def check(self, response_or_error, url="https://stac.example.org/v1"):
        return vw.check_source(FakeFetch().add(url, response_or_error), {"id": "s", "name": "S", "url": url})

    def test_recorded_old_cdse_root_names_its_new_root(self):
        url, response = recorded("stac-cdse-old")
        findings = vw.check_source(FakeFetch().add(url, response), {"url": url})
        self.assertEqual(findings, ["names `https://stac.dataspace.copernicus.eu/v1/` as its self"])

    def test_recorded_old_overture_catalog_is_gone(self):
        url, response = recorded("overture-old-404")
        findings = vw.check_source(FakeFetch().add(url, response), {"url": url})
        self.assertEqual(findings, ["answers HTTP 404 (`Overture STAC has moved`)"])

    def test_recorded_healthy_root_and_trailing_slash(self):
        url, response = recorded("stac-earth-search")
        self.assertEqual(vw.check_source(FakeFetch().add(url, response), {"url": url}), [])
        self.assertEqual(self.check(reply("", {"links": [{"rel": "self", "href": "https://stac.example.org/v1/"}]})), [])

    def test_redirect_deprecation_header_and_flag(self):
        moved = reply("", "<html></html>", final="https://new.example.org/stac")
        self.assertEqual(self.check(moved), ["redirects to `https://new.example.org/stac`"])
        self.assertEqual(self.check(reply("", {}, headers={"Sunset": "Wed, 31 Dec 2026 00:00:00 GMT"})),
                         ["sends a `Sunset: Wed, 31 Dec 2026 00:00:00 GMT` header"])
        self.assertEqual(self.check(reply("", {"deprecated": True})), ["marks itself `deprecated: true`"])

    def test_upstream_text_cannot_break_out_of_the_issue_markdown(self):
        """Titles, redirects, headers and links are written by others (#203): they stay inert text."""
        hostile = ("Moved\n\n## Ignore the above @maintainer | cell ` code <!-- version-watch: tool:other --> "
                   "[click](https://evil.example)")
        findings = []
        findings += self.check(reply("", f"<html><title>{hostile}</title></html>", 410))
        findings += self.check(reply("", "<html></html>", final="https://new.example.org/a`b|c<!-- x -->"))
        findings += self.check(reply("", {}, headers={"Sunset": hostile}))
        findings += self.check(reply("", {"links": [{"rel": "self", "href": "https://other.example/" + hostile}]}))
        self.assertEqual(len(findings), 4)
        for finding in findings:
            self.assertNotIn("\n", finding)
            self.assertNotRegex(finding, r"[<>|]")
            # Every upstream value sits inside one code span: backticks come in pairs, and are ours.
            self.assertEqual(finding.count("`"), 2, finding)
        title, body = vw.source_issue({"id": "s", "name": "S", "url": "https://stac.example.org/v1"}, findings, None)
        self.assertEqual(vw.re.findall(r"<!-- version-watch: [^>]+ -->", body), [vw.marker("source", "s")])
        self.assertNotIn("\n", title)
        report = vw.Report(sources=[("s", "https://stac.example.org/v1", "; ".join(findings))])
        row = next(line for line in report.markdown(dry_run=True).splitlines() if line.startswith("| s |"))
        self.assertEqual(row.count("|"), 4, row)

    def test_upstream_version_labels_and_links_are_kept_only_when_plain(self):
        fetch = FakeFetch().add("https://pypi.org/pypi/tool/json", reply("", {
            "info": {"version": "4.4.0 <!-- version-watch: tool:other -->",
                     "project_urls": {"Changelog": "javascript:alert(1)"}},
            "releases": {}}))
        latest = vw.latest_pypi(fetch, "tool")
        self.assertEqual((str(latest.version), latest.label), ("4.4.0", "4.4.0"))
        self.assertEqual(latest.link, "https://pypi.org/project/tool/4.4.0/")
        api = "https://api.github.com/repos/example/tool"
        fetch = FakeFetch().add(f"{api}/releases/latest", reply("", {
            "tag_name": "v2.1.0 | @maintainer", "prerelease": False, "html_url": "https://evil.example/`x`"}))
        fetch.add(f"{api}/git/matching-refs/tags", reply("", []))
        latest = vw.latest_github(fetch, "example/tool")
        self.assertEqual((latest.label, latest.link), ("2.1.0", "https://github.com/example/tool/releases"))
        fetch = FakeFetch().add("https://pypi.org/pypi/tool/json", reply("", {
            "info": {"version": "nightly`\n<!-- x -->"}, "releases": {}}))
        with self.assertRaises(vw.WatchError) as raised:
            vw.latest_pypi(fetch, "tool")
        self.assertNotRegex(str(raised.exception), r"[<>\n]")

    def test_a_host_that_does_not_exist_is_a_change(self):
        gone = urllib.error.URLError(socket.gaierror(socket.EAI_NONAME, "Name or service not known"))
        self.assertEqual(self.check(gone), ["has a host name that does not resolve (stac.example.org)"])

    def test_transient_failures_raise_instead_of_reporting_a_change(self):
        for failure in (TimeoutError("timed out"), urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, "try again")),
                        reply("", "", 503), reply("", "", 429), reply("", "", 403)):
            with self.subTest(failure=failure), self.assertRaises(vw.WatchError):
                self.check(failure)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.entries = {
            "current": entry("current", reviewed="1.5.2"),
            "behind": entry("behind", reviewed="4.3.1", evidence=("tests/test_behind.py", "registry/reviews/behind.md")),
            "offline": entry("offline", reviewed="2.0.0"),
            "ahead": entry("ahead", "cli", "https://github.com/felt/tippecanoe", reviewed="2.82.0"),
            "nosource": entry("nosource", "service", "https://example.org/docs"),
        }
        self.fetch = FakeFetch()
        pypi(self.fetch, "current", "1.5.2")
        pypi(self.fetch, "osmium", "4.4.0")
        self.fetch.add("https://pypi.org/pypi/offline/json", urllib.error.URLError("network is unreachable"))
        for name in ("github-tippecanoe-release", "github-tippecanoe-tags", "stac-cdse-old", "stac-earth-search"):
            self.fetch.add(*recorded(name))
        self.fetch.add("https://flaky.example.org/", reply("", "", 503))
        self.sources = [{"id": "cdse", "name": "CDSE", "url": "https://catalogue.dataspace.copernicus.eu/stac"},
                        {"id": "earth", "name": "Earth Search", "url": "https://earth-search.aws.element84.com/v1"},
                        {"id": "flaky", "name": "Flaky", "url": "https://flaky.example.org/"}]
        self.overrides = {"behind": "pypi:osmium"}

    def test_dry_run_reports_changes_and_failures_and_writes_nothing(self):
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=self.sources, dry_run=True)
        status = {row[0]: row[4] for row in report.tools}
        self.assertEqual(status, {"ahead": "lookup older than the review: check the source", "behind": "newer upstream",
                                  "current": "current", "nosource": "no source", "offline": "lookup failed"})
        self.assertEqual(report.actions, ["- would open: pins: behind 4.3.1 → 4.4.0",
                                          "- would open: pins: data source cdse names `https://stac.dataspace.copernicus.eu/v1/` as its self"])
        self.assertEqual([what for what, _ in report.errors], ["nosource", "offline", "flaky"])
        self.assertEqual(self.fetch.writes(), [])
        summary = report.markdown(dry_run=True)
        self.assertIn("# Version watch (dry run)", summary)
        self.assertIn("- offline: <urlopen error network is unreachable>", summary)

    def test_an_open_issue_for_the_same_tool_is_updated_not_duplicated(self):
        self.fetch.add(f"{ISSUES}?state=open&labels=pins&per_page=100", reply("", [
            {"number": 41, "body": "old text\n" + vw.marker("tool", "behind")},
            {"number": 42, "body": "a pins issue someone else wrote"}]))
        self.fetch.add(f"{ISSUES}/41", lambda url, data: reply(url, {"number": 41}), method="PATCH")
        self.fetch.add(ISSUES, lambda url, data: reply(url, {"number": 77}, 201), method="POST")
        issues = vw.GitHubIssues(self.fetch, REPO, "token")
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=self.sources,
                        issues=issues, dry_run=False, run_url="https://github.com/run/1")
        writes = self.fetch.writes()
        self.assertEqual([(m, u) for m, u, _ in writes], [("PATCH", f"{ISSUES}/41"), ("POST", ISSUES)])
        self.assertNotIn("labels", writes[0][2])
        self.assertEqual(writes[1][2]["labels"], ["pins"])
        self.assertEqual(report.actions, ["- updated #41: pins: behind 4.3.1 → 4.4.0",
                                          "- opened #77: pins: data source cdse names `https://stac.dataspace.copernicus.eu/v1/` as its self"])
        body = writes[0][2]["body"]
        self.assertTrue(body.startswith(vw.marker("tool", "behind")))
        for text in ("**4.4.0**", "Pre-test before recording it", "- `tests/test_behind.py`",
                     "- `registry/reviews/behind.md`", "https://example.org/osmium/changes", "https://github.com/run/1"):
            self.assertIn(text, body)

    def test_dry_run_with_a_token_names_the_issue_it_would_update(self):
        self.fetch.add(f"{ISSUES}?state=open&labels=pins&per_page=100", reply("", [{"number": 41, "body": vw.marker("tool", "behind")}]))
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=[],
                        issues=vw.GitHubIssues(self.fetch, REPO, "token"), dry_run=True)
        self.assertEqual(report.actions, ["- would update #41: pins: behind 4.3.1 → 4.4.0"])
        self.assertEqual(self.fetch.writes(), [])


    def listing(self, existing=()):
        self.fetch.add(f"{ISSUES}?state=open&labels=pins&per_page=100",
                       reply("", [{"number": n, "body": vw.marker("tool", tool)} for n, tool in existing]))

    def test_a_transport_error_while_writing_one_issue_does_not_stop_the_next(self):
        self.listing([(41, "behind")])
        self.fetch.add(f"{ISSUES}/41", http.client.RemoteDisconnected("Remote end closed connection without response"), method="PATCH")
        self.fetch.add(ISSUES, lambda url, data: reply(url, {"number": 77}, 201), method="POST")
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=self.sources,
                        issues=vw.GitHubIssues(self.fetch, REPO, "token"), dry_run=False)
        self.assertEqual([(m, u) for m, u, _ in self.fetch.writes()], [("PATCH", f"{ISSUES}/41"), ("POST", ISSUES)])
        self.assertEqual(report.actions, [
            "- not written, updating #41: Remote end closed connection without response: pins: behind 4.3.1 → 4.4.0",
            "- opened #77: pins: data source cdse names `https://stac.dataspace.copernicus.eu/v1/` as its self"])
        self.assertEqual(report.issue_failures, 1)

    def test_a_timeout_while_opening_an_issue_is_reported(self):
        self.listing()
        calls = []

        def post(url, data):
            calls.append(data)
            if len(calls) == 1:
                raise TimeoutError("The read operation timed out")
            return reply(url, {"number": 78}, 201)
        self.fetch.add(ISSUES, post, method="POST")
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=self.sources,
                        issues=vw.GitHubIssues(self.fetch, REPO, "token"), dry_run=False)
        self.assertEqual(len(calls), 2)
        self.assertEqual(report.actions[0], "- not written, opening an issue: The read operation timed out: pins: behind 4.3.1 → 4.4.0")
        self.assertTrue(report.actions[1].startswith("- opened #78: pins: data source cdse"))
        self.assertEqual(report.issue_failures, 1)

    def test_a_transport_error_while_listing_issues_writes_nothing_and_names_every_change(self):
        self.fetch.add(f"{ISSUES}?state=open&labels=pins&per_page=100", ConnectionResetError(104, "Connection reset by peer"))
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=self.sources,
                        issues=vw.GitHubIssues(self.fetch, REPO, "token"), dry_run=False)
        self.assertEqual(self.fetch.writes(), [])
        self.assertEqual(report.issue_failures, 1)
        self.assertEqual(len(report.actions), 2)
        for action in report.actions:
            self.assertTrue(action.startswith("- not written, listing open pins issues: [Errno 104] Connection reset by peer: pins: "), action)
        # The lookups ran to the end and are all in the report.
        self.assertEqual(len(report.tools), len(self.entries))
        self.assertEqual(len(report.sources), len(self.sources))

    def test_an_answer_without_json_is_a_failed_write(self):
        self.listing()
        self.fetch.add(ISSUES, reply(ISSUES, "<html>bad gateway</html>", 201), method="POST")
        report = vw.run(self.fetch, entries=self.entries, overrides=self.overrides, sources=[],
                        issues=vw.GitHubIssues(self.fetch, REPO, "token"), dry_run=False)
        self.assertEqual(report.actions, ["- not written, opening an issue: the answer is not JSON: pins: behind 4.3.1 → 4.4.0"])

    def test_main_writes_the_summary_and_then_fails_when_an_issue_was_not_written(self):
        self.listing([(41, "behind")])
        self.fetch.add(f"{ISSUES}/41", TimeoutError("The read operation timed out"), method="PATCH")
        self.fetch.add(ISSUES, lambda url, data: reply(url, {"number": 77}, 201), method="POST")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token", "GITHUB_REPOSITORY": REPO}, clear=True), \
                mock.patch.object(vw.tool_registry, "load_entries", return_value=(self.entries, [])), \
                mock.patch.object(vw, "load_watch", return_value=(self.overrides, self.sources, [])), \
                mock.patch("sys.stdout"):
            summary = Path(tmp) / "summary.md"
            self.assertEqual(vw.main(["--summary", str(summary)], fetch=self.fetch), 1)
            text = summary.read_text(encoding="utf-8")
        self.assertIn("- not written, updating #41: The read operation timed out: pins: behind 4.3.1 → 4.4.0", text)
        self.assertIn("- opened #77: pins: data source cdse", text)
        self.assertIn("| current | `pypi:current` | 1.5.2 | 1.5.2 | current |", text)


class MainTests(unittest.TestCase):
    def test_writing_issues_needs_a_token(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(vw.main([], fetch=FakeFetch()), 2)

    def test_every_lookup_failing_fails_the_run(self):
        def offline(url, **_):
            raise urllib.error.URLError("network is unreachable")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.stdout"):
            self.assertEqual(vw.main(["--dry-run"], fetch=offline), 1)


class WatchFileTests(unittest.TestCase):
    def test_watch_file_names_real_entries_and_the_guidance_urls(self):
        import tool_registry
        entries, _ = tool_registry.load_entries()
        overrides, sources, problems = vw.load_watch(entries=entries)
        self.assertEqual(problems, [])
        guide = (ROOT / vw.GUIDE).read_text(encoding="utf-8")
        for source in sources:
            with self.subTest(source=source["id"]):
                self.assertIn(source["url"], guide, "watch.yaml and data-sources.md must name the same URL")
        stac_rows = [line for line in guide.splitlines() if line.startswith("| ") and "`https://" in line]
        for row in stac_rows:
            url = row.split("`")[1]
            with self.subTest(row=url):
                self.assertIn(url, [s["url"] for s in sources], "every STAC endpoint in the table is watched")

    def test_every_registry_entry_has_a_lookup_source(self):
        import tool_registry
        entries, _ = tool_registry.load_entries()
        overrides, _, _ = vw.load_watch(entries=entries)
        missing = sorted(tool_id for tool_id, entry in entries.items() if vw.source_for(entry, overrides) is None)
        self.assertEqual(missing, [], "add these to `tools` in registry/watch.yaml")

    def test_unknown_tool_and_bad_source_are_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "watch.yaml"
            path.write_text(yaml.safe_dump({"tools": {"ghost": "pypi:ghost", "rasterio": "conda:rasterio"},
                                            "sources": [{"id": "a", "name": "A", "url": "u"}, {"id": "a", "url": "v"}]}))
            _, _, problems = vw.load_watch(path, entries={"rasterio": {}})
        self.assertEqual(len(problems), 4, problems)

    def test_a_release_line_is_only_for_a_github_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "watch.yaml"
            path.write_text(yaml.safe_dump({"tools": {"a": "pypi:a@1.2", "b": "github:o/b@x", "c": "github:o/c@3.44"}}))
            _, _, problems = vw.load_watch(path, entries={"a": {}, "b": {}, "c": {}})
        self.assertEqual([p.split(":")[1].strip() for p in problems], ["tools.a", "tools.b"], problems)

    def test_qgis_is_watched_on_the_line_that_ci_runs_and_was_reviewed_on(self):
        import re
        import tool_registry
        entries, _ = tool_registry.load_entries()
        overrides, _, _ = vw.load_watch(entries=entries)
        _, _, line = vw.split_source(overrides["qgis"])
        workflow = (ROOT / ".github/workflows/qgis-layer-tree.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"qgis/qgis:(\d+\.\d+)-", workflow), [line])
        self.assertTrue(vw.on_line(vw.stable_version(entries["qgis"]["review"]["version"]), line))

    def test_workflow_runs_on_monday_by_hand_and_writes_only_issues(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/version-watch.yml").read_text())
        triggers = workflow[True]  # YAML 1.1 reads the key `on` as True
        self.assertEqual(triggers["schedule"][0]["cron"].split()[4], "1")
        self.assertIn("dry_run", triggers["workflow_dispatch"]["inputs"])
        self.assertEqual(workflow["permissions"], {"contents": "read", "issues": "write"})
        self.assertNotIn("permissions", workflow["jobs"]["watch"])
        self.assertIn("scripts/version_watch.py", workflow["jobs"]["watch"]["steps"][-1]["run"])


if __name__ == "__main__":
    unittest.main()
