"""Remote requests of a page under test, answered without the network.

A dashboard asks a CDN for its map library and a provider for its basemap. A browser test must not
depend on either, and must not quietly use them. Route every http(s) request of the page through
`MapLibraryRoute`: it serves the map library from the copy vendored for the evals and refuses the
rest. Then call `assert_library_ran`, so that a route that matches nothing fails the test instead of
letting the page load the library from the network. A test of the page without its map library
uses `MapLibraryRoute(available=False)` and `assert_library_refused`.

The pattern is a regular expression on purpose. Playwright reads a glob without a path, such as
"http*://**" or "https://**", as "http*://**/" and "https://**/", which match only a URL that ends
in "/". Such a route is never called for a library, style or tile request. `assert_library_ran` and
`assert_library_refused` of `MapLibraryRoute` fail when that happens; `tests/test_browser_routes.py`
also refuses the usual spelling of such a pattern in the repository's Python files.

The library that runs is the vendored version, whatever version the page names.
"""

from __future__ import annotations

import re
from pathlib import Path

MAPLIBRE = Path(__file__).resolve().parents[1] / "evals/fixtures/vendor/maplibre-gl-3.6.2"
VENDORED_VERSION = MAPLIBRE.name.rsplit("-", 1)[1]
LIBRARY_FILES = ("maplibre-gl.css", "maplibre-gl.js")
EVERY_REMOTE_REQUEST = re.compile(r"^https?://")


class MapLibraryRoute:
    """Answers a page's two map-library requests from the vendored copy and refuses the rest.

    `served` lists the library files answered and `refused` the URLs refused, in request order.
    `script_suffix` is JavaScript appended to the library, for a test that needs a handle on the map.
    With `available=False` the library is refused too: the page as it is when the CDN cannot be reached.
    """

    def __init__(self, script_suffix: str = "", *, available: bool = True) -> None:
        self.script_suffix = script_suffix
        self.available = available
        self.served: list[str] = []
        self.refused: list[str] = []

    @staticmethod
    def library_file(url: str) -> str | None:
        """The library file a URL asks for, or None for any other request."""
        for name in LIBRARY_FILES:
            if "/maplibre-gl@" in url and url.endswith("/" + name):
                return name
        return None

    def __call__(self, route) -> None:
        url = route.request.url
        for name in LIBRARY_FILES if self.available else ():
            if self.library_file(url) == name:
                try:
                    body = (MAPLIBRE / name).read_bytes()
                except OSError:
                    break  # A request left unanswered hangs the page load; refuse it and let the assertion speak.
                if name.endswith(".js"):
                    body += self.script_suffix.encode("utf-8")
                route.fulfill(body=body, content_type="application/javascript" if name.endswith(".js") else "text/css")
                self.served.append(name)
                return
        self.refused.append(url)
        route.abort()

    def assert_library_ran(self, test, page) -> None:
        """The interception worked: the vendored library was served and is the one that ran."""
        test.assertEqual(sorted(set(self.served)), sorted(LIBRARY_FILES),
                         "the route did not serve the vendored map library")
        test.assertEqual(page.evaluate("() => maplibregl.version || maplibregl.getVersion()"), VENDORED_VERSION)

    def assert_library_refused(self, test, page) -> None:
        """The interception worked the other way: the page asked for the library and did not get it."""
        test.assertEqual(self.served, [])
        test.assertTrue(any("/maplibre-gl@" in url and url.endswith("/maplibre-gl.js") for url in self.refused),
                        f"the route refused no map library request: {self.refused}")
        test.assertEqual(page.evaluate("() => typeof maplibregl"), "undefined")

    def assert_refused_only(self, test, *allowed: str) -> None:
        """The page asked for nothing unexpected: every refused request is to one of these addresses.

        A new remote dependency of the page shows up here; the offline page keeps it off the network
        either way. With `available=False` the library's own files are expected among the refused.
        Call it after the page has done what the test makes it do: only requests made so far count.
        It passes when the route was never called, so it stands beside `assert_library_ran` or
        `assert_library_refused`, never alone.
        """
        unexpected = [url for url in self.refused
                      if not url.startswith(allowed) and (self.available or self.library_file(url) is None)]
        test.assertEqual(unexpected, [], f"the page asked for more than {list(allowed) or 'the map library'}")
