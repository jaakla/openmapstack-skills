"""The privacy check enforces min_k >= 5; a missing header reader is not a missing datum (#291)."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack.checks import methodology
from openmapstack.schema import project_schema_errors
from openmapstack.verify import verify_project
from tests.evals.helpers import make_workspace, minimal_project, write_project

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "evals" / "fixtures" / "methodology" / "gen.py"
AGGREGATE = "data/derived/od_zones.csv"


def _aggregate(ws: Path, smallest_cell: int) -> None:
    (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
    (ws / AGGREGATE).write_text(
        f"zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,{smallest_cell},28.1\n", encoding="utf-8"
    )


def _check(ws: Path, min_k):
    return methodology.privacy_k_anonymity(ws, AGGREGATE, count_column="n_objects", min_k=min_k)


class KAnonymityFloorTests(unittest.TestCase):
    def test_min_k_below_five_fails_with_a_cell_of_that_size(self) -> None:
        for min_k in (2, 4):
            with self.subTest(min_k=min_k):
                ws = make_workspace()
                _aggregate(ws, smallest_cell=min_k)
                result = _check(ws, min_k)
                self.assertEqual((result.status, result.data["code"]), ("failed", "disclosure_threshold_too_low"))
                self.assertIn("at least 5", result.detail)
                self.assertEqual((result.data["min_k"], result.data["min_k_floor"]), (min_k, 5))

    def test_min_k_of_five_passes_with_a_cell_of_five_and_fails_with_a_cell_of_four(self) -> None:
        ws = make_workspace()
        _aggregate(ws, smallest_cell=5)
        self.assertEqual(_check(ws, 5).status, "passed")
        _aggregate(ws, smallest_cell=4)
        result = _check(ws, 5)
        self.assertEqual((result.status, result.data["code"]), ("failed", "k_anonymity_violation"))

    def test_a_value_that_is_not_a_whole_number_fails(self) -> None:
        ws = make_workspace()
        _aggregate(ws, smallest_cell=12)
        for min_k in (True, 5.0, "5", None):
            with self.subTest(min_k=min_k):
                self.assertEqual(_check(ws, min_k).data["code"], "disclosure_threshold_too_low")

    def test_the_schema_still_accepts_two_and_says_the_check_refuses_it(self) -> None:
        manifest = minimal_project()
        manifest["outputs"]["od_zones"] = {
            "path": AGGREGATE, "format": "CSV", "kind": "table",
            "disclosure_control": {"min_k": 2, "count_column": "n_objects"},
        }
        self.assertFalse([e for e in project_schema_errors(manifest) if "min_k" in e])
        manifest["outputs"]["od_zones"]["disclosure_control"]["min_k"] = 1
        self.assertTrue([e for e in project_schema_errors(manifest) if "min_k" in e])
        schema = (ROOT / "openmapstack" / "schemas" / "project-v1.schema.json").read_text(encoding="utf-8")
        self.assertIn("the methodology.privacy_k_anonymity check refuses a value below 5", schema)

    def test_the_review_probe_now_fails_verify(self) -> None:
        # The probe from the review of pull request 285: min_k 2 and a published cell of two people.
        ws = make_workspace()
        project = ws / "project"
        subprocess.run([sys.executable, str(GENERATOR), str(project)], check=True, capture_output=True)
        manifest = yaml.safe_load((project / "project.yaml").read_text(encoding="utf-8"))
        manifest["outputs"]["od_zones"]["disclosure_control"]["min_k"] = 2
        (project / "project.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
        (project / AGGREGATE).write_text(
            "zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,2,28.1\nC,9,31.0\n", encoding="utf-8"
        )
        report = verify_project(project)
        checks = {check.name: check.result for check in report.checks}
        result = checks["methodology.od_zones.privacy_k_anonymity"]
        self.assertEqual((result.status, result.data["code"]), ("failed", "disclosure_threshold_too_low"))
        self.assertEqual(report.status, "failed")


class MissingHeaderReaderTests(unittest.TestCase):
    """Without a sidecar the datum is read from the file's header; without the reader that is not_testable."""

    def _workspace(self, name: str) -> Path:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / name).write_bytes(b"synthetic")
        project = minimal_project()
        project["outputs"]["dtm"] = {"path": f"data/derived/{name}", "format": "GeoTIFF",
                                     "vertical_datum": {"crs": "EPSG:3301+9663"}}
        write_project(ws, project)
        return ws

    def test_geotiff_without_rasterio_is_not_testable(self) -> None:
        ws = self._workspace("dtm.tif")
        with patch.dict(sys.modules, {"rasterio": None}):
            result = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((result.status, result.data["code"]), ("not_testable", "rasterio_unavailable"), result.detail)
        self.assertIn("rasterio is not installed", result.detail)

    def test_point_cloud_without_pdal_is_not_testable(self) -> None:
        ws = self._workspace("points.laz")
        with patch.object(methodology.subprocess, "run", side_effect=FileNotFoundError("pdal")):
            result = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((result.status, result.data["code"]), ("not_testable", "pdal_unavailable"), result.detail)

    def test_a_reader_that_cannot_read_the_file_still_fails(self) -> None:
        ws = self._workspace("points.laz")
        refused = subprocess.CompletedProcess(["pdal"], 1, stdout="", stderr="not a LAS file")
        with patch.object(methodology.subprocess, "run", return_value=refused):
            result = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((result.status, result.data["code"]), ("failed", "vertical_datum_missing"), result.detail)


if __name__ == "__main__":
    unittest.main()
