"""Clean-rerun comparison for declared GeoTIFF outputs (`rerun.rasters_semantically_equal`)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack import api
from openmapstack.checks import passed
from openmapstack.checks import rerun as rerun_checks
from openmapstack.cli import main
from openmapstack.verify import CheckRun, GEODATA_SUFFIXES, RASTER_SUFFIXES, VerifyResult, verify_project
from tests.evals.helpers import make_workspace, minimal_project, write_project

REPO_ROOT = Path(__file__).resolve().parents[1]


class RerunRasterNoDependencyTests(unittest.TestCase):
    """Tests that run everywhere, without requiring rasterio to be installed."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="openmapstack-rerun-raster-")
        self.addCleanup(self.temp.cleanup)
        self.original = Path(self.temp.name) / "original"
        self.rerun = Path(self.temp.name) / "rerun"
        self.original.mkdir()
        self.rerun.mkdir()

    def test_raster_suffixes_stay_out_of_geodata_suffixes(self) -> None:
        self.assertEqual(RASTER_SUFFIXES, {".tif", ".tiff"})
        self.assertTrue(RASTER_SUFFIXES.isdisjoint(GEODATA_SUFFIXES))

    def test_missing_rasterio_is_not_testable_and_names_raster_extra(self) -> None:
        (self.original / "dem.tif").write_bytes(b"geotiff-original")
        (self.rerun / "dem.tif").write_bytes(b"geotiff-rerun-different-bytes")
        with patch.dict(sys.modules, {"rasterio": None}):
            result = rerun_checks.rasters_semantically_equal(
                self.original, str(self.rerun), ["dem.tif"]
            )
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data.get("code"), "raster_reader_missing")
        self.assertIn("openmapstack[raster]", result.detail)
        self.assertIn("needs Python 3.12 or newer", result.detail)

    def test_byte_identical_files_pass_without_rasterio(self) -> None:
        payload = b"identical-geotiff-bytes"
        (self.original / "dem.tif").write_bytes(payload)
        (self.rerun / "dem.tif").write_bytes(payload)
        with patch.dict(sys.modules, {"rasterio": None}):
            result = rerun_checks.rasters_semantically_equal(
                self.original, str(self.rerun), ["dem.tif"]
            )
        self.assertEqual(result.status, "passed", result.detail)

    def test_byte_identical_files_with_gdal_sidecar_skip_shortcut_without_rasterio(self) -> None:
        payload = b"identical-geotiff-bytes"
        for suffix in (".msk", ".aux.xml"):
            for side_name, side_dir in (("original", self.original), ("rerun", self.rerun)):
                with self.subTest(suffix=suffix, side=side_name):
                    name = f"sidecar_{side_name}_{suffix.strip('.').replace('.', '_')}.tif"
                    (self.original / name).write_bytes(payload)
                    (self.rerun / name).write_bytes(payload)
                    (side_dir / f"{name}{suffix}").write_bytes(b"sidecar-data")
                    with patch.dict(sys.modules, {"rasterio": None}):
                        result = rerun_checks.rasters_semantically_equal(
                            self.original, str(self.rerun), [name]
                        )
                    self.assertEqual(result.status, "not_testable", result.detail)
                    self.assertEqual(result.data.get("code"), "raster_reader_missing")

    def test_raster_ci_workflow_triggers_on_packaging_and_api_changes(self) -> None:
        workflow = yaml.safe_load(
            (REPO_ROOT / ".github/workflows/raster-examples.yml").read_text(encoding="utf-8")
        )
        on_block = workflow.get("on") or workflow.get(True) or {}
        paths = set(on_block["pull_request"]["paths"])
        for required in (
            "pyproject.toml",
            "openmapstack/api.py",
            "openmapstack/checks/rerun.py",
            "openmapstack/verify.py",
            "tests/test_rerun_raster.py",
        ):
            self.assertIn(required, paths)

    def test_missing_rerun_workspace_is_not_testable(self) -> None:
        (self.original / "dem.tif").write_bytes(b"tif")
        result = rerun_checks.rasters_semantically_equal(
            self.original, str(Path(self.temp.name) / "absent"), ["dem.tif"]
        )
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data.get("code"), "rerun_workspace_missing")

    def test_missing_output_file_fails(self) -> None:
        (self.original / "dem.tif").write_bytes(b"tif")
        result = rerun_checks.rasters_semantically_equal(
            self.original, str(self.rerun), ["dem.tif"]
        )
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_missing")
        self.assertEqual(result.data.get("missing"), ["dem.tif"])

    def test_check_is_listed_in_public_api_and_cli_catalogue(self) -> None:
        descriptor = api.describe_check("rerun.rasters_semantically_equal")
        self.assertEqual(descriptor.dimension, "rerun_success")
        self.assertTrue(descriptor.oracle_free)
        self.assertTrue(descriptor.summary)
        self.assertTrue(descriptor.fix_hint)
        by_name = {param.name: param for param in descriptor.parameters}
        self.assertTrue(by_name["rerun_workspace"].required)
        self.assertTrue(by_name["paths"].required)
        self.assertFalse(by_name["project_dir"].required)
        self.assertEqual(by_name["project_dir"].default, ".")

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["checks", "--json"])
        self.assertEqual(code, 0, err.getvalue())
        catalogue = json.loads(out.getvalue())
        entries = {entry["name"]: entry for entry in catalogue["checks"]}
        self.assertIn("rerun.rasters_semantically_equal", entries)
        self.assertTrue(entries["rerun.rasters_semantically_equal"]["summary"])

        (self.original / "dem.tif").write_bytes(b"a")
        (self.rerun / "dem.tif").write_bytes(b"b")
        with patch.dict(sys.modules, {"rasterio": None}):
            record = api.run_check(
                "rerun.rasters_semantically_equal",
                self.original,
                {"rerun_workspace": str(self.rerun), "paths": ["dem.tif"]},
            )
        self.assertEqual((record["status"], record["code"]), ("not_testable", "raster_reader_missing"))

    def test_verify_plans_raster_and_vector_checks_independently_and_keeps_geodata_not_testable(self) -> None:
        workspace = make_workspace()
        project = minimal_project()
        project["outputs"] = {
            "parcels": {"path": "data/derived/parcels.geojson", "format": "GeoJSON (EPSG:4326)", "generated_by": "export"},
            "dem": {"path": "data/derived/dem.TIFF", "format": "GeoTIFF (EPSG:3301)", "generated_by": "export"},
        }
        write_project(workspace, project)
        (workspace / "data/derived").mkdir(parents=True, exist_ok=True)
        geojson = json.dumps({"type": "FeatureCollection", "features": []})
        (workspace / "data/derived/parcels.geojson").write_text(geojson, encoding="utf-8")
        (workspace / "data/derived/dem.TIFF").write_bytes(b"original-tiff")

        def mock_rerun(project_root: Path, rerun_root: Path, timeout_s: float, **kwargs) -> dict[str, str]:
            shutil.copytree(project_root, rerun_root, dirs_exist_ok=True)
            (rerun_root / "data/derived/dem.TIFF").write_bytes(b"rerun-tiff-different-bytes")
            return {"status": "passed"}

        with (
            patch("openmapstack.verify.perform_clean_rerun", side_effect=mock_rerun),
            patch.dict(sys.modules, {"rasterio": None}),
        ):
            result = verify_project(workspace / "project.yaml", rerun=True)

        raster_rerun = next(run for run in result.checks if run.name == "rerun.rasters_semantically_equal")
        vector_rerun = next(run for run in result.checks if run.name == "rerun.outputs_semantically_equal")
        geodata_tif = next(
            run
            for run in result.checks
            if run.name == "geodata.geometry_all_valid" and run.args.get("path") == "data/derived/dem.TIFF"
        )

        self.assertEqual(raster_rerun.args["paths"], ["data/derived/dem.TIFF"])
        self.assertEqual(
            (raster_rerun.result.status, raster_rerun.result.data.get("code")),
            ("not_testable", "raster_reader_missing"),
        )
        self.assertEqual(vector_rerun.args["paths"], ["data/derived/parcels.geojson"])
        self.assertEqual(vector_rerun.result.status, "passed", vector_rerun.result.detail)
        self.assertEqual(
            (geodata_tif.result.status, geodata_tif.result.data.get("code")),
            ("not_testable", "unsupported_format"),
        )
        self.assertEqual(api.validate_verify_result(result.to_dict()), [])


