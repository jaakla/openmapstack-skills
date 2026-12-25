"""site/build/banner.js in a real browser, on a host page it must not disturb.

The site is served from one origin with the open CORS header GitHub Pages sends; the demo
("host") pages come from another origin. A host page has hostile global CSS and a full-screen
MapLibre map. tests/site_build_page.test.mjs covers the prompt text and the analytics rules.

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
DEMOS = [demo["id"] for demo in json.loads((SITE / "build/prompts.json").read_text(encoding="utf-8"))["demos"]]
REQUIRED = os.environ.get("OPENMAPSTACK_REQUIRE_BROWSER") == "1"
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

IN_SHADOW = """(selector) => {
  const host = document.querySelector('openmapstack-build');
  return host ? host.shadowRoot.querySelector(selector) : null;
}"""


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
            cls.browser = cls.playwright.chromium.launch(args=["--enable-unsafe-swiftshader"])
        except Exception as error:  # pragma: no cover - depends on the environment
            cls.playwright.stop()
            cls.tearDownServers()
            if REQUIRED:
                raise
            raise unittest.SkipTest(f"Chromium is not available: {error}")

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
        return page.evaluate("() => document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open")

    def open_dialog(self, page) -> None:
        self.shadow(page, ".cta").click()
        page.wait_for_function("() => document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open")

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
          const host = document.querySelector('openmapstack-build');
          const nodes = host ? Array.from(host.shadowRoot.querySelectorAll('*')) : [];
          const visible = nodes.filter((node) => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden');
          const dialog = host?.shadowRoot.querySelector('dialog[open]');
          return { page: document.documentElement.scrollWidth,
                   widest: Math.max(0, ...visible.filter((node) => !dialog || dialog.contains(node) || !node.closest('dialog'))
                     .map((node) => node.getBoundingClientRect().right)),
                   dialog: dialog ? dialog.scrollWidth - dialog.clientWidth : 0 };
        }""", width)
        self.assertLessEqual(overflow["page"], width, overflow)
        self.assertLessEqual(overflow["widest"], width, overflow)
        self.assertLessEqual(overflow["dialog"], 0, overflow)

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
        found = page.evaluate("""() => { const root = document.querySelector('openmapstack-build').shadowRoot;
          const nodes = Array.from(root.querySelectorAll('*'));
          return { images: root.querySelectorAll('img, picture, canvas, video, object, embed, iframe, image, use, foreignObject, '
              + '[href]:not(a), [src], [style]').length,
            svgs: root.querySelectorAll('svg').length,
            hidden: root.querySelectorAll('svg[aria-hidden="true"]').length,
            inside: Array.from(new Set(Array.from(root.querySelectorAll('svg *')).map((node) => node.tagName))),
            urls: nodes.filter((node) => /url\\(/.test(getComputedStyle(node).backgroundImage + getComputedStyle(node).content
              + getComputedStyle(node).listStyleImage + getComputedStyle(node).maskImage)).length,
            fonts: Array.from(new Set(nodes.map((node) => getComputedStyle(node).fontFamily))) }; }""")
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
        return page.evaluate("""(selector) => { const node = document.querySelector('openmapstack-build')?.shadowRoot
          .querySelector(selector); return !!node && node.getClientRects().length > 0; }""", selector)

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

    def test_a_strict_content_security_policy_gets_a_styled_banner_or_none(self) -> None:
        policy = """<meta http-equiv="Content-Security-Policy" content="style-src 'self'">"""
        page = self.open_page(self.write_host("csp.html", self.tag("tallinn-transit"), head=policy))
        self.wait_drawn(page)
        card = self.shadow(page, ".card")
        self.assertEqual(card.evaluate("node => getComputedStyle(node).position"), "fixed")
        self.assertEqual(card.evaluate("node => getComputedStyle(node).animationName"), "oms-in")
        self.assert_top_centre(page, 1280)
        self.open_dialog(page)
        self.assertEqual(self.shadow(page, "dialog").evaluate("node => getComputedStyle(node).borderRadius"), "12px")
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
        self.shadow(page, "#oms-prompt").focus()
        page.keyboard.press("End")
        page.keyboard.type(" x")
        page.keyboard.press("Tab")
        self.assertIn("for fly to Riga, like", self.shadow(page, "#oms-prompt").input_value())
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open")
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
        page.wait_for_function("() => !document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open")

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
        # The build page keeps the text form of a prompt whose entry is broken.
        def route(page):
            page.route("**/build/prompts.json", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({**good, "demos": [{**transit, "parameters": [None]}, *good["demos"][1:]]})))
        page = self.open_page(self.site + "build/", setup=route)
        page.wait_for_function("() => document.querySelector('.build-form[data-demo=\"pv-location\"]')?.shadowRoot")
        self.assertIsNone(page.evaluate("document.querySelector('.build-form[data-demo=\"tallinn-transit\"]').shadowRoot"))
        self.assertTrue(page.locator("#prompt-tallinn-transit").is_visible())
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
        page = self.open_page(self.write_host("shot-dialog.html", self.tag("tallinn-transit"), css=CLEAN_CSS), 1100, 800)
        self.wait_drawn(page)
        page.wait_for_function("() => window.hostMap?.loaded() || window.hostMapError")
        self.shadow(page, ".cta").click()
        self.shadow(page, "#oms-place").fill("Tampere")
        self.assertIn("for Tampere, like", self.shadow(page, "#oms-prompt").input_value())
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

    def test_the_dialog_keeps_focus_closes_with_escape_and_labels_every_field(self) -> None:
        page = self.open_page(self.write_host("dialog.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.shadow(page, ".cta").focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open")
        active = "() => document.querySelector('openmapstack-build').shadowRoot.activeElement?.id || document.activeElement.tagName"
        self.assertEqual(page.evaluate(active), "oms-place")
        inside = """() => { const root = document.querySelector('openmapstack-build').shadowRoot;
          return !!root.activeElement && root.querySelector('dialog').contains(root.activeElement); }"""
        for _ in range(25):
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate(inside))
        self.shadow(page, "#oms-place").focus()
        page.keyboard.press("Shift+Tab")
        self.assertTrue(page.evaluate(inside))
        self.assertNotEqual(page.evaluate(active), "oms-place")
        fields = page.evaluate("""() => {
          const root = document.querySelector('openmapstack-build').shadowRoot;
          const dialog = root.querySelector('dialog');
          return { label: root.getElementById(dialog.getAttribute('aria-labelledby'))?.textContent,
            fields: Array.from(dialog.querySelectorAll('input, textarea')).map((field) => ({ id: field.id,
              labels: Array.from(field.labels).map((label) => label.textContent),
              hint: root.getElementById(field.getAttribute('aria-describedby'))?.textContent || null })),
            buttons: Array.from(dialog.querySelectorAll('button')).map((button) => button.textContent.trim() || button.getAttribute('aria-label')) };
        }""")
        self.assertEqual(fields["label"], "Build this for my area")
        self.assertEqual([field["id"] for field in fields["fields"]],
                         ["oms-place", "oms-capacity", "oms-surface", "oms-prices", "oms-prompt"])
        for field in fields["fields"]:
            self.assertEqual(len(field["labels"]), 1, field)
            self.assertTrue(field["hint"], field)
        self.assertTrue(all(fields["buttons"]), fields["buttons"])
        links = page.evaluate("""() => Array.from(document.querySelector('openmapstack-build').shadowRoot
          .querySelectorAll('.foot a')).map((link) => [link.textContent, link.href, link.rel, link.target])""")
        self.assertEqual(links, [
            ["Install it from the OpenMapStack homepage", self.site + "#install", "noopener noreferrer", "_blank"],
            ["All prompts", self.site + "build/", "noopener noreferrer", "_blank"]])
        is_open = "() => document.querySelector('openmapstack-build').shadowRoot.querySelector('dialog').open"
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

    def test_typed_text_stays_text_and_copy_takes_the_prompt_as_shown(self) -> None:
        page = self.open_page(self.write_host("copy.html", self.tag("tallinn-transit")),
                              permissions=["clipboard-read", "clipboard-write"])
        self.wait_drawn(page)
        self.shadow(page, ".cta").click()
        hostile = '<img src=x onerror="window.pwned=1"></textarea><script>window.pwned=2</script>'
        self.shadow(page, "#oms-place").fill(hostile)
        self.shadow(page, "#oms-feed").fill('"><svg onload="window.pwned=3">')
        prompt = self.shadow(page, "#oms-prompt").input_value()
        self.assertIn(f"for {hostile}, like", prompt)
        self.assertIn('(start from this feed: "><svg onload="window.pwned=3">)', prompt)
        page.wait_for_timeout(300)
        self.assertIsNone(page.evaluate("window.pwned"))
        self.assertEqual(page.evaluate("""() => document.querySelector('openmapstack-build').shadowRoot
          .querySelectorAll('img, script, svg:not([aria-hidden]), svg[onload], [onerror]').length"""), 0)
        long_feed = "https://example.org/gtfs.zip?" + "&".join(f"key{index}=value{index}" for index in range(100))
        self.assertGreater(len(long_feed), 1000)
        self.shadow(page, "#oms-feed").fill(long_feed)
        self.assertIn(f"(start from this feed: {long_feed})", self.shadow(page, "#oms-prompt").input_value())
        self.shadow(page, "#oms-place").fill("Gent, Belgium")
        self.shadow(page, "#oms-feed").fill("")
        self.shadow(page, ".actions .cta").click()
        page.wait_for_function("""() => document.querySelector('openmapstack-build').shadowRoot
          .querySelector('.status').textContent === 'Prompt copied. Paste it into your agent.'""")
        copied = page.evaluate("navigator.clipboard.readText()")
        self.assertEqual(copied, self.shadow(page, "#oms-prompt").input_value())
        self.assertIn("for Gent, Belgium, like", copied)
        # A hand edit is kept: the fields no longer overwrite it until the visitor asks.
        self.shadow(page, "#oms-prompt").fill(copied + "\nAlso add a legend.")
        self.assertFalse(self.shadow(page, ".note").evaluate("node => node.hidden"))
        self.shadow(page, "#oms-place").fill("Ghent")
        self.assertTrue(self.shadow(page, "#oms-prompt").input_value().endswith("Also add a legend."))
        self.shadow(page, ".note button").click()
        regenerated = self.shadow(page, "#oms-prompt").input_value()
        self.assertIn("for Ghent, like", regenerated)
        self.assertNotIn("Also add a legend.", regenerated)
        self.assertFalse([url for url in self.requests if "posthog" in url])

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
        self.assert_no_horizontal_scroll(page, 360)
        box = self.shadow(page, "dialog").bounding_box()
        self.assertGreaterEqual(box["x"], 0)
        self.assertLessEqual(box["x"] + box["width"], 360)
        page.keyboard.press("Escape")
        self.assertFalse(self.visible(page, ".card"))
        self.assertFalse(self.visible(page, ".tab"))

    def test_the_card_and_the_dialog_say_it_is_free_and_name_the_agents_in_text(self) -> None:
        page = self.open_page(self.write_host("copytext.html", self.tag("pv-location")))
        self.wait_drawn(page)
        self.open_dialog(page)
        texts = page.evaluate("""() => { const root = document.querySelector('openmapstack-build').shadowRoot;
          return { terms: root.querySelector('dialog .terms').textContent,
                   agents: Array.from(root.querySelectorAll('dialog .foot')).map((node) => node.textContent) }; }""")
        self.assertEqual(texts["terms"], "Free: it runs in your own agent, with no account, and nothing you type is sent to us.")
        self.assertEqual(self.shadow(page, "#oms-title").inner_text(), "Build this for my area")
        self.assertEqual(self.shadow(page, ".actions .cta").inner_text(), "Copy prompt")
        self.assert_icons_are_ours(page)
        self.assertIn("Works in your own agent: Claude Code, Codex, Antigravity, GitHub Copilot, Cursor.", texts["agents"])
        self.assertTrue(self.visible(page, "dialog .terms"))

    def test_the_page_and_the_dialog_give_the_same_prompt(self) -> None:
        values = {"place": "Lyon", "minutes": "12", "schools": "https://example.org/schools.csv"}
        page = self.open_page(self.site + "build/?demo=tartu-school-walk")
        page.wait_for_function("""() => document.querySelector('.build-form[data-demo="tartu-school-walk"]')?.shadowRoot
          ?.querySelector('#oms-prompt')""")
        self.assertEqual(page.evaluate("""() => Array.from(document.querySelectorAll('.build-prompt'))
          .filter((node) => !node.hidden).map((node) => node.dataset.demo)"""), ["tartu-school-walk"])
        form = page.locator('.build-form[data-demo="tartu-school-walk"]')
        for name, value in values.items():
            form.locator(f"#oms-{name}").fill(value)
        from_page = form.locator("#oms-prompt").input_value()

        banner = self.open_page(self.write_host("same.html", self.tag("tartu-school-walk")))
        self.wait_drawn(banner)
        self.shadow(banner, ".cta").click()
        for name, value in values.items():
            self.shadow(banner, f"#oms-{name}").fill(value)
        self.assertEqual(self.shadow(banner, "#oms-prompt").input_value(), from_page)
        self.assertIn("more than a 12-minute walk", from_page)

    def test_the_page_without_javascript_shows_every_prompt_as_text(self) -> None:
        page = self.open_page(self.site + "build/?demo=pv-location", java_script_enabled=False)
        self.assertEqual(page.locator(".build-prompt:visible").count(), len(DEMOS))
        self.assertEqual(page.locator("textarea.build-field:visible").count(), len(DEMOS))
        self.assertIn("<your town or district>", page.locator("#prompt-pv-location").input_value())


if __name__ == "__main__":
    unittest.main()
