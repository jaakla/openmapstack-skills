"""The worked raster project in `examples/terrain-slope`."""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack.validation import validate_project
from tests.browser_routes import EVERY_REMOTE_REQUEST, MapLibraryRoute

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = REPO_ROOT / "examples" / "terrain-slope"
COMMITTED = (
    "README.md", "pipeline.py", "dashboard-template.html", "requirements.txt", "project.yaml",
    "findings.md", "dashboard.html", "project.qgz", "data/source/municipalities.geojson",
    "screenshots/dashboard.jpg", "screenshots/qgis.jpg",
)


COPERNICUS_NOTICE = (
    "produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 "
    "provided under COPERNICUS by the European Union and ESA; all rights reserved"
)


def load_manifest() -> dict:
    return yaml.safe_load((EXAMPLE / "project.yaml").read_text(encoding="utf-8"))


class CommittedExampleTests(unittest.TestCase):
    """What a fresh checkout holds; needs no raster library and no network."""

    def test_preflight_passes_on_a_checkout_without_the_fetched_tile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openmapstack-terrain-") as scratch:
            copy = Path(scratch) / "terrain-slope"
            shutil.copytree(EXAMPLE, copy, ignore=shutil.ignore_patterns("*.tif", "derived", "__pycache__"))
            result = validate_project(copy / "project.yaml", artifacts=False)
        failed = [(check.id, check.message) for check in result.checks if check.status == "failed"]
        self.assertEqual(failed, [])

    def test_slope_output_declares_the_raster_contract(self) -> None:
        slope = load_manifest()["outputs"]["slope"]
        self.assertEqual(slope["kind"], "raster")
        block = slope["raster"]
        self.assertEqual(block["crs"], "EPSG:3301")
        self.assertEqual(block["units"], "degree")
        self.assertEqual(block["value_range"], [0, 90])
        self.assertIs(block["cog"], True)
        self.assertEqual(load_manifest()["processing"]["analysis_crs"], block["crs"])

    def test_every_source_is_pinned_by_hash_and_the_stored_snapshot_matches(self) -> None:
        sources = load_manifest()["sources"]
        for key, source in sources.items():
            with self.subTest(source=key):
                self.assertRegex(source["pin"]["sha256"], r"^sha256:[0-9a-f]{64}$")
                for field in ("provider", "dataset", "source_url"):
                    self.assertTrue(source[field])
                self.assertTrue(source["license"]["name"] and source["license"]["url"])
                self.assertTrue(source["version"]["published_at"])
        pin = sources["municipalities"]["pin"]
        digest = hashlib.sha256((EXAMPLE / pin["path"]).read_bytes()).hexdigest()
        self.assertEqual("sha256:" + digest, pin["sha256"])

    def test_both_views_show_the_raster_layer(self) -> None:
        manifest = load_manifest()
        kinds = {target["kind"]: target for target in manifest["delivery"]["targets"]}
        self.assertEqual(set(kinds), {"dashboard", "qgis"})
        for target in kinds.values():
            self.assertIn("slope", target["inputs"])
        layers = {layer["source"]: layer for layer in manifest["presentation"]["map"]["layers"]}
        self.assertEqual(layers["slope"]["geometry"], "raster")
        dashboard = (EXAMPLE / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('"image": {"url": "data:image/png;base64,', dashboard)
        self.assertIn("(nodata)", dashboard)

    def test_findings_state_what_the_example_does_not_show(self) -> None:
        findings = (EXAMPLE / "findings.md").read_text(encoding="utf-8")
        for phrase in ("surface model", "No hydrology", "One area and one tile", "nearest neighbour 8 to 10 %",
                       "flattens lakes and rivers"):
            self.assertIn(phrase, findings)

    def test_licences_quote_the_publishers_own_terms(self) -> None:
        sources = load_manifest()["sources"]
        zones = sources["municipalities"]["license"]
        self.assertNotIn("CC BY", zones["name"])
        self.assertIn("administrative-and-settlement-division", zones["url"])
        self.assertIn("not restricted", zones["terms"])
        self.assertIn("validity date must be made", zones["terms"])
        self.assertEqual(zones["attribution"],
                         "Administrative and settlement units, Estonian Land and Spatial Development Board 01.11.2026")
        self.assertTrue(sources["elevation"]["license"]["attribution"].startswith(COPERNICUS_NOTICE[:40]))
        readme = (EXAMPLE / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("CC BY", readme)

    def test_required_data_notices_are_on_the_rendered_page_in_the_findings_and_in_qgis(self) -> None:
        import html
        import re
        import zipfile

        notices = [COPERNICUS_NOTICE,
                   "Administrative and settlement units, Estonian Land and Spatial Development Board 01.11.2026"]
        page = (EXAMPLE / "dashboard.html").read_text(encoding="utf-8")
        # Static markup inside the always-visible provenance footer, not only the embedded JSON.
        footer = re.search(r"<footer[^>]*data-openmapstack-provenance[^>]*>(.*?)</footer>", page, re.DOTALL)
        self.assertIsNotNone(footer)
        visible = html.unescape(re.sub(r"<[^>]+>", " ", footer.group(1)))
        findings = (EXAMPLE / "findings.md").read_text(encoding="utf-8")
        body = findings.split("\n---\n", 1)[1]
        with zipfile.ZipFile(EXAMPLE / "project.qgz") as archive:
            qgs = html.unescape(archive.read("project.qgs").decode("utf-8"))
        rights = re.findall(r"<rights>(.*?)</rights>", qgs)
        abstract = " ".join(re.search(r"<abstract>(.*?)</abstract>", qgs, re.DOTALL).group(1).split())
        readme = " ".join((EXAMPLE / "README.md").read_text(encoding="utf-8").split())
        for notice in notices:
            with self.subTest(notice=notice[:30]):
                self.assertIn(notice, " ".join(visible.split()))
                self.assertIn(notice, " ".join(body.split()))
                self.assertEqual(rights.count(notice), 2, "once per QGIS layer")
                self.assertIn(notice, abstract)
                self.assertIn(notice, readme)

    def test_snapshot_names_the_export_it_was_cut_from(self) -> None:
        import json

        source = load_manifest()["sources"]["municipalities"]
        features = json.loads((EXAMPLE / source["pin"]["path"]).read_text(encoding="utf-8"))["features"]
        self.assertEqual([f["properties"]["OKOOD"] for f in features], ["0283", "0528", "0793"])
        exported = {f["properties"]["EKSPORT"] for f in features}
        self.assertEqual(exported, {source["version"]["published_at"]})
        year, month, day = source["version"]["published_at"].split("-")
        self.assertTrue(source["license"]["attribution"].endswith(f"{day}.{month}.{year}"))
        self.assertIn("omavalitsus_shp.zip", source["source_url"])

    def test_grid_keeps_a_margin_around_the_zones(self) -> None:
        import json

        manifest = load_manifest()
        left, top = manifest["outputs"]["slope"]["raster"]["grid"]["origin"]
        pixel = manifest["outputs"]["slope"]["raster"]["grid"]["resolution"][0]
        width, height = next(s for s in manifest["processing"]["steps"] if s["id"] == "reproject_elevation")["grid_size"]
        xs, ys = [], []
        for feature in json.loads((EXAMPLE / "data/source/municipalities.geojson").read_text(encoding="utf-8"))["features"]:
            for x, y in feature["geometry"]["coordinates"][0]:
                xs.append(x)
                ys.append(y)
        # Horn has no slope in the outer ring, so the zones must stay at least two pixels inside.
        self.assertGreaterEqual(min(xs) - left, 2 * pixel)
        self.assertGreaterEqual(top - max(ys), 2 * pixel)
        self.assertGreaterEqual(left + width * pixel - max(xs), 2 * pixel)
        self.assertGreaterEqual(min(ys) - (top - height * pixel), 2 * pixel)
        self.assertIn("no_zone_pixel_without_slope", manifest["validation"]["required"])

    def test_both_views_are_written_with_the_declared_opacity(self) -> None:
        import zipfile

        manifest = load_manifest()
        opacity = next(l for l in manifest["presentation"]["map"]["layers"] if l["source"] == "slope")["style"]["opacity"]
        with zipfile.ZipFile(EXAMPLE / "project.qgz") as archive:
            qgs = archive.read("project.qgs").decode("utf-8")
        self.assertIn(f'type="singlebandpseudocolor" band="1" opacity="{opacity:g}"', qgs)
        page = (EXAMPLE / "dashboard.html").read_text(encoding="utf-8")
        # What is written, not what is painted: the page passes the declared value to the map.
        self.assertIn(f'"opacity": {opacity}', page)
        self.assertIn('"raster-opacity": layer.opacity ?? 1', page)

    def test_committed_files_exist_and_the_tile_is_not_committed(self) -> None:
        for name in COMMITTED:
            self.assertTrue((EXAMPLE / name).is_file(), name)
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("examples/terrain-slope/data/source/*.tif", ignore)
        self.assertIn("examples/terrain-slope/data/derived/", ignore)
        self.assertIn("examples/terrain-slope/data/source/*.part", ignore)

    def test_ci_runs_the_pipeline_and_a_clean_rerun(self) -> None:
        text = (REPO_ROOT / ".github/workflows/terrain-example.yml").read_text(encoding="utf-8")
        for needed in ("python pipeline.py", "openmapstack validate examples/terrain-slope/project.yaml",
                       "openmapstack verify examples/terrain-slope/project.yaml --rerun",
                       "tests.test_terrain_slope_example", "OPENMAPSTACK_REQUIRE_QGIS=1", "actions/cache@v4"):
            self.assertIn(needed, text)
        workflow = yaml.safe_load(text)
        steps = workflow["jobs"]["terrain-example"]["steps"]
        cache = next(step for step in steps if str(step.get("uses", "")).startswith("actions/cache@"))
        # Keyed on the pinned hash, so a new pin never reuses an old tile; and never
        # on the schedule, whose job is to fetch the tile and notice a changed source.
        self.assertIn("steps.pin.outputs.sha256", cache["with"]["key"])
        self.assertEqual(cache["if"], "github.event_name != 'schedule'")
        tests_step = next(step for step in steps if "tests.test_terrain_slope_example" in str(step.get("run", ""))
                          and "docker" not in step["run"])
        self.assertEqual(tests_step["env"]["OPENMAPSTACK_REQUIRE_BROWSER"], "1")
        smoke = (REPO_ROOT / ".github/workflows/evals.yml").read_text(encoding="utf-8")
        self.assertIn("openmapstack validate examples/terrain-slope/project.yaml --preflight", smoke)


def load_pipeline():
    spec = importlib.util.spec_from_file_location("terrain_slope_pipeline", EXAMPLE / "pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(
    os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
    "optional raster runtime not selected (set OPENMAPSTACK_RASTER_TESTS=1)",
)
class PipelineFunctionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        global np
        import numpy as np

        cls.pipeline = load_pipeline()

    def test_horn_slope_of_a_tilted_plane_is_its_angle(self) -> None:
        rows, columns = np.indices((6, 7))
        for rise_x, rise_y in ((30.0, 0.0), (0.0, 30.0), (3.0, 4.0)):
            with self.subTest(rise=(rise_x, rise_y)):
                plane = 100 + rise_x * columns + rise_y * rows
                slope = self.pipeline.horn_slope_degrees(plane, 30.0)
                expected = math.degrees(math.atan(math.hypot(rise_x, rise_y) / 30.0))
                self.assertTrue(np.allclose(slope[1:-1, 1:-1], expected))
                self.assertTrue(np.isnan(slope[0]).all() and np.isnan(slope[:, -1]).all())

    def test_slope_on_degree_spacing_would_be_wrong(self) -> None:
        # The same plane read with the pixel size in degrees: the reason for A2.
        rows, columns = np.indices((5, 5))
        plane = 100 + 3.0 * columns
        metric = self.pipeline.horn_slope_degrees(plane, 30.0)[2, 2]
        geographic = self.pipeline.horn_slope_degrees(plane, 1 / 3600)[2, 2]
        self.assertAlmostEqual(metric, math.degrees(math.atan(0.1)))
        self.assertGreater(geographic, 89.9)

    def test_class_labels_cover_every_break(self) -> None:
        self.assertEqual(self.pipeline.class_labels([0, 1, 2]), ["0–1°", "1–2°", "over 2°"])

    def test_a_value_on_a_break_belongs_to_the_class_below_as_in_qgis(self) -> None:
        nodata = self.pipeline.NODATA
        slope = np.array([[0.0, 0.5, 1.0, 1.0001, 2.0, 2.5, 90.0, nodata]], dtype="float32")
        classes = self.pipeline.slope_classes(slope, [0.0, 1.0, 2.0])
        self.assertEqual(classes.tolist(), [[1, 1, 1, 2, 2, 3, 3, 0]])

    def test_download_retries_a_dropped_connection_and_never_an_http_error(self) -> None:
        import io
        import tempfile
        import urllib.error

        class Response(io.BytesIO):
            headers = {"Content-Length": "10"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with tempfile.TemporaryDirectory(prefix="openmapstack-terrain-") as scratch:
            target = Path(scratch) / "tile.tif"
            answers = [urllib.error.URLError("connection reset"), TimeoutError("timed out"), Response(b"tile-bytes")]

            def flaky(url, timeout):
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            with patch("urllib.request.urlopen", side_effect=flaky), patch("time.sleep") as sleep:
                self.pipeline.download("https://example.invalid/tile.tif", target)
            self.assertEqual(target.read_bytes(), b"tile-bytes")
            self.assertEqual(sleep.call_count, 2)
            self.assertFalse(target.with_suffix(".tif.part").exists())

            gone = urllib.error.HTTPError("https://example.invalid/tile.tif", 404, "Not Found", None, None)
            with patch("urllib.request.urlopen", side_effect=gone) as opened, patch("time.sleep") as sleep:
                with self.assertRaises(urllib.error.HTTPError):
                    self.pipeline.download("https://example.invalid/tile.tif", Path(scratch) / "other.tif")
            self.assertEqual(opened.call_count, 1)
            sleep.assert_not_called()

            down = urllib.error.URLError("no route to host")
            with patch("urllib.request.urlopen", side_effect=down) as opened, patch("time.sleep"):
                with self.assertRaises(SystemExit) as stop:
                    self.pipeline.download("https://example.invalid/tile.tif", Path(scratch) / "other.tif", attempts=3)
            self.assertEqual(opened.call_count, 3)
            self.assertIn("after 3 attempts", str(stop.exception))

    def test_a_zone_pixel_without_slope_stops_the_run(self) -> None:
        slope = self.pipeline.horn_slope_degrees(np.ones((4, 4)), 30.0)  # outer ring is NaN
        inside = np.zeros((4, 4), dtype="uint8")
        inside[1:3, 1:3] = 1
        self.pipeline.require_slope_for_zone_pixels(inside, slope)  # no stop
        ring = inside.copy()
        ring[0, 1] = 2  # one pixel of a second zone in the outer ring
        with self.assertRaises(SystemExit) as stop:
            self.pipeline.require_slope_for_zone_pixels(ring, slope)
        self.assertIn("1 zone pixel(s) have no slope", str(stop.exception))

    def test_a_zone_that_reaches_the_grid_edge_or_lies_outside_stops_the_run(self) -> None:
        def square(left: float, bottom: float, size: float, name: str = "Zone") -> dict:
            ring = [[left, bottom], [left + size, bottom], [left + size, bottom + size], [left, bottom + size], [left, bottom]]
            return {"properties": {"ONIMI": name}, "geometry": {"type": "Polygon", "coordinates": [ring]}}

        bounds = (0.0, 0.0, 300.0, 300.0)
        self.pipeline.require_zones_inside_grid([square(30, 30, 240)], bounds, 30.0)  # exactly one pixel inside
        for label, zone in (
            ("in the ring", square(29, 30, 100, "Ring")),
            ("across the edge", square(250, 100, 100, "Across")),
            ("wholly outside", square(1000, 1000, 50, "Exclave")),
        ):
            with self.subTest(label=label), self.assertRaises(SystemExit) as stop:
                self.pipeline.require_zones_inside_grid([square(60, 60, 60), zone], bounds, 30.0)
            self.assertIn(zone["properties"]["ONIMI"], str(stop.exception))
        multi = {"properties": {"ONIMI": "Multi"}, "geometry": {"type": "MultiPolygon", "coordinates": [
            square(60, 60, 60)["geometry"]["coordinates"], square(1000, 1000, 50)["geometry"]["coordinates"]]}}
        with self.assertRaises(SystemExit):
            self.pipeline.require_zones_inside_grid([multi], bounds, 30.0)

    def test_main_calls_both_zone_guards_before_the_statistics(self) -> None:
        source = (EXAMPLE / "pipeline.py").read_text(encoding="utf-8")
        body = source[source.index("def main()"):]
        self.assertLess(body.index("require_zones_inside_grid("), body.index("rasterize("))
        self.assertLess(body.index("require_slope_for_zone_pixels(burned, slope)"), body.index("# STEP 5"))

    def test_nan_is_nodata_in_the_class_picture(self) -> None:
        classes = self.pipeline.slope_classes(np.array([[np.nan, self.pipeline.NODATA, 0.0, 20.0]]), [0.0, 1.0, 15.0])
        self.assertEqual(classes.tolist(), [[0, 0, 1, 3]])

    def test_a_body_shorter_than_announced_is_retried_and_never_kept(self) -> None:
        import io
        import tempfile

        class Response(io.BytesIO):
            def __init__(self, body: bytes, length: int) -> None:
                super().__init__(body)
                self.headers = {"Content-Length": str(length)}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with tempfile.TemporaryDirectory(prefix="openmapstack-terrain-") as scratch:
            target = Path(scratch) / "tile.tif"
            answers = [Response(b"half", 8), Response(b"complete", 8)]
            with patch("urllib.request.urlopen", side_effect=lambda url, timeout: answers.pop(0)), patch("time.sleep"):
                self.pipeline.download("https://example.invalid/tile.tif", target)
            self.assertEqual(target.read_bytes(), b"complete")
            target.unlink()
            with patch("urllib.request.urlopen", side_effect=lambda url, timeout: Response(b"half", 8)), patch("time.sleep"):
                with self.assertRaises(SystemExit) as stop:
                    self.pipeline.download("https://example.invalid/tile.tif", target, attempts=2)
            self.assertIn("received 4 of 8 bytes", str(stop.exception))
            self.assertEqual(list(Path(scratch).iterdir()), [], "no short file and no .part file may remain")

    def test_an_interrupted_download_leaves_no_partial_file(self) -> None:
        import io
        import tempfile

        class Interrupted(io.BytesIO):
            headers = {"Content-Length": "8"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size=-1):
                raise KeyboardInterrupt

        with tempfile.TemporaryDirectory(prefix="openmapstack-terrain-") as scratch:
            with patch("urllib.request.urlopen", side_effect=lambda url, timeout: Interrupted(b"")):
                with self.assertRaises(KeyboardInterrupt):
                    self.pipeline.download("https://example.invalid/tile.tif", Path(scratch) / "tile.tif")
            self.assertEqual(list(Path(scratch).iterdir()), [])


try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False
REQUIRE_BROWSER = os.environ.get("OPENMAPSTACK_REQUIRE_BROWSER") == "1"


class BrowserRequiredTests(unittest.TestCase):
    def test_playwright_is_importable_where_ci_requires_it(self) -> None:
        if REQUIRE_BROWSER:
            self.assertTrue(HAS_PLAYWRIGHT, "OPENMAPSTACK_REQUIRE_BROWSER=1 but Playwright cannot be imported")


@unittest.skipUnless(HAS_PLAYWRIGHT, "Playwright is not installed")
class DashboardInBrowserTests(unittest.TestCase):
    """The committed dashboard as a reader sees it, in headless Chromium."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            cls.playwright.stop()
            if REQUIRE_BROWSER:
                raise
            raise unittest.SkipTest(f"Chromium is not available: {exc}") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def open(self, width: int, height: int):
        # The basemap needs the network; the legend, the notices and the layout do not. The map
        # library comes from the vendored copy, every other remote request is refused, and a
        # request that slips past the route fails offline.
        page = self.browser.new_page(viewport={"width": width, "height": height}, offline=True)
        self.addCleanup(page.close)
        remote = MapLibraryRoute()
        page.route(EVERY_REMOTE_REQUEST, remote)
        page.goto((EXAMPLE / "dashboard.html").resolve().as_uri(), wait_until="domcontentloaded")
        remote.assert_library_ran(self, page)
        page.wait_for_selector("#map-legend li", state="attached")
        # When the test is over: the page asked for nothing but the library and its basemap's tiles.
        self.addCleanup(remote.assert_refused_only, self, "https://tile.openstreetmap.org/")
        return page

    def test_legend_is_over_the_map_on_every_tab_and_follows_the_layer_toggle(self) -> None:
        page = self.open(1280, 800)
        legend = page.locator("#map-legend")
        labels = [text.strip() for text in legend.locator("li").all_inner_texts()]
        self.assertEqual(labels, ["0–1°", "1–2°", "2–4°", "4–8°", "8–15°", "over 15°"])
        for tab in ("analysis", "findings", "map", "provenance"):
            with self.subTest(tab=tab):
                page.click(f"#tab-{tab}")
                self.assertTrue(legend.is_visible())
                box, area = legend.bounding_box(), page.locator("#map").bounding_box()
                self.assertGreaterEqual(box["x"], area["x"])
                self.assertLessEqual(box["y"] + box["height"], area["y"] + area["height"])
        self.assertTrue(legend.get_attribute("aria-label"))
        page.click("#tab-map")
        toggle = page.locator('[data-oms-layer-group="result"]')
        toggle.uncheck()
        self.assertFalse(legend.is_visible(), "the legend must go when the raster is switched off")
        toggle.check()
        self.assertTrue(legend.is_visible())

    def test_both_notices_are_visible_on_the_page_without_scrolling(self) -> None:
        page = self.open(1280, 800)
        notices = page.locator('[data-testid="data-notices"]')
        self.assertTrue(notices.is_visible())
        text = " ".join(notices.inner_text().split())
        self.assertIn(COPERNICUS_NOTICE, text)
        self.assertIn("Administrative and settlement units, Estonian Land and Spatial Development Board 01.11.2026", text)
        box = notices.bounding_box()
        self.assertLessEqual(box["y"] + box["height"], 800)
        for tab in ("findings", "map", "provenance"):
            page.click(f"#tab-{tab}")
            self.assertTrue(notices.is_visible(), tab)

    def test_phone_width_does_not_scroll_sideways_and_keeps_legend_and_notices(self) -> None:
        page = self.open(390, 844)
        # Either element can be the scroller at this width, so both are measured.
        sideways = "() => Math.max(...[document.documentElement, document.body].map((e) => e.scrollWidth - e.clientWidth))"
        self.assertEqual(page.evaluate(sideways), 0)
        sidebar = page.locator(".sidebar").bounding_box()
        self.assertLessEqual(sidebar["x"] + sidebar["width"], 391)
        self.assertTrue(page.locator("#map-legend").is_visible())
        notices = page.locator('[data-testid="data-notices"]')
        notices.scroll_into_view_if_needed()
        self.assertTrue(notices.is_visible())

    def test_phone_width_table_scrolls_in_its_own_wrapper_and_the_card_stays_put(self) -> None:
        page = self.open(390, 844)
        measured = page.evaluate("""() => {
            const card = document.querySelector("#table-card");
            const wrapper = card.querySelector(".table-scroll");
            const left = () => ["h2", "#table-download"].map((s) => Math.round(card.querySelector(s).getBoundingClientRect().left));
            const before = left();
            wrapper.scrollLeft = wrapper.scrollWidth;
            return {
                table: card.querySelector("table").getBoundingClientRect().width,
                card: card.getBoundingClientRect().width,
                reach: wrapper.scrollWidth - wrapper.clientWidth,
                scrolled: wrapper.scrollLeft,
                cardScroll: card.scrollWidth - card.clientWidth,
                before, after: left(),
                page: Math.max(...[document.documentElement, document.body].map((e) => e.scrollWidth - e.clientWidth)),
            };
        }""")
        self.assertGreater(measured["table"], measured["card"], "the table must really be wider than its card")
        self.assertLessEqual(measured["card"], 390)
        # The whole table can be reached, by scrolling the wrapper and nothing else.
        self.assertGreater(measured["reach"], 0)
        self.assertEqual(measured["scrolled"], measured["reach"])
        self.assertEqual(measured["cardScroll"], 0)
        self.assertEqual(measured["page"], 0)
        self.assertEqual(measured["after"], measured["before"], "the heading and the download link must not move")

    # The four ways a reader gets a theme: the system's, and the page's Theme button from either one.
    THEMES = (("system light", "light", False), ("system dark", "dark", False),
              ("switched to dark with the Theme button", "light", True),
              ("switched to light with the Theme button", "dark", True))

    def open_in_theme(self, scheme: str, toggle: bool):
        """The page with its map, in the given theme. The map library is served from the vendored copy;
        the page opens offline and every other remote request is refused."""
        from tests.test_dashboard_template_browser import EVERY_REMOTE_REQUEST, MapLibraryRoute

        page = self.browser.new_page(viewport={"width": 1280, "height": 800}, color_scheme=scheme, offline=True)
        self.addCleanup(page.close)
        remote = MapLibraryRoute()
        page.route(EVERY_REMOTE_REQUEST, remote)
        page.goto((EXAMPLE / "dashboard.html").resolve().as_uri(), wait_until="domcontentloaded")
        remote.assert_library_ran(self, page)
        page.wait_for_selector(".maplibregl-ctrl-attrib-inner")
        # When the test is over, as in `open`: the page asked for nothing but the library and its basemap's tiles.
        self.addCleanup(remote.assert_refused_only, self, "https://tile.openstreetmap.org/")
        if toggle:
            page.click("#theme-toggle")
        dark = page.evaluate("() => getComputedStyle(document.body).backgroundColor") == "rgb(15, 20, 26)"
        self.assertEqual(dark, (scheme == "dark") != toggle, "the page must really be in the theme under test")
        return page

    def test_basemap_credit_is_readable_in_both_themes(self) -> None:
        # The rules are the shipped template's (issue 237); this measures them on this example's page, by
        # the measure of the template's own tests.
        from tests.test_dashboard_template_browser import CREDIT_CONTRAST, MINIMUM_CONTRAST

        for label, scheme, toggle in self.THEMES:
            with self.subTest(theme=label):
                measured = self.open_in_theme(scheme, toggle).evaluate(CREDIT_CONTRAST)
                self.assertIn("OpenStreetMap", measured["credit"])
                self.assertGreaterEqual(
                    measured["text_ratio"], MINIMUM_CONTRAST,
                    f"{label}: credit text {measured['text']} on {measured['background']} has contrast "
                    f"{measured['text_ratio']:.2f}:1, below {MINIMUM_CONTRAST}:1")

    def test_every_text_element_is_readable_in_both_themes(self) -> None:
        # Issue 252: the "passed" status pill was 3.71:1 in the light theme.
        from tests.test_dashboard_template_browser import MINIMUM_CONTRAST, unreadable_text

        for label, scheme, toggle in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_in_theme(scheme, toggle)
                page.click("#tab-findings")
                self.assertTrue(page.locator(".pill.ok").first.is_visible(), "the status pill must be among the measured")
                kinds, failures = unreadable_text(page, ("#tab-analysis", "#tab-findings", "#tab-map", "#tab-provenance"))
                self.assertGreaterEqual(kinds, 30, "the measure found too little text to mean anything")
                self.assertEqual(failures, [], f"{label}: text below {MINIMUM_CONTRAST}:1")

    def test_every_link_is_readable_in_both_themes(self) -> None:
        # Issue 247: the download link and the two delivery credits had the browser's own link blue,
        # 1.56:1 on the dark surface.
        from tests.test_dashboard_template_browser import MINIMUM_CONTRAST, unreadable_links

        for label, scheme, toggle in self.THEMES:
            with self.subTest(theme=label):
                page = self.open_in_theme(scheme, toggle)
                seen, failures = unreadable_links(page, ("#tab-analysis", "#tab-findings", "#tab-map", "#tab-provenance"))
                for text in ("Download CSV", "OpenMapStack", "Raw findings.md ↗"):
                    self.assertIn(text, seen, f"not measured; the page showed {sorted(seen)}")
                self.assertEqual(failures, [], f"{label}: links below {MINIMUM_CONTRAST}:1")


try:
    import qgis.core  # noqa: F401
    HAS_PYQGIS = True
except ImportError:
    HAS_PYQGIS = False


class QgisRequiredTests(unittest.TestCase):
    def test_pyqgis_is_importable_where_ci_requires_it(self) -> None:
        # In the QGIS container a failed import must not turn the tests below into skips.
        if os.environ.get("OPENMAPSTACK_REQUIRE_QGIS") == "1":
            self.assertTrue(HAS_PYQGIS, "OPENMAPSTACK_REQUIRE_QGIS=1 but PyQGIS cannot be imported")


@unittest.skipUnless(HAS_PYQGIS, "PyQGIS is not installed")
class QgisRuntimeTests(unittest.TestCase):
    """Run in the QGIS container, after the pipeline has written the raster."""

    def test_qgis_opens_the_project_and_paints_the_raster(self) -> None:
        from openmapstack.checks import qgis as qgis_checks

        for name in ("runtime_load", "layers_match_manifest", "every_declared_layer_renders"):
            with self.subTest(check=name):
                result = getattr(qgis_checks, name)(EXAMPLE, path="project.qgz")
                self.assertEqual(result.status, "passed", result.detail)

    def test_the_layer_tree_resolves_to_the_raster_and_the_zones(self) -> None:
        from qgis.core import QgsApplication, QgsProject, QgsRasterLayer

        app = QgsApplication.instance() or QgsApplication([], False)
        app.initQgis()
        project = QgsProject.instance()
        self.assertTrue(project.read(str(EXAMPLE / "project.qgz")))
        root = project.layerTreeRoot()
        nodes = {node.layerId(): node.layer() for node in root.findLayers()}
        # The first layer in the order paints on top: the boundaries must lie over the raster.
        self.assertEqual([layer.id() for layer in root.layerOrder()], ["zones_layer", "slope_layer"])
        self.assertTrue(project.readBoolEntry("CopyrightLabel", "/Enabled")[0])
        self.assertIn(COPERNICUS_NOTICE, project.readEntry("CopyrightLabel", "/Label")[0])
        self.assertEqual(set(nodes), {"slope_layer", "zones_layer"})
        self.assertNotIn(None, nodes.values(), "a tree node that names no loaded layer shows nothing in QGIS")
        raster = nodes["slope_layer"]
        self.assertIsInstance(raster, QgsRasterLayer)
        self.assertEqual(raster.renderer().type(), "singlebandpseudocolor")
        self.assertEqual(raster.crs().authid(), "EPSG:3301")
        self.assertTrue(raster.dataProvider().sourceHasNoDataValue(1))
        self.assertAlmostEqual(raster.renderer().opacity(), 0.8)
        # Where a QGIS user sees the notices: each layer's metadata and the project abstract.
        for layer in nodes.values():
            rights = layer.metadata().rights()
            self.assertIn(COPERNICUS_NOTICE, rights)
            self.assertTrue(any("Estonian Land and Spatial Development Board 01.11.2026" in right for right in rights))
        abstract = " ".join(project.metadata().abstract().split())
        self.assertIn(COPERNICUS_NOTICE, abstract)
        self.assertIn("Estonian Land and Spatial Development Board 01.11.2026", abstract)
        # The same classes as the dashboard picture: a discrete ramp keyed by each class's
        # upper break, with the pipeline's colours, and a break value in the class below.
        from qgis.core import QgsColorRampShader

        # The QGIS container has no rasterio, so the pipeline module cannot be imported here:
        # its colour ramp is read from the source instead.
        import ast
        import re

        source = (EXAMPLE / "pipeline.py").read_text(encoding="utf-8")
        ramp = ast.literal_eval(re.search(r"^RAMP = (\[.*?\])$", source, re.MULTILINE).group(1))
        rgb = [tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5)) for colour in ramp]
        manifest = load_manifest()
        breaks = next(s for s in manifest["processing"]["steps"] if s["id"] == "render_views")["slope_class_breaks_deg"]
        shader = raster.renderer().shader().rasterShaderFunction()
        self.assertEqual(shader.colorRampType(), QgsColorRampShader.Discrete)
        items = shader.colorRampItemList()
        self.assertEqual([item.value for item in items], [*breaks[1:], 90.0])
        self.assertEqual([item.color.name() for item in items], ramp)
        self.assertEqual([item.label for item in items],
                         [*(f"{low:g}–{high:g}°" for low, high in zip(breaks, breaks[1:])), f"over {breaks[-1]:g}°"])
        for index, upper in enumerate(breaks[1:]):
            on_break = shader.shade(float(upper))
            above = shader.shade(float(upper) + 1e-4)
            self.assertEqual(tuple(on_break[1:4]), rgb[index], f"{upper} belongs to the class below")
            self.assertEqual(tuple(above[1:4]), rgb[index + 1])
