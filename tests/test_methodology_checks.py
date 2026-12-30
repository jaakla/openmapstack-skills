"""Unit tests for executable scientific-methodology, map-series, and metric-unit checks."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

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

        # Declaring vertical datum without sidecar_path and with an unreadable binary header fails.
        # The reader is present (a stub that refuses the file), so this holds with or without rasterio;
        # a missing reader is not_testable (#291, tests/test_k_anonymity_floor.py).
        del proj["outputs"]["dtm"]["vertical_datum"]["sidecar_path"]
        write_project(ws, proj)

        def refuse(*_args, **_kwargs):
            raise OSError("not a TIFF file")

        with patch.dict(sys.modules, {"rasterio": types.SimpleNamespace(open=refuse)}):
            res2 = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((res2.status, res2.data["code"]), ("failed", "vertical_datum_missing"))


# Real WKT exported by PROJ 9.8 (pyproj 3.8): the Estonian grid with two different vertical datums.
_EST97_WKT1 = (
    'PROJCS["Estonian Coordinate System of 1997",GEOGCS["EST97",DATUM["Estonia_1997",SPHEROID["GRS 1980",6378137,'
    '298.257222101,AUTHORITY["EPSG","7019"]],AUTHORITY["EPSG","6180"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
    'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4180"]],'
    'PROJECTION["Lambert_Conformal_Conic_2SP"],PARAMETER["latitude_of_origin",57.5175539305556],'
    'PARAMETER["central_meridian",24],PARAMETER["standard_parallel_1",59.3333333333333],'
    'PARAMETER["standard_parallel_2",58],PARAMETER["false_easting",500000],PARAMETER["false_northing",6375000],'
    'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AUTHORITY["EPSG","3301"]]'
)
_BALTIC_1977_WKT1 = (
    'VERT_CS["Baltic 1977 height",VERT_DATUM["Baltic 1977",2005,AUTHORITY["EPSG","5105"]],'
    'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP],AUTHORITY["EPSG","5705"]]'
)
_EGM2008_WKT1 = (
    'VERT_CS["EGM2008 height",VERT_DATUM["EGM2008 geoid",2005,AUTHORITY["EPSG","1027"]],'
    'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP],AUTHORITY["EPSG","3855"]]'
)
WKT1_BALTIC = f'COMPD_CS["Estonian Coordinate System of 1997 + Baltic 1977 height",{_EST97_WKT1},{_BALTIC_1977_WKT1}]'
WKT1_EGM2008 = f'COMPD_CS["Estonian Coordinate System of 1997 + EGM2008 height",{_EST97_WKT1},{_EGM2008_WKT1}]'
# WKT2 records a geoid model inside the vertical CRS; PROJ keeps GEOIDMODEL on a round trip.
WKT2_EH2000_GEOID = (
    'VERTCRS["EH2000 height",VDATUM["European Vertical Reference Frame 2007 Estonia"],CS[vertical,1],'
    'AXIS["gravity-related height (H)",up,LENGTHUNIT["metre",1]],GEOIDMODEL["EST-GEOID2017"],ID["EPSG",9663]]'
)


class VerticalDatumHeaderTests(unittest.TestCase):
    """An embedded vertical CRS passes only when it matches the declaration (#217 review)."""

    def _check(self, compound_wkt: str, vertical_wkt: str, crs: str, geoid: str | None = None):
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / "points.laz").write_bytes(b"LASF placeholder")
        proj = minimal_project()
        vdatum = {"crs": crs}
        if geoid:
            vdatum["geoid_model"] = geoid
        proj["outputs"]["points"] = {"path": "data/derived/points.laz", "format": "LAZ", "vertical_datum": vdatum}
        write_project(ws, proj)
        # The shape `pdal info --metadata` prints: the same CRS as several strings.
        metadata = {"filename": "points.laz", "metadata": {
            "comp_spatialreference": compound_wkt,
            "srs": {"compoundwkt": compound_wkt, "wkt": compound_wkt, "vertical": vertical_wkt, "units": {"vertical": "metre"}},
        }}
        pdal = subprocess.CompletedProcess(["pdal"], 0, stdout=json.dumps(metadata), stderr="")
        with patch.object(methodology.subprocess, "run", return_value=pdal):
            return methodology.vertical_datum_recorded(ws, "points")

    def test_matching_embedded_vertical_crs_passes_with_what_the_header_records(self) -> None:
        res = self._check(WKT1_BALTIC, _BALTIC_1977_WKT1, "EPSG:3301+5705")
        self.assertEqual(res.status, "passed", res.detail)
        self.assertEqual(res.data["vertical_crs"], "EPSG:5705")

    def test_different_embedded_vertical_datum_fails(self) -> None:
        res = self._check(WKT1_EGM2008, _EGM2008_WKT1, "EPSG:3301+5705")
        self.assertEqual((res.status, res.data["code"]), ("failed", "vertical_datum_mismatch"), res.detail)
        self.assertIn("EPSG:3855", res.detail)

    def test_declared_geoid_model_missing_from_the_header_fails(self) -> None:
        # WKT1 has no geoid-model element, so the header cannot record EST-GEOID2017.
        res = self._check(WKT1_BALTIC, _BALTIC_1977_WKT1, "EPSG:3301+5705", geoid="EST-GEOID2017")
        self.assertEqual((res.status, res.data["code"]), ("failed", "geoid_model_missing"), res.detail)

    def test_wkt2_geoid_model_in_the_header_satisfies_the_declaration(self) -> None:
        res = self._check(WKT2_EH2000_GEOID, WKT2_EH2000_GEOID, "EPSG:3301+9663", geoid="EST-GEOID2017")
        self.assertEqual(res.status, "passed", res.detail)
        self.assertEqual((res.data["vertical_crs"], res.data["geoid_model"]), ("EPSG:9663", "EST-GEOID2017"))
        res = self._check(WKT2_EH2000_GEOID, WKT2_EH2000_GEOID, "EPSG:3301+9663", geoid="EGM2008")
        self.assertEqual((res.status, res.data["code"]), ("failed", "geoid_model_missing"), res.detail)

    def test_a_code_the_header_cannot_be_compared_with_is_not_testable(self) -> None:
        # EPSG:9286 is a compound CRS; a header carrying only its vertical part does not prove or disprove it.
        res = self._check(_BALTIC_1977_WKT1, _BALTIC_1977_WKT1, "EPSG:9286")
        self.assertEqual((res.status, res.data["code"]), ("not_testable", "vertical_datum_unverified"), res.detail)

    def test_a_compound_crs_without_a_vertical_part_is_not_a_vertical_datum(self) -> None:
        res = self._check(f'COMPD_CS["grid + local",{_EST97_WKT1},LOCAL_CS["site"]]', "", "EPSG:3301+5705")
        self.assertEqual((res.status, res.data["code"]), ("failed", "vertical_datum_missing"), res.detail)

    def test_geotiff_tags_compare_only_the_vertical_code(self) -> None:
        # In EPSG:3301+5705 the horizontal 3301 must not make EPSG:3301+3855 look like a match.
        identity = methodology._embedded_vertical_identity({"texts": [], "tags": {"vertical_crs": "EPSG:3301+5705"}})
        self.assertEqual(methodology._match_vertical_crs("EPSG:3301+5705", identity), "match")
        self.assertEqual(methodology._match_vertical_crs("EPSG:3301+3855", identity), "mismatch")
        identity = methodology._embedded_vertical_identity({"texts": [], "tags": {"vertical_crs": "EPSG:5705"}})
        self.assertEqual(methodology._match_vertical_crs("EPSG:3301+5705", identity), "match")

    @unittest.skipUnless(importlib.util.find_spec("rasterio"), "rasterio is not installed")
    def test_geotiff_header_is_compared_with_the_declaration(self) -> None:
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        with rasterio.open(ws / "data" / "derived" / "dtm.tif", "w", driver="GTiff", width=2, height=2, count=1,
                           dtype="float32", crs="EPSG:3301+5705", transform=from_origin(650000, 6470000, 1, 1)) as dst:
            dst.write(np.ones((1, 2, 2), dtype="float32"))
        proj = minimal_project()
        proj["outputs"]["dtm"] = {"path": "data/derived/dtm.tif", "format": "GeoTIFF",
                                  "vertical_datum": {"crs": "EPSG:3301+5705"}}
        write_project(ws, proj)
        self.assertEqual(methodology.vertical_datum_recorded(ws, "dtm").status, "passed")
        proj["outputs"]["dtm"]["vertical_datum"]["crs"] = "EPSG:3301+3855"
        write_project(ws, proj)
        res = methodology.vertical_datum_recorded(ws, "dtm")
        self.assertEqual((res.status, res.data["code"]), ("failed", "vertical_datum_mismatch"), res.detail)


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


