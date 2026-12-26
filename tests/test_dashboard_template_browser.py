"""The shipped dashboard template in a real browser: phone width and the dark theme (issue 237).

Needs Playwright with Chromium. Set OPENMAPSTACK_REQUIRE_BROWSER=1 to turn a skip into a failure.

The tests need no network, and prove it: the browser context is offline, every http(s) request goes
through `MapLibraryRoute` (see `tests/browser_routes.py`), which serves the map library from the
copy vendored for the evals and refuses everything else, and each page load asserts that the
vendored library is the one that ran and that nothing but the test basemap's tiles was refused.

The library under test is therefore the vendored version, whatever version the template names.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

import tests.test_p0_fast_checks_and_template as template_tests
from tests.browser_routes import EVERY_REMOTE_REQUEST, MAPLIBRE, VENDORED_VERSION, MapLibraryRoute

ROOT = Path(__file__).resolve().parents[1]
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

# Every element the selector finds that is laid out on the page (every link, by default), with its text
# colour, the background it sits on and their WCAG contrast ratio. The selector ":text" stands for
# every element that holds text of its own, except inside a disabled control. The background is what the element
# and its ancestors paint, composited from the nearest opaque one; a page that paints none is white.
# Where the map is behind the text and nothing opaque lies between (inside the map, or in a box laid
# over it), the ratio is the worse of a black and a white map, as in CREDIT_CONTRAST. Text that the
# page fades with `opacity`, on the element or an ancestor, is measured as faded. A field that shows a
# placeholder is measured by its placeholder colour. What is not read is an error, not a number: a
# colour syntax other than sRGB, and a background image or gradient behind the text. The colour is the
# element's own; a child element with another colour is measured as an element of its own if it holds
# text, and not otherwise.
LINK_CONTRAST = """(selector) => {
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
  const map = document.querySelector(".maplibregl-map");
  const overlaps = (a, b) => { const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
    return x.left < y.right && y.left < x.right && x.top < y.bottom && y.top < x.bottom; };
  const faded = (element) => { let alpha = 1;
    for (let e = element; e; e = e.parentElement) alpha *= Number(getComputedStyle(e).opacity);
    return alpha; };
  const backdrops = (element) => {
    const layers = [];
    let bases = [[255, 255, 255]];
    for (let e = element; e; e = e.parentElement) {
      // The map is behind: the element is in it, or in a box that shares an ancestor with it and lies over it.
      if (map && (e === map || (e.contains(map) && overlaps(element, map)))) { bases = [[0, 0, 0], [255, 255, 255]]; break; }
      const style = getComputedStyle(e);
      if (style.backgroundImage !== "none") throw new Error("background image behind the text: " + style.backgroundImage.slice(0, 80));
      const colour = parse(style.backgroundColor);
      if (colour[3] > 0) layers.push(colour);
      if (colour[3] === 1) break;
    }
    return bases.map((base) => layers.slice().reverse().reduce((under, layer) => over(layer, under), base));
  };
  const ownText = (e) => [...e.childNodes].some((node) => node.nodeType === 3 && node.textContent.trim().length);
  const placeholder = (e) => /^(input|textarea)$/i.test(e.tagName) && e.placeholder && !e.value;
  const found = selector === ":text"
    ? [...document.querySelectorAll("body *")].filter((e) => !/^(script|style|noscript|option)$/i.test(e.tagName)
        && (ownText(e) || placeholder(e)) && !e.closest("[disabled]"))
    : [...document.querySelectorAll(selector || "a")];
  return found
    .filter((a) => a.getClientRects().length && getComputedStyle(a).visibility !== "hidden")
    .map((a) => {
      const shown = placeholder(a) ? getComputedStyle(a, "::placeholder") : getComputedStyle(a);
      const colour = shown.color;
      const text = parse(colour);
      text[3] *= faded(a) * (placeholder(a) ? Number(shown.opacity) : 1);
      const measured = backdrops(a).map((under) => [ratio(over(text, under), under), under]);
      const worst = measured.reduce((x, y) => (y[0] < x[0] ? y : x));
      return {
        text: (placeholder(a) ? a.placeholder : a.textContent).trim().slice(0, 60),
        element: a.tagName.toLowerCase() + (typeof a.className === "string" && a.className ? "." + a.className.trim().split(/\\s+/).join(".") : ""),
        in_credit: !!a.closest(".maplibregl-ctrl-attrib"),
        colour,
        on: "rgb(" + worst[1].map(Math.round).join(", ") + ")",
        ratio: worst[0],
      };
    });
}"""


# A page that animates its colours is measured at rest: read in mid-change, a colour is neither the
# old nor the new one, and what is measured depends on the moment. Animations are switched off with
# the transitions. No template or example page has an animation of its own today. One that holds a
# state, such as a colour or an opacity kept after a fade-in, would be measured without that state:
# the measure would see the element's style before the animation, not what the reader sees.
AT_REST = "*,*::before,*::after{transition:none!important;animation:none!important}"


def unreadable_links(page, tabs: tuple[str, ...]) -> tuple[dict[str, dict], list[str]]:
    """Every link the page shows on these tabs, by its text, and a line for each one below the minimum contrast."""
    page.add_style_tag(content=AT_REST)
    seen: dict[str, dict] = {}
    for tab in tabs:
        page.click(tab)
        for link in page.evaluate(LINK_CONTRAST):
            worst = seen.get(link["text"])
            if worst is None or link["ratio"] < worst["ratio"]:
                seen[link["text"]] = link
    failures = [f"{link['text']!r}: {link['colour']} on {link['on']} is {link['ratio']:.2f}:1"
                for link in seen.values() if link["ratio"] < MINIMUM_CONTRAST]
    return seen, failures


def kinds_of_text(page, tabs: tuple[str | None, ...]) -> list[dict]:
    """Every kind of text the page shows on these tabs, each with its worst contrast.

    A kind is an element name with its classes, a text colour and a background. Every element that
    holds text of its own is measured, links and the basemap credit included; text in a disabled
    control is not, as WCAG exempts it.
    """
    page.add_style_tag(content=AT_REST)
    worst: dict[tuple[str, str, str], dict] = {}
    for tab in tabs:
        if tab:  # None: measure the page as it stands, without changing the tab
            page.click(tab)
        for item in page.evaluate(LINK_CONTRAST, ":text"):
            key = (item["element"], item["colour"], item["on"])
            if key not in worst or item["ratio"] < worst[key]["ratio"]:
                worst[key] = item
    return list(worst.values())


def unreadable_text(page, tabs: tuple[str, ...]) -> tuple[int, list[str]]:
    """How many kinds of text the page shows on these tabs, and a line for each kind below the minimum contrast."""
    kinds = kinds_of_text(page, tabs)
    failures = sorted(f"{item['ratio']:.2f}:1 <{item['element']}> {item['colour']} on {item['on']}: {item['text'][:40]!r}"
                      for item in kinds if item["ratio"] < MINIMUM_CONTRAST)
    return len(kinds), failures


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
        self.remote.assert_library_ran(self, page)
        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
        # Everything else the page asked for was refused. It may ask for the test basemap's tiles only:
        # a new remote dependency in the template shows up here.
        self.remote.assert_refused_only(self, TEST_TILES)
        # And again when the test is over, for what the page asks for on a theme switch or a tab change.
        self.addCleanup(self.remote.assert_refused_only, self, TEST_TILES)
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

    # --- links -------------------------------------------------------------

    def test_every_link_is_readable_in_both_themes(self) -> None:
        tabs = ("#tab-analysis", "#tab-findings", "#tab-map", "#tab-provenance")
        for label, kwargs, page_background in (
            ("system light", {"color_scheme": "light"}, "rgb(247, 248, 250)"),
            ("system dark", {"color_scheme": "dark"}, "rgb(15, 20, 26)"),
            ("switched to dark with the Theme button", {"color_scheme": "light", "toggle_theme": True}, "rgb(15, 20, 26)"),
            ("switched to light with the Theme button", {"color_scheme": "dark", "toggle_theme": True}, "rgb(247, 248, 250)"),
        ):
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                self.assertEqual(page.evaluate("() => getComputedStyle(document.body).backgroundColor"), page_background)
                seen, failures = unreadable_links(page, tabs)
                # The links of the test project must be among the measured ones: the two delivery credits,
                # which no rule styled, and the basemap credit's link.
                for text in ("OpenMapStack", "Test Analyst (analyst@example.com)", "OpenStreetMap"):
                    self.assertIn(text, seen, f"not measured; the page showed {sorted(seen)}")
                self.assertTrue(seen["OpenStreetMap"]["in_credit"])
                self.assertEqual(failures, [], f"{label}: links below {MINIMUM_CONTRAST}:1")
                self.assertEqual(self.page_errors, [])

    THEMES = (("system light", {"color_scheme": "light"}), ("system dark", {"color_scheme": "dark"}),
              ("switched to dark with the Theme button", {"color_scheme": "light", "toggle_theme": True}),
              ("switched to light with the Theme button", {"color_scheme": "dark", "toggle_theme": True}))

    def test_text_on_accent_fills_and_in_a_map_popup_is_readable_in_both_themes(self) -> None:
        # What the template styles and the test project does not show: a pressed option, the bar of an
        # exploratory view, and a popup on the map with a link in it. Each is put on the page as the
        # template's script and the map library write it.
        add = """() => {
          const chips = document.body.appendChild(document.createElement("div"));
          chips.className = "chips";
          chips.innerHTML = '<button aria-pressed="true">pressed option</button>';
          const bar = document.body.appendChild(document.createElement("div"));
          bar.className = "exploratory-bar";
          bar.textContent = "exploratory view";
          const popup = document.querySelector(".maplibregl-map").appendChild(document.createElement("div"));
          popup.className = "maplibregl-popup maplibregl-popup-anchor-bottom";
          popup.innerHTML = '<div class="maplibregl-popup-tip"></div><div class="maplibregl-popup-content">'
            + 'popup text <a href="#popup">popup link</a></div>';
        }"""
        selector = '.chips button[aria-pressed="true"], .exploratory-bar, .maplibregl-popup-content, .maplibregl-popup-content a'
        for label, kwargs in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                page.evaluate(add)
                measured = page.evaluate(LINK_CONTRAST, selector)
                # The test project's own pressed option is measured with them.
                texts = {item["text"] for item in measured}
                for text in ("pressed option", "exploratory view", "popup text popup link", "popup link"):
                    self.assertIn(text, texts, f"not measured; found {sorted(texts)}")
                for item in measured:
                    self.assertGreaterEqual(
                        item["ratio"], MINIMUM_CONTRAST,
                        f"{label}: {item['text']!r} is {item['colour']} on {item['on']}, {item['ratio']:.2f}:1")

    def test_every_text_element_is_readable_in_both_themes(self) -> None:
        # Issue 252: no kind of text on the page is below the minimum, in any theme state or tab.
        tabs = ("#tab-analysis", "#tab-findings", "#tab-map", "#tab-provenance")
        for label, kwargs in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                kinds, failures = unreadable_text(page, tabs)
                self.assertGreaterEqual(kinds, 10, "the measure found too little text to mean anything")
                self.assertEqual(failures, [], f"{label}: text below {MINIMUM_CONTRAST}:1")

    def test_status_pills_are_readable_in_both_themes(self) -> None:
        # The test project shows no status pill. All three are put on the page, in a card and on the
        # sidebar's own surface, as the template's script writes them.
        add = """() => {
          for (const host of [document.querySelector("#warnings-card"), document.querySelector(".sidebar")]) {
            for (const kind of ["ok", "warn", "err"]) {
              const pill = host.appendChild(document.createElement("span"));
              pill.className = "pill " + kind;
              pill.textContent = "status " + kind;
            }
          }
        }"""
        for label, kwargs in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                page.evaluate(add)
                measured = [item for item in page.evaluate(LINK_CONTRAST, ".pill") if item["text"].startswith("status ")]
                self.assertEqual(len(measured), 6, measured)
                for item in measured:
                    self.assertGreaterEqual(
                        item["ratio"], MINIMUM_CONTRAST,
                        f"{label}: {item['text']!r} is {item['colour']} on {item['on']}, {item['ratio']:.2f}:1")

    def test_a_projects_own_accent_shows_in_both_system_themes(self) -> None:
        # A project sets its colours where the design language says: light values on :root, dark values in
        # the dark block. The page's script sets data-theme at load, so a rule for data-theme must not
        # put the shipped value back.
        shipped = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        self.assertEqual(shipped.count("--oms-accent:#1d63dc;"), 1, "the light accent is declared once")
        self.assertEqual(shipped.count("--oms-accent:#60a5fa;"), 2, "the dark accent is declared for both ways into the dark theme")
        own = shipped.replace("--oms-accent:#1d63dc;", "--oms-accent:#b91c1c;").replace("--oms-accent:#60a5fa;", "--oms-accent:#fca5a5;", 1)
        folder = template_tests.make_workspace()
        template = folder / "own-accent-template.html"
        template.write_text(own, encoding="utf-8")
        self.template = template
        accent = "() => getComputedStyle(document.documentElement).getPropertyValue('--oms-accent').trim()"
        expected = {"system light": "#b91c1c", "system dark": "#fca5a5",
                    # Only the first dark block was changed: the reader's own choice of dark keeps the shipped value.
                    "switched to dark with the Theme button": "#60a5fa",
                    "switched to light with the Theme button": "#b91c1c"}
        for label, kwargs in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_dashboard(viewport={"width": 1200, "height": 800}, **kwargs)
                self.assertEqual(page.evaluate(accent), expected[label])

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
