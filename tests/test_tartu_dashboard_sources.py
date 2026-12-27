"""Layer provenance shown by the Tartu example dashboard."""

import unittest
import json
import re
import tempfile
from pathlib import Path

import yaml

from openmapstack.integrity import declared_input_paths, sha256_file
from tests.browser_routes import EVERY_REMOTE_REQUEST, MAPLIBRE, MapLibraryRoute


DASHBOARD = Path(__file__).resolve().parents[1] / "examples/tartu-development/dashboard.html"

# Appended to the vendored map library: a handle on the page's map for the tests.
TEST_MAP_HANDLE = """
const TestMap = maplibregl.Map;
maplibregl.Map = class extends TestMap {
  constructor(options) {
    super(options); window.testMap = this;
    this.on("style.load", () => { window.testStyleLoads = (window.testStyleLoads || 0) + 1; });
  }
};
"""


# The screen position of a candidate parcel that the map draws, or null.
PARCEL_ON_SCREEN = """() => {
  const map = window.testMap;
  for (const layer of ["tier1-fill", "tier2-fill"]) {
    if (!map.getLayer(layer)) continue;
    for (const feature of map.queryRenderedFeatures({layers: [layer]})) {
      const ring = feature.geometry.type === "Polygon" ? feature.geometry.coordinates[0] : feature.geometry.coordinates[0][0];
      const centre = [0, 1].map((i) => ring.reduce((sum, point) => sum + point[i], 0) / ring.length);
      const pixel = map.project(centre);
      if (map.queryRenderedFeatures([pixel.x, pixel.y], {layers: [layer]}).length) {
        const box = map.getCanvas().getBoundingClientRect();
        return [box.left + pixel.x, box.top + pixel.y];
      }
    }
  }
  return null;
}"""


class ProviderRequests(list):
    """The URLs a page asked the basemap provider for.

    `library` is the route that answered every other remote request: it served the vendored map
    library and refused the rest.
    """

    library: MapLibraryRoute


def route_basemap(page, *, source_id="candidates", layer_id="pois"):
    """Real MapLibre renderer with deterministic, offline provider responses.

    Returns the provider URLs the page asks for. Any other remote request is refused, so a page
    under this route cannot reach the network.
    """
    seen = ProviderRequests()
    seen.library = MapLibraryRoute(script_suffix=TEST_MAP_HANDLE)
    # Registered first: Playwright asks the route registered last first, so the provider routes win.
    page.route(EVERY_REMOTE_REQUEST, seen.library)

    def provider(route):
        url = route.request.url
        seen.append(url)
        if "/styles/" in url or url.endswith("/style.json"):
            dark = url.endswith("/dark.json")
            body = {"version": 8, "sources": {source_id: {
                "type": "vector", "tiles": ["https://custom.example/tiles/{z}/{x}/{y}.mvt" if "custom.example" in url
                                            else "https://tiles.goplex.ee/planet-20261006/{z}/{x}/{y}.mvt"]}},
                "layers": [{"id": "background", "type": "background",
                            "paint": {"background-color": "#222222" if dark else "#eeeeee"}},
                           {"id": "land", "type": "fill", "source": source_id, "source-layer": "land"},
                           {"id": layer_id, "type": "fill", "source": source_id, "source-layer": "land"}]}
        elif url.endswith(".json"):
            body = {"tilejson": "3.0.0", "tiles": ["https://tiles.goplex.ee/planet-20261006/{z}/{x}/{y}.mvt"],
                    "minzoom": 0, "maxzoom": 15}
        else:
            # Serve a real synthetic land polygon through the vector renderer.
            tile = MAPLIBRE.parent.parent / "vector-basemap/land.mvt"
            route.fulfill(body=tile.read_bytes(), content_type="application/x-protobuf",
                          headers={"Access-Control-Allow-Origin": "*"})
            return
        route.fulfill(body=json.dumps(body), content_type="application/json", headers={"Access-Control-Allow-Origin": "*"})

    page.route("https://tiles.goplex.ee/**", provider)
    page.route("https://custom.example/**", provider)
    return seen


