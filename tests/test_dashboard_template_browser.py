"""The shipped dashboard template in a real browser: phone width and the dark theme (issue 237).

Needs Playwright with Chromium. Set OPENMAPSTACK_REQUIRE_BROWSER=1 to turn a skip into a failure.
The map library is served from the copy vendored for the evals, so the tests need no network.
"""

from __future__ import annotations

import json
import os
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
# A translucent box is judged against the backdrop that suits it worst, black or white.
CREDIT_CONTRAST = """() => {
  const channel = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const luminance = (c) => 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2]);
  const parse = (text) => {
    const n = text.match(/-?[\\d.]+(e-?\\d+)?/g).map(Number);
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
RASTER_BASEMAP = json.dumps({
    "id": "test-raster",
    "kind": "raster-xyz",
    "tiles": ["https://tiles.invalid/{z}/{x}/{y}.png"],
    "attribution": '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).replace("<", "\\u003c")


def serve_map_library(route) -> None:
    """Answer the template's two map-library requests from the vendored copy; refuse everything else."""
    url = route.request.url
    if "/maplibre-gl@" in url and url.endswith("maplibre-gl.css"):
        route.fulfill(path=str(MAPLIBRE / "maplibre-gl.css"))
    elif "/maplibre-gl@" in url and url.endswith("maplibre-gl.js"):
        route.fulfill(path=str(MAPLIBRE / "maplibre-gl.js"))
    else:
        route.abort()


class BrowserRequiredTests(unittest.TestCase):
    def test_browser_is_available_where_ci_requires_it(self) -> None:
        if REQUIRED:
            self.assertIsNotNone(sync_playwright, "OPENMAPSTACK_REQUIRE_BROWSER=1 but Playwright cannot be imported")


@unittest.skipUnless(sync_playwright is not None, "Playwright is not installed")
class DashboardTemplateBrowserTests(unittest.TestCase):
    template = ROOT / "templates" / "dashboard.html"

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

        context = self.browser.new_context(viewport=viewport, color_scheme=color_scheme)
        self.addCleanup(context.close)
        page = context.new_page()
        self.page_errors: list[str] = []
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.route("http*://**", serve_map_library)
        page.goto(path.as_uri(), wait_until="load")
        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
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
                self.assertAlmostEqual(measured["text_ratio"], 7.64, delta=0.05)

    def test_light_theme_credit_is_readable(self) -> None:
        for label, kwargs in (
            ("system light", {"color_scheme": "light"}),
            ("switched to light with the Theme button", {"color_scheme": "dark", "toggle_theme": True}),
        ):
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                self.assertEqual(page.evaluate("() => getComputedStyle(document.body).backgroundColor"), "rgb(247, 248, 250)")
                measured = self.assert_credit_readable(page, label)
                self.assertAlmostEqual(measured["text_ratio"], 6.75, delta=0.05)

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