@unittest.skipUnless(
    os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
    "optional raster runtime not selected (set OPENMAPSTACK_RASTER_TESTS=1)",
)
class RerunRasterTests(unittest.TestCase):
    """Real GeoTIFF comparison tests requiring rasterio and numpy."""

    @classmethod
    def setUpClass(cls) -> None:
        # Missing packages are failures when this integration is selected.
        global np, rasterio, Affine
        import numpy as np
        import rasterio
        from affine import Affine

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="openmapstack-rerun-raster-rio-")
        self.addCleanup(self.temp.cleanup)
        self.original = Path(self.temp.name) / "original"
        self.rerun = Path(self.temp.name) / "rerun"
        self.original.mkdir()
        self.rerun.mkdir()
        self.base_transform = Affine(10.0, 0.0, 660000.0, 0.0, -10.0, 6470000.0)

    def _write_tif(
        self,
        path: Path,
        data,
        *,
        crs: str | None = "EPSG:3301",
        transform=None,
        nodata=-9999,
        scales=None,
        offsets=None,
        mask=None,
        internal_mask: bool = False,
        compress: str | None = None,
        tiled: bool = False,
        blockxsize: int | None = None,
        blockysize: int | None = None,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        arr = np.asarray(data)
        if arr.ndim == 2:
            arr = arr[np.newaxis, :, :]
        count, height, width = arr.shape
        profile: dict[str, object] = {
            "driver": "GTiff",
            "width": width,
            "height": height,
            "count": count,
            "dtype": str(arr.dtype),
            "crs": crs,
            "transform": self.base_transform if transform is None else transform,
            "nodata": nodata,
        }
        if compress is not None:
            profile["compress"] = compress
        if tiled:
            profile["tiled"] = True
            profile["blockxsize"] = 16 if blockxsize is None else blockxsize
            profile["blockysize"] = 16 if blockysize is None else blockysize
        env = rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True) if internal_mask else nullcontext()
        with env:
            with rasterio.open(path, "w", **profile) as dst:
                dst.write(arr)
                if scales is not None:
                    dst.scales = tuple(scales)
                if offsets is not None:
                    dst.offsets = tuple(offsets)
                if mask is not None:
                    dst.write_mask(mask)
        return path

    def _int16_grid(self, *, bands: int = 1, height: int = 8, width: int = 8):
        base = np.arange(bands * height * width, dtype="int16").reshape((bands, height, width))
        base[:, 0, 0] = -9999
        return base

    def _float32_grid(self, *, bands: int = 2, height: int = 8, width: int = 8):
        base = (np.arange(bands * height * width, dtype="float32").reshape((bands, height, width)) * 0.25)
        base[0, 1, 2] = np.nan
        if bands > 1:
            base[1, 3, 4] = np.nan
        return base

    def _check(self, name: str = "dem.tif"):
        return rerun_checks.rasters_semantically_equal(
            self.original, str(self.rerun), [name]
        )

    # -- pass cases

    def test_same_pixels_with_different_compression_and_tiling_pass(self) -> None:
        for label, data, nodata in (
            ("int16_1band", self._int16_grid(bands=1), -9999),
            ("float32_2band", self._float32_grid(bands=2), -9999.0),
        ):
            with self.subTest(case=label):
                name = f"{label}.tif"
                left = self._write_tif(self.original / name, data, nodata=nodata)
                right = self._write_tif(
                    self.rerun / name, data, nodata=nodata, compress="DEFLATE", tiled=True
                )
                self.assertNotEqual(left.read_bytes(), right.read_bytes())
                result = self._check(name)
                self.assertEqual(result.status, "passed", result.detail)

    def test_nan_pixels_and_nan_nodata_pass_when_equal(self) -> None:
        data = self._float32_grid(bands=2)
        left = self._write_tif(self.original / "nan.tif", data, nodata=np.nan)
        right = self._write_tif(self.rerun / "nan.tif", data, nodata=np.nan, compress="DEFLATE")
        self.assertNotEqual(left.read_bytes(), right.read_bytes())
        result = self._check("nan.tif")
        self.assertEqual(result.status, "passed", result.detail)

    def test_byte_identical_geotiffs_pass_without_opening_rasterio(self) -> None:
        left = self._write_tif(self.original / "same.tif", self._int16_grid())
        shutil.copyfile(left, self.rerun / "same.tif")
        with patch.object(rasterio, "open", side_effect=AssertionError("must not open byte-identical files")):
            result = self._check("same.tif")
        self.assertEqual(result.status, "passed", result.detail)

    def test_same_scale_offset_and_internal_mask_pass_across_compression(self) -> None:
        data = np.arange(64, dtype="int16").reshape((1, 8, 8))
        mask = np.full((8, 8), 255, dtype="uint8")
        mask[0:2, 0:2] = 0
        left = self._write_tif(
            self.original / "cal.tif",
            data,
            nodata=None,
            scales=(0.25,),
            offsets=(-10.0,),
            mask=mask,
            internal_mask=True,
        )
        right = self._write_tif(
            self.rerun / "cal.tif",
            data,
            nodata=None,
            scales=(0.25,),
            offsets=(-10.0,),
            mask=mask,
            internal_mask=True,
            compress="DEFLATE",
        )
        self.assertNotEqual(left.read_bytes(), right.read_bytes())
        result = self._check("cal.tif")
        self.assertEqual(result.status, "passed", result.detail)

    def test_different_stored_values_under_masked_invalid_pixels_pass(self) -> None:
        mask = np.full((8, 8), 255, dtype="uint8")
        mask[0:2, 0:2] = 0
        int_left = np.arange(64, dtype="int16").reshape((1, 8, 8))
        int_right = int_left.copy()
        int_right[0, 0:2, 0:2] = 999
        flt_left = (np.arange(64, dtype="float32").reshape((1, 8, 8)) * 0.5)
        flt_right = flt_left.copy()
        flt_right[0, 0:2, 0:2] = 999.25

        for label, left_arr, right_arr in (
            ("int16", int_left, int_right),
            ("float32", flt_left, flt_right),
        ):
            with self.subTest(dtype=label):
                name = f"masked_invalid_{label}.tif"
                self._write_tif(
                    self.original / name, left_arr, nodata=None, mask=mask, internal_mask=True
                )
                self._write_tif(
                    self.rerun / name, right_arr, nodata=None, mask=mask, internal_mask=True
                )
                result = self._check(name)
                self.assertEqual(result.status, "passed", result.detail)

    # -- fail cases (each compared property has its own test)

    def test_one_changed_pixel_fails_for_int_and_float_with_band_and_count(self) -> None:
        # int16 single band, one changed pixel
        int_orig = self._int16_grid(bands=1)
        int_rerun = int_orig.copy()
        int_rerun[0, 4, 5] += 1
        self._write_tif(self.original / "int.tif", int_orig, nodata=-9999)
        self._write_tif(self.rerun / "int.tif", int_rerun, nodata=-9999)
        int_res = self._check("int.tif")
        self.assertEqual(int_res.status, "failed", int_res.detail)
        self.assertEqual(int_res.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            int_res.data.get("evidence"),
            {"int.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )

        # float32 two bands with shared NaNs; change one finite pixel in band 2
        flt_orig = self._float32_grid(bands=2)
        flt_rerun = flt_orig.copy()
        flt_rerun[1, 0, 0] = 999.5
        self._write_tif(self.original / "flt.tif", flt_orig, nodata=np.nan)
        self._write_tif(self.rerun / "flt.tif", flt_rerun, nodata=np.nan)
        flt_res = self._check("flt.tif")
        self.assertEqual(flt_res.status, "failed", flt_res.detail)
        self.assertEqual(flt_res.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            flt_res.data.get("evidence"),
            {"flt.tif": {"property": "pixels", "band": 2, "differing_pixels": 1}},
        )

        # float32 where a NaN nodata pixel becomes finite -> validity mask changed
        nan_rerun = flt_orig.copy()
        nan_rerun[0, 1, 2] = 0.0
        self._write_tif(self.original / "nan_diff.tif", flt_orig, nodata=np.nan)
        self._write_tif(self.rerun / "nan_diff.tif", nan_rerun, nodata=np.nan)
        nan_res = self._check("nan_diff.tif")
        self.assertEqual(nan_res.status, "failed", nan_res.detail)
        self.assertEqual(
            nan_res.data.get("evidence"),
            {"nan_diff.tif": {"property": "mask", "band": 1, "differing_pixels": 1}},
        )

        # float32 where a valid NaN pixel (nodata=-9999.0) becomes finite while another valid NaN stays NaN
        valid_nan_orig = flt_orig.copy()
        valid_nan_orig[0, 2, 2] = np.nan
        valid_nan_rerun = valid_nan_orig.copy()
        valid_nan_rerun[0, 1, 2] = 0.0
        self._write_tif(self.original / "nan_valid_diff.tif", valid_nan_orig, nodata=-9999.0)
        self._write_tif(self.rerun / "nan_valid_diff.tif", valid_nan_rerun, nodata=-9999.0)
        valid_nan_res = self._check("nan_valid_diff.tif")
        self.assertEqual(valid_nan_res.status, "failed", valid_nan_res.detail)
        self.assertEqual(
            valid_nan_res.data.get("evidence"),
            {"nan_valid_diff.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )

    def test_valid_pixel_change_ignores_differing_values_under_invalid_mask(self) -> None:
        mask = np.full((8, 8), 255, dtype="uint8")
        mask[0:2, 0:2] = 0  # 4 invalid pixels
        left = np.arange(64, dtype="int16").reshape((1, 8, 8))
        right = left.copy()
        right[0, 0:2, 0:2] = 999  # 4 differing stored values under invalid mask
        right[0, 5, 6] += 1  # 1 differing valid pixel
        self._write_tif(self.original / "valid_diff.tif", left, nodata=None, mask=mask, internal_mask=True)
        self._write_tif(self.rerun / "valid_diff.tif", right, nodata=None, mask=mask, internal_mask=True)
        result = self._check("valid_diff.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"valid_diff.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )

    def test_smallest_float32_step_fails_with_zero_tolerance(self) -> None:
        left = np.ones((1, 8, 8), dtype="float32")
        right = left.copy()
        right[0, 3, 4] = np.nextafter(np.float32(1.0), np.float32(2.0))
        self.assertNotEqual(left[0, 3, 4], right[0, 3, 4])
        self._write_tif(self.original / "ulp.tif", left, nodata=-9999.0)
        self._write_tif(self.rerun / "ulp.tif", right, nodata=-9999.0)
        result = self._check("ulp.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"ulp.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )

    def test_several_changed_pixels_in_later_integer_band_reports_exact_band_and_count(self) -> None:
        left = self._int16_grid(bands=3)
        right = left.copy()
        for row, col in ((1, 1), (2, 3), (4, 5), (6, 2), (7, 7)):
            right[2, row, col] += 10
        self._write_tif(self.original / "multi_int.tif", left, nodata=-9999)
        self._write_tif(self.rerun / "multi_int.tif", right, nodata=-9999)
        result = self._check("multi_int.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"multi_int.tif": {"property": "pixels", "band": 3, "differing_pixels": 5}},
        )

    def test_shifted_origin_fails_with_transform_property(self) -> None:
        data = self._int16_grid()
        shifted = Affine(10.0, 0.0, 660010.0, 0.0, -10.0, 6470000.0)
        self._write_tif(self.original / "dem.tif", data, transform=self.base_transform)
        self._write_tif(self.rerun / "dem.tif", data, transform=shifted)
        result = self._check("dem.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(result.data["evidence"]["dem.tif"]["property"], "transform")

    def test_non_finite_transform_fails_with_strict_json_evidence(self) -> None:
        # #195: a NaN or infinite transform fails, and its evidence must stay valid JSON.
        data = self._int16_grid()
        nan_origin = Affine(10.0, 0.0, float("nan"), 0.0, -10.0, 6470000.0)
        inf_origin = Affine(10.0, 0.0, float("inf"), 0.0, -10.0, 6470000.0)
        for label, left, right, expected in (
            ("nan_both", nan_origin, nan_origin, (["NaN"], ["NaN"])),
            ("inf_vs_finite", inf_origin, self.base_transform, (["Infinity"], [660000.0])),
        ):
            with self.subTest(case=label):
                name = f"{label}.tif"
                self._write_tif(self.original / name, data, transform=left)
                self._write_tif(self.rerun / name, data, transform=right, compress="DEFLATE")
                result = self._check(name)
                self.assertEqual(result.status, "failed", result.detail)
                evidence = result.data["evidence"][name]
                self.assertEqual(evidence["property"], "transform")
                self.assertEqual((evidence["original"][2:3], evidence["rerun"][2:3]), expected)
                json.dumps(result.data["evidence"], allow_nan=False)

    def test_complex_pixels_with_nan_pass_across_recompression_and_a_changed_part_fails(self) -> None:
        # #195: complex64 pixels compare their real and imaginary parts, NaN equal to NaN.
        data = (np.arange(64, dtype="float32") + 1j * np.arange(64, dtype="float32")).astype("complex64")
        data = data.reshape((1, 8, 8))
        data[0, 1, 1] = complex(float("nan"), 2.0)
        data[0, 2, 2] = complex(float("nan"), float("nan"))
        left = self._write_tif(self.original / "radar.tif", data, nodata=None)
        right = self._write_tif(self.rerun / "radar.tif", data, nodata=None, compress="DEFLATE")
        self.assertNotEqual(left.read_bytes(), right.read_bytes())
        result = self._check("radar.tif")
        self.assertEqual(result.status, "passed", result.detail)

        changed = data.copy()
        changed[0, 3, 3] = complex(changed[0, 3, 3].real, changed[0, 3, 3].imag + 1)  # imaginary part only
        changed[0, 1, 1] = complex(float("nan"), 3.0)  # finite part next to a NaN part
        self._write_tif(self.rerun / "radar.tif", changed, nodata=None, compress="DEFLATE")
        result = self._check("radar.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data["evidence"]["radar.tif"],
                         {"property": "pixels", "band": 1, "differing_pixels": 2})

    def test_different_crs_fails_with_crs_property(self) -> None:
        data = self._int16_grid()
        for other_crs in ("EPSG:32635", None):
            with self.subTest(other_crs=other_crs):
                name = f"crs_{other_crs or 'none'}.tif".replace(":", "_")
                self._write_tif(self.original / name, data, crs="EPSG:3301")
                self._write_tif(self.rerun / name, data, crs=other_crs)
                result = self._check(name)
                self.assertEqual(result.status, "failed", result.detail)
                self.assertEqual(result.data.get("code"), "output_semantically_changed")
                self.assertEqual(result.data["evidence"][name]["property"], "crs")

    def test_different_width_fails_with_width_property(self) -> None:
        self._write_tif(self.original / "dem.tif", self._int16_grid(height=8, width=8))
        self._write_tif(self.rerun / "dem.tif", self._int16_grid(height=8, width=9))
        result = self._check("dem.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(result.data["evidence"]["dem.tif"]["property"], "width")

    def test_different_height_fails_with_height_property(self) -> None:
        self._write_tif(self.original / "dem.tif", self._int16_grid(height=8, width=8))
        self._write_tif(self.rerun / "dem.tif", self._int16_grid(height=9, width=8))
        result = self._check("dem.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(result.data["evidence"]["dem.tif"]["property"], "height")

    def test_different_band_count_fails_with_count_property(self) -> None:
        self._write_tif(self.original / "dem.tif", self._int16_grid(bands=1))
        self._write_tif(self.rerun / "dem.tif", self._int16_grid(bands=2))
        result = self._check("dem.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(result.data["evidence"]["dem.tif"]["property"], "count")

    def test_different_dtype_with_same_pixel_values_fails_with_dtypes_property(self) -> None:
        int16_data = self._int16_grid(bands=1)
        int32_data = int16_data.astype("int32")
        self._write_tif(self.original / "dem.tif", int16_data, nodata=-9999)
        self._write_tif(self.rerun / "dem.tif", int32_data, nodata=-9999)
        result = self._check("dem.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(result.data["evidence"]["dem.tif"]["property"], "dtypes")

    def test_different_nodata_with_same_pixels_fails_with_nodatavals_property(self) -> None:
        int_data = np.arange(64, dtype="int16").reshape((1, 8, 8))
        for label, data, left_nd, right_nd in (
            ("int_changed", int_data, -9999, -9998),
            ("none_vs_val", int_data, None, -9999),
            ("nan_vs_val", int_data.astype("float32"), np.nan, -9999.0),
        ):
            with self.subTest(case=label):
                name = f"{label}.tif"
                self._write_tif(self.original / name, data, nodata=left_nd)
                self._write_tif(self.rerun / name, data, nodata=right_nd)
                result = self._check(name)
                self.assertEqual(result.status, "failed", result.detail)
                self.assertEqual(result.data.get("code"), "output_semantically_changed")
                self.assertEqual(result.data["evidence"][name]["property"], "nodatavals")
                # Evidence must be strict JSON (no bare NaN token).
                json.dumps(result.data["evidence"], allow_nan=False)

    def test_infinite_nodata_encodes_as_strict_json_strings(self) -> None:
        data = np.arange(64, dtype="float32").reshape((1, 8, 8))
        # Equal infinite nodata with different compression passes.
        left_eq = self._write_tif(self.original / "inf_eq.tif", data, nodata=float("inf"))
        right_eq = self._write_tif(
            self.rerun / "inf_eq.tif", data, nodata=float("inf"), compress="DEFLATE"
        )
        self.assertNotEqual(left_eq.read_bytes(), right_eq.read_bytes())
        self.assertEqual(self._check("inf_eq.tif").status, "passed")

        # Differing infinite nodata produces strict JSON strings, never bare Infinity/-Infinity.
        self._write_tif(self.original / "inf_diff.tif", data, nodata=float("inf"))
        self._write_tif(self.rerun / "inf_diff.tif", data, nodata=float("-inf"))
        result = self._check("inf_diff.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"inf_diff.tif": {"property": "nodatavals", "original": ["Infinity"], "rerun": ["-Infinity"]}},
        )
        json.dumps(result.data["evidence"], allow_nan=False)

    def test_different_band_scale_with_same_pixels_fails_with_scales_property(self) -> None:
        data = np.arange(64, dtype="int16").reshape((1, 8, 8))
        self._write_tif(self.original / "scale.tif", data, nodata=-9999, scales=(1.0,))
        self._write_tif(self.rerun / "scale.tif", data, nodata=-9999, scales=(0.5,))
        result = self._check("scale.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"scale.tif": {"property": "scales", "original": [1.0], "rerun": [0.5]}},
        )

    def test_different_band_offset_with_same_pixels_fails_with_offsets_property(self) -> None:
        data = np.arange(64, dtype="int16").reshape((1, 8, 8))
        self._write_tif(self.original / "offset.tif", data, nodata=-9999, offsets=(0.0,))
        self._write_tif(self.rerun / "offset.tif", data, nodata=-9999, offsets=(10.0,))
        result = self._check("offset.tif")
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(
            result.data.get("evidence"),
            {"offset.tif": {"property": "offsets", "original": [0.0], "rerun": [10.0]}},
        )

    def test_different_internal_validity_mask_with_same_pixels_fails_with_mask_property(self) -> None:
        data = np.arange(64, dtype="int16").reshape((1, 8, 8))
        all_valid = np.full((8, 8), 255, dtype="uint8")
        masked_four = all_valid.copy()
        masked_four[0:2, 0:2] = 0

        for label, left_mask, left_internal, expected_diff in (
            ("two_internal_masks", all_valid, True, 4),
            ("unmasked_vs_internal_mask", None, False, 4),
        ):
            with self.subTest(case=label):
                name = f"mask_{label}.tif"
                self._write_tif(
                    self.original / name,
                    data,
                    nodata=None,
                    mask=left_mask,
                    internal_mask=left_internal,
                )
                self._write_tif(
                    self.rerun / name,
                    data,
                    nodata=None,
                    mask=masked_four,
                    internal_mask=True,
                )
                result = self._check(name)
                self.assertEqual(result.status, "failed", result.detail)
                self.assertEqual(result.data.get("code"), "output_semantically_changed")
                self.assertEqual(
                    result.data.get("evidence"),
                    {name: {"property": "mask", "band": 1, "differing_pixels": expected_diff}},
                )

    # -- not_testable case

    def test_unreadable_tif_is_not_testable_with_normalize_error(self) -> None:
        self._write_tif(self.original / "dem.tif", self._int16_grid())
        (self.rerun / "dem.tif").write_bytes(b"not a valid geotiff")
        result = self._check("dem.tif")
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data.get("code"), "normalize_error")
        self.assertIn("dem.tif", result.data.get("errors", {}))

    def test_unreadable_raster_does_not_hide_confirmed_difference_in_another_raster(self) -> None:
        orig_arr = self._int16_grid(bands=1)
        changed_arr = orig_arr.copy()
        changed_arr[0, 3, 3] += 1
        self._write_tif(self.original / "corrupt.tif", orig_arr)
        (self.rerun / "corrupt.tif").write_bytes(b"not a valid geotiff")
        self._write_tif(self.original / "changed.tif", orig_arr)
        self._write_tif(self.rerun / "changed.tif", changed_arr)

        for paths in (["corrupt.tif", "changed.tif"], ["changed.tif", "corrupt.tif"]):
            with self.subTest(paths=paths):
                result = rerun_checks.rasters_semantically_equal(
                    self.original, str(self.rerun), paths
                )
                self.assertEqual(result.status, "failed", result.detail)
                self.assertEqual(result.data.get("code"), "output_semantically_changed")
                self.assertEqual(result.data.get("mismatches"), ["changed.tif"])
                self.assertEqual(
                    result.data.get("evidence"),
                    {"changed.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
                )
                self.assertIn("corrupt.tif", result.data.get("errors", {}))

        # Through verify --rerun, aggregate status must be failed (never warning).
        workspace = make_workspace()
        project = minimal_project()
        project["outputs"] = {
            "corrupt": {"path": "data/derived/corrupt.tif", "format": "GeoTIFF (EPSG:3301)", "generated_by": "export"},
            "changed": {"path": "data/derived/changed.tif", "format": "GeoTIFF (EPSG:3301)", "generated_by": "export"},
        }
        write_project(workspace, project)
        self._write_tif(workspace / "data/derived/corrupt.tif", orig_arr)
        self._write_tif(workspace / "data/derived/changed.tif", orig_arr)

        def mixed_rerun(project_root: Path, rerun_root: Path, timeout_s: float, **kwargs) -> dict[str, str]:
            shutil.copytree(project_root, rerun_root, dirs_exist_ok=True)
            (rerun_root / "data/derived/corrupt.tif").write_bytes(b"not a valid geotiff")
            self._write_tif(rerun_root / "data/derived/changed.tif", changed_arr)
            return {"status": "passed"}

        with patch("openmapstack.verify.perform_clean_rerun", side_effect=mixed_rerun):
            verify_res = verify_project(workspace / "project.yaml", rerun=True)

        self.assertEqual(verify_res.status, "failed")
        raster_run = next(run for run in verify_res.checks if run.name == "rerun.rasters_semantically_equal")
        self.assertEqual(raster_run.result.status, "failed")
        self.assertEqual(
            VerifyResult(workspace / "project.yaml", [CheckRun("project.parses", passed()), raster_run]).status,
            "failed",
        )
        self.assertIn("data/derived/corrupt.tif", raster_run.result.data.get("errors", {}))
        self.assertEqual(
            raster_run.result.data.get("evidence"),
            {"data/derived/changed.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )
        self.assertEqual(api.validate_verify_result(verify_res.to_dict()), [])

    def test_byte_identical_geotiff_with_external_msk_or_aux_xml_sidecar_detects_change(self) -> None:
        data = np.arange(64, dtype="int16").reshape((1, 8, 8))

        with self.subTest(sidecar=".msk"):
            orig_msk = self._write_tif(self.original / "ext_msk.tif", data, nodata=None)
            masked_four = np.full((8, 8), 255, dtype="uint8")
            masked_four[0:2, 0:2] = 0
            donor = Path(self.temp.name) / "donor_msk.tif"
            with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False):
                self._write_tif(donor, data, nodata=None, mask=masked_four, internal_mask=False)
            donor_sidecar = Path(f"{donor}.msk")
            self.assertTrue(donor_sidecar.is_file(), "GDAL did not write external .msk sidecar")
            rerun_msk = self.rerun / "ext_msk.tif"
            shutil.copyfile(orig_msk, rerun_msk)
            shutil.copyfile(donor_sidecar, Path(f"{rerun_msk}.msk"))
            self.assertEqual(orig_msk.read_bytes(), rerun_msk.read_bytes())

            msk_res = self._check("ext_msk.tif")
            self.assertEqual(msk_res.status, "failed", msk_res.detail)
            self.assertEqual(msk_res.data.get("code"), "output_semantically_changed")
            self.assertEqual(
                msk_res.data.get("evidence"),
                {"ext_msk.tif": {"property": "mask", "band": 1, "differing_pixels": 4}},
            )

        with self.subTest(sidecar=".aux.xml"):
            orig_aux = self._write_tif(self.original / "ext_aux.tif", data, nodata=None)
            rerun_aux = self.rerun / "ext_aux.tif"
            shutil.copyfile(orig_aux, rerun_aux)
            Path(f"{rerun_aux}.aux.xml").write_text(
                "<PAMDataset><PAMRasterBand band='1'><Scale>0.5</Scale></PAMRasterBand></PAMDataset>\n",
                encoding="utf-8",
            )
            self.assertEqual(orig_aux.read_bytes(), rerun_aux.read_bytes())

            aux_res = self._check("ext_aux.tif")
            self.assertEqual(aux_res.status, "failed", aux_res.detail)
            self.assertEqual(aux_res.data.get("code"), "output_semantically_changed")
            self.assertEqual(
                aux_res.data.get("evidence"),
                {"ext_aux.tif": {"property": "scales", "original": [1.0], "rerun": [0.5]}},
            )

    # -- verify integration with real GeoTIFFs

    def test_verify_rerun_with_real_geotiff_passes_on_reencoded_and_fails_on_pixel_change(self) -> None:
        workspace = make_workspace()
        project = minimal_project()
        project["outputs"] = {
            "dem": {"path": "data/derived/dem.tif", "format": "GeoTIFF (EPSG:3301)", "generated_by": "export"}
        }
        write_project(workspace, project)
        data = self._float32_grid(bands=2)
        orig_tif = self._write_tif(workspace / "data/derived/dem.tif", data, nodata=np.nan)

        def equal_reencoded_rerun(project_root: Path, rerun_root: Path, timeout_s: float, **kwargs) -> dict[str, str]:
            shutil.copytree(project_root, rerun_root, dirs_exist_ok=True)
            rerun_tif = self._write_tif(
                rerun_root / "data/derived/dem.tif", data, nodata=np.nan, compress="DEFLATE", tiled=True
            )
            self.assertNotEqual(orig_tif.read_bytes(), rerun_tif.read_bytes())
            return {"status": "passed"}

        with patch("openmapstack.verify.perform_clean_rerun", side_effect=equal_reencoded_rerun):
            passed_result = verify_project(workspace / "project.yaml", rerun=True)

        self.assertFalse(any(run.name == "rerun.outputs_semantically_equal" for run in passed_result.checks))
        raster_run = next(run for run in passed_result.checks if run.name == "rerun.rasters_semantically_equal")
        geodata_run = next(
            run
            for run in passed_result.checks
            if run.name == "geodata.geometry_all_valid" and run.args.get("path") == "data/derived/dem.tif"
        )
        self.assertEqual(raster_run.result.status, "passed", raster_run.result.detail)
        self.assertEqual(
            (geodata_run.result.status, geodata_run.result.data.get("code")),
            ("not_testable", "unsupported_format"),
        )
        self.assertEqual(api.validate_verify_result(passed_result.to_dict()), [])

        changed_data = data.copy()
        changed_data[0, 2, 3] = 42.0

        def changed_rerun(project_root: Path, rerun_root: Path, timeout_s: float, **kwargs) -> dict[str, str]:
            shutil.copytree(project_root, rerun_root, dirs_exist_ok=True)
            self._write_tif(rerun_root / "data/derived/dem.tif", changed_data, nodata=np.nan)
            return {"status": "passed"}

        with patch("openmapstack.verify.perform_clean_rerun", side_effect=changed_rerun):
            failed_result = verify_project(workspace / "project.yaml", rerun=True)

        payload = failed_result.to_dict()
        self.assertEqual(api.validate_verify_result(payload), [])
        raster_entry = next(entry for entry in payload["checks"] if entry["check"] == "rerun.rasters_semantically_equal")
        self.assertEqual(raster_entry["status"], "failed")
        self.assertEqual(raster_entry["code"], "output_semantically_changed")
        self.assertEqual(
            raster_entry["evidence"],
            {"data/derived/dem.tif": {"property": "pixels", "band": 1, "differing_pixels": 1}},
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
