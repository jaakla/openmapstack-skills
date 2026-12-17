"""Review checks for the GDAL raster command-line utilities (#159).

Opt in with OPENMAPSTACK_GDAL_CLI_TESTS=1 where the GDAL command-line tools
(3.11 or newer, for the `gdal raster` commands), the osgeo Python bindings and
numpy are installed, for example inside ghcr.io/osgeo/gdal:ubuntu-small-3.13.4.
Missing tools then fail, never skip. Inputs are small synthetic rasters.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ENABLED = os.environ.get("OPENMAPSTACK_GDAL_CLI_TESTS") == "1"
TRUE_SLOPE = math.degrees(math.atan(0.01))  # a plane rising 1 m per 100 m eastward


def run(*args, ok=True):
    result = subprocess.run(list(args), capture_output=True, text=True)
    if ok and result.returncode != 0:
        raise AssertionError(f"{args[0]} failed ({result.returncode}): {result.stderr}")
    return result


@unittest.skipUnless(ENABLED, "GDAL CLI review; set OPENMAPSTACK_GDAL_CLI_TESTS=1")
class GdalRasterCliReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import numpy as np
        from osgeo import gdal, osr

        gdal.UseExceptions()
        cls.np, cls.gdal, cls.osr = np, gdal, osr
        cls.version = tuple(int(part) for part in gdal.__version__.split(".")[:2])
        if cls.version < (3, 11):
            raise AssertionError(f"GDAL {gdal.__version__} has no `gdal raster` commands")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        data = self.np.arange(64 * 64, dtype="int16").reshape(64, 64)
        data[:4, :4] = -9999
        self.src = self.write("src.tif", data, epsg=3301, origin=(650000, 6470640), res=10,
                              nodata=-9999, options=["TILED=YES", "BLOCKXSIZE=16", "BLOCKYSIZE=16"])

    def write(self, name, array, *, epsg, origin, res, nodata=None, options=()):
        path = str(self.tmp / name)
        kind = self.gdal.GDT_Float32 if array.dtype.kind == "f" else self.gdal.GDT_Int16
        ds = self.gdal.GetDriverByName("GTiff").Create(path, array.shape[1], array.shape[0], 1, kind,
                                                       options=list(options))
        ds.SetGeoTransform((origin[0], res[0] if isinstance(res, tuple) else res, 0,
                            origin[1], 0, -(res[1] if isinstance(res, tuple) else res)))
        if epsg:
            srs = self.osr.SpatialReference()
            srs.ImportFromEPSG(epsg)
            srs.SetAxisMappingStrategy(self.osr.OAMS_TRADITIONAL_GIS_ORDER)
            ds.SetProjection(srs.ExportToWkt())
        band = ds.GetRasterBand(1)
        if nodata is not None:
            band.SetNoDataValue(nodata)
        band.WriteArray(array)
        ds = None
        return path

    def read(self, path):
        ds = self.gdal.Open(str(path))
        return ds.ReadAsArray(), ds.GetGeoTransform(), ds.GetRasterBand(1).GetNoDataValue()

    def cog_problems(self, path):
        from osgeo_utils.samples.validate_cloud_optimized_geotiff import validate

        _warnings, errors, _details = validate(str(path), full_check=True)
        return errors

    def test_legacy_and_gdal_raster_reproject_agree(self):
        legacy, new = self.tmp / "w_legacy.tif", self.tmp / "w_new.tif"
        run("gdalwarp", "-q", "-t_srs", "EPSG:4326", "-r", "bilinear", self.src, str(legacy))
        run("gdal", "raster", "reproject", "--dst-crs", "EPSG:4326", "-r", "bilinear", self.src, str(new))
        (a, gt_a, nd_a), (b, gt_b, nd_b) = self.read(legacy), self.read(new)
        self.assertEqual(gt_a, gt_b)
        self.assertEqual(nd_a, nd_b)
        self.assertTrue(self.np.array_equal(a, b))

    def test_both_entry_points_write_a_valid_cog(self):
        legacy, new = self.tmp / "c_legacy.tif", self.tmp / "c_new.tif"
        run("gdal_translate", "-q", "-of", "COG", "-co", "COMPRESS=DEFLATE", self.src, str(legacy))
        run("gdal", "raster", "convert", "--of", "COG", "--co", "COMPRESS=DEFLATE", self.src, str(new))
        for path in (legacy, new):
            with self.subTest(path=path.name):
                self.assertEqual(self.cog_problems(path), [])
                self.assertTrue(self.np.array_equal(self.read(path)[0], self.read(self.src)[0]))

    def test_layout_cog_metadata_is_not_a_validation(self):
        appended = self.tmp / "appended.tif"
        run("gdal_translate", "-q", "-co", "TILED=YES", "-co", "COMPRESS=DEFLATE", self.src, str(appended))
        run("gdaladdo", "-q", str(appended), "2", "4")
        self.assertNotEqual(self.cog_problems(appended), [], "overviews after the data break the COG layout")
        layout = self.gdal.Open(str(appended)).GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE")
        if self.version >= (3, 13):
            self.assertEqual(layout, "COG", "3.13+ reports LAYOUT=COG from a structural heuristic")

    def test_unknown_creation_option_only_warns(self):
        result = run("gdal_translate", "-q", "-of", "COG", "-co", "TILED=YES", self.src,
                     str(self.tmp / "tiled.tif"))
        self.assertEqual(result.returncode, 0)
        self.assertIn("does not support creation option TILED", result.stderr)

    def test_new_commands_refuse_to_overwrite_without_flag(self):
        out = self.tmp / "out.tif"
        run("gdal", "raster", "convert", "--of", "COG", self.src, str(out))
        self.assertNotEqual(run("gdal", "raster", "convert", "--of", "COG", self.src, str(out), ok=False).returncode, 0)
        run("gdal", "raster", "convert", "--overwrite", "--of", "COG", self.src, str(out))
        self.assertEqual(run("gdal_translate", "-q", "-of", "COG", self.src, str(out), ok=False).returncode, 0)

    def test_mosaic_entry_points_rebuild_the_source(self):
        left, right = self.tmp / "left.tif", self.tmp / "right.tif"
        run("gdal_translate", "-q", "-srcwin", "0", "0", "32", "64", self.src, str(left))
        run("gdal_translate", "-q", "-srcwin", "32", "0", "32", "64", self.src, str(right))
        run("gdalbuildvrt", "-q", str(self.tmp / "m_legacy.vrt"), str(left), str(right))
        run("gdal", "raster", "mosaic", str(left), str(right), str(self.tmp / "m_new.vrt"))
        source = self.read(self.src)[0]
        for name in ("m_legacy.vrt", "m_new.vrt"):
            self.assertTrue(self.np.array_equal(self.read(self.tmp / name)[0], source), name)

    def slope_dem(self, lat0, *, epsg=4326):
        res = 0.0002
        x = self.np.arange(200) * res
        east_m_per_degree = 111320 * math.cos(math.radians(lat0))
        z = self.np.repeat((x * east_m_per_degree * 0.01)[None, :], 200, axis=0).astype("float32")
        return self.write(f"dem_{lat0}_{epsg}.tif", z, epsg=epsg, origin=(26.7, lat0 + 100 * res), res=res)

    def median_slope(self, path):
        data = self.read(path)[0]
        centre = data[data.shape[0] // 4: 3 * data.shape[0] // 4, data.shape[1] // 4: 3 * data.shape[1] // 4]
        return float(self.np.median(centre[centre > -9000]))

    def test_slope_on_geographic_input(self):
        dem = self.slope_dem(58.4)
        out = {}
        for name, args in (("auto", []), ("scale_111120", ["-s", "111120"])):
            out[name] = self.tmp / f"slope_{name}.tif"
            run("gdaldem", "slope", "-q", dem, str(out[name]), *args)
        out["new"] = self.tmp / "slope_new.tif"
        run("gdal", "raster", "slope", dem, str(out["new"]))
        metric = self.tmp / "dem_3301.tif"
        run("gdalwarp", "-q", "-t_srs", "EPSG:3301", "-r", "bilinear", "-dstnodata", "-9999", dem, str(metric))
        out["reprojected"] = self.tmp / "slope_3301.tif"
        run("gdaldem", "slope", "-q", str(metric), str(out["reprojected"]))
        no_crs = self.write("dem_no_crs.tif", self.read(dem)[0], epsg=None, origin=(26.7, 58.42), res=0.0002)
        out["no_crs"] = self.tmp / "slope_no_crs.tif"
        run("gdaldem", "slope", "-q", no_crs, str(out["no_crs"]))
        slope = {name: self.median_slope(path) for name, path in out.items()}
        self.assertAlmostEqual(slope["auto"], TRUE_SLOPE, delta=0.005, msg="3.11+ derives the ratio")
        self.assertAlmostEqual(slope["new"], TRUE_SLOPE, delta=0.005)
        self.assertAlmostEqual(slope["reprojected"], TRUE_SLOPE, delta=0.005)
        self.assertAlmostEqual(slope["scale_111120"], TRUE_SLOPE * math.cos(math.radians(58.4)), delta=0.01,
                               msg="a fixed 111120 understates east-west slope by cos(latitude)")
        self.assertGreater(slope["no_crs"], 89, "without a CRS degrees are taken as metres")

    def test_warp_reads_averaged_overviews_unless_told_not_to(self):
        ones = self.write("ones.tif", self.np.ones((64, 64), dtype="int16"), epsg=3301,
                          origin=(650000, 6470640), res=10)
        classes = self.np.full((64, 64), 10, dtype="int16")
        classes[:, 1::2] = 30
        classes = self.write("classes.tif", classes, epsg=3301, origin=(650000, 6470640), res=10)
        for path in (ones, classes):
            run("gdaladdo", "-q", "-r", "average", path, "2", "4")
        out = str(self.tmp / "out.tif")
        warp = ("gdalwarp", "-q", "-overwrite", "-tr", "40", "40")
        run(*warp, "-r", "sum", ones, out)
        self.assertEqual(self.read(out)[0].sum(), 256, "the default reads the averaged overview")
        run(*warp, "-ovr", "NONE", "-ot", "Float64", "-dstnodata", "nan", "-r", "sum", ones, out)
        self.assertEqual(self.read(out)[0].sum(), 4096)
        for method in ("near", "mode"):
            with self.subTest(method=method):
                run(*warp, "-r", method, classes, out)
                self.assertEqual(set(self.read(out)[0].flat), {20}, "a class that does not exist")
                run(*warp, "-ovr", "NONE", "-dstnodata", "255", "-r", method, classes, out)
                self.assertLessEqual(set(self.read(out)[0].flat), {10, 30})

    def test_warp_turns_internally_masked_cells_into_zeros_without_dstnodata(self):
        data = self.np.tile(self.np.array([0, 0, 1, 1], dtype="int16"), (4, 1))
        path = self.write("masked.tif", data, epsg=3301, origin=(650000, 6470640), res=10)
        with self.gdal.config_options({"GDAL_TIFF_INTERNAL_MASK": "YES"}):
            ds = self.gdal.Open(path, self.gdal.GA_Update)
            ds.CreateMaskBand(self.gdal.GMF_PER_DATASET)
            mask = self.np.zeros((4, 4), dtype="uint8")
            mask[:2] = 255  # the lower half is invalid
            ds.GetRasterBand(1).GetMaskBand().WriteArray(mask)
            ds = None

        def warped(*options):
            out = str(self.tmp / "out.tif")
            run("gdalwarp", "-q", "-overwrite", "-ovr", "NONE", "-tr", "20", "20", *options, path, out)
            ds = self.gdal.Open(out)
            band = ds.GetRasterBand(1)
            return (band.GetMaskBand().ReadAsArray() > 0).tolist(), band.ReadAsArray().tolist()

        for options, top_row in ((("-dstnodata", "255", "-r", "near"), [0, 1]),
                                 (("-dstnodata", "255", "-r", "mode"), [0, 1]),
                                 (("-dstnodata", "nan", "-ot", "Float64", "-r", "sum"), [0, 4])):
            with self.subTest(options=options):
                mask, values = warped(*options)
                self.assertEqual((mask, values[0]), ([[True, True], [False, False]], top_row))
                self.assertEqual(warped(*options[2:]), ([[True, True], [True, True]], [top_row, [0, 0]]),
                                 "without -dstnodata the mask is lost and the cells become zeros")

    def test_dstnodata_outside_the_data_type_changes_a_valid_class(self):
        src, out = str(self.tmp / "byte.tif"), str(self.tmp / "out.tif")
        data = self.np.tile(self.np.array([0, 0, 2, 2], dtype="int16"), (4, 1))
        path = self.write("int16.tif", data, epsg=3301, origin=(650000, 6470640), res=10)
        run("gdal_translate", "-q", "-ot", "Byte", path, src)
        warp = ("gdalwarp", "-q", "-overwrite", "-ovr", "NONE", "-tr", "20", "20", "-r", "near")
        run(*warp, "-dstnodata", "-9999", src, out)
        self.assertEqual(self.read(out)[0].tolist(), [[1, 2], [1, 2]], "class 0 became class 1")
        run(*warp, "-dstnodata", "255", src, out)
        self.assertEqual(self.read(out)[0].tolist(), [[0, 2], [0, 2]])


if __name__ == "__main__":
    unittest.main()
