"""The route that keeps browser tests off the network (`tests/browser_routes.py`).

Two parts. Browser tests show that `MapLibraryRoute` serves the vendored map library, refuses the
rest, and that `assert_library_ran` and `assert_library_refused` fail when the route was not called:
those two are what catches a route that matches nothing, however its pattern is written. A lexical guard also refuses
the usual spelling of such a pattern, a string literal passed to `.route(`, so that the mistake is
named where it is made. It does not see a pattern held in a variable.

The browser tests need Playwright with Chromium. Set OPENMAPSTACK_REQUIRE_BROWSER=1 to turn a skip
into a failure.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import browser_routes
from tests.browser_routes import EVERY_REMOTE_REQUEST, LIBRARY_FILES, MAPLIBRE, VENDORED_VERSION, MapLibraryRoute

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = os.environ.get("OPENMAPSTACK_REQUIRE_BROWSER") == "1"
SCANNED = ("tests", "evals", "openmapstack", "scripts", "examples")

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on the environment
    sync_playwright = None

# The first argument of a `.route(` call when it is a string literal, with or without `url=` and a
# string prefix.
ROUTE_LITERAL = re.compile(r"""\.route\(\s*(?:url\s*=\s*)?[rRfFbBuU]{0,2}(["'])(?P<pattern>[^"'\n]*)\1""")
# A glob with a scheme, a wildcard in the host and no path. Playwright reads it as a URL and adds
# the path "/", so the pattern matches only a URL that ends in "/". A pattern that starts with a
# wildcard, such as "*://**" or "**", is not read as a URL and matches every request.
GLOB_WITHOUT_A_PATH = re.compile(r"^[a-z][a-z*{},?]*://[^/]*\*[^/]*$")


def dead_route_patterns(text: str) -> list[str]:
    return [m["pattern"] for m in ROUTE_LITERAL.finditer(text) if GLOB_WITHOUT_A_PATH.match(m["pattern"])]


class RoutePatternGuardTests(unittest.TestCase):
    def test_the_guard_finds_the_dead_forms_and_leaves_the_working_ones(self) -> None:
        dead = ['page.route("http*://**", refuse)', "page.route('https://**', refuse)",
                'context.route(\n    "http://*", refuse)', 'page.route("https://*.example.com", refuse)',
                'page.route("http{s,}://**", refuse)', 'page.route(r"https://**", refuse)',
                'page.route(url="https://**", handler=refuse)']
        for line in dead:
            with self.subTest(line=line):
                self.assertEqual(len(dead_route_patterns(line)), 1)
        working = ['page.route("https://tiles.example.com/**", provider)', 'page.route("**/build/prompts.json", answer)',
                   'page.route("**", refuse)', 'page.route("*://**", refuse)', 'page.route("**://**", refuse)',
                   "page.route(EVERY_REMOTE_REQUEST, remote)", 'page.route(re.compile(r"^https?://"), refuse)']
        for line in working:
            with self.subTest(line=line):
                self.assertEqual(dead_route_patterns(line), [])

    def test_no_python_file_routes_a_glob_without_a_path(self) -> None:
        found = []
        for folder in SCANNED:
            for path in sorted((ROOT / folder).rglob("*.py")):
                if path == Path(__file__).resolve():
                    continue  # This file holds the dead forms as test data.
                for pattern in dead_route_patterns(path.read_text(encoding="utf-8", errors="replace")):
                    found.append(f"{path.relative_to(ROOT)}: {pattern}")
        self.assertEqual(found, [], "Playwright matches these globs only against a URL ending in '/'; "
                                    "use tests.browser_routes.EVERY_REMOTE_REQUEST")

    def test_the_pattern_matches_what_a_page_asks_for(self) -> None:
        for url in ("https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js", "http://tiles.example.com/3/4/2.png",
                    "https://tiles.example.com/styles/white.json", "https://example.com/"):
            self.assertRegex(url, EVERY_REMOTE_REQUEST)
        for url in ("file:///tmp/dashboard.html", "data:text/plain,x", "about:blank"):
            self.assertNotRegex(url, EVERY_REMOTE_REQUEST)

    def test_browser_is_available_where_ci_requires_it(self) -> None:
        if REQUIRED:
            self.assertIsNotNone(sync_playwright, "OPENMAPSTACK_REQUIRE_BROWSER=1 but Playwright cannot be imported")


# A page that asks for the map library as a dashboard does, and for two other remote files.
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@9.9.9/dist/maplibre-gl.css">
</head><body><img src="http://plain.invalid/picture.png" alt="">
<script src="https://unpkg.com/maplibre-gl@9.9.9/dist/maplibre-gl.js"></script>
<script src="https://cdn.invalid/other.js"></script>
</body></html>
"""
OTHER_REQUESTS = ["http://plain.invalid/picture.png", "https://cdn.invalid/other.js"]


@unittest.skipUnless(sync_playwright is not None, "Playwright is not installed")
class MapLibraryRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001 - a missing browser binary is an environment fact
            cls.playwright.stop()
            if REQUIRED:
                raise
            raise unittest.SkipTest(f"Chromium is not installed: {exc}") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def load(self, remote: MapLibraryRoute, pattern=EVERY_REMOTE_REQUEST):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "page.html"
        path.write_text(PAGE, encoding="utf-8")
        # Offline, so that a request the route does not take fails instead of reaching the network.
        page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        page.route(pattern, remote)
        page.goto(path.as_uri(), wait_until="load")
        return page

    def test_serves_the_vendored_library_and_refuses_the_rest(self) -> None:
        remote = MapLibraryRoute()
        page = self.load(remote)
        remote.assert_library_ran(self, page)
        self.assertEqual(sorted(remote.served), sorted(LIBRARY_FILES))
        self.assertEqual(sorted(remote.refused), OTHER_REQUESTS)
        self.assertEqual(page.evaluate("() => maplibregl.version"), VENDORED_VERSION)
        # The stylesheet that was served is applied: an element of the library's class gets its rule.
        self.assertEqual(page.evaluate("""() => {
            const map = document.body.appendChild(document.createElement("div"));
            const plain = getComputedStyle(map).position;
            map.className = "maplibregl-map";
            return [plain, getComputedStyle(map).position];
        }"""), ["static", "relative"])
        with self.assertRaisesRegex(AssertionError, "refused no map library request|!= \\[\\]"):
            remote.assert_library_refused(self, page)

    def test_refused_requests_are_checked_against_what_the_page_may_ask_for(self) -> None:
        remote = MapLibraryRoute()
        self.load(remote)
        remote.assert_refused_only(self, "http://plain.invalid/", "https://cdn.invalid/")
        with self.assertRaisesRegex(AssertionError, "https://cdn.invalid/other.js"):
            remote.assert_refused_only(self, "http://plain.invalid/")
        with self.assertRaisesRegex(AssertionError, "asked for more than the map library"):
            remote.assert_refused_only(self)
        # With the library refused too, its two files are expected and everything else still counts.
        unavailable = MapLibraryRoute(available=False)
        self.load(unavailable)
        unavailable.assert_refused_only(self, "http://plain.invalid/", "https://cdn.invalid/")
        with self.assertRaisesRegex(AssertionError, "http://plain.invalid/picture.png"):
            unavailable.assert_refused_only(self, "https://cdn.invalid/")
        # A route that was never called has refused nothing, so this assertion passes: alone it proves no
        # interception. Every caller pairs it with `assert_library_ran` or `assert_library_refused`.
        never = MapLibraryRoute()
        self.load(never, pattern=re.compile(r"^matches-nothing://"))
        never.assert_refused_only(self)

    def test_script_suffix_runs_after_the_library(self) -> None:
        remote = MapLibraryRoute(script_suffix="\nwindow.suffixSaw = typeof maplibregl.Map;\n")
        page = self.load(remote)
        self.assertEqual(page.evaluate("() => window.suffixSaw"), "function")

    def test_unavailable_library_is_refused_with_the_rest(self) -> None:
        remote = MapLibraryRoute(available=False)
        page = self.load(remote)
        remote.assert_library_refused(self, page)
        self.assertEqual(remote.served, [])
        self.assertEqual(len(remote.refused), 4)
        with self.assertRaisesRegex(AssertionError, "did not serve the vendored map library"):
            remote.assert_library_ran(self, page)

    def test_both_assertions_fail_when_the_route_is_never_called(self) -> None:
        # What a pattern that matches nothing does: the handler is not asked, and nothing is recorded.
        for remote in (MapLibraryRoute(), MapLibraryRoute(available=False)):
            page = self.load(remote, pattern=re.compile(r"^matches-nothing://"))
            self.assertEqual((remote.served, remote.refused), ([], []))
            with self.assertRaisesRegex(AssertionError, "did not serve the vendored map library"):
                remote.assert_library_ran(self, page)
            with self.assertRaisesRegex(AssertionError, "refused no map library request"):
                remote.assert_library_refused(self, page)

    def test_missing_vendored_file_is_refused_not_left_hanging(self) -> None:
        with tempfile.TemporaryDirectory() as empty, patch.object(browser_routes, "MAPLIBRE", Path(empty)):
            remote = MapLibraryRoute()
            page = self.load(remote)
        self.assertEqual(remote.served, [])
        self.assertEqual(len(remote.refused), 4)
        with self.assertRaisesRegex(AssertionError, "did not serve the vendored map library"):
            remote.assert_library_ran(self, page)

    def test_the_vendored_library_is_there(self) -> None:
        for name in LIBRARY_FILES:
            self.assertTrue((MAPLIBRE / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
