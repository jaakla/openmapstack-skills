"""Unit tests for executable scientific-methodology, map-series, and metric-unit checks."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from openmapstack import api
from openmapstack.checks import geodata, methodology, presentation
from openmapstack.schema import validation_errors
from openmapstack.verify import verify_project
from tests.evals.helpers import make_workspace, minimal_project, write_project

SCHEMAS = Path(__file__).resolve().parents[1] / "openmapstack" / "schemas"


def _check_result_schema() -> dict:
    return json.loads((SCHEMAS / "check-result-v1.schema.json").read_text(encoding="utf-8"))


class EoComparabilityTests(unittest.TestCase):
    def _eo_project(self, obs_a: dict, obs_b: dict) -> dict:
        proj = minimal_project()
        proj["sources"] = {
            "s2_t1": {
                "provider": "Copernicus",
                "access": {"method": "stac", "retrieved_at": "2026-01-01T00:00:00Z"},
                "version": {"identifier": "S2A_T1"},
                "license": {"name": "Copernicus Open"},
                "rationale": "Baseline scene",
                "observation": obs_a,
            },
            "s2_t2": {
                "provider": "Copernicus",
                "access": {"method": "stac", "retrieved_at": "2026-01-01T00:00:00Z"},
                "version": {"identifier": "S2A_T2"},
                "license": {"name": "Copernicus Open"},
                "rationale": "Comparison scene",
                "observation": obs_b,
            },
        }
        return proj

    def test_comparable_scenes_pass(self) -> None:
        ws = make_workspace()
        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.09", "acquired_at": "2024-07-10"},
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.11", "acquired_at": "2025-07-18"},
        ))
        res = methodology.eo_scenes_comparable(ws)
        self.assertEqual(res.status, "passed")

    def test_season_mismatch_fails(self) -> None:
        ws = make_workspace()
        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.09", "acquired_at": "2024-05-10"},
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.11", "acquired_at": "2025-09-18"},
        ))
        res = methodology.eo_scenes_comparable(ws)
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.data["code"], "eo_season_mismatch")

    def test_processing_level_mismatch_fails(self) -> None:
        ws = make_workspace()
        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2", "processing_level": "L1C", "acquired_at": "2024-07-10"},
            {"sensor": "sentinel-2", "processing_level": "L2A", "acquired_at": "2025-07-18"},
        ))
        res = methodology.eo_scenes_comparable(ws)
        self.assertEqual((res.status, res.data["code"]), ("failed", "eo_level_mismatch"))

    def test_sentinel2_baseline_04_crossing_fails_unless_harmonized(self) -> None:
        ws = make_workspace()
        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "03.01", "acquired_at": "2021-07-10"},
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.09", "acquired_at": "2023-07-12"},
        ))
        res = methodology.eo_scenes_comparable(ws)
        self.assertEqual((res.status, res.data["code"]), ("failed", "eo_baseline_mismatch"))

        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "03.01", "acquired_at": "2021-07-10", "offset_handled": True},
            {"sensor": "sentinel-2", "processing_level": "L2A", "processing_baseline": "05.09", "acquired_at": "2023-07-12", "offset_handled": True},
        ))
        self.assertEqual(methodology.eo_scenes_comparable(ws).status, "passed")

    def test_missing_observation_axes_abstain_never_pass(self) -> None:
        ws = make_workspace()
        write_project(ws, self._eo_project(
            {"sensor": "sentinel-2"},
            {"sensor": "sentinel-2"},
        ))
        res = methodology.eo_scenes_comparable(ws)
        self.assertEqual((res.status, res.data["code"]), ("not_testable", "eo_observation_incomplete"))


class VerticalDatumTests(unittest.TestCase):
    def test_sidecar_passes_and_prose_only_fails(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / "dtm.tif").write_bytes(b"II*\x00placeholder")
        (ws / "data" / "derived" / "dtm.vertical.json").write_text(json.dumps({
            "compound_crs": "EPSG:3301+5705",
            "geoid_model": "EST-GEOID2017",
        }), encoding="utf-8")

        proj = minimal_project()
        proj["outputs"]["dtm"] = {
            "path": "data/derived/dtm.tif",
            "format": "COG (EPSG:3301)",
            "vertical_datum": {
                "crs": "EPSG:3301+5705",
                "geoid_model": "EST-GEOID2017",
                "sidecar_path": "data/derived/dtm.vertical.json",
            },
        }
        write_project(ws, proj)
        self.assertEqual(methodology.vertical_datum_recorded(ws, "dtm").status, "passed")

        # Removing sidecar fails with vertical_datum_sidecar_missing
        (ws / "data" / "derived" / "dtm.vertical.json").unlink()
        res = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((res.status, res.data["code"]), ("failed", "vertical_datum_sidecar_missing"))

        # Declaring vertical datum without sidecar_path and with unreadable binary header fails
        del proj["outputs"]["dtm"]["vertical_datum"]["sidecar_path"]
        write_project(ws, proj)
        res2 = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((res2.status, res2.data["code"]), ("failed", "vertical_datum_missing"))


class MultiplicityInterpolationPrivacyTests(unittest.TestCase):
    def test_local_stats_multiplicity_catches_uncorrected_clusters(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        csv_path = ws / "data" / "derived" / "lisa.csv"
        csv_path.write_text(
            "id,p_sim,lisa_p_fdr,lisa_q\n"
            "1,0.001,0.004,1\n"
            "2,0.030,0.090,0\n"
            "3,0.400,0.600,0\n",
            encoding="utf-8",
        )
        self.assertEqual(
            methodology.local_stats_multiplicity_corrected(ws, "data/derived/lisa.csv").status,
            "passed",
        )

        # Mutate: row 2 classified significant on raw p_sim=0.030 even though lisa_p_fdr=0.090 >= 0.05
        csv_path.write_text(
            "id,p_sim,lisa_p_fdr,lisa_q\n"
            "1,0.001,0.004,1\n"
            "2,0.030,0.090,1\n"
            "3,0.400,0.600,0\n",
            encoding="utf-8",
        )
        res = methodology.local_stats_multiplicity_corrected(ws, "data/derived/lisa.csv")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncorrected_multiplicity"))

        # Mutate: drop adjusted p-value column entirely
        csv_path.write_text("id,p_sim,lisa_q\n1,0.001,1\n2,0.030,1\n", encoding="utf-8")
        res2 = methodology.local_stats_multiplicity_corrected(ws, "data/derived/lisa.csv")
        self.assertEqual((res2.status, res2.data["code"]), ("failed", "adjusted_p_column_missing"))

    def test_interpolation_uncertainty_pairing(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / "pred.csv").write_text("cell_id,temp_c\n1,21.5\n2,22.1\n", encoding="utf-8")
        (ws / "data" / "derived" / "pred_sd.csv").write_text("cell_id,kriging_sd\n1,0.45\n2,0.82\n", encoding="utf-8")

        proj = minimal_project()
        proj["outputs"]["temp_surface"] = {
            "path": "data/derived/pred.csv",
            "kind": "table",
            "analysis_type": "interpolation",
            "uncertainty_output": "temp_sd",
        }
        proj["outputs"]["temp_sd"] = {"path": "data/derived/pred_sd.csv", "kind": "table"}
        write_project(ws, proj)
        self.assertEqual(methodology.interpolation_uncertainty_paired(ws, "temp_surface").status, "passed")

        # Remove companion declaration -> failed
        del proj["outputs"]["temp_surface"]["uncertainty_output"]
        write_project(ws, proj)
        res = methodology.interpolation_uncertainty_paired(ws, "temp_surface")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncertainty_surface_missing"))

    def test_privacy_k_anonymity_and_identifier_exposure(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        agg = ws / "data" / "derived" / "od_zones.csv"
        agg.write_text("zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,6,28.1\n", encoding="utf-8")
        self.assertEqual(
            methodology.privacy_k_anonymity(ws, "data/derived/od_zones.csv", count_column="n_objects", min_k=5).status,
            "passed",
        )

        # Violate k=5
        agg.write_text("zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,3,28.1\n", encoding="utf-8")
        res = methodology.privacy_k_anonymity(ws, "data/derived/od_zones.csv", count_column="n_objects", min_k=5)
        self.assertEqual((res.status, res.data["code"]), ("failed", "k_anonymity_violation"))

        # Expose object_id
        agg.write_text("zone_id,object_id,n_objects\nA,u01,12\n", encoding="utf-8")
        res2 = methodology.privacy_k_anonymity(ws, "data/derived/od_zones.csv", count_column="n_objects", min_k=5)
        self.assertEqual((res2.status, res2.data["code"]), ("failed", "individual_identifier_exposed"))


class SeriesBreaksAndUnitsTests(unittest.TestCase):
    def test_map_series_shared_breaks(self) -> None:
        ws = make_workspace()
        proj = minimal_project()
        proj["presentation"]["map"]["series"] = [{
            "id": "ndvi_change",
            "panels": [
                {"id": "2024", "breaks": [0.1, 0.3, 0.5, 0.7], "ramp": "YlGn"},
                {"id": "2025", "breaks": [0.1, 0.3, 0.5, 0.7], "ramp": "YlGn"},
            ],
        }]
        write_project(ws, proj)
        self.assertEqual(presentation.map_series_shared_breaks(ws).status, "passed")

        # Diverged per-date Jenks breaks
        proj["presentation"]["map"]["series"][0]["panels"][1]["breaks"] = [0.12, 0.34, 0.58, 0.79]
        write_project(ws, proj)
        res = presentation.map_series_shared_breaks(ws)
        self.assertEqual((res.status, res.data["code"]), ("failed", "series_breaks_diverged"))

    def test_metric_column_units_explicit(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        path = ws / "data" / "derived" / "parcels.csv"
        path.write_text("id,area_m2,dist_m\n1,1200.0,150.0\n", encoding="utf-8")
        self.assertEqual(geodata.metric_column_units_explicit(ws, "data/derived/parcels.csv").status, "passed")

        path.write_text("id,area,distance\n1,1200.0,150.0\n", encoding="utf-8")
        res = geodata.metric_column_units_explicit(ws, "data/derived/parcels.csv")
        self.assertEqual((res.status, res.data["code"]), ("warning", "ambiguous_metric_unit"))
        self.assertEqual(res.data["columns"], ["area", "distance"])

        # Explicit unit metadata clears the warning
        declared = [{"name": "area", "unit": "m2"}, {"name": "distance", "unit": "m"}]
        self.assertEqual(
            geodata.metric_column_units_explicit(ws, "data/derived/parcels.csv", declared_columns=declared).status,
            "passed",
        )


class ApiAndVerifyIntegrationTests(unittest.TestCase):
    def test_new_checks_are_registered_and_validate_against_result_schema(self) -> None:
        names = {d.name for d in api.list_checks()}
        for expected in (
            "methodology.eo_scenes_comparable",
            "methodology.vertical_datum_recorded",
            "methodology.local_stats_multiplicity_corrected",
            "methodology.interpolation_uncertainty_paired",
            "methodology.privacy_k_anonymity",
            "presentation.map_series_shared_breaks",
            "geodata.metric_column_units_explicit",
        ):
            self.assertIn(expected, names)
            desc = api.describe_check(expected)
            self.assertTrue(desc.fix_hint, f"missing fix_hint for {expected}")

        ws = make_workspace()
        write_project(ws, minimal_project())
        rec = api.run_check("methodology.eo_scenes_comparable", ws)
        self.assertEqual(validation_errors(rec, _check_result_schema()), [])
        self.assertEqual(rec["dimension"], "gis_correctness")

    def test_verify_auto_plans_declared_methodology_checks(self) -> None:
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / "lisa.csv").write_text("id,p_sim,lisa_p_fdr,lisa_q\n1,0.01,0.02,1\n", encoding="utf-8")
        proj = minimal_project()
        proj["sources"]["s2_b"] = {
            "provider": "Copernicus",
            "access": {"method": "stac", "retrieved_at": "2026-01-01T00:00:00Z"},
            "version": {"identifier": "S2_B"},
            "license": {"name": "Copernicus Open"},
            "rationale": "Scene B",
            "observation": {"sensor": "sentinel-2", "processing_level": "L2A", "acquired_at": "2025-07-10"},
        }
        proj["sources"]["test_source"]["observation"] = {
            "sensor": "sentinel-2", "processing_level": "L2A", "acquired_at": "2024-07-12",
        }
        proj["outputs"]["hotspots"] = {
            "path": "data/derived/lisa.csv",
            "kind": "table",
            "analysis_type": "local_spatial_stats",
            "table": {"columns": ["id", "p_sim", "lisa_p_fdr", "lisa_q"]},
        }
        proj["presentation"]["map"]["series"] = [{
            "id": "s1",
            "panels": [{"id": "p1", "breaks": [0, 1]}, {"id": "p2", "breaks": [0, 1]}],
        }]
        write_project(ws, proj)

        result = verify_project(ws / "project.yaml")
        planned = {c.name: c.result.status for c in result.checks}
        self.assertEqual(planned["methodology.eo_scenes_comparable"], "passed")
        self.assertEqual(planned["methodology.hotspots.local_stats_multiplicity_corrected"], "passed")
        self.assertEqual(planned["presentation.map_series_shared_breaks"], "passed")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
