"""site/build/banner.js in a real browser, on a host page it must not disturb.

The site is served from one origin with the open CORS header GitHub Pages sends; the demo
("host") pages come from another origin. A host page has hostile global CSS and a full-screen
MapLibre map. tests/site_build_banner.test.mjs covers the prompt text and the analytics rules.

A banner tag written by ``tag()`` asks for no wait, so that a test of the dialog does not wait
for the card; the tests of the wait set the delays themselves.

Needs Playwright with Chromium. Set OPENMAPSTACK_REQUIRE_BROWSER=1 to turn a skip into a failure.
Set OPENMAPSTACK_BANNER_SCREENSHOTS=<dir> to save the screenshots the documentation uses.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
MAPLIBRE = ROOT / "evals/fixtures/vendor/maplibre-gl-3.6.2"
PROMPTS = {demo["id"]: demo for demo in json.loads((SITE / "build/prompts.json").read_text(encoding="utf-8"))["demos"]}
DEMOS = list(PROMPTS)
# What the renderer gave for these values before the compact dialog; see tests/site_build_banner.test.mjs.
TEXTS = json.loads((ROOT / "tests/fixtures/build_prompt_texts.json").read_text(encoding="utf-8"))["cases"]
CLIPBOARD = ["clipboard-read", "clipboard-write"]


def optional(parameter: dict) -> bool:
    return "empty" in parameter


def expected_text(demo: str, values: dict) -> str:
    """The earlier renderer's text for these values. An emptied part with a default shows the default again."""
    effective = {parameter["name"]: values.get(parameter["name"], "") or parameter.get("default", "")
                 for parameter in PROMPTS[demo]["parameters"]}
    found = [case["text"] for case in TEXTS if case["demo"] == demo and case["values"] == effective]
    if len(found) != 1:
        raise AssertionError(f"no recorded text for {demo} {effective}")
    return found[0]
REQUIRED = os.environ.get("OPENMAPSTACK_REQUIRE_BROWSER") == "1"
# OPENMAPSTACK_BANNER_BROWSER=firefox runs the tests in Firefox. Every test runs in both browsers
# unless it is named here with its reason, so a new test is never left out of Firefox by default.
ENGINE = os.environ.get("OPENMAPSTACK_BANNER_BROWSER", "chromium")
CHROMIUM_ONLY: dict[str, str] = {
    "test_the_card_draws_and_the_host_page_stays_as_it_was":
        "it compares the test map before and after, and the map needs WebGL, which headless Firefox lacks",
    "test_screenshots_of_the_card_the_tab_and_the_dialog_on_a_map":
        "the documentation's screenshots show the test map, which needs WebGL",
}
FIREFOX_PREFS = {"dom.events.asyncClipboard.readText": True, "dom.events.testing.asyncClipboard": True,
                 "dom.events.asyncClipboard.clipboardItem": True}
SCREENSHOTS = os.environ.get("OPENMAPSTACK_BANNER_SCREENSHOTS")

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on the environment
    sync_playwright = None

HOSTILE_CSS = """
html { font-size: 40px !important; }
*, *::before, *::after { margin: 13px !important; padding: 11px !important; box-sizing: content-box !important;
  font: italic 900 29px/3 "Comic Sans MS", fantasy !important; color: #f0f !important; background: #ff0 !important;
  letter-spacing: 5px !important; text-transform: uppercase !important; border: 4px dashed red !important;
  border-radius: 0 !important; opacity: 0.97 !important; visibility: visible !important; }
button, input, textarea, dialog, a, p, label, div, h2, span { display: inline !important; position: static !important;
  width: 20px !important; height: 20px !important; max-width: none !important; float: left !important; }
dialog { display: block !important; }
::backdrop { background: lime !important; }
[hidden] { display: block !important; }
body { overflow: hidden !important; margin: 0 !important; padding: 0 !important; }
#map { position: absolute !important; inset: 0 !important; margin: 0 !important; padding: 0 !important;
  width: auto !important; height: auto !important; border: 0 !important; float: none !important; display: block !important; }
"""

# An ordinary demo page for the documentation screenshots: a full-window map.
CLEAN_CSS = "html, body { margin: 0; height: 100%; } #head { display: none; } #map { position: absolute; inset: 0; }"


def host_page(script: str, css: str = HOSTILE_CSS, head: str = "") -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
{head}<title>Host demo</title>
<link rel="stylesheet" href="maplibre/maplibre-gl.css">
<style>{css}</style>
<script src="maplibre/maplibre-gl.js"></script>
</head><body>
<header id="head"><h1>Host demo</h1></header>
<script>
  // When the banner appeared, for the tests of its wait.
  new MutationObserver(() => {{
    if (window.drawnAt === undefined && document.querySelector('openmapstack-build')) window.drawnAt = performance.now();
  }}).observe(document.documentElement, {{ childList: true }});
</script>
<div id="map"></div>
<script>
  window.hostGlobal = 1;
  try {{
    window.hostMap = new maplibregl.Map({{ container: 'map', center: [24.75, 59.44], zoom: 12, attributionControl: true,
      style: {{ version: 8, sources: {{ demo: {{ type: 'geojson', data: {{ type: 'FeatureCollection', features: [
        {{ type: 'Feature', properties: {{}}, geometry: {{ type: 'LineString', coordinates: [[24.70, 59.43], [24.745, 59.437], [24.80, 59.445]] }} }},
        {{ type: 'Feature', properties: {{}}, geometry: {{ type: 'LineString', coordinates: [[24.74, 59.40], [24.75, 59.44], [24.77, 59.47]] }} }},
        {{ type: 'Feature', properties: {{}}, geometry: {{ type: 'MultiPoint', coordinates: [[24.72, 59.433], [24.745, 59.437], [24.775, 59.441], [24.75, 59.44], [24.76, 59.455]] }} }}] }} }} }},
        layers: [{{ id: 'bg', type: 'background', paint: {{ 'background-color': '#cfe3d4' }} }},
          {{ id: 'lines', type: 'line', source: 'demo', filter: ['==', ['geometry-type'], 'LineString'], paint: {{ 'line-color': '#1f6f78', 'line-width': 4 }} }},
          {{ id: 'stops', type: 'circle', source: 'demo', filter: ['==', ['geometry-type'], 'Point'], paint: {{ 'circle-color': '#ffffff', 'circle-stroke-color': '#1f6f78', 'circle-stroke-width': 3, 'circle-radius': 6 }} }}] }} }});
    window.hostMap.addControl(new maplibregl.NavigationControl(), 'top-right');
  }} catch (error) {{ window.hostMapError = String(error); }}