class UncertaintyCorrespondenceTests(unittest.TestCase):
    """The uncertainty table must cover the prediction's cells, not only as many rows (#217 review)."""

    def _check(self, prediction: str, uncertainty: str, suffix: str = ".csv"):
        ws = make_workspace()
        (ws / "data" / "derived").mkdir(parents=True, exist_ok=True)
        (ws / "data" / "derived" / f"pred{suffix}").write_text(prediction, encoding="utf-8")
        (ws / "data" / "derived" / f"pred_sd{suffix}").write_text(uncertainty, encoding="utf-8")
        proj = minimal_project()
        proj["outputs"]["temp_surface"] = {"path": f"data/derived/pred{suffix}", "kind": "table",
                                           "analysis_type": "interpolation", "uncertainty_output": "temp_sd"}
        proj["outputs"]["temp_sd"] = {"path": f"data/derived/pred_sd{suffix}", "kind": "table"}
        write_project(ws, proj)
        return methodology.interpolation_uncertainty_paired(ws, "temp_surface")

    def test_same_cells_in_another_order_pass(self) -> None:
        res = self._check("cell_id,temp_c\n1,21.5\n2,22.1\n3,20.8\n", "cell_id,kriging_sd\n3,0.61\n1,0.45\n2,0.82\n")
        self.assertEqual(res.status, "passed", res.detail)
        self.assertEqual(res.data["matched_on"], "cell id column 'cell_id'")

    def test_integer_and_float_cell_ids_are_the_same_cells(self) -> None:
        res = self._check("cell_id,temp_c\n1,21.5\n2,22.1\n", "cell_id,kriging_sd\n2.0,0.82\n1.0,0.45\n")
        self.assertEqual(res.status, "passed", res.detail)

    def test_other_cells_with_the_same_row_count_fail(self) -> None:
        res = self._check("cell_id,temp_c\n1,21.5\n2,22.1\n3,20.8\n", "cell_id,kriging_sd\n4,0.45\n5,0.82\n6,0.61\n")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncertainty_grid_mismatch"), res.detail)
        self.assertEqual(res.data["unmatched_cells"], 3)
        self.assertIn("e.g. 1, 2, 3", res.detail)

    def test_duplicated_cells_fail_even_when_the_id_sets_agree(self) -> None:
        res = self._check("cell_id,temp_c\n1,21.5\n2,22.1\n2,20.8\n", "cell_id,kriging_sd\n1,0.45\n1,0.82\n2,0.61\n")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncertainty_grid_mismatch"), res.detail)

    def test_no_shared_cell_id_or_geometry_is_not_testable(self) -> None:
        res = self._check("station,temp_c\na,21.5\nb,22.1\n", "kriging_sd\n0.45\n0.82\n")
        self.assertEqual((res.status, res.data["code"]), ("not_testable", "uncertainty_correspondence_unknown"), res.detail)

    def test_missing_cell_ids_are_not_testable(self) -> None:
        res = self._check("cell_id,temp_c\n1,21.5\n,22.1\n", "cell_id,kriging_sd\n1,0.45\n,0.82\n")
        self.assertEqual((res.status, res.data["code"]), ("not_testable", "uncertainty_correspondence_unknown"), res.detail)

    def test_degenerate_uncertainty_still_fails_before_correspondence_is_considered(self) -> None:
        res = self._check("station,temp_c\na,21.5\nb,22.1\n", "kriging_sd\n0.5\n0.5\n")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncertainty_degenerate"), res.detail)

    def test_cells_are_matched_on_geometry_without_a_cell_id(self) -> None:
        def points(values: list[tuple[float, float, str, float]]) -> str:
            return json.dumps({"type": "FeatureCollection", "features": [
                {"type": "Feature", "properties": {name: value}, "geometry": {"type": "Point", "coordinates": [x, y]}}
                for x, y, name, value in values]})

        prediction = points([(26.70, 58.37, "temp_c", 21.5), (26.71, 58.37, "temp_c", 22.1)])
        same = points([(26.71, 58.37, "kriging_sd", 0.82), (26.70, 58.37, "kriging_sd", 0.45)])
        shifted = points([(26.70, 58.37, "kriging_sd", 0.45), (26.72, 58.37, "kriging_sd", 0.82)])
        res = self._check(prediction, same, ".geojson")
        self.assertEqual((res.status, res.data["matched_on"]), ("passed", "geometry"), res.detail)
        res = self._check(prediction, shifted, ".geojson")
        self.assertEqual((res.status, res.data["code"]), ("failed", "uncertainty_grid_mismatch"), res.detail)
        self.assertEqual(res.data["unmatched_cells"], 1)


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
