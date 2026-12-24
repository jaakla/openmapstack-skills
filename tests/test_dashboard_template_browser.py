"""The shipped dashboard template in a real browser: phone width and the dark theme (issue 237).

Needs Playwright with Chromium. Set OPENMAPSTACK_REQUIRE_BROWSER=1 to turn a skip into a failure.

The tests need no network, and prove it: the browser context is offline, every http(s) request goes
through `MapLibraryRoute`, which serves the map library from the copy vendored for the evals and
refuses everything else, and each page load asserts that the vendored library is the one that ran
and that nothing but the test basemap's tiles was refused.

The library under test is therefore the vendored version, whatever version the template names.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path

import tests.test_p0_fast_checks_and_template as template_tests

ROOT = Path(__file__).resolve().parents[1]
MAPLIBRE = ROOT / "evals/fixtures/vendor/maplibre-gl-3.6.2"
REQUIRED = os.environ.get("OPENMAPSTACK_REQUIRE_BROWSER") == "1"
PHONE = {"width": 390, "height": 844}
MINIMUM_CONTRAST = 4.5  # WCAG 2 level AA for text of this size

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on the environment
    sync_playwright = None

# How far the page can be scrolled sideways, in CSS pixels. Either element can be the scroller.
SIDEWAYS_SCROLL = "() => Math.max(...[document.documentElement, document.body].map((e) => e.scrollWidth - e.clientWidth))"

# A table far wider than a phone, appended to the given card as a pipeline would write it.
ADD_WIDE_TABLE = """(selector) => {
  const table = document.createElement("table");
  const row = (tag) => "<tr>" + Array.from({length: 14}, (_, i) => `<${tag}>column_${i}_value</${tag}>`).join("") + "</tr>";
  table.innerHTML = row("th") + row("td") + row("td");
  document.querySelector(selector).appendChild(table);
  return table.getBoundingClientRect().width;
}"""

# Colours of the basemap credit as the browser computed them, and their WCAG contrast ratios.
# A translucent box is judged against the worse of a black and a white backdrop. Only the colour
# syntaxes Chromium reports for sRGB colours are read; any other is an error, not a number.
CREDIT_CONTRAST = """() => {
  const channel = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const luminance = (c) => 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2]);
  const parse = (text) => {
    if (!/^(rgba?\\(|color\\(srgb )/.test(text)) throw new Error("unsupported colour syntax: " + text);
    const n = text.replace(/^color\\(srgb /, "").match(/-?[\\d.]+(e-?\\d+)?/g).map(Number);
    const scale = text.startsWith("color(") ? 255 : 1;
    return [n[0] * scale, n[1] * scale, n[2] * scale, n.length > 3 ? n[3] : 1];
  };
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3]));
  const ratio = (a, b) => { const x = luminance(a), y = luminance(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const box = document.querySelector(".maplibregl-ctrl-attrib");
  if (!box) return null;
  const inner = box.querySelector(".maplibregl-ctrl-attrib-inner");
  const link = box.querySelector("a");
  const background = parse(getComputedStyle(box).backgroundColor);
  const worst = (colour) => Math.min(...[[0, 0, 0], [255, 255, 255]].map((backdrop) => {
    const under = over(background, backdrop);
    return ratio(over(parse(colour), under), under);
  }));
  const text = getComputedStyle(inner).color;
  return {
    credit: inner.textContent.trim(),
    background: getComputedStyle(box).backgroundColor,
    text,
    text_ratio: worst(text),
    link: link ? getComputedStyle(link).color : null,
    link_ratio: link ? worst(getComputedStyle(link).color) : null,
  };
}"""

# The basemap of the test project as the page embeds it, and the one these tests put in its place.
VECTOR_BASEMAP = json.dumps({
    "id": "goplex-protomaps",
    "kind": "vector-style",
    "url": "https://tiles.goplex.ee/styles/5.7.2/white.json",
    "attribution": "© OpenStreetMap contributors, Protomaps tiles by goplex.ee",
})
TEST_TILES = "https://tiles.invalid/"
RASTER_BASEMAP = json.dumps({
    "id": "test-raster",
    "kind": "raster-xyz",
    "tiles": [TEST_TILES + "{z}/{x}/{y}.png"],
    "attribution": '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).replace("<", "\\u003c")


# Every http(s) request. A regular expression, not a glob: Playwright reads the glob "http*://**" as
# "http*://**/", which matches only a URL that ends in "/". The library and tile requests then never
# reach the handler, and the page quietly uses the network.
EVERY_REMOTE_REQUEST = re.compile(r"^https?://")
VENDORED_VERSION = MAPLIBRE.name.rsplit("-", 1)[1]


class MapLibraryRoute:
    """Answers the template's two map-library requests from the vendored copy and refuses the rest."""

    def __init__(self) -> None:
        self.served: list[str] = []
        self.refused: list[str] = []

    def __call__(self, route) -> None:
        url = route.request.url
        for name in ("maplibre-gl.css", "maplibre-gl.js"):
            if "/maplibre-gl@" in url and url.endswith("/" + name):
                try:
                    route.fulfill(path=str(MAPLIBRE / name))
                except OSError:
                    break  # A request left unanswered hangs the page load; refuse it and let the assertion speak.
                self.served.append(name)
                return
        self.refused.append(url)
        route.abort()


class BrowserRequiredTests(unittest.TestCase):
    def test_browser_is_available_where_ci_requires_it(self) -> None:
        if REQUIRED:
            self.assertIsNotNone(sync_playwright, "OPENMAPSTACK_REQUIRE_BROWSER=1 but Playwright cannot be imported")

    def test_the_vendored_map_library_is_there(self) -> None:
        self.assertRegex(VENDORED_VERSION, r"^\d+\.\d+\.\d+$")
        for name in ("maplibre-gl.css", "maplibre-gl.js"):
            self.assertTrue((MAPLIBRE / name).is_file(), name)


@unittest.skipUnless(sync_playwright is not None, "Playwright is not installed")
class DashboardTemplateBrowserTests(unittest.TestCase):
    template = ROOT / "templates" / "dashboard.html"

    @classmethod
    def setUpClass(cls) -> None:
        for name in ("maplibre-gl.css", "maplibre-gl.js"):
            if not (MAPLIBRE / name).is_file():
                raise AssertionError(f"the vendored map library is missing: {MAPLIBRE / name}")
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

    def open_dashboard(self, *, viewport: dict, color_scheme: str = "light", toggle_theme: bool = False):
        original = template_tests.DASHBOARD_TEMPLATE
        template_tests.DASHBOARD_TEMPLATE = self.template
        try:
            workspace = template_tests._build_template_project()
        finally:
            template_tests.DASHBOARD_TEMPLATE = original
        path = workspace / "dashboard.html"
        html = path.read_text(encoding="utf-8")
        # A raster basemap needs no style download, and its credit holds a link as real credits do.
        self.assertEqual(html.count(VECTOR_BASEMAP), 1, "the test project's basemap changed; update VECTOR_BASEMAP")
        path.write_text(html.replace(VECTOR_BASEMAP, RASTER_BASEMAP), encoding="utf-8")

        # Offline: a request that slips past the route fails instead of reaching the network.
        context = self.browser.new_context(viewport=viewport, color_scheme=color_scheme, offline=True)
        self.addCleanup(context.close)
        page = context.new_page()
        self.page_errors: list[str] = []
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.remote = MapLibraryRoute()
        page.route(EVERY_REMOTE_REQUEST, self.remote)
        page.goto(path.as_uri(), wait_until="load")
        # The interception must have worked: the vendored library was served and is the one that ran.
        # Asserted before anything waits for the map, so a route that matches nothing fails at once.
        self.assertEqual(sorted(set(self.remote.served)), ["maplibre-gl.css", "maplibre-gl.js"],
                         "the route did not serve the vendored map library")
        self.assertEqual(page.evaluate("() => maplibregl.version || maplibregl.getVersion()"), VENDORED_VERSION)
        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
        # Everything else the page asked for was refused. It may ask for the test basemap's tiles only:
        # a new remote dependency in the template shows up here.
        self.assertEqual([url for url in self.remote.refused if not url.startswith(TEST_TILES)], [])
        if toggle_theme:
            # The page opens in the system's theme; its Theme button switches to the other one.
            page.click("#theme-toggle")
        return page

    # --- phone width -------------------------------------------------------

    def test_phone_page_does_not_scroll_sideways_with_a_wide_table_in_a_card(self) -> None:
        page = self.open_dashboard(viewport=PHONE)
        self.assertEqual(page.evaluate(SIDEWAYS_SCROLL), 0, "the template alone must fit a phone")
        for tab, card in (("#tab-analysis", "#warnings-card"), ("#tab-findings", "#findings-meta-card"),
                          ("#tab-map", "#legend-card")):
            with self.subTest(card=card):
                page.click(tab)
                table_width = page.evaluate(ADD_WIDE_TABLE, card)
                self.assertGreater(table_width, 2 * PHONE["width"], "the table must really be wider than the phone")
                self.assertEqual(page.evaluate(SIDEWAYS_SCROLL), 0, f"a wide table in {card} widened the page")
                # The table is still reachable: its card scrolls sideways instead of the page.
                reach = page.evaluate("(s) => { const c = document.querySelector(s); return c.scrollWidth - c.clientWidth; }", card)
                self.assertGreater(reach, PHONE["width"])
        self.assertEqual(self.page_errors, [])

    def test_phone_page_keeps_the_map_and_the_sidebar_at_the_screen_width(self) -> None:
        page = self.open_dashboard(viewport=PHONE)
        page.evaluate(ADD_WIDE_TABLE, "#warnings-card")
        widths = page.evaluate("() => ['.map-wrap', '.sidebar', '#warnings-card'].map((s) => document.querySelector(s).getBoundingClientRect().width)")
        self.assertEqual(widths[0], PHONE["width"])
        self.assertEqual(widths[1], PHONE["width"])
        self.assertLessEqual(widths[2], PHONE["width"])

    def test_desktop_page_does_not_scroll_sideways_with_a_wide_table_in_a_card(self) -> None:
        page = self.open_dashboard(viewport={"width": 1200, "height": 800})
        page.evaluate(ADD_WIDE_TABLE, "#warnings-card")
        self.assertEqual(page.evaluate(SIDEWAYS_SCROLL), 0)
        panel = page.evaluate("() => { const p = document.querySelector('.panels'); return p.scrollWidth - p.clientWidth; }")
        self.assertEqual(panel, 0, "the table scrolls inside its card, not the whole sidebar")

    # --- basemap credit ----------------------------------------------------

    def assert_credit_readable(self, page, label: str) -> dict:
        measured = page.evaluate(CREDIT_CONTRAST)
        self.assertIsNotNone(measured, "the map library drew no credit box")
        self.assertIn("OpenStreetMap", measured["credit"])
        self.assertIsNotNone(measured["link"], "the credit's link must be measured too")
        for part in ("text", "link"):
            self.assertGreaterEqual(
                measured[f"{part}_ratio"], MINIMUM_CONTRAST,
                f"{label}: credit {part} {measured[part]} on {measured['background']} has contrast "
                f"{measured[f'{part}_ratio']:.2f}:1, below {MINIMUM_CONTRAST}:1",
            )
        return measured

    def test_dark_theme_credit_is_readable(self) -> None:
        for label, kwargs in (
            ("system dark", {"color_scheme": "dark"}),
            ("switched to dark with the Theme button", {"color_scheme": "light", "toggle_theme": True}),
        ):
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                self.assertEqual(page.evaluate("() => getComputedStyle(document.body).backgroundColor"), "rgb(15, 20, 26)",
                                 "the page must really be in the dark theme")
                measured = self.assert_credit_readable(page, label)
                # Measured with the fix: text and link #9fb0c3 on the opaque dark surface #161d26.
                self.assertAlmostEqual(measured["text_ratio"], 7.65, delta=0.01)
                self.assertAlmostEqual(measured["link_ratio"], 7.65, delta=0.01)

    def test_light_theme_credit_is_readable(self) -> None:
        for label, kwargs in (
            ("system light", {"color_scheme": "light"}),
            ("switched to light with the Theme button", {"color_scheme": "dark", "toggle_theme": True}),
        ):
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                self.assertEqual(page.evaluate("() => getComputedStyle(document.body).backgroundColor"), "rgb(247, 248, 250)")
                measured = self.assert_credit_readable(page, label)
                # Text and link #4e5d6c on the opaque light surface #ffffff.
                self.assertAlmostEqual(measured["text_ratio"], 6.76, delta=0.01)
                self.assertAlmostEqual(measured["link_ratio"], 6.76, delta=0.01)

    def test_phone_dark_theme_credit_is_readable(self) -> None:
        page = self.open_dashboard(viewport=PHONE, color_scheme="dark")
        self.assert_credit_readable(page, "phone, system dark")


class InstalledCopiesTests(unittest.TestCase):
    def test_installed_templates_are_the_canonical_one(self) -> None:
        canonical = (ROOT / "templates/dashboard.html").read_bytes()
        for skill in ("open-map-stack", "reproducible-gis-project"):
            with self.subTest(skill=skill):
                self.assertEqual((ROOT / "skills" / skill / "templates/dashboard.html").read_bytes(), canonical)


if __name__ == "__main__":
    unittest.main()