</script>
{script}
</body></html>"""


class _Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        # GitHub Pages sends this header; the host origin reads prompts.json through it.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args) -> None:
        pass


def _serve(directory: Path) -> tuple[http.server.ThreadingHTTPServer, str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/"


SNAPSHOT = """() => {
  const style = (selector) => { const node = document.querySelector(selector); if (!node) return null;
    const s = getComputedStyle(node);
    return [s.margin, s.padding, s.font, s.color, s.backgroundColor, s.display, s.position, s.overflow, s.width, s.height].join('|'); };
  return {
    globals: Object.getOwnPropertyNames(window).sort(),
    cookie: document.cookie,
    storage: Object.keys(localStorage).sort(),
    sheets: document.styleSheets.length,
    styles: ['html', 'body', '#head', 'h1', '#map', '.maplibregl-canvas', '.maplibregl-ctrl-zoom-in'].map(style),
    rects: ['#head', '#map', '.maplibregl-canvas'].map((selector) => JSON.stringify(document.querySelector(selector)?.getBoundingClientRect())),
    title: document.title,
  };
}"""

# The card and its tab are in <openmapstack-build>, under <html>; the dialog has a host of its own
# in <body>. A selector is looked up in the card's tree first, then in the dialog's.
ROOTS = ("['openmapstack-build', 'openmapstack-build-dialog'].map((name) => document.querySelector(name))"
         ".filter(Boolean).map((host) => host.shadowRoot)")
IN_SHADOW = """(selector) => {
  for (const root of %s) { const node = root.querySelector(selector); if (node) return node; }
  return null;
}""" % ROOTS


@unittest.skipUnless(sync_playwright or REQUIRED, "browser tests need Playwright")
class BannerBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.hosts = Path(cls.temporary.name)
        shutil.copytree(MAPLIBRE, cls.hosts / "maplibre")
        cls.site_server, cls.site = _serve(SITE)
        cls.host_server, cls.host = _serve(cls.hosts)
        cls.playwright = sync_playwright().start()
        try:
            if ENGINE == "firefox":
                cls.browser = cls.playwright.firefox.launch(firefox_user_prefs=FIREFOX_PREFS)
            else:
                cls.browser = cls.playwright.chromium.launch(args=["--enable-unsafe-swiftshader"])
        except Exception as error:  # pragma: no cover - depends on the environment
            cls.playwright.stop()
            cls.tearDownServers()
            if REQUIRED:
                raise
            raise unittest.SkipTest(f"{ENGINE} is not available: {error}")

    @classmethod
    def tearDownServers(cls) -> None:
        for server in (cls.site_server, cls.host_server):
            server.shutdown()
            server.server_close()
        cls.temporary.cleanup()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()
        cls.tearDownServers()

    def setUp(self) -> None:
        if ENGINE != "chromium" and self._testMethodName in CHROMIUM_ONLY:
            self.skipTest("Chromium only: " + CHROMIUM_ONLY[self._testMethodName])
        self.requests: list[str] = []
        self.errors: list[str] = []

    def write_host(self, name: str, script: str = "", css: str = HOSTILE_CSS, head: str = "") -> str:
        (self.hosts / name).write_text(host_page(script, css, head), encoding="utf-8")
        return self.host + name

    def tag(self, demo: str | None, **attributes: str) -> str:
        attributes = {"delay": "0", "fallback_delay": "0", **attributes}
        extra = "".join(f' data-{key.replace("_", "-")}="{value}"' for key, value in attributes.items())
        demo_attribute = "" if demo is None else f' data-demo="{demo}"'
        return f'<script src="{self.site}build/banner.js"{demo_attribute}{extra} defer></script>'

    def open_page(self, url: str, width: int = 1280, height: int = 800, setup=None, **context_options):
        if ENGINE != "chromium":
            context_options.pop("permissions", None)  # Firefox takes its clipboard rules from FIREFOX_PREFS
        context = self.browser.new_context(viewport={"width": width, "height": height}, **context_options)
        self.addCleanup(context.close)
        page = context.new_page()
        page.on("request", lambda request: self.requests.append(request.url))
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        if setup:
            setup(page)
        page.goto(url)
        return page

    def is_open(self, page) -> bool:
        return page.evaluate("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")

    def open_dialog(self, page) -> None:
        self.shadow(page, ".cta").click()
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")

    def wait_drawn(self, page) -> None:
        # Drawn, and its entrance over: a box measured during the slide is not where the card stays.
        page.wait_for_function("""() => { const root = document.querySelector('openmapstack-build')?.shadowRoot;
          return !!root?.querySelector('.cta') && root.querySelector('.card').getAnimations().length === 0; }""")

    def shadow(self, page, selector: str):
        return page.evaluate_handle(IN_SHADOW, selector).as_element()

    def screenshot(self, page, name: str) -> None:
        if SCREENSHOTS:
            Path(SCREENSHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SCREENSHOTS) / name))

    def assert_no_horizontal_scroll(self, page, width: int) -> None:
        overflow = page.evaluate("""(width) => {
          const roots = %s;
          const nodes = roots.flatMap((root) => Array.from(root.querySelectorAll('*')));
          // Firefox keeps boxes for the folded paragraphs of a closed <details>; they are not shown.
          const visible = nodes.filter((node) => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden'
            && node.checkVisibility());
          const dialog = roots.map((root) => root.querySelector('dialog[open]')).find(Boolean);
          return { page: document.documentElement.scrollWidth,
                   widest: Math.max(0, ...visible.filter((node) => !dialog || dialog.contains(node) || !node.closest('dialog'))
                     .map((node) => node.getBoundingClientRect().right)),
                   beyond: visible.filter((node) => node.getBoundingClientRect().right > width)
                     .map((node) => node.tagName.toLowerCase() + '.' + node.className).slice(0, 5),
                   dialog: dialog ? dialog.scrollWidth - dialog.clientWidth : 0 };
        }""" % ROOTS, width)
        self.assertLessEqual(overflow["page"], width, overflow)
        self.assertLessEqual(overflow["widest"], width, overflow)
        self.assertLessEqual(overflow["dialog"], 0, overflow)

    def set_values(self, page, demo: str, values: dict) -> None:
        """Enter values as a visitor does: type in the marked parts, switch an optional part on and fill its input."""
        for parameter in PROMPTS[demo]["parameters"]:
            name, value = parameter["name"], values.get(parameter["name"], "")
            if not optional(parameter):
                self.shadow(page, f"#oms-{name}").fill(value)
                continue
            pill = self.shadow(page, f".pill:nth-of-type({self.pill_index(demo, name)})")
            if (pill.get_attribute("aria-pressed") == "true") != bool(value):
                pill.click()
            if value:
                self.shadow(page, f"#oms-{name}").fill(value)

    @staticmethod
    def pill_index(demo: str, name: str) -> int:
        return [parameter["name"] for parameter in PROMPTS[demo]["parameters"] if optional(parameter)].index(name) + 1

    def copy_prompt(self, page) -> str:
        page.evaluate("navigator.clipboard.writeText('nothing copied yet')")
        self.shadow(page, ".copy").click()
        page.wait_for_function("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelector('.status').textContent === 'Copied'""")
        return page.evaluate("navigator.clipboard.readText()")

    def shown_text(self, page) -> str:
        """The prompt as the dialog shows it: the unfolded paragraphs, then the folded ones."""
        return page.evaluate("""() => Array.from(document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelectorAll('.lead p, .rest p')).map((node) => node.textContent).join('\\n')""")

    def status(self, page) -> str:
        return self.shadow(page, ".status").inner_text()

    def assert_top_centre(self, page, width: int) -> dict:
        """The card is a compact box at the top centre that leaves both ends of a header free."""
        box = self.shadow(page, ".card").bounding_box()
        self.assertAlmostEqual(box["x"] + box["width"] / 2, width / 2, delta=1)
        self.assertEqual(box["y"], 12)
        self.assertLessEqual(box["width"], 440, "about 400 px wide")
        self.assertGreaterEqual(box["width"], 340)
        self.assertLess(box["height"], 90, "two lines: the button with Free, and the agents")
        if width >= 1280:
            self.assertGreaterEqual(box["x"], 420, "the left end of a header stays reachable")
            self.assertLessEqual(box["x"] + box["width"], width - 420, "and the right end")
        return box

    def assert_icons_are_ours(self, page) -> None:
        """Icons are inline SVG paths drawn by the script: no image, no vendor logo, nothing loaded."""
        found = page.evaluate("""() => { const roots = %s;
          const all = (selector) => roots.flatMap((root) => Array.from(root.querySelectorAll(selector)));
          const nodes = all('*');
          return { images: all('img, picture, canvas, video, object, embed, iframe, image, use, foreignObject, '
              + '[href]:not(a), [src], [style]').length,
            svgs: all('svg').length,
            hidden: all('svg[aria-hidden="true"]').length,
            inside: Array.from(new Set(all('svg *').map((node) => node.tagName))),
            urls: nodes.filter((node) => /url\\(/.test(getComputedStyle(node).backgroundImage + getComputedStyle(node).content
              + getComputedStyle(node).listStyleImage + getComputedStyle(node).maskImage)).length,
            fonts: Array.from(new Set(nodes.map((node) => getComputedStyle(node).fontFamily))) }; }""" % ROOTS)
        self.assertEqual(found["images"], 0)
        self.assertGreater(found["svgs"], 0)
        self.assertEqual(found["hidden"], found["svgs"], "every icon is hidden from assistive technology")
        self.assertEqual(found["inside"], ["path"])
        self.assertEqual(found["urls"], 0)
        for family in found["fonts"]:
            self.assertRegex(family, r"^(system-ui|ui-monospace)", "system fonts only")
        # A blob: address is the test map's own worker.
        outside = [url for url in self.requests if not url.startswith((self.site, self.host, "blob:" + self.host))]
        self.assertEqual(outside, [], "nothing loaded from elsewhere: no font, no image")

    def drawn_count(self, page) -> int:
        return page.locator("openmapstack-build").count()

    def visible(self, page, selector: str) -> bool:
        node = self.shadow(page, selector)
        return node is not None and node.evaluate("node => node.getClientRects().length > 0")

    def test_the_card_draws_and_the_host_page_stays_as_it_was(self) -> None:
        page = self.open_page(self.write_host("plain.html"))
        page.wait_for_function("() => window.hostMap?.loaded() || window.hostMapError")
        self.assertIsNone(page.evaluate("window.hostMapError"), "the test map itself works")
        before = page.evaluate(SNAPSHOT)
        # The script listens for use from the moment it runs, which is when it asks for the prompts.
        with page.expect_request("**/build/prompts.json"):
            page.evaluate("""(src) => { const s = document.createElement('script'); s.src = src;
              s.dataset.demo = 'tallinn-transit'; s.dataset.delay = '0'; s.dataset.fallbackDelay = '60'; s.defer = true;
              document.body.append(s); }""", self.site + "build/banner.js")
        # Using the page is what brings the card: the page must be the same after it.
        page.mouse.click(640, 400)
        page.mouse.wheel(0, 200)
        page.keyboard.press("ArrowLeft")
        self.wait_drawn(page)
        page.wait_for_function("() => !window.hostMap.isMoving()")
        before = page.evaluate(SNAPSHOT)
        page.mouse.click(640, 400)
        page.wait_for_timeout(300)
        after = page.evaluate(SNAPSHOT)
        self.assertEqual(after, before)
        self.assertEqual(self.errors, [])
        # The banner sits on <html>, outside the page's body.
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build').parentNode.tagName"), "HTML")
        card = self.shadow(page, ".card")
        self.assertEqual(card.evaluate("node => getComputedStyle(node).position"), "fixed")
        self.assert_top_centre(page, 1280)
        self.assertEqual(self.shadow(page, ".cta").inner_text(), "Prompt for your area")
        self.assertEqual(self.shadow(page, ".free").inner_text(), "Free")
        self.assertEqual(self.shadow(page, ".agents").inner_text(), "Claude Code · Codex · Cursor · + more")
        # Those three texts are all the card says.
        self.assertEqual(self.shadow(page, ".card").inner_text().split(),
                         "Prompt for your area Free Claude Code · Codex · Cursor · + more".split())
        # Its accessible names say more than the short visible text.
        self.assertEqual(self.shadow(page, ".card").evaluate("node => [node.getAttribute('role'), node.getAttribute('aria-label')]"),
                         ["region", "Build this for my area"])
        self.assertEqual(self.shadow(page, ".card .dismiss").get_attribute("aria-label"), "Minimise “Build this for my area”")
        self.assert_icons_are_ours(page)
        pin = self.shadow(page, ".card .pin").bounding_box()
        self.assertEqual((pin["x"], pin["y"], pin["width"]), (self.shadow(page, ".card").bounding_box()["x"], 12, 54))
        self.assertEqual(self.shadow(page, ".card .pin").evaluate("node => getComputedStyle(node).backgroundColor"),
                         "rgb(11, 93, 99)")
        self.assertEqual(self.shadow(page, ".cta svg").evaluate("node => getComputedStyle(node).color"), "rgb(242, 184, 75)")
        self.assertEqual(self.shadow(page, ".cta").evaluate("node => node.querySelectorAll('svg').length"), 2, "sparkle and arrow")
        # Host CSS does not reach inside: the button keeps its own type and colours.
        cta = self.shadow(page, ".cta").evaluate(
            "node => [getComputedStyle(node).fontStyle, getComputedStyle(node).textTransform, getComputedStyle(node).color]")
        self.assertEqual(cta, ["normal", "none", "rgb(255, 255, 255)"])
        self.assertEqual(page.evaluate("document.cookie"), "")
        loaded = sorted({url.rsplit("/", 1)[-1] for url in self.requests if url.startswith(self.site)})
        self.assertEqual(loaded, ["banner.js", "prompts.json"])
        self.assertFalse([url for url in self.requests if "posthog" in url])

    def test_the_prompts_request_sends_the_demo_origin_but_no_referrer_or_cookie(self) -> None:
        sent = []
        page = self.open_page(self.write_host("headers.html", self.tag("tallinn-transit")),
                              setup=lambda page: page.on("request", lambda request: sent.append(request)))
        self.wait_drawn(page)
        headers = {request.url.rsplit("/", 1)[-1]: request.all_headers() for request in sent if request.url.startswith(self.site)}
        prompts = headers["prompts.json"]
        self.assertNotIn("referer", prompts)
        self.assertNotIn("cookie", prompts)
        # A demo on another site than the homepage sends its origin, without a path, as any
        # cross-origin request does.
        self.assertEqual(prompts.get("origin"), self.host.rstrip("/"))

    def test_the_card_stays_at_the_top_centre_when_the_page_moves_its_body(self) -> None:
        # data-position is no longer read: the demos that still send "corner" get the same card.
        css = CLEAN_CSS + " body { margin: 30px; transform: translateX(0); height: 2000px; } html { overflow: auto; }"
        for position in (None, "corner"):
            with self.subTest(position=position):
                attributes = {"position": position} if position else {}
                page = self.open_page(self.write_host(f"transform-{position}.html", self.tag("pv-location", **attributes),
                                                      css=css), 1000, 700)
                self.wait_drawn(page)
                page.mouse.wheel(0, 400)
                page.wait_for_function("() => document.scrollingElement.scrollTop > 0")
                self.assertIsNone(self.shadow(page, ".corner, .bar"))
                self.assert_top_centre(page, 1000)

    def test_data_top_places_the_card_and_the_tab_and_a_bad_value_keeps_the_default(self) -> None:
        # A demo whose header holds its own controls puts the card and the tab below it.
        url = self.write_host("top-96.html", self.tag("tallinn-transit", top="96"))
        page = self.open_page(url)
        self.wait_drawn(page)
        card = self.shadow(page, ".card").bounding_box()
        self.assertEqual(card["y"], 96)
        self.assertAlmostEqual(card["x"] + card["width"] / 2, 640, delta=1, msg="still centred")
        self.shadow(page, ".card .dismiss").click()
        self.assertEqual(self.shadow(page, ".tab").bounding_box()["y"], 96)
        # On the next visit the minimised banner draws its tab at once, at the same place.
        page.goto(url)
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".tab"))
        self.assertEqual(self.shadow(page, ".tab").bounding_box()["y"], 96)
        self.assertEqual(self.errors, [])
        # 0 is a value: the card at the top edge. Not a whole number from 0 to 240: the default
        # places, the card 12 px below the top edge and the tab at it.
        for value, card_y, tab_y in (("0", 0, 0), ("241", 12, 0), ("96px", 12, 0), ("9.5", 12, 0), ("-1", 12, 0)):
            with self.subTest(value=value):
                page = self.open_page(self.write_host(f"top-{value}.html", self.tag("tallinn-transit", top=value)))
                self.wait_drawn(page)
                self.assertEqual(self.shadow(page, ".card").bounding_box()["y"], card_y)
                self.shadow(page, ".card .dismiss").click()
                self.assertEqual(self.shadow(page, ".tab").bounding_box()["y"], tab_y)
                self.assertEqual(self.errors, [])

    def test_a_card_or_tab_that_is_not_at_its_place_is_not_drawn(self) -> None:
        # Page CSS cannot reach the shadow tree, so the page's script changes the banner's style
        # sheet as it is made: fixed, but 1 px off the offset of data-top, or with a top that reads
        # as no number (auto, which display: contents leaves unresolved).
        shift = """CSSStyleSheet.prototype.replaceSync = ((original) => function (css) {
          return original.call(this, css.CHANGE); })(CSSStyleSheet.prototype.replaceSync);"""
        changes = {"1px": "replaceAll('top: 96px;', 'top: 97px;')",
                   "auto": "replace(/top: 96px; display: [a-z-]+;/g, 'top: auto; display: contents;')"}
        # Counts each time the banner's host was put on the page, even if it was removed at once.
        count = """window.hostMounts = 0; new MutationObserver((records) => { for (const record of records) {
          window.hostMounts += [...record.addedNodes].filter((node) => node.localName === 'openmapstack-build').length; } })
          .observe(document, { childList: true, subtree: true });"""
        minimised = "localStorage.setItem('omsBuildMinimised:tallinn-transit', '1');"
        for top, name, script in ((top, name, shift.replace("CHANGE", change) + count + extra) for top, change in changes.items()
                                  for name, extra in (("card", ""), ("tab", minimised))):
            with self.subTest(top=top, shown=name):
                page = self.open_page(self.write_host(f"top-{top}-{name}.html", self.tag("tallinn-transit", top="96")),
                                      setup=lambda page, script=script: page.add_init_script(script))
                page.wait_for_function("() => window.hostMounts > 0")
                self.assertEqual(page.locator("openmapstack-build, openmapstack-build-dialog").count(), 0)
                self.assertEqual(self.errors, [])
        # Unchanged, the same style sheet keeps the banner.
        page = self.open_page(self.write_host("top-kept.html", self.tag("tallinn-transit", top="96")),
                              setup=lambda page: page.add_init_script(count))
        self.wait_drawn(page)
        self.assertEqual(page.evaluate("window.hostMounts"), 1)
        self.assertEqual(self.shadow(page, ".card").bounding_box()["y"], 96)

    def test_a_page_zoom_keeps_the_card_and_the_tab_with_or_without_data_top(self) -> None:
        # Under a CSS zoom on <html> Firefox gives the card's top as 11.9943px, not 12px: the check
        # must allow for that rounding and keep the banner.
        count = """window.hostMounts = 0; new MutationObserver((records) => { for (const record of records) {
          window.hostMounts += [...record.addedNodes].filter((node) => node.localName === 'openmapstack-build').length; } })
          .observe(document, { childList: true, subtree: true });"""
        minimised = "localStorage.setItem('omsBuildMinimised:tallinn-transit', '1');"
        for zoom in ("1.17", "0.67"):
            for top in (None, "96"):
                for shown in ("card", "tab"):
                    with self.subTest(zoom=zoom, top=top, shown=shown):
                        tag = self.tag("tallinn-transit", **({"top": top} if top else {}))
                        script = count + (minimised if shown == "tab" else "")
                        url = self.write_host(f"zoom-{zoom}-{top}-{shown}.html", tag, css=CLEAN_CSS + f" html {{ zoom: {zoom}; }}")
                        page = self.open_page(url, setup=lambda page, script=script: page.add_init_script(script))
                        page.wait_for_function("() => window.hostMounts > 0")
                        self.assertEqual(page.locator("openmapstack-build").count(), 1)
                        self.assertTrue(self.visible(page, f".{shown}"))
                        self.assertEqual(self.errors, [])

    def test_a_strict_content_security_policy_gets_a_styled_banner_or_none(self) -> None:
        policy = """<meta http-equiv="Content-Security-Policy" content="style-src 'self'">"""
        page = self.open_page(self.write_host("csp.html", self.tag("tallinn-transit"), head=policy))
        self.wait_drawn(page)
        card = self.shadow(page, ".card")
        self.assertEqual(card.evaluate("node => getComputedStyle(node).position"), "fixed")
        self.assertEqual(card.evaluate("node => getComputedStyle(node).animationName"), "oms-in")
        self.assert_top_centre(page, 1280)
        self.open_dialog(page)
        self.assertEqual(self.shadow(page, "dialog").evaluate("node => getComputedStyle(node).borderRadius"), "14px")
        self.assertEqual(self.shadow(page, ".cta").evaluate("node => getComputedStyle(node).color"), "rgb(255, 255, 255)")
        # A browser without constructed style sheets falls back to a <style> element, which the
        # policy blocks: the banner then draws nothing at all.
        page = self.open_page(self.write_host("csp-old.html", self.tag("tallinn-transit"), head=policy),
                              setup=lambda page: page.add_init_script(
                                  "delete ShadowRoot.prototype.adoptedStyleSheets; delete Document.prototype.adoptedStyleSheets;"))
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(300)
        self.assertTrue(any(url.endswith("/build/prompts.json") for url in self.requests), "the script ran")
        self.assertEqual(page.locator("openmapstack-build").count(), 0)
        self.assertEqual(self.errors, [])
        # Without such a policy the fallback works.
        page = self.open_page(self.write_host("old.html", self.tag("tallinn-transit")),
                              setup=lambda page: page.add_init_script("delete ShadowRoot.prototype.adoptedStyleSheets;"))
        self.wait_drawn(page)
        self.assertEqual(self.shadow(page, ".card").evaluate("node => getComputedStyle(node).position"), "fixed")

    def test_keys_pressed_in_the_banner_do_not_reach_the_page(self) -> None:
        listen = """<script>
  window.hostKeys = [];
  for (const type of ['keydown', 'keyup', 'keypress']) {
    document.addEventListener(type, (event) => {
      if (!['INPUT', 'TEXTAREA'].includes(event.target.tagName)) window.hostKeys.push(type + ':' + event.key);
    });
  }
</script>"""
        page = self.open_page(self.write_host("keys.html", listen + self.tag("tallinn-transit")))
        self.wait_drawn(page)
        page.keyboard.press("f")
        self.assertEqual(page.evaluate("window.hostKeys"), ["keydown:f", "keypress:f", "keyup:f"], "the page's own listener works")
        page.evaluate("window.hostKeys = []")
        self.open_dialog(page)
        self.shadow(page, "#oms-place").focus()
        page.keyboard.type("fly to Riga")
        page.keyboard.press("Enter")
        self.shadow(page, ".pill").focus()
        page.keyboard.press("Space")
        page.keyboard.type("gtfs x")
        page.keyboard.press("Tab")
        self.assertIn("for fly to Riga, like", self.shown_text(page))
        self.assertIn("(start from this feed: gtfs x)", self.shown_text(page))
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        self.assertEqual(page.evaluate("window.hostKeys"), [])

    def test_a_selection_dragged_onto_the_backdrop_keeps_the_dialog_open(self) -> None:
        page = self.open_page(self.write_host("drag.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.open_dialog(page)
        self.shadow(page, "#oms-place").fill("Tampere and its surroundings")
        field = self.shadow(page, "#oms-place").bounding_box()
        dialog = self.shadow(page, "dialog").bounding_box()
        outside = (dialog["x"] / 2, field["y"] + field["height"] / 2)
        page.mouse.move(field["x"] + field["width"] - 5, field["y"] + field["height"] / 2)
        page.mouse.down()
        page.mouse.move(*outside, steps=8)
        page.mouse.up()
        page.wait_for_timeout(200)
        self.assertTrue(self.is_open(page), "a drag that ends on the backdrop keeps the dialog")
        # Pressed on the backdrop and released inside: still open.
        page.mouse.move(*outside)
        page.mouse.down()
        page.mouse.move(field["x"] + 10, field["y"] + 5, steps=4)
        page.mouse.up()
        page.wait_for_timeout(200)
        self.assertTrue(self.is_open(page))
        page.mouse.click(*outside)
        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")

    def test_a_second_copy_or_a_host_hook_does_not_change_the_banner(self) -> None:
        hook = "<script>window.__omsBuildTest = () => { window.hookCalled = true; };</script>"
        page = self.open_page(self.write_host("twice.html", hook + self.tag("tallinn-transit") + self.tag("tallinn-transit")
                                              + self.tag("pv-location", position="corner")))
        self.wait_drawn(page)
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(300)
        self.assertEqual(page.locator("openmapstack-build").count(), 1)
        self.assertEqual(self.shadow(page, ".cta").inner_text(), "Prompt for your area")
        self.assertIsNotNone(self.shadow(page, ".card"))
        self.assertIsNone(page.evaluate("window.hookCalled"))
        self.assertEqual(self.errors, [])
        # Loaded again after the banner drew: no second banner and no second request.
        before = len([url for url in self.requests if url.endswith("/prompts.json")])
        page.evaluate("""(src) => { const s = document.createElement('script'); s.src = src;
          s.dataset.demo = 'tallinn-transit'; s.dataset.delay = '0'; s.dataset.fallbackDelay = '0';
          document.body.append(s); }""", self.site + "build/banner.js")
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(300)
        self.assertEqual(page.locator("openmapstack-build").count(), 1)
        self.assertEqual(len([url for url in self.requests if url.endswith("/prompts.json")]), before)

    def test_a_malformed_prompts_file_draws_nothing_and_throws_nothing(self) -> None:
        good = json.loads((SITE / "build/prompts.json").read_text(encoding="utf-8"))
        transit = good["demos"][0]
        bodies = {
            "other-schema": json.dumps({**good, "schema": "openmapstack-build-prompts/v0"}),
            "null-parameter": json.dumps({**good, "demos": [{**transit, "parameters": [None]}]}),
            "prompt-not-a-list": json.dumps({**good, "demos": [{**transit, "prompt": "one line"}]}),
            "not-json": "<html>",
        }
        for index, (name, body) in enumerate(bodies.items()):
            with self.subTest(case=name):
                def route(page, body=body):
                    page.route("**/build/prompts.json", lambda route: route.fulfill(
                        status=200, body=body, content_type="application/json", headers={"Access-Control-Allow-Origin": "*"}))
                page = self.open_page(self.write_host(f"malformed-{index}.html", self.tag("tallinn-transit")), setup=route)
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(300)
                self.assertEqual(page.locator("openmapstack-build").count(), 0)
                self.assertEqual(self.errors, [])

    def test_screenshots_of_the_card_the_tab_and_the_dialog_on_a_map(self) -> None:
        page = self.open_page(self.write_host("shot-card.html", self.tag("tallinn-transit"), css=CLEAN_CSS), 1100, 620,
                              reduced_motion="reduce")
        self.wait_drawn(page)
        page.wait_for_function("() => window.hostMap?.loaded() || window.hostMapError")
        self.assertIsNone(page.evaluate("window.hostMapError"))
        self.assert_top_centre(page, 1100)
        self.screenshot(page, "build-banner-card.png")
        self.shadow(page, ".card .dismiss").click()
        box = self.shadow(page, ".tab").bounding_box()
        self.assertEqual(box["y"], 0)
        self.assertLess(box["width"], 220)
        self.assertLess(box["height"], 32)
        self.assertAlmostEqual(box["x"] + box["width"] / 2, 550, delta=1)
        self.screenshot(page, "build-banner-tab.png")
        page = self.open_page(self.write_host("shot-dialog.html", self.tag("tallinn-transit"), css=CLEAN_CSS), 1100, 800,
                              reduced_motion="reduce")
        self.wait_drawn(page)
        page.wait_for_function("() => window.hostMap?.loaded() || window.hostMapError")
        self.shadow(page, ".cta").click()
        self.shadow(page, "#oms-place").fill("Tampere")
        self.shadow(page, ".pill").click()
        self.assertIn("for Tampere, like", self.shown_text(page))
        self.screenshot(page, "build-banner-dialog.png")

    def test_nothing_is_drawn_until_the_visitor_uses_the_page_and_the_delay_has_passed(self) -> None:
        css = CLEAN_CSS + " body { height: 3000px; } html { overflow: auto; } #map { height: 600px; }"
        uses = {
            "click": lambda page: page.mouse.click(640, 700),
            "wheel on the map": lambda page: page.mouse.wheel(0, -300),
            "scroll": lambda page: page.evaluate("document.scrollingElement.scrollTo(0, 500)"),
            "key": lambda page: page.keyboard.press("ArrowDown"),
            "map drag": lambda page: (page.mouse.move(600, 300), page.mouse.down(), page.mouse.move(700, 350, steps=4),
                                      page.mouse.up()),
        }
        for index, (name, use) in enumerate(uses.items()):
            with self.subTest(use=name):
                page = self.open_page(self.write_host(f"interest-{index}.html",
                                                      self.tag("tallinn-transit", delay="0.4", fallback_delay="60"), css=css))
                page.wait_for_function("() => window.hostMap?.loaded() || window.hostMapError")
                page.wait_for_function("() => performance.now() > 1200")
                self.assertTrue(any(url.endswith("/build/prompts.json") for url in self.requests), "the script ran")
                # Time alone, well past the delay, draws nothing.
                self.assertEqual(self.drawn_count(page), 0)
                page.mouse.move(640, 300)
                page.wait_for_timeout(200)
                self.assertEqual(self.drawn_count(page), 0, "moving the pointer is not use")
                use(page)
                self.wait_drawn(page)
                self.assertTrue(self.visible(page, ".card"))
                self.assertFalse(self.visible(page, ".tab"))
                self.assertEqual(self.errors, [])
        # Use alone, before the delay, draws nothing either: the card comes when the delay ends.
        page = self.open_page(self.write_host("interest-early.html",
                                              self.tag("tallinn-transit", delay="1.5", fallback_delay="60"), css=css))
        page.mouse.click(640, 700)
        used_at = page.evaluate("performance.now()")
        self.assertEqual(self.drawn_count(page), 0)
        self.assertLess(used_at, 1400, "the click came before the delay")
        self.wait_drawn(page)
        self.assertGreaterEqual(page.evaluate("window.drawnAt"), 1500)
        self.assertLess(page.evaluate("window.drawnAt"), 3000)

    def test_a_visitor_who_only_reads_gets_the_card_after_the_fallback_delay(self) -> None:
        page = self.open_page(self.write_host("fallback.html", self.tag("pv-location", delay="60", fallback_delay="1.2")))
        self.assertEqual(self.drawn_count(page), 0)
        self.wait_drawn(page)
        self.assertGreaterEqual(page.evaluate("window.drawnAt"), 1200)
        self.assertLess(page.evaluate("window.drawnAt"), 3000)
        self.assertTrue(self.visible(page, ".card"))
        # The fallback counts only the time the tab is visible.
        hidden = """<script>
  window.hostVisibility = 'hidden';
  Object.defineProperty(document, 'visibilityState', { get: () => window.hostVisibility });
</script>"""
        page = self.open_page(self.write_host("fallback-hidden.html",
                                              hidden + self.tag("pv-location", delay="60", fallback_delay="0.6")))
        page.wait_for_function("() => performance.now() > 1500")
        self.assertEqual(self.drawn_count(page), 0, "a tab in the background does not count")
        shown_at = page.evaluate("""() => { window.hostVisibility = 'visible';
          document.dispatchEvent(new Event('visibilitychange')); return performance.now(); }""")
        self.assertEqual(self.drawn_count(page), 0)
        self.wait_drawn(page)
        self.assertGreaterEqual(page.evaluate("window.drawnAt"), shown_at + 600)
        # Without the attributes the defaults apply: 6 s with use, 30 s without. Nothing after 2 s.
        page = self.open_page(self.write_host("defaults.html",
                                              '<script src="%sbuild/banner.js" data-demo="pv-location" defer></script>' % self.site))
        page.mouse.click(640, 400)
        page.wait_for_function("() => performance.now() > 2000")
        self.assertEqual(self.drawn_count(page), 0)
        # A delay that is not a number from 0 up is the default, not zero.
        page = self.open_page(self.write_host("bad-delay.html", self.tag("pv-location", delay="-1", fallback_delay="soon")))
        page.mouse.click(640, 400)
        page.wait_for_function("() => performance.now() > 1500")
        self.assertEqual(self.drawn_count(page), 0)

    def test_the_listeners_for_use_are_passive_and_removed_once_the_card_is_there(self) -> None:
        spy = """<script>
  window.hostListeners = { added: [], removed: [], active: 0 };
  for (const [method, list] of [['addEventListener', 'added'], ['removeEventListener', 'removed']]) {
    const original = window[method];
    window[method] = function (type, listener, options) {
      if (this === window && options && options.capture === true && options.passive === true) {
        window.hostListeners[list].push(type);
      }
      return original.apply(this, arguments);
    };
  }
  window.hostDefaults = [];
  for (const type of ['pointerdown', 'wheel', 'keydown']) {
    document.addEventListener(type, (event) => window.hostDefaults.push(type + ':' + event.defaultPrevented));
  }
</script>"""
        page = self.open_page(self.write_host("listeners.html",
                                              spy + self.tag("tallinn-transit", delay="0.3", fallback_delay="60")))
        page.wait_for_function("() => window.hostListeners.added.length >= 5")
        self.assertEqual(sorted(page.evaluate("window.hostListeners.added")),
                         ["keydown", "pointerdown", "scroll", "touchstart", "wheel"])
        self.assertEqual(page.evaluate("window.hostListeners.removed"), [])
        page.mouse.click(640, 400)
        page.keyboard.press("f")
        # The page still gets its own events, and the banner prevented none of them.
        self.assertEqual(page.evaluate("window.hostDefaults"), ["pointerdown:false", "keydown:false"])
        self.wait_drawn(page)
        self.assertEqual(sorted(set(page.evaluate("window.hostListeners.removed"))),
                         ["keydown", "pointerdown", "scroll", "touchstart", "wheel"])
        self.assertFalse([url for url in self.requests if "posthog" in url])
        self.assertEqual(page.evaluate("Object.keys(localStorage)"), [])

    def test_the_card_slides_in_once_and_not_under_reduced_motion(self) -> None:
        animation = "node => [getComputedStyle(node).animationName, getComputedStyle(node).animationDuration]"
        page = self.open_page(self.write_host("motion.html", self.tag("tartu-school-walk")))
        self.wait_drawn(page)
        self.assertEqual(self.shadow(page, ".card").evaluate(animation), ["oms-in", "0.42s"])
        # Restored from the tab, the card does not slide in again.
        self.shadow(page, ".card .dismiss").click()
        self.shadow(page, ".tab").click()
        self.assertTrue(self.visible(page, ".card"))
        self.assertEqual(self.shadow(page, ".card").evaluate(animation)[0], "none")
        page = self.open_page(self.write_host("motion-reduced.html", self.tag("tartu-school-walk")), reduced_motion="reduce")
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".card"))
        self.assertEqual(self.shadow(page, ".card").evaluate(animation)[0], "none")
        self.assertEqual(page.evaluate("""() => document.querySelector('openmapstack-build').shadowRoot
          .querySelector('.card').getAnimations().length"""), 0)

    def test_the_cross_minimises_to_a_tab_that_is_remembered_for_that_demo_only(self) -> None:
        # Long delays: a minimised banner shows its tab at once, without waiting for use.
        url = self.write_host("minimise.html", self.tag("tartu-school-walk", delay="0", fallback_delay="0"))
        slow = self.write_host("minimise-slow.html", self.tag("tartu-school-walk", delay="60", fallback_delay="60"))
        page = self.open_page(url)
        self.wait_drawn(page)
        self.assertEqual(page.evaluate("Object.keys(localStorage)"), [])
        card = self.shadow(page, ".card").bounding_box()
        self.shadow(page, ".card .dismiss").click()
        self.assertFalse(self.visible(page, ".card"))
        self.assertTrue(self.visible(page, ".tab"))
        tab = self.shadow(page, ".tab").bounding_box()
        self.assertEqual(tab["y"], 0)
        self.assertLess(tab["height"], 32)
        self.assertLess(tab["width"] * tab["height"], card["width"] * card["height"] / 5, "the tab gives the screen back")
        self.assertEqual(self.shadow(page, ".tab").inner_text(), "Your area")
        self.assertEqual(self.shadow(page, ".tab").evaluate(
            "node => [node.getAttribute('aria-label'), node.getAttribute('aria-expanded'), getComputedStyle(node).backgroundColor]"),
            ["Your area: show “Build this for my area”", "false", "rgb(11, 93, 99)"])
        self.assertEqual(self.shadow(page, ".tab svg").evaluate("node => getComputedStyle(node).color"), "rgb(242, 184, 75)")
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build').shadowRoot.activeElement.className"), "tab")
        self.assertEqual(page.evaluate("Object.keys(localStorage)"), ["omsBuildMinimised:tartu-school-walk"])
        page.goto(slow)
        self.wait_drawn(page)
        self.assertLess(page.evaluate("window.drawnAt"), 5000, "the tab does not wait for the delays")
        self.assertTrue(self.visible(page, ".tab"))
        self.assertFalse(self.visible(page, ".card"))
        self.assertNotIn("enter", self.shadow(page, ".card").evaluate("node => node.className"))
        self.assertEqual(page.evaluate("""() => document.querySelector('openmapstack-build').shadowRoot
          .querySelector('.tab').getAnimations().length"""), 0)
        # A click on the tab brings the card back, and that is remembered too.
        self.shadow(page, ".tab").click()
        self.assertTrue(self.visible(page, ".card"))
        self.assertFalse(self.visible(page, ".tab"))
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build').shadowRoot.activeElement.className"), "cta")
        self.assertEqual(page.evaluate("Object.keys(localStorage)"), [])
        self.open_dialog(page)
        page.goto(url)
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".card"))
        # Another demo on the same site keeps its own state.
        self.shadow(page, ".card .dismiss").click()
        page.goto(self.write_host("other.html", self.tag("pv-location", position="corner")))
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".card"))
        self.assertEqual(page.evaluate("document.cookie"), "")
        # A visitor who hid the earlier banner for good gets the tab, and can restore the card.
        page.evaluate("() => { localStorage.clear(); localStorage.setItem('omsBuildDismissed:tartu-school-walk', '1'); }")
        page.goto(slow)
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".tab"))
        self.assertFalse(self.visible(page, ".card"))
        self.shadow(page, ".tab").click()
        self.assertTrue(self.visible(page, ".card"))
        self.assertEqual(page.evaluate("Object.keys(localStorage)"), [])

    def test_an_unknown_or_missing_id_draws_nothing_and_echoes_nothing(self) -> None:
        for index, demo in enumerate(['<img src=x onerror=alert(1)>', '__proto__', 'constructor',
                                      'TALLINN-TRANSIT', 'tallinn-transit ', '', None]):
            with self.subTest(demo=demo):
                attribute = None if demo is None else demo.replace('"', "&quot;").replace("<", "&lt;")
                page = self.open_page(self.write_host(f"unknown-{index}.html", self.tag(attribute)))
                page.wait_for_load_state("networkidle")
                self.assertEqual(page.locator("openmapstack-build").count(), 0)
                self.assertEqual(page.evaluate("Object.keys(localStorage)"), [])
                self.assertEqual(page.evaluate("document.querySelectorAll('img').length"), 0)
                self.assertEqual(self.errors, [])

    def test_the_dialog_keeps_focus_closes_with_escape_and_names_every_part(self) -> None:
        page = self.open_page(self.write_host("dialog.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.shadow(page, ".cta").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        active = "() => document.querySelector('openmapstack-build-dialog').shadowRoot.activeElement?.id || document.activeElement.tagName"
        self.assertEqual(page.evaluate(active), "oms-place")
        inside = """() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
          return !!root.activeElement && root.querySelector('dialog').contains(root.activeElement); }"""
        for pill in page.evaluate_handle("""() => Array.from(document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelectorAll('.pill'))""").get_properties().values():
            pill.as_element().click()
        seen = set()
        for _ in range(25):
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate(inside))
            seen.add(page.evaluate(active))
        # Tab reaches every part and input, and comes round again.
        self.assertTrue({"oms-place", "oms-capacity", "oms-surface", "oms-prices"} <= seen, seen)
        self.shadow(page, "#oms-place").focus()
        page.keyboard.press("Shift+Tab")
        self.assertTrue(page.evaluate(inside))
        self.assertNotEqual(page.evaluate(active), "oms-place")
        named = page.evaluate("""() => {
          const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
          const dialog = root.querySelector('dialog');
          const described = (node) => root.getElementById(node.getAttribute('aria-describedby'))?.textContent || null;
          return { label: root.getElementById(dialog.getAttribute('aria-labelledby'))?.textContent,
            parts: Array.from(dialog.querySelectorAll('.chip')).map((node) => ({ id: node.id, role: node.getAttribute('role'),
              name: node.getAttribute('aria-label'), required: node.getAttribute('aria-required'),
              editable: node.isContentEditable, hint: described(node), placeholder: node.dataset.ph,
              said: node.getAttribute('aria-placeholder') })),
            inputs: Array.from(dialog.querySelectorAll('input')).map((node) => ({ id: node.id, name: node.getAttribute('aria-label'),
              hint: described(node) })),
            pills: Array.from(dialog.querySelectorAll('.pill')).map((node) => [
              Array.from(node.childNodes).filter((child) => child.nodeType !== 1 || child.getAttribute('aria-hidden') !== 'true')
                .map((child) => child.textContent).join(''),
              node.getAttribute('aria-pressed'), node.querySelector('[aria-hidden="true"]').textContent]),
            buttons: Array.from(dialog.querySelectorAll('button')).map((button) => button.textContent.trim() || button.getAttribute('aria-label')),
            status: dialog.querySelector('.status').getAttribute('role'),
            editable: Array.from(dialog.querySelectorAll('[contenteditable], textarea:not([readonly])')).map((node) => node.className) };
        }""")
        self.assertEqual(named["label"], "Prompt for your area")
        self.assertEqual([(part["id"], part["role"], part["name"], part["required"], part["editable"]) for part in named["parts"]],
                         [("oms-place", "textbox", "Place", "true", True),
                          ("oms-capacity", "textbox", "Panel capacity, kWp", "true", True)])
        for part in named["parts"]:
            self.assertTrue(part["hint"], part)
            self.assertTrue(part["placeholder"], part)
            self.assertEqual(part["said"], part["placeholder"], "the placeholder is not only drawn by the style sheet")
        self.assertEqual([(field["id"], field["name"]) for field in named["inputs"]],
                         [("oms-surface", "Surface model address"), ("oms-prices", "Electricity price area")])
        for field in named["inputs"]:
            self.assertTrue(field["hint"], field)
        # A switch is named by its label alone; the "+" or "✓" before it is hidden from the name.
        self.assertEqual(named["pills"], [["Surface model address", "true", "✓ "], ["Electricity price area", "true", "✓ "]])
        self.assertTrue(all(named["buttons"]), named["buttons"])
        self.assertEqual(named["status"], "status")
        # Only the marked parts can be edited: there is no free text box.
        self.assertEqual([name.split()[0] for name in named["editable"]], ["chip", "chip"])
        links = page.evaluate("""() => Array.from(document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelectorAll('dialog a')).map((link) => [link.textContent, link.href, link.rel, link.target])""")
        self.assertEqual(links, [["Install it from the OpenMapStack homepage", self.site + "#install", "noopener noreferrer", "_blank"]])
        # Focus is visible on a marked part reached by keyboard.
        # The line that names the skill is in the footer, in view without unfolding.
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build-dialog').shadowRoot.querySelectorAll('details a').length"), 0)
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('.end .foot').textContent"),
                         "Needs the open-map-stack skill. Install it from the OpenMapStack homepage.")
        self.shadow(page, "dialog a").focus()
        page.keyboard.press("Tab")
        label = "document.querySelector('openmapstack-build-dialog').shadowRoot.activeElement.getAttribute('aria-label')"
        self.assertEqual(page.evaluate(label), "Close", "Tab from the last stop comes round to the first")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate(active), "oms-place")
        # Backwards, every stop is reached in turn: no jump to the end from a part, a switch or the fold.
        back = []
        self.shadow(page, "dialog a").focus()
        for _ in range(10):
            page.keyboard.press("Shift+Tab")
            self.assertTrue(page.evaluate(inside))
            back.append(page.evaluate("""() => { const node = document.querySelector('openmapstack-build-dialog').shadowRoot.activeElement;
              return node.id || node.getAttribute('aria-label') || node.className || node.tagName; }"""))
        self.assertEqual(back, ["cta copy", "SUMMARY", "oms-prices", "oms-surface", "pill", "pill", "oms-capacity", "oms-place",
                                "Close", "A"])
        self.shadow(page, "#oms-place").focus()
        self.assertEqual(self.shadow(page, "#oms-place").evaluate(
            "node => [getComputedStyle(node).outlineStyle, getComputedStyle(node).outlineWidth]"), ["solid", "3px"])
        self.assertEqual(self.shadow(page, ".hint").inner_text(),
                         "Place: A town, or a district of a city. The demo covers 2 × 2 km.")
        self.shadow(page, ".cta.copy").focus()
        self.assertEqual(self.shadow(page, ".hint").inner_text(), "Click a marked part to change it.",
                         "the hint of a part goes when the focus leaves it")
        is_open = "() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open"
        focused = "() => document.querySelector('openmapstack-build').shadowRoot.activeElement?.className"

        def settled_focus():
            # The dialog's close event, which moves focus back, fires in a
            # task after `open` drops, so give it a moment before reading.
            for _ in range(20):
                if page.evaluate(focused) == "cta":
                    break
                page.wait_for_timeout(50)
            return page.evaluate(focused)

        page.keyboard.press("Escape")
        page.wait_for_function(f"() => !({is_open})()")
        self.assertEqual(settled_focus(), "cta")
        # Safari does not focus a button on click, so the dialog can open with
        # nothing focused. The browser then has no element to return focus to,
        # and the banner must move it back to the button itself.
        page.evaluate("""() => { const root = document.querySelector('openmapstack-build').shadowRoot;
          root.activeElement?.blur(); root.querySelector('.cta').click(); }""")
        page.wait_for_function(is_open)
        page.keyboard.press("Escape")
        page.wait_for_function(f"() => !({is_open})()")
        self.assertEqual(settled_focus(), "cta")

    def test_copy_gives_the_text_of_the_earlier_renderer_for_every_entry(self) -> None:
        for demo in DEMOS:
            alerts = []
            page = self.open_page(self.write_host(f"copy-{demo}.html", self.tag(demo), css=CLEAN_CSS + " #map { display: none; }"),
                                  permissions=CLIPBOARD,
                                  setup=lambda page: page.on("dialog", lambda dialog: (alerts.append(dialog.message), dialog.dismiss())))
            self.wait_drawn(page)
            self.open_dialog(page)
            cases = [case for case in TEXTS if case["demo"] == demo]
            self.assertGreaterEqual(len(cases), 5)
            for index, case in enumerate(cases):
                with self.subTest(demo=demo, case=index):
                    self.set_values(page, demo, case["values"])
                    # What was typed is text in its part: no element, and nothing ran.
                    self.assertEqual(page.evaluate("""() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
                      return [root.querySelectorAll('.chip *, img, script, svg:not([aria-hidden]), [onerror], [onload]').length,
                        document.querySelectorAll('img, svg').length]; }"""), [0, 0])
                    self.assertEqual(alerts, [])
                    copied = self.copy_prompt(page)
                    self.assertEqual(copied, expected_text(demo, case["values"]))
                    typed = {parameter["name"]: case["values"][parameter["name"]].strip() for parameter in PROMPTS[demo]["parameters"]}
                    filled = all(typed[parameter["name"]] or parameter.get("default")
                                 for parameter in PROMPTS[demo]["parameters"] if not optional(parameter))
                    # A unit typed after a number stays in the part and is dropped from the prompt.
                    plain_numbers = all(typed[parameter["name"]].replace(".", "").isdigit() or not typed[parameter["name"]]
                                        for parameter in PROMPTS[demo]["parameters"] if parameter.get("type") == "number")
                    if filled and plain_numbers:
                        # With every part filled in, what the dialog shows is what it copies.
                        self.assertEqual(self.shown_text(page), copied)
                        self.assertEqual(self.status(page), "Copied")
            # Nothing typed became markup or ran.
            self.assertIsNone(page.evaluate("window.pwned"))
            self.assertEqual(page.evaluate("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
              .querySelectorAll('img, script, svg:not([aria-hidden]), svg[onload], [onerror], .chip *').length"""), 0)
            self.assertFalse([url for url in self.requests if "posthog" in url])
            self.assertEqual(self.errors, [])

    def test_required_parts_are_edited_in_place_and_a_default_comes_back(self) -> None:
        page = self.open_page(self.write_host("parts.html", self.tag("tartu-school-walk")), permissions=CLIPBOARD)
        self.wait_drawn(page)
        self.open_dialog(page)
        state = """(id) => { const node = document.querySelector('openmapstack-build-dialog').shadowRoot.getElementById(id);
          return { text: node.textContent, need: node.classList.contains('need'), editable: node.getAttribute('contenteditable'),
            placeholder: getComputedStyle(node, '::before').content, colour: getComputedStyle(node).color,
            border: getComputedStyle(node).borderBottomStyle }; }"""
        place, minutes = page.evaluate(state, "oms-place"), page.evaluate(state, "oms-minutes")
        # An unfilled part shows its placeholder in the "to fill" style; a default shows as a value.
        self.assertEqual((place["text"], place["need"], place["placeholder"], place["border"]),
                         ("", True, '"your city or area"', "dashed"))
        self.assertEqual((minutes["text"], minutes["need"], minutes["border"]), ("15", False, "solid"))
        self.assertNotEqual(place["colour"], minutes["colour"])
        self.assertEqual(place["editable"], "plaintext-only")
        self.assertEqual(self.status(page), "1 to fill")
        self.assertEqual(self.shadow(page, ".status").evaluate("node => node.classList.contains('todo')"), True)
        self.assertEqual(self.shadow(page, ".hint").inner_text(), "Place: A city or municipality.")
        # The headline is the first paragraph, in larger type than the folded rest.
        sizes = page.evaluate("""() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
          return [root.querySelectorAll('.lead p').length, parseFloat(getComputedStyle(root.querySelector('.lead')).fontSize),
            parseFloat(getComputedStyle(root.querySelector('.rest')).fontSize), root.querySelector('details').open,
            root.querySelector('summary').textContent, root.querySelectorAll('.rest p').length]; }""")
        self.assertEqual(sizes[0], 1)
        self.assertGreater(sizes[1], sizes[2])
        self.assertEqual(sizes[3:], [False, "The rest of the prompt, 3 more paragraphs", 3])
        page.keyboard.type("Lyon")
        self.assertEqual(self.status(page), "Ready")
        self.assertFalse(page.evaluate(state, "oms-place")["need"])
        self.assertIn("parts of Lyon, and", self.shown_text(page))
        # Emptied, the place is "to fill" again; the number returns to its default when left.
        self.shadow(page, "#oms-place").fill("")
        self.assertEqual(self.status(page), "1 to fill")
        self.assertTrue(page.evaluate(state, "oms-place")["need"])
        self.shadow(page, "#oms-place").fill("Lyon")
        self.shadow(page, "#oms-minutes").fill("")
        # Emptied, a part with a default takes the default at once: it shows in the part's place,
        # the prompt uses it, and it is the part's text again when the focus leaves. Nothing moves.
        emptied = page.evaluate(state, "oms-minutes")
        self.assertEqual((emptied["text"], emptied["need"], emptied["placeholder"]), ("", False, '"15"'))
        self.assertEqual(self.status(page), "Ready")
        self.assertIn("more than a 15-minute walk", self.shown_text(page).replace("a -minute", "a 15-minute"))
        box = self.shadow(page, "#oms-minutes").bounding_box()
        self.shadow(page, "#oms-place").focus()
        restored = page.evaluate(state, "oms-minutes")
        self.assertEqual((restored["text"], restored["need"]), ("15", False))
        self.assertEqual(self.shadow(page, "#oms-minutes").bounding_box(), box, "leaving the part does not move the text")
        self.assertEqual(self.status(page), "Ready")
        self.assertIn("more than a 15-minute walk", self.copy_prompt(page))
        self.shadow(page, "#oms-minutes").fill("12 min")
        self.assertIn("more than a 12-minute walk", self.copy_prompt(page))
        # The folded rest follows the values, and opening it changes nothing that is copied.
        before = self.copy_prompt(page)
        self.shadow(page, "summary").click()
        self.assertTrue(self.shadow(page, "details").evaluate("node => node.open"))
        self.assertTrue(self.visible(page, ".rest p"))
        self.assertEqual(self.copy_prompt(page), before)
        self.assertEqual(self.errors, [])

    def test_text_in_a_part_can_be_deleted_replaced_and_is_cut_at_300_characters(self) -> None:
        page = self.open_page(self.write_host("edit.html", self.tag("tartu-school-walk")), permissions=CLIPBOARD)
        self.wait_drawn(page)
        # The card stays under <html>. The dialog's host goes into <body>, where Firefox can edit
        # its parts, when the dialog first opens.
        where = """['openmapstack-build', 'openmapstack-build-dialog']
          .map((name) => document.querySelector(name)?.parentNode.tagName ?? null)"""
        self.assertEqual(page.evaluate(where), ["HTML", None])
        self.open_dialog(page)
        self.assertEqual(page.evaluate(where), ["HTML", "BODY"])
        text = lambda name: self.shadow(page, f"#oms-{name}").evaluate("node => node.textContent")
        minutes = self.shadow(page, "#oms-minutes")
        minutes.click()
        page.keyboard.press("End")
        page.keyboard.type("7")
        self.assertEqual(text("minutes"), "157")
        page.keyboard.press("Backspace")
        self.assertEqual(text("minutes"), "15")
        page.keyboard.press("Home")
        page.keyboard.press("Delete")
        self.assertEqual(text("minutes"), "5")
        page.keyboard.press("Control+A")
        page.keyboard.type("9")
        self.assertEqual(text("minutes"), "9", "typing replaces a selection")
        minutes.dblclick()
        page.keyboard.type("20")
        self.assertEqual(text("minutes"), "20")
        self.shadow(page, "#oms-place").click()
        page.keyboard.type("Riga")
        for _ in range(4):
            page.keyboard.press("Backspace")
        self.assertEqual(text("place"), "")
        self.assertEqual(self.status(page), "1 to fill")
        page.keyboard.type("Tartu")
        self.assertEqual((text("place"), self.status(page)), ("Tartu", "Ready"))
        copied = self.copy_prompt(page)
        self.assertIn("which parts of Tartu, and", copied)
        self.assertIn("more than a 20-minute walk", copied)
        # A part holds at most 300 characters, as the place field did before. A longer paste goes
        # in as far as it fits, also over a selection.
        page.evaluate("navigator.clipboard.writeText('p'.repeat(5000))")
        self.shadow(page, "#oms-place").click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Control+V")
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.getElementById('oms-place').textContent.startsWith('ppp')")
        self.assertEqual(text("place"), "p" * 300)
        # At the limit a typed character is refused: the text and the caret stay as they were.
        page.keyboard.press("End")
        page.keyboard.type("QRS")
        self.assertEqual(text("place"), "p" * 300)
        page.keyboard.press("Control+Home")
        page.keyboard.type("Q")
        self.assertEqual(text("place"), "p" * 300, "a character typed in the middle does not push the last one out")
        page.keyboard.press("Delete")
        self.assertEqual(text("place"), "p" * 299, "the caret did not move: Delete took the first character")
        page.keyboard.type("QR")
        self.assertEqual(text("place"), "Q" + "p" * 299, "one fits, the next is refused")
        page.keyboard.type("S")
        self.assertEqual(text("place"), "Q" + "p" * 299)
        # Typing over a selection at the limit works: the selected text makes room.
        page.keyboard.press("Shift+ArrowRight")
        page.keyboard.type("z")
        self.assertEqual(text("place"), "Qz" + "p" * 298)
        self.shadow(page, "#oms-place").fill("t" * 400)
        self.assertEqual(text("place"), "t" * 300)
        self.assertIn("which parts of " + "t" * 300 + ", and", self.copy_prompt(page))
        # A composition (an input method building a word) is never cut part-way: the text is
        # cut when the composition ends.
        composed = self.shadow(page, "#oms-place").evaluate("""node => {
          node.focus();
          node.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
          node.textContent = 'k'.repeat(299) + 'かんじ';
          node.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, inputType: 'insertCompositionText' }));
          const during = node.textContent.length;
          node.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: 'かんじ' }));
          return [during, node.textContent.length, node.textContent.slice(-2)]; }""")
        self.assertEqual(composed, [302, 300, "kか"])
        page.keyboard.press("Backspace")
        self.assertEqual(text("place"), "k" * 299, "the caret is at the end after that cut")
        self.assertEqual(self.errors, [])

    def test_the_dialog_opens_after_the_page_replaced_its_body(self) -> None:
        # A page that redraws itself can drop the dialog's host, which is in <body>. The card,
        # under <html>, stays; a click on it puts the host back and opens the dialog.
        changes = {
            "children replaced": "document.body.replaceChildren(document.createElement('main'))",
            "innerHTML rewritten": "document.body.innerHTML = '<main><h1>Redrawn</h1></main>'",
            "body element replaced": "document.documentElement.replaceChild(document.createElement('body'), document.body)",
        }
        present = """['openmapstack-build', 'openmapstack-build-dialog'].map((name) => document.querySelector(name)?.parentNode.tagName ?? null)"""
        for index, (name, change) in enumerate(changes.items()):
            for opened_before in (False, True):
                with self.subTest(change=name, opened_before=opened_before):
                    page = self.open_page(self.write_host(f"body-{index}-{opened_before}.html", self.tag("pv-location"), css=CLEAN_CSS),
                                          permissions=CLIPBOARD)
                    self.wait_drawn(page)
                    if opened_before:
                        self.open_dialog(page)
                        self.shadow(page, "#oms-place").fill("Gent, Belgium")
                        page.keyboard.press("Escape")
                        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
                    page.evaluate(change)
                    self.assertEqual(page.evaluate(present), ["HTML", None])
                    self.open_dialog(page)
                    self.assertEqual(page.evaluate(present), ["HTML", "BODY"])
                    self.assertTrue(page.evaluate("document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').matches(':modal')"))
                    box = self.shadow(page, "dialog").bounding_box()
                    self.assertAlmostEqual(box["x"] + box["width"] / 2, 640, delta=1)
                    # What was typed before is still there, and the dialog works.
                    self.assertEqual(self.shadow(page, "#oms-place").evaluate("node => node.textContent"),
                                     "Gent, Belgium" if opened_before else "")
                    self.shadow(page, "#oms-place").fill("Lyon")
                    self.assertIn("2 × 2 km area of Lyon, like", self.copy_prompt(page))
                    self.assertEqual(self.errors, [])
        # The body is cleared while the dialog is open: the dialog is gone with it, nothing is
        # thrown, and the next click on the card opens it again as a modal dialog.
        page = self.open_page(self.write_host("body-open.html", self.tag("pv-location"), css=CLEAN_CSS), permissions=CLIPBOARD)
        self.wait_drawn(page)
        self.open_dialog(page)
        self.shadow(page, "#oms-place").fill("Gent, Belgium")
        page.evaluate("document.body.replaceChildren()")
        self.assertEqual(page.evaluate(present), ["HTML", None])
        self.shadow(page, ".cta").evaluate("node => node.click()")
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').matches(':modal')")
        self.assertEqual(page.evaluate(present), ["HTML", "BODY"])
        self.assertEqual(self.shadow(page, "#oms-place").evaluate("node => node.textContent"), "Gent, Belgium")
        self.assertIn("2 × 2 km area of Gent, Belgium, like", self.copy_prompt(page))
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        self.assertEqual(self.errors, [])

    def test_the_dialog_is_not_moved_by_a_transform_on_the_body(self) -> None:
        # The dialog's host is in <body>. An open modal dialog is in the top layer, so the body's
        # margin, transform and scroll position do not move it, or its backdrop.
        css = CLEAN_CSS + " body { margin: 30px; transform: translate(40px, 25px); height: 2000px; } html { overflow: auto; }"
        page = self.open_page(self.write_host("transform-dialog.html", self.tag("pv-location"), css=css), 1000, 700)
        self.wait_drawn(page)
        page.mouse.wheel(0, 400)
        page.wait_for_function("() => document.scrollingElement.scrollTop > 0")
        self.assert_top_centre(page, 1000)
        self.open_dialog(page)
        box = self.shadow(page, "dialog").bounding_box()
        self.assertAlmostEqual(box["x"] + box["width"] / 2, 500, delta=1)
        self.assertAlmostEqual(box["y"] + box["height"] / 2, 350, delta=1)
        self.assertEqual(box["width"], 600)
        # The backdrop covers the whole window: a press in any corner lands on the dialog element.
        corners = page.evaluate("""() => [[2, 2], [997, 2], [2, 697], [997, 697]].map(([x, y]) => {
          const top = document.elementFromPoint(x, y);
          return top.tagName + ':' + (top.shadowRoot?.elementFromPoint(x, y)?.tagName ?? ''); })""")
        self.assertEqual(corners, ["OPENMAPSTACK-BUILD-DIALOG:DIALOG"] * 4)
        self.shadow(page, "#oms-place").fill("Gent")
        self.assertEqual(self.status(page), "Ready")
        page.mouse.click(5, 5)
        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        self.assert_top_centre(page, 1000)
        self.assertEqual(self.errors, [])

    def test_every_required_part_shows_without_unfolding(self) -> None:
        # tallinn-tram-options has a required part in its second paragraph, so two paragraphs show.
        expected = {"tallinn-transit": (1, ["oms-place"]), "tartu-school-walk": (1, ["oms-place", "oms-minutes"]),
                    "pv-location": (1, ["oms-place", "oms-capacity"]),
                    "tallinn-tram-options": (2, ["oms-place", "oms-distance", "oms-options"]),
                    "toompea-3d": (1, ["oms-place"]), "estonia-embeddings-browser": (1, ["oms-place"]),
                    "urban-network-audit": (1, ["oms-place"])}
        for demo in DEMOS:
            with self.subTest(demo=demo):
                page = self.open_page(self.write_host(f"lead-{demo}.html", self.tag(demo)))
                self.wait_drawn(page)
                self.open_dialog(page)
                found = page.evaluate("""() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
                  const dialog = root.querySelector('dialog').getBoundingClientRect();
                  return { paragraphs: root.querySelectorAll('.lead p').length,
                    parts: Array.from(root.querySelectorAll('.lead .chip')).map((node) => node.id),
                    visible: Array.from(root.querySelectorAll('.chip')).every((node) => { const box = node.getBoundingClientRect();
                      return box.height > 0 && box.top >= dialog.top && box.bottom <= dialog.bottom; }),
                    open: root.querySelector('details').open, folded: root.querySelectorAll('.rest p').length,
                    summary: root.querySelector('summary').textContent }; }""")
                paragraphs, parts = expected[demo]
                self.assertEqual((found["paragraphs"], found["parts"]), (paragraphs, parts))
                required = [f"oms-{p['name']}" for p in PROMPTS[demo]["parameters"] if not optional(p)]
                self.assertEqual(sorted(found["parts"]), sorted(required))
                self.assertTrue(found["visible"])
                self.assertFalse(found["open"])
                folded = len(PROMPTS[demo]["prompt"]) - paragraphs
                self.assertEqual((found["folded"], found["summary"]), (folded, f"The rest of the prompt, {folded} more paragraphs"))

    def test_an_optional_part_is_a_switch_with_one_input(self) -> None:
        page = self.open_page(self.write_host("optional.html", self.tag("pv-location")), permissions=CLIPBOARD)
        self.wait_drawn(page)
        self.open_dialog(page)
        self.shadow(page, "#oms-place").fill("Gent, Belgium")
        self.shadow(page, "#oms-capacity").fill("35.5")
        look = """() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
          return Array.from(root.querySelectorAll('.pill')).map((pill, index) => { const row = root.querySelectorAll('.optrow')[index];
            return [pill.textContent, pill.getAttribute('aria-pressed'), row.getClientRects().length > 0, row.querySelector('input').value,
              row.querySelector('small').textContent]; }); }"""
        self.assertEqual([row[:4] for row in page.evaluate(look)],
                         [["+ Surface model address", "false", False, ""], ["+ Electricity price area", "false", False, ""]])
        self.assertIn("covers the world. Leave out the value of the energy.", self.shown_text(page))
        prices = self.shadow(page, ".pill:nth-of-type(2)")
        prices.click()
        rows = page.evaluate(look)
        self.assertEqual(rows[1][:4], ["✓ Electricity price area", "true", True, ""])
        self.assertTrue(rows[1][4].startswith("Optional. A day-ahead market area"))
        self.assertEqual(rows[0][2], False, "the other part stays off")
        self.assertEqual(page.evaluate("document.querySelector('openmapstack-build-dialog').shadowRoot.activeElement.id"), "oms-prices")
        # Switched on but empty, the prompt is as without it.
        self.assertIn("Leave out the value of the energy.", self.shown_text(page))
        page.keyboard.type("DE-LU")
        self.assertIn("Value the energy with the day-ahead spot prices of the DE-LU price area.", self.shown_text(page))
        self.assertNotIn("Leave out the value", self.shown_text(page))
        self.assertEqual(self.status(page), "Ready", "an optional part is never one to fill")
        with_prices = self.copy_prompt(page)
        self.assertEqual(with_prices, expected_text("pv-location", {"place": "Gent, Belgium", "capacity": "35.5", "surface": "",
                                                                    "prices": "DE-LU"}))
        # Switched off, it is cleared: the prompt and the input are as at the start.
        prices.click()
        self.assertEqual(page.evaluate(look)[1][:4], ["+ Electricity price area", "false", False, ""])
        self.assertEqual(self.copy_prompt(page), expected_text("pv-location", {"place": "Gent, Belgium", "capacity": "35.5",
                                                                               "surface": "", "prices": ""}))
        prices.click()
        self.assertEqual(page.evaluate(look)[1][:4], ["✓ Electricity price area", "true", True, ""])
        self.assertEqual(self.errors, [])

    def test_the_dialog_works_with_the_keyboard_only(self) -> None:
        page = self.open_page(self.write_host("keyboard.html", self.tag("tallinn-tram-options")), permissions=CLIPBOARD)
        self.wait_drawn(page)
        active = "() => { const node = document.querySelector('openmapstack-build-dialog').shadowRoot.activeElement; return node?.id || node?.className; }"
        self.shadow(page, ".cta").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        self.assertEqual(page.evaluate(active), "oms-place")
        page.keyboard.type("Gent, Belgium")
        # An Enter that ends a composition (an input method choosing a word) does not move on.
        self.shadow(page, "#oms-place").evaluate("""node => node.dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }))""")
        self.assertEqual(page.evaluate(active), "oms-place")
        # Safari reports the same Enter with keyCode 229 and without isComposing.
        self.shadow(page, "#oms-place").evaluate("""node => { const event = new KeyboardEvent('keydown',
          { key: 'Enter', bubbles: true, cancelable: true });
          Object.defineProperty(event, 'keyCode', { get: () => 229 }); node.dispatchEvent(event); }""")
        self.assertEqual(page.evaluate(active), "oms-place")
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate(active), "oms-distance")
        # Enter did not break the line, and the part's text is selected by neither key.
        self.assertEqual(self.shadow(page, "#oms-place").evaluate("node => [node.textContent, node.childElementCount]"),
                         ["Gent, Belgium", 0])
        page.keyboard.press("Control+A")
        page.keyboard.type("400")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate(active), "oms-options")
        self.assertEqual(self.shadow(page, ".hint").inner_text(), "Line options: The routes being discussed, or the plan or "
                         "study that draws them. The agent does not invent routes.")
        page.keyboard.type("the three lines of the 2035 mobility plan")
        self.assertEqual(self.status(page), "Ready")
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate(active), "cta copy", "Enter in the last part goes to the copy button")
        page.keyboard.press("Enter")
        page.wait_for_function("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelector('.status').textContent === 'Copied'""")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), expected_text(
            "tallinn-tram-options", {"place": "Gent, Belgium", "options": "the three lines of the 2035 mobility plan", "distance": "400"}))
        # The fold opens and closes with the keyboard.
        self.shadow(page, "summary").focus()
        page.keyboard.press("Enter")
        self.assertTrue(self.shadow(page, "details").evaluate("node => node.open"))
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        # A switch, its input and the copy button, on a demo with an optional part.
        page = self.open_page(self.write_host("keyboard-optional.html", self.tag("tallinn-transit")), permissions=CLIPBOARD)
        self.wait_drawn(page)
        self.shadow(page, ".cta").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog').open")
        page.keyboard.type("Gent, Belgium")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate(active), "pill")
        page.keyboard.press("Space")
        self.assertEqual(page.evaluate(active), "oms-feed")
        page.keyboard.type("https://example.org/gtfs.zip?a=1&b=2")
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate(active), "cta copy")
        page.keyboard.press("Space")
        page.wait_for_function("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelector('.status').textContent === 'Copied'""")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), expected_text(
            "tallinn-transit", {"place": "Gent, Belgium", "feed": "https://example.org/gtfs.zip?a=1&b=2"}))
        self.assertEqual(self.errors, [])

    def test_pasted_rich_text_arrives_as_plain_text_with_or_without_plaintext_only(self) -> None:
        no_plaintext_only = """(() => {
          const own = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'contentEditable');
          Object.defineProperty(HTMLElement.prototype, 'contentEditable', { configurable: true, get() { return own.get.call(this); },
            set(value) { if (value === 'plaintext-only') throw new DOMException('not supported', 'SyntaxError'); own.set.call(this, value); } });
        })();"""
        rich = """async () => { await navigator.clipboard.write([new ClipboardItem({
          'text/html': new Blob(['<p>Old <b onclick="window.pwned=1">Town</b></p><img src=x onerror="window.pwned=2"><p>of <i>Gent</i></p>'], { type: 'text/html' }),
          'text/plain': new Blob(['Old Town\\n\\nof   Gent'], { type: 'text/plain' }) })]); }"""
        for mode, script in (("plaintext-only", None), ("true", no_plaintext_only)):
            with self.subTest(contenteditable=mode):
                page = self.open_page(self.write_host(f"paste-{mode}.html", self.tag("tallinn-transit")), permissions=CLIPBOARD,
                                      setup=(lambda page, script=script: page.add_init_script(script)) if script else None)
                self.wait_drawn(page)
                self.open_dialog(page)
                chip = self.shadow(page, "#oms-place")
                self.assertEqual(chip.get_attribute("contenteditable"), mode)
                self.assertTrue(chip.evaluate("node => node.isContentEditable"))
                chip.focus()
                page.keyboard.type("in the ")
                page.evaluate(rich)
                page.keyboard.press("Control+V")
                page.wait_for_function("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
                  .getElementById('oms-place').textContent.includes('Gent')""")
                self.assertEqual(chip.evaluate("node => [node.textContent, node.childElementCount, node.innerHTML]"),
                                 ["in the Old Town of Gent", 0, "in the Old Town of Gent"])
                # Formatting keys and Enter leave it plain, and typing goes on after the paste.
                page.keyboard.press("Control+A")
                page.keyboard.press("Control+B")
                page.keyboard.press("End")
                page.keyboard.type(", Belgium")
                page.keyboard.press("Shift+Enter")
                self.assertEqual(chip.evaluate("node => [node.textContent, node.childElementCount]"),
                                 ["in the Old Town of Gent, Belgium", 0])
                self.assertEqual(chip.evaluate("node => getComputedStyle(node).fontWeight"), "600", "the part's own weight")
                self.assertIsNone(page.evaluate("window.pwned"))
                self.assertEqual(self.status(page), "Ready")
                copied = self.copy_prompt(page)
                self.assertIn("journey planner for in the Old Town of Gent, Belgium, like", copied)
                self.assertEqual(copied, self.shown_text(page))
                self.assertEqual(self.errors, [])

    def test_without_a_clipboard_the_whole_prompt_is_shown_selected(self) -> None:
        page = self.open_page(self.write_host("noclipboard.html", self.tag("tallinn-transit")),
                              setup=lambda page: page.add_init_script(
                                  "navigator.clipboard.writeText = () => Promise.reject(new Error('denied'));"))
        self.wait_drawn(page)
        self.open_dialog(page)
        self.assertFalse(self.visible(page, ".whole"))
        self.shadow(page, "#oms-place").fill("Gent, Belgium")
        self.shadow(page, ".copy").click()
        page.wait_for_function("""() => document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelector('.status').textContent.startsWith('Clipboard unavailable')""")
        whole = self.shadow(page, ".whole").evaluate(
            "node => [node.value, node.readOnly, node.selectionStart, node.selectionEnd, node.getRootNode().activeElement === node]")
        text = expected_text("tallinn-transit", {"place": "Gent, Belgium", "feed": ""})
        self.assertEqual(whole, [text, True, 0, len(text), True])
        self.assertTrue(self.visible(page, ".whole"))
        # It goes again when a value changes, so it never shows an old text.
        self.shadow(page, "#oms-place").fill("Ghent")
        self.assertFalse(self.visible(page, ".whole"))
        self.assertEqual(self.status(page), "Ready")

    def test_the_dialog_fits_1280_by_800_with_every_optional_part_on(self) -> None:
        for demo in DEMOS:
            with self.subTest(demo=demo):
                page = self.open_page(self.write_host(f"fit-{demo}.html", self.tag(demo)), 1280, 800)
                self.wait_drawn(page)
                self.open_dialog(page)
                for parameter in PROMPTS[demo]["parameters"]:
                    if optional(parameter):
                        self.shadow(page, f".pill:nth-of-type({self.pill_index(demo, parameter['name'])})").click()
                        self.shadow(page, f"#oms-{parameter['name']}").fill("https://example.org/a/long/address/of/a/file.zip")
                    elif not parameter.get("default"):
                        self.shadow(page, f"#oms-{parameter['name']}").fill("the three lines of the 2035 mobility plan")
                size = page.evaluate("""() => { const dialog = document.querySelector('openmapstack-build-dialog').shadowRoot.querySelector('dialog');
                  const box = dialog.getBoundingClientRect();
                  return { top: box.top, bottom: box.bottom, left: box.left, right: box.right, scroll: dialog.scrollHeight - dialog.clientHeight,
                    sideways: dialog.scrollWidth - dialog.clientWidth,
                    bar: dialog.querySelector('.end').getBoundingClientRect().bottom }; }""")
                self.assertLessEqual(size["scroll"], 0, size)
                self.assertLessEqual(size["sideways"], 0, size)
                self.assertGreaterEqual(size["top"], 0, size)
                self.assertLessEqual(size["bottom"], 800, size)
                self.assertLessEqual(size["bar"], size["bottom"] + 0.5, "the copy button is in view")
                self.assertLessEqual(size["right"] - size["left"], 600)
                self.assert_no_horizontal_scroll(page, 1280)
                self.screenshot(page, f"build-dialog-{demo}.png") if demo == "tallinn-tram-options" else None

    def test_nothing_in_the_dialog_moves_under_reduced_motion(self) -> None:
        moving = """() => { const root = document.querySelector('openmapstack-build-dialog').shadowRoot;
          const nodes = Array.from(root.querySelectorAll('dialog, dialog *'));
          return { transitions: nodes.filter((node) => parseFloat(getComputedStyle(node).transitionDuration) > 0).map((node) => node.className),
            animations: root.querySelector('dialog').getAnimations({ subtree: true }).length }; }"""
        page = self.open_page(self.write_host("still.html", self.tag("pv-location")), reduced_motion="reduce")
        self.wait_drawn(page)
        self.open_dialog(page)
        self.shadow(page, ".pill").click()
        self.shadow(page, "#oms-place").fill("Gent")
        self.assertEqual(page.evaluate(moving), {"transitions": [], "animations": 0})
        # Without the preference only the marked parts and the switches fade their background.
        page = self.open_page(self.write_host("moving.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.open_dialog(page)
        found = page.evaluate(moving)
        self.assertEqual(sorted(set(name.split()[0] for name in found["transitions"])), ["chip", "pill"])

    def test_a_phone_gets_no_banner_and_no_request_for_the_prompts(self) -> None:
        stored = "<script>localStorage.setItem('omsBuildMinimised:tallinn-tram-options', '1');</script>"
        cases = ((360, 740, ""), (639, 800, ""), (390, 844, stored))
        for index, (width, height, before) in enumerate(cases):
            with self.subTest(width=width, stored=bool(before)):
                self.requests.clear()
                page = self.open_page(self.write_host(f"phone-{index}.html", before + self.tag("tallinn-tram-options")),
                                      width, height)
                page.mouse.click(width / 2, 300)
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(400)
                self.assertTrue(any(url.endswith("/build/banner.js") for url in self.requests), "the script ran")
                self.assertFalse([url for url in self.requests if url.endswith("/prompts.json")], "nothing fetched")
                self.assertEqual(self.drawn_count(page), 0)
                self.assertEqual(self.errors, [])
        # 640 px is the narrowest screen with a banner: the card and the dialog fit it.
        page = self.open_page(self.write_host("narrow.html", self.tag("tallinn-tram-options")), 640, 800)
        self.wait_drawn(page)
        self.assertTrue(self.visible(page, ".card"))
        self.assert_top_centre(page, 640)
        self.assert_no_horizontal_scroll(page, 640)
        self.open_dialog(page)
        self.assert_no_horizontal_scroll(page, 640)
        # A window made narrower afterwards: the open dialog still fits 360 px, and the card goes.
        page.set_viewport_size({"width": 360, "height": 740})
        # Firefox lays the page out again a moment after the window changes.
        page.wait_for_function("""() => innerWidth === 360 && document.querySelector('openmapstack-build-dialog').shadowRoot
          .querySelector('dialog').getBoundingClientRect().right <= 360""")
        self.assert_no_horizontal_scroll(page, 360)
        box = self.shadow(page, "dialog").bounding_box()
        self.assertGreaterEqual(box["x"], 0)
        self.assertLessEqual(box["x"] + box["width"], 360)
        page.keyboard.press("Escape")
        self.assertFalse(self.visible(page, ".card"))
        self.assertFalse(self.visible(page, ".tab"))

    def test_the_dialog_names_the_agents_in_text_and_does_not_say_free(self) -> None:
        page = self.open_page(self.write_host("copytext.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.assertEqual(self.shadow(page, ".free").inner_text(), "Free", "the card keeps its label")
        self.open_dialog(page)
        for pill in (1, 2):
            self.shadow(page, f".pill:nth-of-type({pill})").click()
        # The line that names the skill: small, in the footer, in view with the rest still folded.
        foot = self.shadow(page, ".end .foot")
        self.assertEqual(foot.inner_text(), "Needs the open-map-stack skill. Install it from the OpenMapStack homepage.")
        self.assertEqual(foot.evaluate("node => getComputedStyle(node).fontSize"), "12px")
        self.assertFalse(self.shadow(page, "details").evaluate("node => node.open"))
        dialog = self.shadow(page, "dialog").bounding_box()
        self.assertLessEqual(foot.bounding_box()["y"] + foot.bounding_box()["height"], dialog["y"] + dialog["height"])
        self.assertLessEqual(dialog["y"] + dialog["height"], 800)
        self.shadow(page, "summary").click()
        said = self.shadow(page, "dialog").inner_text()
        self.assertNotRegex(said, r"(?i)\bfree\b")
        self.assertEqual(self.shadow(page, "#oms-title").inner_text(), "Prompt for your area")
        self.assertEqual(self.shadow(page, ".copy").inner_text(), "Copy prompt")
        self.assertEqual(self.shadow(page, ".meta").inner_text(), "Paste it into Claude Code, Codex, Cursor or another agent.")
        self.assertEqual(self.shadow(page, ".end").evaluate("node => Array.from(node.children).map((child) => child.className)"),
                         ["cta copy", "status todo", "meta", "foot"])
        self.assert_icons_are_ours(page)

    def test_the_usage_events_are_the_same_two_with_the_same_properties(self) -> None:
        # Events are sent only from https://jaakla.github.io, to a browser that is not automated.
        # The test serves the demo and the script at that address itself and plays such a browser.
        origin = "https://jaakla.github.io"
        demo_page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Demo</title></head><body><h1>Demo</h1>'
                     f'<script src="{origin}/openmapstack-skills/build/banner.js" data-demo="pv-location" data-delay="0" '
                     'data-fallback-delay="0" defer></script></body></html>')
        sent = []

        def setup(page):
            def serve(route):
                path = route.request.url.split(origin, 1)[1].split("?", 1)[0]
                if path == "/openmapstack-samples/pv-location/":
                    route.fulfill(status=200, content_type="text/html", body=demo_page)
                elif path.startswith("/openmapstack-skills/build/"):
                    name = path.rsplit("/", 1)[1]
                    route.fulfill(status=200, body=(SITE / "build" / name).read_bytes(),
                                  content_type="application/json" if name.endswith(".json") else "text/javascript",
                                  headers={"Access-Control-Allow-Origin": "*"})
                else:
                    route.fulfill(status=404, body="")

            def capture(route):
                sent.append(route.request.post_data_json)
                route.fulfill(status=200, content_type="application/json", body="{}",
                              headers={"Access-Control-Allow-Origin": "*"})

            page.route(origin + "/**", serve)
            page.route("https://eu.i.posthog.com/**", capture)
            page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => false });")

        page = self.open_page(origin + "/openmapstack-samples/pv-location/?utm=SECRET#SECRET", setup=setup, permissions=CLIPBOARD,
                              user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                         "Chrome/145.0.0.0 Safari/537.36")
        self.wait_drawn(page)
        self.assertEqual(sent, [], "nothing is sent before the visitor opens the dialog")
        self.open_dialog(page)
        page.wait_for_timeout(200)
        self.assertEqual([event["event"] for event in sent], ["build_dialog_opened"])
        self.shadow(page, "#oms-place").fill("SECRET town")
        self.shadow(page, ".pill").click()
        self.shadow(page, "#oms-surface").fill("https://example.org/SECRET.tif")
        self.shadow(page, "summary").click()
        page.wait_for_timeout(200)
        self.assertEqual(len(sent), 1, "typing, switching and unfolding send nothing")
        self.assertIn("SECRET town", self.copy_prompt(page))
        page.wait_for_function("() => true")
        for _ in range(20):
            if len(sent) == 2:
                break
            page.wait_for_timeout(50)
        self.assertEqual([event["event"] for event in sent], ["build_dialog_opened", "build_prompt_copied"])
        for event in sent:
            self.assertEqual(sorted(event), ["api_key", "distinct_id", "event", "properties"])
            self.assertEqual(event["properties"], {"demo": "pv-location", "site": "build-banner", "$lib": "openmapstack-build-banner",
                                                   "$process_person_profile": False, "$geoip_disable": True})
            self.assertNotIn("SECRET", json.dumps(event))
        self.assertEqual(sent[0]["distinct_id"], sent[1]["distinct_id"])
        self.assertEqual(page.evaluate("document.cookie"), "")
        # A second copy is a second event; nothing else in the dialog sends one.
        self.copy_prompt(page)
        page.wait_for_timeout(300)
        self.assertEqual([event["event"] for event in sent], ["build_dialog_opened", "build_prompt_copied", "build_prompt_copied"])
        self.assertEqual(self.errors, [])

    def test_every_chromium_only_test_exists(self) -> None:
        # A name left in the list after its test was renamed would hide nothing, but would mislead.
        for name, reason in CHROMIUM_ONLY.items():
            self.assertTrue(callable(getattr(self, name, None)), name)
            self.assertGreater(len(reason), 10, name)

    def test_the_old_prompt_page_address_leads_to_the_homepage(self) -> None:
        # Published links to the old page, with or without a demo in the query, must not end in a 404.
        for address in ("build/", "build/" + "?demo=pv-location", "build/index.html"):
            with self.subTest(address=address):
                self.requests.clear()
                page = self.open_page(self.site + address)
                page.wait_for_url(self.site)
                self.assertIn("OpenMapStack", page.title())
                self.assertFalse([url for url in self.requests if url.endswith(("/banner.js", "/prompts.json"))])
        markup = (SITE / "build/index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script", markup)
        self.assertIn('<a href="../">', markup, "a link for a browser that does not follow the refresh")


if __name__ == "__main__":
    unittest.main()