class TartuDashboardSourceTests(unittest.TestCase):
    def test_template_is_declared_and_attested_as_a_run_input(self):
        root = DASHBOARD.parent
        project = yaml.safe_load((root / "project.yaml").read_text())
        template = project["presentation"]["dashboard"]["template"]
        self.assertIn(template, declared_input_paths(root, project))
        record = json.loads((root / project["runs"]["latest"]["record"]["path"]).read_text())
        inventory = {entry["path"]: entry["sha256"] for entry in record["inputs"]}
        self.assertEqual(inventory[template], sha256_file(root / template))

    def test_layer_switches_and_basemap_show_their_sources(self):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(headless=True)
            except Error as error:
                self.skipTest(f"Chromium unavailable: {error}")
            with browser:
                page = browser.new_page(viewport={"width": 1440, "height": 960}, offline=True)
                provider = route_basemap(page)
                page.goto(DASHBOARD.as_uri(), wait_until="domcontentloaded")
                provider.library.assert_library_ran(self, page)
                page.locator('[data-tab="map"]').click()
                page.locator('[data-lineage="candidates_tier1"]').wait_for()
                self.assertEqual(page.locator('[data-lineage]').count(), 7)
                self.assertFalse(page.locator('[data-lineage="candidates_tier1"]').evaluate("node => node.open"))
                page.locator('[data-lineage="candidates_tier1"] summary').click()
                self.assertEqual(page.locator('[data-lineage="candidates_tier1"] .stage-name').all_text_contents(),
                                 ["Source", "Snapshots", "Prepared inputs", "Screening", "Final"])
                self.assertIn("data/derived/final-candidates.json",
                              page.locator('[data-lineage="candidates_tier1"]').inner_text())
                self.assertIn("Tartu City Government GIS",
                              page.locator('[data-lineage="candidates_tier1"]').inner_text())
                page.locator('[data-lineage="catchments"] summary').click()
                self.assertIn("data/derived/education_catchment_variants.json",
                              page.locator('[data-lineage="catchments"]').inner_text())
                page.locator('[data-layerrow="infrastructure"]').click()
                self.assertFalse(page.locator('[data-layer="infrastructure"]').is_checked())
                page.locator('[data-lineage="infrastructure"] summary').click()
                self.assertIn("etak:e_501_tee_j",
                              page.locator('[data-lineage="infrastructure"]').inner_text())
                page.locator('[data-acc="basemap"] > summary').click()
                page.locator("#basemapLineage summary").click()
                page.locator('[data-basemap="dark"]').click()
                self.assertIn("styles/5.7.2/dark.json", page.locator("#basemapLineage").inner_text())
                self.assertEqual(page.locator("#basemapLineage .lineage-stage").count(), 1)
                provider.library.assert_refused_only(self)

    def test_basemap_credit_and_links_are_readable_in_both_themes(self):
        # Issue 247. The credit box was translucent: 4.45:1 in the light theme, in the worst case.
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        from tests.test_dashboard_template_browser import (
            CREDIT_CONTRAST, MINIMUM_CONTRAST, unreadable_links, unreadable_text)

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(headless=True)
            except Error as error:
                self.skipTest(f"Chromium unavailable: {error}")
            with browser:
                # The four ways a reader gets a theme: the system's, and the page's own switch from either one.
                for label, scheme, toggle in (("system light", "light", False), ("system dark", "dark", False),
                                              ("switched to dark", "light", True), ("switched to light", "dark", True)):
                    with self.subTest(theme=label):
                        context = browser.new_context(viewport={"width": 1440, "height": 960}, color_scheme=scheme,
                                                      offline=True)
                        page = context.new_page()
                        provider = route_basemap(page)
                        page.goto(DASHBOARD.as_uri(), wait_until="domcontentloaded")
                        provider.library.assert_library_ran(self, page)
                        page.wait_for_function("window.testMap && testMap.isStyleLoaded()")
                        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
                        if toggle:
                            page.click("#themeToggle")
                        channels = page.evaluate(
                            "() => getComputedStyle(document.body).backgroundColor.match(/[\\d.]+/g).slice(0, 3).map(Number)")
                        self.assertEqual(sum(channels) < 384, (scheme == "dark") != toggle,
                                         f"the page must really be in the theme under test; its background is {channels}")
                        credit = page.evaluate(CREDIT_CONTRAST)
                        self.assertIn("Protomaps tiles by goplex.ee", credit["credit"])
                        self.assertGreaterEqual(
                            credit["text_ratio"], MINIMUM_CONTRAST,
                            f"{label}: credit text {credit['text']} on {credit['background']} has contrast "
                            f"{credit['text_ratio']:.2f}:1, below {MINIMUM_CONTRAST}:1")
                        seen, failures = unreadable_links(page, ("#tab-analysis", "#tab-map", "#tab-edit", "#tab-provenance"))
                        for text in ("OpenMapStack", "Licence terms ↗", "Read pipeline findings ↗"):
                            self.assertIn(text, seen, f"not measured; the page showed {sorted(seen)}")
                        self.assertEqual(failures, [], f"{label}: links below {MINIMUM_CONTRAST}:1")
                        # Issue 252: every kind of text, not only links. The faint text was 2.55:1 to 2.99:1 in
                        # the light theme and the primary button 3.12:1.
                        tabs = ("#tab-analysis", "#tab-map", "#tab-edit", "#tab-provenance")
                        kinds, low = unreadable_text(page, tabs)
                        self.assertGreaterEqual(kinds, 50, "the measure found too little text to mean anything")
                        self.assertEqual(low, [], f"{label}: text below {MINIMUM_CONTRAST}:1")
                        # The layer that is switched off by default is among the measured: its row was faded to 1.9:1.
                        page.click("#tab-map")
                        self.assertTrue(page.locator(".layer-row.is-off .txt .t").first.is_visible())
                        # What the map says about a parcel: the tooltip on hover and the popup on a click.
                        # The tier was named in its fill colour, 2.5:1 to 3.3:1 in the light theme.
                        point = page.evaluate(PARCEL_ON_SCREEN)
                        self.assertIsNotNone(point, "no candidate parcel is drawn on the map")
                        page.mouse.move(point[0], point[1])
                        page.wait_for_selector("#tooltip.is-on")
                        self.assertTrue(page.locator("#tooltip .tier-swatch").is_visible())
                        self.assertEqual(unreadable_text(page, (None,))[1], [], f"{label}: tooltip")
                        page.mouse.click(point[0], point[1])
                        page.wait_for_selector(".maplibregl-popup-content .pop-badge")
                        self.assertEqual(unreadable_text(page, (None,))[1], [], f"{label}: popup")
                        # Edit mode, with its draft note and its form fields and their placeholders.
                        page.click("#editModeToggle")
                        self.assertTrue(page.locator(".note.warn", has_text="Draft preview").is_visible())
                        self.assertEqual(unreadable_text(page, tabs)[1], [], f"{label}: Edit mode")
                        # A moved control: the notes and the tag of an exploratory view.
                        page.click("#tab-analysis")
                        page.evaluate("""() => {
                            const control = document.getElementById("ctlArea");
                            control.value = Number(control.min) + (Number(control.max) - Number(control.min)) / 4;
                            control.dispatchEvent(new Event("input", {bubbles: true}));
                            control.dispatchEvent(new Event("change", {bubbles: true}));
                        }""")
                        shown = "(selector) => [...document.querySelectorAll(selector)].filter((e) => e.getClientRects().length).length"
                        self.assertGreater(page.evaluate(shown, ".crit .tag"), 0, "the tag of a changed criterion must be shown")
                        self.assertEqual(unreadable_text(page, tabs)[1], [], f"{label}: a control moved")
                        # After everything the test made the page do: it asked for nothing but the library and its basemap.
                        provider.library.assert_refused_only(self)
                        context.close()

    def test_themes_preserve_overlays_and_credit_and_honor_manifest_choice(self):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(headless=True)
            except Error as error:
                self.skipTest(f"Chromium unavailable: {error}")
            with browser, tempfile.TemporaryDirectory() as directory:
                for custom in (False, True):
                    with self.subTest(custom=custom):
                        html = DASHBOARD.read_text()
                        if custom:
                            match = re.search(r"^const VIEW = (.*);$", html, re.M)
                            view = json.loads(match.group(1))
                            view["basemap"] = {"id": "regional-custom", "kind": "vector-style",
                                               "url": "https://custom.example/style.json",
                                               "attribution": "Regional provider"}
                            html = html[:match.start(1)] + json.dumps(view) + html[match.end(1):]
                        target = Path(directory) / "dashboard.html"
                        target.write_text(html)
                        context = browser.new_context(viewport={"width": 1440, "height": 960}, color_scheme="light",
                                                      offline=True)
                        page = context.new_page()
                        seen = route_basemap(page)
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                        page.goto(target.as_uri(), wait_until="domcontentloaded")
                        # Before any wait for the map: a route that serves nothing must fail here, at once.
                        seen.library.assert_library_ran(self, page)
                        page.locator('[data-tab="map"]').click()
                        page.wait_for_function("window.testMap && testMap.isStyleLoaded() && !!testMap.getLayer('basemap-land') && !!testMap.getLayer('main-roads')")
                        credit = "Regional provider" if custom else "Protomaps tiles by goplex.ee"
                        self.assertIn(credit, page.locator(".maplibregl-ctrl-attrib").inner_text())
                        expected = "https://custom.example/style.json" if custom else "https://tiles.goplex.ee/styles/5.7.2/white.json"
                        self.assertIn(expected, seen)
                        page.locator('[data-layerrow="infrastructure"]').click()
                        page.locator('[data-acc="basemap"] > summary').click()
                        for theme in ("dark", "light"):
                            loads = page.evaluate("testStyleLoads")
                            page.locator(f'[data-basemap="{theme}"]').click()
                            page.wait_for_function("previous => testStyleLoads > previous && testMap.isStyleLoaded() && !!testMap.getLayer('main-roads')", arg=loads)
                            self.assertEqual(page.evaluate("testMap.getLayoutProperty('main-roads', 'visibility')"), "none")
                            self.assertTrue(page.evaluate("!!testMap.getSource('candidates')"))
                            self.assertIn(credit, page.locator(".maplibregl-ctrl-attrib").inner_text())
                        loads = page.evaluate("testStyleLoads")
                        page.locator('[data-basemap="auto"]').click()
                        page.locator("#themeToggle").click()
                        page.wait_for_function("previous => testStyleLoads > previous && testMap.isStyleLoaded() && !!testMap.getLayer('main-roads')", arg=loads)
                        if custom:
                            self.assertFalse(any("tiles.goplex.ee" in url for url in seen))
                        else:
                            self.assertIn("https://tiles.goplex.ee/planet-20261006.json", seen)
                            self.assertTrue(any(url.endswith(".mvt") for url in seen))
                            self.assertIn("https://tiles.goplex.ee/styles/5.7.2/dark.json", seen)
                        # Before the console errors: a refused request is one of them, without its address.
                        seen.library.assert_refused_only(self)
                        self.assertEqual(errors, [])
                        context.close()


if __name__ == "__main__":
    unittest.main()
