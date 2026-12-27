"""The NYC dashboard is a view over reproducible, aggregate-only evidence."""

import copy
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack.checks.spatial import connect_spatial
from openmapstack.integrity import declared_input_paths
from tests.browser_routes import EVERY_REMOTE_REQUEST, MapLibraryRoute
from tests.test_tartu_dashboard_sources import route_basemap


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/nyc-private-mobility"


def pipeline_module():
    specification = importlib.util.spec_from_file_location("nyc_dashboard_pipeline", EXAMPLE / "pipeline.py")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


class NycDashboardTests(unittest.TestCase):
    def setUp(self):
        self.pipeline = pipeline_module()
        self.manifest = yaml.safe_load((EXAMPLE / "project.yaml").read_text())

    def test_template_is_a_reproducible_input(self):
        self.assertIn("dashboard-template.html", declared_input_paths(EXAMPLE, self.manifest))

    def test_generated_dashboard_contains_complete_derived_evidence_only(self):
        rendered = (EXAMPLE / "dashboard.html").read_text()
        match = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', rendered, re.S)
        self.assertIsNotNone(match)
        payload = json.loads(match.group(1))
        zones = json.loads((EXAMPLE / "data/derived/zone-metrics.geojson").read_text())
        self.assertEqual(payload["zones"], zones)
        self.assertEqual(payload["fleet_points"], json.loads((EXAMPLE / "data/derived/fleet-positions.geojson").read_text()))
        self.assertEqual(len(payload["fleet_points"]["features"]), payload["fleet"]["mapped_vehicles"])
        self.assertEqual(sum("2016 TLC pickup" in feature["properties"]["location_basis"]
                             for feature in payload["fleet_points"]["features"]), 281)
        self.assertEqual(payload["run_id"], self.manifest["runs"]["latest"]["id"])
        self.assertEqual(payload["basemap"], self.manifest["presentation"]["map"]["basemap"])
        self.assertEqual(len(payload["sources"]), len(self.manifest["sources"]))
        self.assertIn("Seeded demo data.", rendered)
        self.assertIn("not NYC taxi zones", rendered)
        self.assertIn('role="tablist"', rendered)
        self.assertNotIn("__DATA__", rendered)
        for feature in payload["zones"]["features"]:
            properties = feature["properties"]
            self.assertTrue({"borough", "demand_score", "coverage_gap_score", "market_score",
                             "saturation_score", "active_days", "transit_pois"}.issubset(properties))
            self.assertFalse({"vehicle_id", "position_id", "contact_email", "rider_reference"} & properties.keys())
            self.assertEqual(properties["eligible"], properties["final_score"] is not None)

    def test_embedded_data_cannot_break_out_of_the_json_script(self):
        manifest = copy.deepcopy(self.manifest)
        manifest["project"]["title"] = '<script>alert("title")</script>'
        payload = {"text": '</script><script>alert("data")</script>&'}
        from openmapstack.credits import credit_payload
        payload["credits"] = credit_payload(manifest)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "dashboard-template.html").write_text((EXAMPLE / "dashboard-template.html").read_text())
            with patch.object(self.pipeline, "ROOT", root), patch.object(self.pipeline, "dashboard_payload", return_value=payload):
                self.pipeline.write_dashboard(manifest, [], "passed", "test", {})
            rendered = (root / "dashboard.html").read_text()
            self.assertNotIn('<script>alert(', rendered)
            match = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', rendered, re.S)
            self.assertEqual(json.loads(match.group(1)), payload)


# The screen position of a feature of this map layer that a click reaches first, or null.
FEATURE_ON_SCREEN = """(layer) => {
  const map = window.testMap;
  const box = map.getCanvas().getBoundingClientRect();
  for (const feature of map.queryRenderedFeatures({layers: [layer]})) {
    const pixel = map.project(feature.geometry.coordinates);
    const x = box.left + pixel.x, y = box.top + pixel.y;
    const top = document.elementFromPoint(x, y);
    const hits = map.queryRenderedFeatures([pixel.x, pixel.y], {layers: ["hubs", "fleet", "zone-fill", "zone-context"]});
    if (top === map.getCanvas() && hits.length && hits[0].layer.id === layer) return [x, y];
  }
  return null;
}"""


