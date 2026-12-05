"""Tests for `openmapstack doctor` read-only environment & tool probes."""

from __future__ import annotations

import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from openmapstack import doctor
from openmapstack.cli import main


class DoctorTests(unittest.TestCase):
    def test_doctor_payload_shape_without_browser_launch(self) -> None:
        report = doctor.run_doctor(probe_browser=False)
        self.assertEqual(report["schema"], doctor.SCHEMA)
        self.assertIn(report["status"], ("ok", "degraded"))
        self.assertIsInstance(report["duration_ms"], float)
        for key in ("cpu_count", "memory_gb", "disk_free_gb", "python_version", "platform"):
            self.assertIn(key, report["host"])
        for tool in ("duckdb_spatial", "osmium_tool", "pyosmium", "valhalla", "playwright_chromium", "gdal", "qgis"):
            self.assertIn(tool, report["tools"])
            self.assertIn(report["tools"][tool]["status"], ("available", "unavailable", "broken"))
        for rec in ("osm_poi_and_graph_read", "osm_pbf_clip", "pedestrian_routing", "browser_qa"):
            self.assertTrue(report["recommendations"].get(rec))

    def test_broken_valhalla_probe_reports_broken_and_recommends_dijkstra(self) -> None:
        failed_proc = subprocess.CompletedProcess(["valhalla_build_tiles"], 139, "", "Segmentation fault")
        fake_valhalla = type(
            "FakeValhalla",
            (),
            {
                "get_config": staticmethod(
                    lambda tile_dir, tile_extract="": {
                        "mjolnir": {"data_processing": {}},
                    }
                )
            },
        )
        with (
            patch("openmapstack.doctor.importlib.util.find_spec", return_value=object()),
            patch.dict("sys.modules", {"valhalla": fake_valhalla}),
            patch("openmapstack.doctor.subprocess.run", return_value=failed_proc),
        ):
            probe = doctor._probe_valhalla()
        self.assertEqual(probe["status"], "broken")
        self.assertIn("139", probe["detail"])

        recs = doctor._recommendations(
            {"memory_gb": 8.0},
            {
                "duckdb_spatial": {"status": "available", "capabilities": {"st_readosm": True}},
                "osmium_tool": {"status": "unavailable"},
                "valhalla": probe,
                "playwright_chromium": {"status": "unavailable"},
            },
        )
        self.assertIn("duckdb_st_readosm", recs["pedestrian_routing"])
        self.assertIn("Dijkstra", recs["pedestrian_routing"])

    def test_cli_doctor_json_and_text(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["doctor", "--json", "--no-browser-probe"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["schema"], "openmapstack-doctor/v1")

        buf_text = io.StringIO()
        with redirect_stdout(buf_text):
            code_text = main(["doctor", "--no-browser-probe"])
        self.assertEqual(code_text, 0)
        self.assertIn("openmapstack doctor", buf_text.getvalue())
        self.assertIn("Recommendations:", buf_text.getvalue())


if __name__ == "__main__":
    unittest.main()
