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

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = REPO_ROOT / "examples" / "terrain-slope"
COMMITTED = (
    "README.md", "pipeline.py", "dashboard-template.html", "requirements.txt", "project.yaml",
    "findings.md", "dashboard.html", "project.qgz", "data/source/municipalities.geojson",
    "screenshots/dashboard.jpg", "screenshots/qgis.jpg",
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
        for phrase in ("surface model", "No hydrology", "One area and one tile"):
            self.assertIn(phrase, findings)

    def test_committed_files_exist_and_the_tile_is_not_committed(self) -> None:
        for name in COMMITTED:
            self.assertTrue((EXAMPLE / name).is_file(), name)
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("examples/terrain-slope/data/source/*.tif", ignore)
        self.assertIn("examples/terrain-slope/data/derived/", ignore)

    def test_ci_runs_the_pipeline_and_a_clean_rerun(self) -> None:
        text = (REPO_ROOT / ".github/workflows/terrain-example.yml").read_text(encoding="utf-8")
        for needed in ("python pipeline.py", "openmapstack validate examples/terrain-slope/project.yaml",
                       "openmapstack verify examples/terrain-slope/project.yaml --rerun",
                       "tests.test_terrain_slope_example"):
            self.assertIn(needed, text)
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

    def test_changed_source_stops_the_run_and_names_the_source(self) -> None:
        manifest = load_manifest()
        manifest["sources"]["municipalities"]["pin"]["sha256"] = "sha256:" + "0" * 64
        with self.assertRaises(SystemExit) as stop:
            self.pipeline.pinned_source(manifest, "municipalities")
        self.assertIn("source 'municipalities' changed", str(stop.exception))
        self.assertIn("pinned sha256:" + "0" * 64, str(stop.exception))

    def test_unchanged_source_is_returned(self) -> None:
        path = self.pipeline.pinned_source(load_manifest(), "municipalities")
        self.assertEqual(path, EXAMPLE / "data/source/municipalities.geojson")

    def test_missing_local_snapshot_is_never_downloaded(self) -> None:
        manifest = load_manifest()
        manifest["sources"]["municipalities"]["pin"]["path"] = "data/source/absent.geojson"
        with patch("urllib.request.urlopen", side_effect=AssertionError("must not fetch")):
            with self.assertRaises(SystemExit) as stop:
                self.pipeline.pinned_source(manifest, "municipalities")
        self.assertIn("is missing", str(stop.exception))


try:
    import qgis.core  # noqa: F401
    HAS_PYQGIS = True
except ImportError:
    HAS_PYQGIS = False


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
        nodes = {node.layerId(): node.layer() for node in project.layerTreeRoot().findLayers()}
        self.assertEqual(set(nodes), {"slope_layer", "zones_layer"})
        self.assertNotIn(None, nodes.values(), "a tree node that names no loaded layer shows nothing in QGIS")
        raster = nodes["slope_layer"]
        self.assertIsInstance(raster, QgsRasterLayer)
        self.assertEqual(raster.renderer().type(), "singlebandpseudocolor")
        self.assertEqual(raster.crs().authid(), "EPSG:3301")
        self.assertTrue(raster.dataProvider().sourceHasNoDataValue(1))


if __name__ == "__main__":
    unittest.main()