def assert_library_ran(test, page, seen) -> None:
    """The route of `seen` served the vendored map library and it is the one that ran.

    The page adds its library script itself. Wait for the library alone, briefly, so that a route
    that serves nothing fails here and not as a timeout of the wait for the map.
    """
    from playwright.sync_api import Error

    try:
        page.wait_for_function("typeof maplibregl !== 'undefined'", timeout=10000)
    except Error:  # a timeout; the assertion below says why
        pass
    seen.library.assert_library_ran(test, page)


class DashboardBrowserTests(unittest.TestCase):
    def test_vector_basemap_credit_and_toggles_preserve_analysis_and_manifest_choice(self):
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
                        rendered = (EXAMPLE / "dashboard.html").read_text()
                        if custom:
                            match = re.search(r'(<script type="application/json" id="dashboard-data">)(.*?)(</script>)', rendered, re.S)
                            payload = json.loads(match.group(2))
                            payload["basemap"] = {"id": "regional-custom", "kind": "vector-style",
                                                 "url": "https://custom.example/style.json", "attribution": "Regional provider"}
                            rendered = rendered[:match.start(2)] + json.dumps(payload) + rendered[match.end(2):]
                        target = Path(directory) / "dashboard.html"
                        target.write_text(rendered)
                        context = browser.new_context(viewport={"width": 1440, "height": 960}, offline=True)
                        page = context.new_page()
                        seen = route_basemap(page, source_id="zones", layer_id="hubs")
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                        page.goto(target.as_uri(), wait_until="domcontentloaded")
                        assert_library_ran(self, page, seen)
                        page.wait_for_function("window.testMap && testMap.isStyleLoaded() && !!testMap.getLayer('basemap-land') && !!testMap.getLayer('zone-fill')")
                        credit = "Regional provider" if custom else "Protomaps tiles by goplex.ee"
                        self.assertIn(credit, page.locator(".maplibregl-ctrl-attrib").inner_text())
                        selected = page.locator(".zone-row").nth(1).get_attribute("data-zone")
                        page.locator(".zone-row").nth(1).click()
                        page.locator("#search").fill(selected)
                        page.locator("#tab-map").click()
                        page.locator("#layer-fleet").uncheck()
                        for visible in (False, True):
                            loads = page.evaluate("testStyleLoads")
                            page.locator("#layer-basemap").set_checked(visible)
                            page.wait_for_function("previous => testStyleLoads > previous && testMap.isStyleLoaded() && !!testMap.getLayer('zone-fill')", arg=loads)
                            self.assertEqual(page.evaluate("!!testMap.getLayer('basemap-land')"), visible)
                            self.assertEqual(page.evaluate("testMap.getSource('zones').type"), "geojson")
                            self.assertEqual(page.evaluate("testMap.getLayoutProperty('fleet', 'visibility')"), "none")
                            self.assertIn(f"Zone {selected}", page.locator("#inspector").inner_text())
                            self.assertIn(credit, page.locator(".maplibregl-ctrl-attrib").inner_text())
                        page.locator("#tab-analysis").click()
                        self.assertEqual(page.locator(".zone-row").count(), 1)
                        self.assertEqual(page.locator("#search").input_value(), selected)
                        if custom:
                            self.assertIn("https://custom.example/style.json", seen)
                            self.assertFalse(any("tiles.goplex.ee" in url for url in seen))
                        else:
                            self.assertIn("https://tiles.goplex.ee/styles/5.7.2/white.json", seen)
                            self.assertIn("https://tiles.goplex.ee/planet-20261006.json", seen)
                        self.assertTrue(any(url.endswith(".mvt") for url in seen))
                        # Before the console errors: a refused request is one of them, without its address.
                        seen.library.assert_refused_only(self)
                        self.assertEqual(errors, [])
                        context.close()

    def test_every_text_element_is_readable_in_both_themes(self):
        # Issue 250. Before it, in the light theme: the basemap credit 3.64:1; the rank and the summary
        # line of a pressed zone row 4.15:1; under the pointer, the selected tab 4.39:1, another tab and
        # the inspector's close button 4.15:1, and the button of the exploratory note 4.02:1; the muted
        # text of the map key and the map footer 4.33:1 over a dark map. In the dark theme: the
        # placeholder of the search field 3.49:1, in the browser's own grey. The page has no theme
        # switch; the system's theme is the only way to either one.
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        from tests.test_dashboard_template_browser import CREDIT_CONTRAST, MINIMUM_CONTRAST, unreadable_text

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(headless=True)
            except Error as error:
                self.skipTest(f"Chromium unavailable: {error}")
            with browser:
                for scheme in ("light", "dark"):
                    with self.subTest(theme=scheme):
                        context = browser.new_context(viewport={"width": 1440, "height": 960}, color_scheme=scheme,
                                                      offline=True)
                        page = context.new_page()
                        seen = route_basemap(page, source_id="zones", layer_id="hubs")
                        page.goto((EXAMPLE / "dashboard.html").as_uri(), wait_until="domcontentloaded")
                        assert_library_ran(self, page, seen)
                        page.wait_for_function(
                            "window.testMap && testMap.isStyleLoaded() && !!testMap.getLayer('hubs') && !!testMap.getLayer('fleet')")
                        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
                        channels = page.evaluate(
                            "() => getComputedStyle(document.documentElement).backgroundColor.match(/[\\d.]+/g).slice(0, 3).map(Number)")
                        self.assertEqual(sum(channels) < 384, scheme == "dark",
                                         f"the page must really be in the theme under test; its background is {channels}")

                        def readable(state: str) -> None:
                            """Nothing the page shows now is below the minimum contrast."""
                            self.assertEqual(unreadable_text(page, (None,))[1], [],
                                             f"{scheme}, {state}: text below {MINIMUM_CONTRAST}:1")

                        credit = page.evaluate(CREDIT_CONTRAST)
                        self.assertIn("Protomaps tiles by goplex.ee", credit["credit"])
                        self.assertGreaterEqual(
                            credit["text_ratio"], MINIMUM_CONTRAST,
                            f"{scheme}: credit text {credit['text']} on {credit['background']} has contrast "
                            f"{credit['text_ratio']:.2f}:1, below {MINIMUM_CONTRAST}:1")
                        # Every tab. The pointer stays on the tab it clicked, so each is also measured under it.
                        kinds, low = unreadable_text(page, ("#tab-analysis", "#tab-map", "#tab-data"))
                        self.assertGreaterEqual(kinds, 40, "the measure found too little text to mean anything")
                        self.assertEqual(low, [], f"{scheme}: text below {MINIMUM_CONTRAST}:1")
                        # What the map says on a click, before a selection moves the map: a hub and a fleet point.
                        for layer, words in (("hubs", "Capacity:"), ("fleet", "Demo timestamp:")):
                            point = page.evaluate(FEATURE_ON_SCREEN, layer)
                            self.assertIsNotNone(point, f"no feature of the layer {layer} is drawn where a click reaches it")
                            page.mouse.click(point[0], point[1])
                            page.wait_for_selector(".maplibregl-popup-content")
                            self.assertIn(words, page.locator(".maplibregl-popup-content").inner_text())
                            readable(f"the popup of the layer {layer}")
                            page.hover(".maplibregl-popup-close-button")
                            readable(f"the pointer on the close button of the popup of the layer {layer}")
                            page.locator(".maplibregl-popup-close-button").click()
                        # A selected zone: its pressed row, with the pointer on it, and the inspector.
                        page.click("#tab-analysis")
                        page.locator(".zone-row").first.click()
                        self.assertTrue(page.locator("#inspector").is_visible())
                        readable("a zone selected, the pointer on its row")
                        page.locator(".zone-row").nth(1).hover()
                        readable("the pointer on another row")
                        page.hover("#inspector .close")
                        readable("the pointer on the inspector's close button")
                        # Every studied zone, one of them not eligible: the reasons, and the note of an exploratory view.
                        page.select_option("#scope", "all")
                        page.locator(".zone-row").last.click()
                        self.assertTrue(page.locator("#inspector .reasons").is_visible(), "the last zone must be an ineligible one")
                        self.assertTrue(page.locator("#exploratory").is_visible())
                        readable("all zones, an ineligible zone selected")
                        page.hover("#reset-filters")
                        readable("the pointer on the button of the exploratory note")
                        page.fill("#search", "no such zone")
                        self.assertTrue(page.locator("#rank-list .empty").is_visible())
                        readable("a search without a match")
                        page.hover("#clear-filters")
                        readable("the pointer on the button of the empty list")
                        page.click("#reset-filters")
                        # The pointer on each button of the header, the map toolbar and the list, and on the
                        # other tabs; then the notice of the first one.
                        for button in ("#share", "#reset", "#fit", "#fit-visible", "#export", "#tab-map", "#tab-data"):
                            page.hover(button)
                            readable(f"the pointer on {button}")
                        page.click("#share")
                        page.wait_for_function("document.getElementById('notice').textContent.length > 0")
                        self.assertTrue(page.locator("#notice").is_visible())
                        readable("the notice after Copy view link")
                        # The folded parts of the other two tabs, open. Chromium gives folded text its boxes,
                        # so the sweep of the tabs above has measured it already; this holds it for a browser
                        # that does not.
                        for tab, panel in (("#tab-map", "#panel-map"), ("#tab-data", "#panel-data")):
                            page.click(tab)
                            summaries = page.locator(f"{panel} summary").all()
                            self.assertGreater(len(summaries), 0)
                            for summary in summaries:
                                summary.click()
                            readable(f"{tab} with every folded part open")
                        # A check that failed and one with a warning. The committed run has neither; the
                        # page writes a check's status as the class and the text of its label.
                        labels = page.locator("#checks .check span")
                        self.assertGreaterEqual(labels.count(), 2)
                        self.assertEqual(set(labels.all_inner_texts()), {"PASSED"})
                        page.evaluate("""() => {
                            const labels = document.querySelectorAll("#checks .check span");
                            labels[0].className = labels[0].textContent = "failed";
                            labels[1].className = labels[1].textContent = "warning";
                        }""")
                        readable("a failed check and a check with a warning")
                        # After everything the test made the page do: it asked for nothing but the library and its basemap.
                        seen.library.assert_refused_only(self)
                        context.close()

    def test_offline_controls_selection_and_responsive_layout(self):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        runtime = sync_playwright().start()
        self.addCleanup(runtime.stop)
        try:
            browser = runtime.chromium.launch(headless=True)
        except Error as error:
            self.skipTest(f"Chromium unavailable: {error}")
        self.addCleanup(browser.close)
        # Offline: every remote request is refused, the map library too, so this is the page as it
        # is when the CDN cannot be reached. It must say so and keep working without the map.
        page = browser.new_page(viewport={"width": 1440, "height": 960}, offline=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        remote = MapLibraryRoute(available=False)
        page.route(EVERY_REMOTE_REQUEST, remote)
        page.goto((EXAMPLE / "dashboard.html").as_uri(), wait_until="domcontentloaded")
        # The message starts as "Loading map…". When the library fails to load the page says so, and ten
        # seconds after load it replaces that wording with a second one, which stays: wait for either.
        unavailable = r"^Map (library unavailable|is unavailable or still loading)\. "
        page.wait_for_function("pattern => new RegExp(pattern).test(document.getElementById('map-message').textContent)",
                               arg=unavailable)
        remote.assert_library_refused(self, page)
        self.assertTrue(page.locator("#map-message").is_visible())
        self.assertRegex(page.locator("#map-message").inner_text(), unavailable)
        self.assertTrue(page.locator("#fit").is_disabled())
        page.wait_for_selector(".zone-row")
        page.locator("#tab-map").click()
        self.assertFalse(page.locator("#lineage-context").evaluate("node => node.open"))
        page.locator("#lineage-context summary").click()
        self.assertEqual(page.locator("#lineage-context .lineage-stage strong").all_text_contents(),
                         ["Source", "Snapshots", "Metrics & scoring", "Final"])
        context = page.locator("#lineage-context").inner_text()
        self.assertIn("Neon PostGIS · neondb.ops.taxi_zones", context)
        self.assertIn("data/source/live-20260928/taxi_zones.parquet", context)
        self.assertIn("BigQuery · northstar-demo-001.northstar_analytics.trip_events", context)
        self.assertIn("MotherDuck · northstar_market.market.analysis_pois", context)
        self.assertIn("data/derived/zone-metrics.geojson", context)
        page.locator("#lineage-hubs summary").click()
        self.assertIn("data/source/live-20260928/hubs.parquet", page.locator("#lineage-hubs").inner_text())
        self.assertFalse(page.locator("#lineage-fleet").evaluate("node => node.open"))
        page.locator("#lineage-fleet summary").click()
        self.assertIn("data/source/tlc-2016-pickups.json", page.locator("#lineage-fleet").inner_text())
        self.assertIn("data/derived/fleet-positions.geojson", page.locator("#lineage-fleet").inner_text())
        page.locator("#layer-fleet").uncheck()
        self.assertIn("fleet=0", page.url)
        page.locator("#lineage-basemap summary").click()
        self.assertIn("goplex-protomaps", page.locator("#lineage-basemap").inner_text())
        self.assertEqual(page.locator("#lineage-basemap .lineage-stage").count(), 1)
        page.locator("#layer-hubs").uncheck()
        self.assertIn("data/derived/existing-hubs.geojson", page.locator("#lineage-hubs").inner_text())
        page.locator("#tab-analysis").click()
        count = page.locator(".zone-row").count()
        self.assertGreater(count, 0)
        layout = page.evaluate("""() => ({
            viewport: innerHeight, content: document.documentElement.scrollHeight,
            detailBottom: document.querySelector('#inspector').getBoundingClientRect().bottom
        })""")
        self.assertLessEqual(layout["content"], layout["viewport"] + 2)
        self.assertLessEqual(layout["detailBottom"], layout["viewport"])
        selected = page.locator(".zone-row").nth(1).get_attribute("data-zone")
        page.locator(".zone-row").nth(1).click()
        self.assertIn(f"Zone {selected}", page.locator("#inspector").inner_text())
        page.locator("#search").fill(selected)
        self.assertEqual(page.locator(".zone-row").count(), 1)
        page.reload(wait_until="domcontentloaded")
        self.assertEqual(page.locator("#search").input_value(), selected)
        page.locator("#search").fill("no-matching-zone")
        self.assertEqual(page.locator(".zone-row").count(), 0)
        self.assertTrue(page.locator("#export").is_disabled())
        self.assertTrue(page.locator("#inspector").is_hidden())
        page.locator("#clear-filters").click()
        self.assertEqual(page.locator(".zone-row").count(), count)
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_function("document.querySelector('#inspector').parentElement.id === 'mobile-inspector'")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertEqual(errors, [])
        # Without its library the page asks for nothing else: no basemap style, no tiles.
        remote.assert_refused_only(self)


class LatestFleetTests(unittest.TestCase):
    def setUp(self):
        self.connection = connect_spatial()
        if self.connection is None:
            self.skipTest("DuckDB Spatial unavailable")
        self.addCleanup(self.connection.close)
        self.pipeline = pipeline_module()
        self.manifest = yaml.safe_load((EXAMPLE / "project.yaml").read_text())
        self.snapshots = self.pipeline.pinned_snapshot_paths(self.manifest)

    def test_snapshot_presence_counts_latest_vehicles_not_position_records(self):
        metrics = self.pipeline.compute_zone_metrics(self.connection, self.snapshots)
        actual = sum(zone["fleet_present"] for zone in metrics)
        count = self.connection.execute(f"SELECT count(DISTINCT vehicle_id), count(*) FROM read_parquet('{self.snapshots['fleet_positions']}')").fetchone()
        self.assertEqual(actual, count[0])
        self.assertLess(actual, count[1])
        self.pipeline.score_candidates(metrics, self.manifest["scoring"])
        self.assertEqual(sum(zone["final_score"] is not None for zone in metrics), 6)

    def test_latest_position_wins_with_tie_breaking_and_no_old_geometry_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fleet.parquet"
            self.connection.execute("""
                CREATE TABLE test_fleet AS
                SELECT position_id, 'alpha' AS tenant_id, vehicle_id, taxi_zone_id,
                       CAST(recorded_at AS TIMESTAMP) AS recorded_at,
                       CASE WHEN missing THEN NULL ELSE ST_Point(-73.9,40.7) END AS geom
                FROM (VALUES
                  (1,'moving',101,'2026-09-01 10:00:00',false),
                  (2,'moving',102,'2026-09-01 11:00:00',false),
                  (3,'tie',101,'2026-09-01 12:00:00',false),
                  (4,'tie',102,'2026-09-01 12:00:00',false),
                  (5,'missing',101,'2026-09-01 10:00:00',false),
                  (6,'missing',102,'2026-09-01 11:00:00',true)
                ) AS positions(position_id, vehicle_id, taxi_zone_id, recorded_at, missing)
            """)
            zones = self.snapshots["taxi_zones"]
            self.connection.execute(f"COPY (SELECT test_fleet.*, zones.h3_cell FROM test_fleet JOIN read_parquet('{zones}') zones ON zones.zone_id = test_fleet.taxi_zone_id) TO '{path}' (FORMAT PARQUET)")
            metrics = self.pipeline.compute_zone_metrics(self.connection, {**self.snapshots, "fleet_positions": path})
            counts = {zone["zone_id"]: zone["fleet_present"] for zone in metrics}
            self.assertEqual(counts[101], 0)
            self.assertEqual(counts[102], 2)
            self.assertEqual(sum(counts.values()), 2)

    def test_fleet_check_rejects_inflated_counts(self):
        metrics = self.pipeline.compute_zone_metrics(self.connection, self.snapshots)
        self.pipeline.score_candidates(metrics, self.manifest["scoring"])
        candidates = [zone for zone in metrics if zone["final_score"] is not None]
        with tempfile.TemporaryDirectory() as directory, patch.object(self.pipeline, "DERIVED", Path(directory)):
            self.pipeline.write_outputs(self.connection, metrics, candidates)
            for expected in ("passed", "failed"):
                checks = self.pipeline.run_checks(self.connection, self.snapshots, metrics, candidates,
                                                  self.manifest["scoring"]["eligibility"])
                check = next(check for check in checks if check["id"] == "fleet_latest_observation")
                self.assertEqual(check["status"], expected)
                if expected == "failed":
                    self.assertEqual(check["mismatched_zones"], [metrics[0]["zone_id"]])
                metrics[0]["fleet_present"] += 1

    def test_zero_fleet_pool_has_no_division_by_zero(self):
        metrics = self.pipeline.compute_zone_metrics(self.connection, self.snapshots)
        for zone in metrics:
            zone["fleet_present"] = 0
        self.pipeline.score_candidates(metrics, self.manifest["scoring"])
        self.assertTrue(all(zone["saturation_score"] == 1 for zone in metrics if zone["final_score"] is not None))
