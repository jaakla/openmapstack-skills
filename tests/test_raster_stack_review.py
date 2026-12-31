"""Offline review checks for the core raster stack registry entries (#159).

Opt in with OPENMAPSTACK_RASTER_STACK_TESTS=1 after installing
evals/requirements-raster-stack.txt on Python 3.13 (rioxarray 0.25 needs it).
Missing dependencies then fail, never skip. Everything runs against synthetic
rasters, local STAC items and loopback fakes of a STAC API and of the Planetary
Computer token and blob endpoints; registry/reviews/raster-stack.md records the
live checks that complement them.

The exactextract command-line checks also need OPENMAPSTACK_EXACTEXTRACT_CLI_IMAGE
(for example isciences/exactextract:v0.3.0) and a working `docker`.
"""

from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlparse
import warnings


ROOT = Path(__file__).resolve().parents[1]
ENABLED = os.environ.get("OPENMAPSTACK_RASTER_STACK_TESTS") == "1"
SKIP = "optional raster stack review runtime; set OPENMAPSTACK_RASTER_STACK_TESTS=1"
CLI_IMAGE = os.environ.get("OPENMAPSTACK_EXACTEXTRACT_CLI_IMAGE")
UTM35 = "EPSG:32635"
X0, Y0 = 600000.0, 6470640.0
STAC_EXTENSIONS = [
    "https://stac-extensions.github.io/projection/v2.0.0/schema.json",
    "https://stac-extensions.github.io/eo/v1.1.0/schema.json",
    "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
]


class TempDirCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)


def write_raster(path, array, *, crs=UTM35, x0=X0, y0=Y0, res=10.0, nodata=None,
                 driver="GTiff", **options):
    import rasterio
    from rasterio.transform import from_origin

    array = array if array.ndim == 3 else array[None]
    profile = dict(driver=driver, width=array.shape[2], height=array.shape[1],
                   count=array.shape[0], dtype=array.dtype.name, crs=crs,
                   transform=from_origin(x0, y0, res, res), nodata=nodata, **options)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(array)
    return str(path)


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


@contextmanager
def serve(handler_class, state):
    handler = type("Handler", (handler_class,), {"state": state})
    server = QuietServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# --------------------------------------------------------------------------
# rasterio
# --------------------------------------------------------------------------

@unittest.skipUnless(ENABLED, SKIP)
class RasterioReview(TempDirCase):
    def setUp(self):
        super().setUp()
        import numpy as np

        self.np = np
        self.data = np.arange(64 * 64, dtype="int16").reshape(64, 64)
        self.data[:4, :4] = -9999
        self.src = write_raster(self.tmp / "src.tif", self.data, crs="EPSG:3301",
                                x0=650000, y0=6470640, nodata=-9999, tiled=True,
                                blockxsize=16, blockysize=16)

    def test_window_read_and_transform_match_the_array_slice(self):
        import rasterio
        from rasterio.windows import Window

        with rasterio.open(self.src) as src:
            window = Window(col_off=10, row_off=20, width=5, height=3)
            self.assertTrue(self.np.array_equal(src.read(1, window=window), self.data[20:23, 10:15]))
            self.assertEqual(tuple(src.window_transform(window))[:6],
                             (10.0, 0.0, 650100.0, 0.0, -10.0, 6470440.0))
            boundless = src.read(1, window=Window(-2, -2, 4, 4), boundless=True)
            self.assertTrue((boundless[:2] == -9999).all(), "boundless fill defaults to nodata")

    def test_nodata_and_internal_mask_round_trip(self):
        import rasterio
        from rasterio.enums import MaskFlags

        with rasterio.open(self.src) as src:
            self.assertEqual(src.read(1, masked=True).mask.sum(), 16)
            self.assertEqual(src.mask_flag_enums, ([MaskFlags.nodata],))
        masked = self.tmp / "mask.tif"
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
            with rasterio.open(masked, "w", driver="GTiff", width=64, height=64, count=1,
                               dtype="uint8", crs="EPSG:3301", transform=rasterio.Affine(10, 0, 0, 0, -10, 640)) as dst:
                dst.write(self.np.full((64, 64), 5, "uint8"), 1)
                mask = self.np.full((64, 64), 255, "uint8")
                mask[:8, :8] = 0
                dst.write_mask(mask)
        with rasterio.open(masked) as src:
            self.assertEqual(src.mask_flag_enums, ([MaskFlags.per_dataset],))
            self.assertEqual(src.read(1, masked=True).mask.sum(), 64)
        self.assertFalse(Path(f"{masked}.msk").exists(), "mask must be internal")

    def test_large_int64_nodata_is_rounded_or_cut_to_its_leading_digit_on_write(self):
        """rasterio 1.5.2 sets NoData through GDAL's double API, also on a 64-bit integer band.

        A NoData beyond 2^53 is rounded to the nearest double, so the file can declare a
        neighbouring valid code, and a masked read hides that code instead. Once the double
        reaches 1e17, only its leading digit is written (-2**63 as -9): the NoData cells are
        read as data, and every valid cell holding that digit is hidden. Values a double holds
        exactly below 1e17 are written as they are.
        `gdal_translate -a_nodata` writes -2**63 and 2**60 exactly.
        """
        import rasterio

        # NoData written -> (NoData the file declares, valid code beside it, cells a masked read hides)
        written = {
            -(2**63): (-9.0, -9, [(0, 1)]), -(2**63) + 1: (-9.0, 5, []), 2**60: (1.0, 1, [(0, 1)]),
            -(10**17): (-1.0, 5, []), 99999999999999999: (1.0, 1, [(0, 1)]),  # its double is 1e17
            2**53 + 5: (float(2**53 + 4), 2**53 + 4, [(0, 1)]),  # rounds onto the valid code beside it
            30000000000000001: (3e16, 30000000000000000, [(0, 1)]),
            -(10**16): (-1e16, 5, [(0, 0)]), -(2**53) - 2: (float(-(2**53) - 2), 5, [(0, 0)]),
            -9999: (-9999.0, 5, [(0, 0)]),
        }
        for nodata, (declared, neighbour, hidden) in written.items():
            with self.subTest(nodata=nodata):
                data = self.np.array([[nodata, neighbour], [6, 7]], dtype="int64")
                path = write_raster(self.tmp / f"int64_{nodata}.tif".replace("-", "m"), data,
                                    crs="EPSG:3301", nodata=nodata)
                with rasterio.open(path) as src:
                    self.assertEqual(src.nodata, declared)
                    mask = src.read(1, masked=True).mask
                self.assertEqual([tuple(int(i) for i in cell) for cell in self.np.argwhere(mask)], hidden)

    def test_cog_write_round_trips_and_refuses_in_place_update(self):
        import rasterio

        cog = write_raster(self.tmp / "cog.tif", self.data, crs="EPSG:3301", x0=650000,
                           y0=6470640, nodata=-9999, driver="COG", compress="deflate",
                           blocksize=32, overview_resampling="nearest")
        with rasterio.open(cog) as src:
            self.assertEqual(src.tags(ns="IMAGE_STRUCTURE").get("LAYOUT"), "COG")
            self.assertEqual(src.overviews(1), [2])
            self.assertEqual(src.nodata, -9999)
            self.assertTrue(self.np.array_equal(src.read(1), self.data))
        with self.assertRaisesRegex(Exception, "IGNORE_COG_LAYOUT_BREAK"):
            with rasterio.open(cog, "r+") as dst:
                dst.write(self.data + 1, 1)

    def test_reproject_carries_source_nodata(self):
        import rasterio
        from rasterio.transform import xy
        from rasterio.warp import Resampling, calculate_default_transform, reproject
        from rasterio.warp import transform as transform_points

        np = self.np
        with rasterio.open(self.src) as src:
            transform, width, height = calculate_default_transform(
                src.crs, "EPSG:4326", src.width, src.height, *src.bounds)
            out = np.full((height, width), -1, dtype="int16")
            reproject(rasterio.band(src, 1), out, dst_transform=transform,
                      dst_crs="EPSG:4326", resampling=Resampling.nearest)
            # Where each destination cell centre falls in the source, in fractional pixels.
            rows, cols = np.mgrid[0:height, 0:width]
            lon, lat = xy(transform, rows.ravel(), cols.ravel())
            east, north = transform_points("EPSG:4326", src.crs, lon, lat)
            col, row = ~src.transform @ (np.asarray(east), np.asarray(north))
        row, col = row.reshape(height, width), col.reshape(height, width)
        source = self.data[np.floor(row).astype(int).clip(0, 63), np.floor(col).astype(int).clip(0, 63)]
        self.assertFalse((out == -1).any(), "every destination cell is written")

        # A centre at least a quarter pixel inside one source pixel gets that pixel's value.
        inside = (row >= 0) & (row < 64) & (col >= 0) & (col < 64)
        clear = inside & (abs(row % 1 - 0.5) < 0.25) & (abs(col % 1 - 0.5) < 0.25)
        valid, masked = clear & (source != -9999), clear & (source == -9999)
        self.assertGreater(valid.sum(), 500)
        np.testing.assert_array_equal(out[valid], source[valid], "valid source pixels keep their values")
        self.assertTrue(masked.any())
        self.assertTrue((out[masked] == -9999).all(), "source nodata pixels stay nodata")

        # More than a pixel outside the source footprint: the source nodata.
        outside = (row < -1) | (row > 65) | (col < -1) | (col > 65)
        self.assertLess(col[0, 0], -1, "the top-left destination cell lies outside the footprint")
        self.assertEqual(out[0, 0], -9999)
        self.assertTrue((out[outside] == -9999).all(), "outside the footprint is the source nodata")


# --------------------------------------------------------------------------
# rioxarray + xarray
# --------------------------------------------------------------------------

@unittest.skipUnless(ENABLED, SKIP)
class RioxarrayReview(TempDirCase):
    def setUp(self):
        super().setUp()
        import numpy as np

        self.np = np
        bands = np.stack([np.full((64, 64), 1000, "uint16"), np.full((64, 64), 3000, "uint16")])
        bands[:, :4, :4] = 0
        bands[:, 10, 10] = (2000, 2000)  # a valid pixel whose NDVI is exactly 0
        self.path = write_raster(self.tmp / "two.tif", bands, crs="EPSG:3301", x0=650000,
                                 y0=6470640, nodata=0, tiled=True, blockxsize=16, blockysize=16)

    def open(self, **kwargs):
        import rioxarray

        return rioxarray.open_rasterio(self.path, chunks={"x": 32, "y": 32}, **kwargs)

    def test_crs_and_transform_survive_band_math(self):
        da = self.open(masked=True)
        ndvi = (da.sel(band=2) - da.sel(band=1)) / (da.sel(band=2) + da.sel(band=1))
        self.assertEqual(ndvi.rio.crs.to_epsg(), 3301)
        self.assertEqual(ndvi.rio.transform(), da.rio.transform())

    def test_nodata_is_wrong_or_lost_after_band_math(self):
        raw = self.open()
        ndvi = (raw.sel(band=2).astype("float32") - raw.sel(band=1)) / (raw.sel(band=2) + raw.sel(band=1))
        self.assertEqual(float(ndvi[10, 10]), 0.0)
        self.assertEqual(ndvi.rio.nodata, 0, "the source nodata 0 now marks a valid NDVI of 0")
        masked = self.open(masked=True)
        self.assertEqual(masked.rio.encoded_nodata, 0)
        result = (masked.sel(band=2) - masked.sel(band=1)) / (masked.sel(band=2) + masked.sel(band=1))
        self.assertIsNone(result.rio.nodata)
        self.assertIsNone(result.rio.encoded_nodata, "masked band math drops the encoded nodata")

    def test_reproject_computes_the_dask_graph(self):
        import dask.array

        da = self.open(masked=True).sel(band=1)
        self.assertIsInstance(da.data, dask.array.Array)
        result = da.rio.reproject("EPSG:4326")
        self.assertNotIsInstance(result.data, dask.array.Array, "rio.reproject is eager")

    def test_cog_write_after_declaring_nodata(self):
        import rasterio

        masked = self.open(masked=True)
        ndvi = (masked.sel(band=2) - masked.sel(band=1)) / (masked.sel(band=2) + masked.sel(band=1))
        ndvi = ndvi.rio.write_nodata(self.np.nan, encoded=True)
        out = self.tmp / "ndvi.tif"
        ndvi.rio.to_raster(out, driver="COG")
        with rasterio.open(out) as src:
            self.assertEqual(src.tags(ns="IMAGE_STRUCTURE").get("LAYOUT"), "COG")
            self.assertTrue(self.np.isnan(src.nodata))
            self.assertEqual(src.crs.to_epsg(), 3301)
            values = src.read(1, masked=True)
        self.assertTrue(values.mask[0, 0])
        self.assertAlmostEqual(float(values[20, 20]), 0.5, places=6)
        self.assertEqual(float(values[10, 10]), 0.0)

    def test_rio_accessor_needs_import_rioxarray(self):
        code = ("import numpy, xarray, odc.geo.xr\n"
                "a = xarray.DataArray(numpy.zeros((2, 2)), dims=('y', 'x'))\n"
                "print(hasattr(a, 'rio'))\n"
                "import rioxarray\n"
                "print(hasattr(a, 'rio'))\n")
        result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True,
                                text=True, check=True)
        self.assertEqual(result.stdout.split(), ["False", "True"])


# --------------------------------------------------------------------------
# odc-stac + odc-geo
# --------------------------------------------------------------------------

def stac_item(style, item_id, when, hrefs, *, x0=X0, y0=Y0, shape=(64, 64), extensions=True):
    """An item shaped like Earth Search (assets red/nir with raster:bands
    scale and offset) or Planetary Computer (assets B04/B08, no raster:bands)."""
    import pystac

    geometry = {"type": "Polygon", "coordinates": [[[26.0, 58.3], [26.02, 58.3],
                                                    [26.02, 58.31], [26.0, 58.31], [26.0, 58.3]]]}
    item = pystac.Item(item_id, geometry, [26.0, 58.3, 26.02, 58.31], when,
                       {"proj:code": UTM35}, stac_extensions=list(STAC_EXTENSIONS) if extensions else [])
    for common, name in (("red", "B04"), ("nir", "B08")):
        extra = {"proj:shape": list(shape), "proj:transform": [10, 0, x0, 0, -10, y0],
                 "eo:bands": [{"name": name, "common_name": common}]}
        if style == "earth-search":
            extra["raster:bands"] = [{"nodata": 0, "data_type": "uint16", "scale": 0.0001, "offset": -0.1}]
        key = common if style == "earth-search" else name
        item.add_asset(key, pystac.Asset(hrefs[common], media_type=pystac.MediaType.COG,
                                         roles=["data"], extra_fields=extra))
    return item


@unittest.skipUnless(ENABLED, SKIP)
class OdcStacReview(TempDirCase):
    def setUp(self):
        super().setUp()
        import numpy as np

        self.np = np
        red = np.full((64, 64), 1500, "uint16")
        nir = np.full((64, 64), 4500, "uint16")
        red[0, 0] = nir[0, 0] = 0
        self.hrefs = {"red": write_raster(self.tmp / "red.tif", red, nodata=0, driver="COG"),
                      "nir": write_raster(self.tmp / "nir.tif", nir, nodata=0, driver="COG")}
        self.when = dt.datetime(2026, 6, 29, 9, 41, tzinfo=dt.timezone.utc)

    def load(self, items, **kwargs):
        import odc.stac

        return odc.stac.load(items, chunks={}, **kwargs)

    def test_aliases_resolve_in_both_catalogue_styles(self):
        for style in ("earth-search", "planetary-computer"):
            item = stac_item(style, style, self.when, self.hrefs)
            for bands in (["red", "nir"], ["B04", "B08"]):
                with self.subTest(style=style, bands=bands):
                    ds = self.load([item], bands=bands)
                    self.assertEqual(list(ds.data_vars), bands)
                    self.assertEqual(float(ds[bands[0]].values[0, 5, 5]), 1500.0)

    def test_scale_offset_not_applied_and_dtype_follows_metadata(self):
        es = self.load([stac_item("earth-search", "es", self.when, self.hrefs)], bands=["red"])
        pc = self.load([stac_item("planetary-computer", "pc", self.when, self.hrefs)], bands=["red"])
        self.assertEqual(es.red.dtype, self.np.uint16)
        self.assertEqual(int(es.red.values[0, 5, 5]), 1500, "raw DN, not 1500 * 0.0001 - 0.1")
        self.assertEqual(es.red.attrs, {"nodata": 0})
        self.assertEqual(pc.red.dtype, self.np.float32, "no raster:bands -> float32")
        self.assertTrue(self.np.isnan(pc.red.values[0, 0, 0]), "no raster:bands -> NaN nodata")

    def test_items_without_declared_extensions_do_not_load(self):
        item = stac_item("earth-search", "bare", self.when, self.hrefs, extensions=False)
        with self.assertRaisesRegex(ValueError, "auto-guess CRS/resolution"):
            self.load([item], bands=["red"])

    def test_solar_day_groups_across_utc_midnight_and_keeps_first_utc_label(self):
        late = dt.datetime(2026, 6, 28, 23, 0, tzinfo=dt.timezone.utc)   # solar 29 June 00:44
        early = dt.datetime(2026, 6, 29, 1, 0, tzinfo=dt.timezone.utc)   # solar 29 June 02:44
        items = [stac_item("earth-search", "a", late, self.hrefs),
                 stac_item("earth-search", "b", early, self.hrefs)]
        self.assertEqual(self.load(items, bands=["red"]).sizes["time"], 2)
        grouped = self.load(items, bands=["red"], groupby="solar_day")
        self.assertEqual(grouped.sizes["time"], 1)
        self.assertEqual(str(grouped.time.values[0])[:10], "2026-06-28", "label is the first UTC time")

    def test_tiles_of_one_day_fill_each_other_only_where_nodata_is_known(self):
        """Two tiles of one day, each valid on one half and DN 0 on the other, loaded with
        groupby="solar_day" as sentinel-2-imagery.md loads them. The fuser fills a tile's 0
        from the next tile where 0 is a known NoData: in raster:bands, in the file, or the
        load's nodata=0, and in any integer load (see the test below). A Planetary Computer
        item, loaded as float32, whose file declares no NoData loses the second tile without it. The fake loader of test_raster_reference_snippets.py
        follows this rule."""
        np = self.np
        for style in ("earth-search", "planetary-computer"):
            band = "red" if style == "earth-search" else "B04"
            for file_nodata in (0, None):
                left = np.full((64, 64), 1500, "uint16")
                left[:, 32:] = 0
                right = np.full((64, 64), 2500, "uint16")
                right[:, :32] = 0
                tag = f"{style}-{file_nodata}"
                a = write_raster(self.tmp / f"left-{tag}.tif", left, nodata=file_nodata)
                b = write_raster(self.tmp / f"right-{tag}.tif", right, nodata=file_nodata)
                items = [stac_item(style, "a", self.when, {"red": a, "nir": a}),
                         stac_item(style, "b", self.when + dt.timedelta(seconds=30), {"red": b, "nir": b})]
                for load_nodata in (0, None):
                    with self.subTest(style=style, file_nodata=file_nodata, load_nodata=load_nodata):
                        options = {} if load_nodata is None else {"nodata": load_nodata}
                        fused = self.load(items, bands=[band], groupby="solar_day", **options)
                        self.assertEqual(fused.sizes["time"], 1, "one scene for the day")
                        values = fused[band].values[0]
                        lost = style == "planetary-computer" and file_nodata is None and load_nodata is None
                        self.assertEqual(float(values[5, 5]), 1500.0, "the first tile's half")
                        self.assertEqual(float(values[5, 50]), 0.0 if lost else 2500.0,
                                         "the second tile's half: filled only where 0 is a known NoData")

    def fill_order(self, fuse_func=None):
        """(red, nir) at a pixel both tiles cover and at one where tile a's red is 0, for
        tiles of one day loaded as sentinel-2-imagery.md loads them."""
        np = self.np
        a_red = np.full((64, 64), 1500, "uint16")
        a_red[:, 32:] = 0  # tile a: red NoData on the right half, nir valid everywhere
        a = {"red": write_raster(self.tmp / "a-red.tif", a_red, nodata=0),
             "nir": write_raster(self.tmp / "a-nir.tif", np.full((64, 64), 4500, "uint16"), nodata=0)}
        b = {"red": write_raster(self.tmp / "b-red.tif", np.full((64, 64), 1520, "uint16"), nodata=0),
             "nir": write_raster(self.tmp / "b-nir.tif", np.full((64, 64), 4400, "uint16"), nodata=0)}
        later = self.when + dt.timedelta(seconds=30)
        options = {"bands": ["red", "nir"], "groupby": "solar_day", "nodata": 0}
        if fuse_func is not None:
            options["fuse_func"] = fuse_func
        observed = {}
        for name, specs in (("a first", [("a", self.when, a), ("b", later, b)]),
                            ("b first", [("a", later, a), ("b", self.when, b)]),
                            ("same time, listed b then a", [("b", self.when, b), ("a", self.when, a)])):
            items = [stac_item("earth-search", item_id, when, hrefs) for item_id, when, hrefs in specs]
            fused = self.load(items, **options)
            self.assertEqual(fused.sizes["time"], 1, "one scene for the day")
            observed[name] = tuple((int(fused.red.values[0, 5, col]), int(fused.nir.values[0, 5, col]))
                                   for col in (5, 50))
        return observed

    def test_tiles_of_one_day_fill_each_band_on_its_own_in_time_order(self):
        """The fuser runs per band, in the order time then id (not the list order). Where
        both tiles have data, the first tile wins in every band. Where the first tile has a
        band's 0, that band comes from the next tile and the other bands, and SCL, stay the
        first tile's: sentinel-2-imagery.md says so."""
        self.assertEqual(self.fill_order(), {
            "a first": ((1500, 4500), (1520, 4500)),
            "b first": ((1520, 4400), (1520, 4400)),
            "same time, listed b then a": ((1500, 4500), (1520, 4500)),
        })

    def test_an_integer_load_fills_zero_without_any_declared_nodata(self):
        """odc-loader fills an integer band with 0 and fuses on its fill value, so an item
        whose raster:bands give a data_type but no nodata, over files without NoData, still
        has its 0 filled by the next tile without nodata=0. Only a float load (no data_type,
        as Planetary Computer) keeps the first tile's 0: there nodata=0 is needed."""
        np = self.np
        left = np.full((64, 64), 1500, "uint16")
        left[:, 32:] = 0
        a = write_raster(self.tmp / "int-a.tif", left, nodata=None)
        b = write_raster(self.tmp / "int-b.tif", np.full((64, 64), 2500, "uint16"), nodata=None)
        items = [stac_item("earth-search", "a", self.when, {"red": a, "nir": a}),
                 stac_item("earth-search", "b", self.when + dt.timedelta(seconds=30), {"red": b, "nir": b})]
        for item in items:
            item.assets["red"].extra_fields["raster:bands"] = [{"data_type": "uint16"}]
        fused = self.load(items, bands=["red"], groupby="solar_day")
        self.assertEqual((float(fused.red.values[0, 5, 5]), float(fused.red.values[0, 5, 50])), (1500.0, 2500.0))
        self.assertEqual(fused.red.dtype, np.uint16)

    def test_the_fill_order_check_catches_a_last_wins_fuser(self):
        self.assertNotEqual(self.fill_order(fuse_func="numpy.copyto")["a first"], ((1500, 4500), (1520, 4500)))

    def test_pixel_grid_matches_rasterio_unless_an_explicit_grid_snaps_it(self):
        import rasterio

        ramp = (self.np.arange(64 * 64).reshape(64, 64) % 4000 + 1).astype("uint16")
        aligned = write_raster(self.tmp / "ramp.tif", ramp, nodata=0, driver="COG")
        shifted = write_raster(self.tmp / "ramp_shift.tif", ramp, x0=X0 + 5, y0=Y0 - 5,
                               nodata=0, driver="COG")
        for href, x0, y0 in ((aligned, X0, Y0), (shifted, X0 + 5, Y0 - 5)):
            item = stac_item("earth-search", "g", self.when, {"red": href, "nir": href}, x0=x0, y0=y0)
            with rasterio.open(href) as src:
                native, transform = src.read(1), src.transform
            ds = self.load([item], bands=["red"])
            self.assertEqual(tuple(ds.odc.geobox.affine)[:6], tuple(transform)[:6])
            self.assertTrue(self.np.array_equal(ds.red.values[0], native))
            if href == shifted:
                snapped = self.load([item], bands=["red"], crs=UTM35, resolution=10)
                self.assertEqual(snapped.red.shape[1:], (65, 65), "snapped to the 10 m lattice")
                kept = self.load([item], bands=["red"], crs=UTM35, resolution=10, anchor="floating")
                self.assertTrue(self.np.array_equal(kept.red.values[0], native))


# --------------------------------------------------------------------------
# pystac-client against a loopback STAC API
# --------------------------------------------------------------------------

QUERY = "https://api.stacspec.org/v1.0.0-rc.2/item-search#query"
FILTER = "https://api.stacspec.org/v1.0.0-rc.2/item-search#filter"
CORE = ["https://api.stacspec.org/v1.0.0/core", "https://api.stacspec.org/v1.0.0/item-search"]
CLOUD = [3, 41, 12, 7, 55, 0, 19, 88, 5, 23, 64, 9, 31, 2, 76, 15, 47, 8, 92, 11, 1, 38, 6]


class StacApi(QuietHandler):
    """Item search over 23 items; paging by POST token. `state` configures it."""

    def base(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def do_GET(self):
        self.state["requests"].append(("GET", self.path))
        if self.path.rstrip("/") in ("", "/conformance"):
            self.send_json(200, {"type": "Catalog", "id": "fake", "description": "fake",
                                 "stac_version": "1.0.0", "conformsTo": self.state["conforms"],
                                 "links": [{"rel": "self", "href": self.base() + "/"},
                                           {"rel": "root", "href": self.base() + "/"},
                                           {"rel": "search", "href": self.base() + "/search",
                                            "method": "POST", "type": "application/geo+json"}]})
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.state["requests"].append(("POST", body))
        if self.state["fail_first"] > 0:
            self.state["fail_first"] -= 1
            return self.send_json(429, {"error": "Rate limit exceeded"})
        if self.state["require_collections"] and not body.get("collections"):
            return self.send_json(400, {"error": "Item Search requires collections"})
        keep = list(range(len(CLOUD)))
        if "ids" in body:
            keep = [i for i in keep if f"item-{i:02d}" in body["ids"]]
        if "query" in body:
            keep = [i for i in keep if CLOUD[i] < body["query"]["eo:cloud_cover"]["lt"]]
        if "filter" in body and FILTER in self.state["conforms"]:
            keep = [i for i in keep if CLOUD[i] < body["filter"]["args"][1]]
        start, limit = int(body.get("token", 0)), int(body.get("limit", 10))
        page = keep[start:start + limit]
        links = []
        if start + limit < len(keep):
            links.append({"rel": "next", "href": self.base() + "/search", "method": "POST",
                          "body": {**body, "token": str(start + limit)}, "merge": False})
        payload = {"type": "FeatureCollection", "links": links, "features": [
            {"type": "Feature", "stac_version": "1.0.0", "id": f"item-{i:02d}",
             "collection": "s2", "geometry": None, "bbox": None, "links": [], "assets": {},
             "properties": {"datetime": "2026-06-01T00:00:00Z", "eo:cloud_cover": CLOUD[i]}}
            for i in page]}
        if self.state["number_matched"]:
            payload["numberMatched"] = len(keep)
        self.send_json(200, payload)


def stac_state(**overrides):
    state = {"conforms": [*CORE, QUERY, FILTER], "number_matched": True, "fail_first": 0,
             "require_collections": False, "requests": []}
    state.update(overrides)
    return state


@unittest.skipUnless(ENABLED, SKIP)
class PystacClientReview(unittest.TestCase):
    FILTER_LT_10 = {"op": "<", "args": [{"property": "eo:cloud_cover"}, 10]}
    EXPECTED_LT_10 = {f"item-{i:02d}" for i, c in enumerate(CLOUD) if c < 10}

    def client(self, url, **kwargs):
        import pystac_client

        return pystac_client.Client.open(url, **kwargs)

    def test_pages_to_completeness_with_and_without_number_matched(self):
        for matched in (True, False):
            with self.subTest(number_matched=matched), serve(StacApi, stac_state(number_matched=matched)) as url:
                search = self.client(url).search(collections=["s2"], limit=5)
                ids = [item.id for item in search.items()]
                self.assertEqual(len(ids), 23)
                self.assertEqual(len(set(ids)), 23)
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    count = search.matched()
                self.assertEqual(count, 23 if matched else None)
                self.assertEqual(bool(caught), not matched)

    def test_query_and_filter_agree_where_both_conform(self):
        with serve(StacApi, stac_state()) as url:
            client = self.client(url)
            by_query = {i.id for i in client.search(collections=["s2"], query={"eo:cloud_cover": {"lt": 10}}).items()}
            by_filter = {i.id for i in client.search(collections=["s2"], filter=self.FILTER_LT_10,
                                                     filter_lang="cql2-json").items()}
        self.assertEqual(by_query, self.EXPECTED_LT_10)
        self.assertEqual(by_filter, self.EXPECTED_LT_10)

    def test_filter_on_a_non_conforming_server_only_warns(self):
        from pystac_client.conformance import ConformanceClasses
        from pystac_client.warnings import DoesNotConformTo

        with serve(StacApi, stac_state(conforms=[*CORE, QUERY])) as url:
            client = self.client(url)
            self.assertFalse(client.conforms_to(ConformanceClasses.FILTER))
            with self.assertWarns(DoesNotConformTo):
                search = client.search(collections=["s2"], filter=self.FILTER_LT_10, filter_lang="cql2-json")
            ids = {i.id for i in search.items()}
        self.assertEqual(len(ids), 23, "the server ignored the filter; pystac-client returned everything")

    def test_pinned_ids_need_collections_on_some_servers(self):
        from pystac_client.exceptions import APIError

        pinned = ["item-03", "item-17"]
        with serve(StacApi, stac_state(require_collections=True)) as url:
            client = self.client(url)
            self.assertEqual(sorted(i.id for i in client.search(ids=pinned, collections=["s2"]).items()), pinned)
            with self.assertRaises(APIError):
                list(client.search(ids=pinned).items())

    def test_default_retries_do_not_cover_429_on_post(self):
        from pystac_client.exceptions import APIError
        from pystac_client.stac_api_io import StacApiIO
        from urllib3 import Retry

        with serve(StacApi, stac_state(fail_first=1)) as url:
            with self.assertRaisesRegex(APIError, "Rate limit"):
                list(self.client(url).search(collections=["s2"]).items())
        status_only = StacApiIO(max_retries=Retry(total=3, backoff_factor=0, status_forcelist=[429]))
        with serve(StacApi, stac_state(fail_first=1)) as url:
            with self.assertRaisesRegex(APIError, "Rate limit"):
                list(self.client(url, stac_io=status_only).search(collections=["s2"]).items())
        retrying = StacApiIO(max_retries=Retry(total=3, backoff_factor=0, status_forcelist=[429],
                                               allowed_methods=None))
        with serve(StacApi, stac_state(fail_first=2)) as url:
            ids = [i.id for i in self.client(url, stac_io=retrying).search(collections=["s2"]).items()]
        self.assertEqual(len(ids), 23)


# --------------------------------------------------------------------------
# exactextract
# --------------------------------------------------------------------------

@unittest.skipUnless(ENABLED, SKIP)
class ExactextractReview(TempDirCase):
    """3x3 cells of 10 m, values 1..9; the zone x 5..20, y 12..30 covers
    cells 1, 2, 4, 5 by 0.5, 1.0, 0.4, 0.8: mean 8.1 / 2.7 = 3.0 by hand."""

    def setUp(self):
        super().setUp()
        import geopandas as gpd
        import numpy as np
        import shapely

        self.np = np
        values = np.arange(1, 10, dtype="float32").reshape(3, 3)
        self.values = write_raster(self.tmp / "v.tif", values, crs="EPSG:3301", x0=0, y0=30)
        holed = values.copy()
        holed[0, 1] = -9999
        self.holed = write_raster(self.tmp / "vnd.tif", holed, crs="EPSG:3301", x0=0, y0=30, nodata=-9999)
        classes = np.array([[1, 1, 2], [2, 1, 2], [2, 2, 2]], dtype="uint8")
        self.classes = write_raster(self.tmp / "cls.tif", classes, crs="EPSG:3301", x0=0, y0=30, nodata=0)
        self.zones = gpd.GeoDataFrame({"bid": ["b1", "b2"]}, crs="EPSG:3301", index=[10, 20],
                                      geometry=[shapely.box(5, 12, 20, 30), shapely.box(20, 0, 30, 10)])

    def extract(self, raster, ops, zones=None, **kwargs):
        from exactextract import exact_extract

        return exact_extract(raster, self.zones if zones is None else zones, ops, **kwargs)

    def test_partial_pixel_coverage_matches_hand_computation(self):
        row = self.extract(self.values, ["mean", "count", "coverage"], output="pandas",
                           include_cols=["bid"]).iloc[0]
        self.assertAlmostEqual(row["mean"], 3.0, places=6)
        self.assertAlmostEqual(row["count"], 2.7, places=6)
        self.np.testing.assert_allclose(row["coverage"], [0.5, 1.0, 0.4, 0.8], rtol=1e-6)

    def test_nodata_cells_are_excluded(self):
        row = self.extract(self.holed, ["mean", "count"], output="pandas").iloc[0]
        self.assertAlmostEqual(row["mean"], 6.1 / 1.7, places=6)
        self.assertAlmostEqual(row["count"], 1.7, places=6)

    def test_categorical_frac_follows_unique_order(self):
        row = self.extract(self.classes, ["unique", "frac"], output="pandas").iloc[0]
        self.assertEqual(list(row["unique"]), [2, 1], "first-seen order, not sorted")
        shares = dict(zip(row["unique"], row["frac"]))
        self.assertAlmostEqual(shares[1], 2.3 / 2.7, places=6)
        self.assertAlmostEqual(shares[2], 0.4 / 2.7, places=6)

    def test_output_shape_and_join_alignment(self):
        self.assertIsInstance(self.extract(self.values, ["mean"]), list)
        result = self.extract(self.values, ["mean"], output="pandas")
        self.assertEqual(list(result.index), [0, 1])
        self.assertTrue(self.zones.join(result)["mean"].isna().all(),
                        "join on a non-default index silently misaligns")
        kept = self.extract(self.values, ["mean"], output="pandas", include_cols=["bid"])
        self.assertEqual(dict(zip(kept["bid"], kept["mean"].round(6))), {"b1": 3.0, "b2": 9.0})

    def test_crs_mismatch_only_warns_and_returns_wrong_values(self):
        with self.assertWarnsRegex(RuntimeWarning, "does not exactly match"):
            row = self.extract(self.values, ["mean", "count"], zones=self.zones.to_crs(4326),
                               output="pandas").iloc[0]
        self.assertLess(row["count"], 1e-6)

    @unittest.skipUnless(CLI_IMAGE, "set OPENMAPSTACK_EXACTEXTRACT_CLI_IMAGE to check the CLI")
    def test_cli_syntax_output_formats_and_id_column(self):
        if shutil.which("docker") is None:
            self.fail("OPENMAPSTACK_EXACTEXTRACT_CLI_IMAGE is set but docker is missing")
        self.zones.to_file(self.tmp / "zones.geojson", driver="GeoJSON")

        def cli(*args):
            command = ["docker", "run", "--rm", "-u", f"{os.getuid()}:{os.getgid()}",
                       "-v", f"{self.tmp}:/w", "-w", "/w", CLI_IMAGE, "-p", "zones.geojson", *args]
            return subprocess.run(command, capture_output=True, text=True)

        good = cli("-r", "v.tif", "-f", "bid", "-s", "mean", "-s", "count", "-o", "out.csv")
        self.assertEqual(good.returncode, 0, good.stderr)
        rows = [line.split(",") for line in (self.tmp / "out.csv").read_text().split()]
        self.assertEqual(rows[0], ["bid", "mean", "count"])
        self.assertEqual(rows[1][0], "b1")
        self.assertAlmostEqual(float(rows[1][1]), 3.0, places=6)
        self.assertAlmostEqual(float(rows[1][2]), 2.7, places=6)
        gpkg = cli("-r", "v.tif", "-s", "median", "-o", "out.gpkg")
        self.assertNotEqual(gpkg.returncode, 0)
        self.assertIn("Unknown output format", gpkg.stderr)
        no_id = cli("-r", "v.tif", "-s", "mean", "-o", "no_id.csv")
        self.assertEqual(no_id.returncode, 0, no_id.stderr)
        lines = (self.tmp / "no_id.csv").read_text().split()
        self.assertEqual(lines[0], "mean,", "no -f: no id column, and a header with an empty field")
        self.assertEqual(len(lines[1].split(",")), 1)


# --------------------------------------------------------------------------
# planetary-computer against loopback token and blob endpoints
# --------------------------------------------------------------------------

def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class PlanetaryFakes(QuietHandler):
    """/token/<account>/<container> issues SAS tokens; /blob/<name> serves the
    fixture with Range support and Azure's errors: 409 unsigned, 403 expired."""

    def do_GET(self):
        url = urlparse(self.path)
        if url.path.startswith("/token/"):
            self.state["token_requests"] += 1
            expiry = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.state["ttl"])
            token = f"st={iso(dt.datetime.now(dt.timezone.utc))}&se={iso(expiry)}&sp=rl&sig=fake"
            return self.send_json(200, {"token": token, "msft:expiry": iso(expiry)})
        if not url.path.startswith("/blob/"):
            return self.send_json(404, {})
        query = parse_qs(url.query)
        if "se" not in query:
            return self.azure_error(409, "PublicAccessNotPermitted")
        expiry = dt.datetime.fromisoformat(query["se"][0].replace("Z", "+00:00"))
        if expiry <= dt.datetime.now(dt.timezone.utc) + self.state["clock_skew"]:
            return self.azure_error(403, "AuthenticationFailed")
        data = self.state["blob"]
        start, end = 0, len(data) - 1
        if "Range" in self.headers:
            first, last = self.headers["Range"].split("=")[1].split("-")
            start, end = int(first), min(int(last or end), end)
        self.send_response(206 if "Range" in self.headers else 200)
        self.send_header("Content-Type", "image/tiff")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if "Range" in self.headers:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.end_headers()
        self.wfile.write(data[start:end + 1])

    do_HEAD = do_GET

    def azure_error(self, status, code):
        body = f"<?xml version=\"1.0\"?><Error><Code>{code}</Code></Error>".encode()
        self.send_response(status)
        self.send_header("x-ms-error-code", code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


@unittest.skipUnless(ENABLED, SKIP)
class PlanetaryComputerReview(TempDirCase):
    def setUp(self):
        super().setUp()
        import numpy as np
        import planetary_computer.sas as sas
        import planetary_computer.settings as settings

        self.np = np
        self.sas = sas
        rng = np.random.default_rng(159)
        self.array = rng.integers(1, 60000, size=(512, 512), dtype="uint16")
        path = write_raster(self.tmp / "blob.tif", self.array, nodata=0, driver="COG",
                            blocksize=128, compress="none")
        self.state = {"ttl": 2700, "token_requests": 0, "clock_skew": dt.timedelta(0),
                      "blob": Path(path).read_bytes()}
        self.server = serve(PlanetaryFakes, self.state)
        self.url = self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)
        env = {"PC_SDK_SAS_URL": self.url + "/token", "PC_SDK_SUBSCRIPTION_KEY": ""}
        old = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        settings.Settings.get.cache_clear()
        self.addCleanup(settings.Settings.get.cache_clear)
        sas.TOKEN_CACHE.clear()
        self.addCleanup(sas.TOKEN_CACHE.clear)

    def gdal_env(self):
        import rasterio

        return rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", VSI_CACHE=False,
                            GDAL_HTTP_MAX_RETRY=0, CPL_VSIL_CURL_CACHE_SIZE=0)

    def signed(self, name):
        token = self.sas.get_token("fakeaccount", "fakecontainer")
        return token.sign(f"{self.url}/blob/{name}").href

    def test_token_is_cached_until_less_than_a_minute_remains(self):
        first = self.sas.get_token("fakeaccount", "fakecontainer")
        again = self.sas.get_token("fakeaccount", "fakecontainer")
        self.assertIs(first, again)
        self.assertEqual(self.state["token_requests"], 1)
        self.assertGreater(first.ttl(), 2600)
        first.expiry = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=59)
        self.assertIsNot(self.sas.get_token("fakeaccount", "fakecontainer"), first)
        self.assertEqual(self.state["token_requests"], 2)

    def test_signing_an_already_signed_href_is_a_no_op_even_when_expired(self):
        import planetary_computer

        expired = ("https://acct.blob.core.windows.net/cont/scene/B04.tif"
                   "?st=2020-01-01T00%3A00%3A00Z&se=2020-01-01T01%3A00%3A00Z&sp=rl&sig=old")
        self.assertEqual(planetary_computer.sign(expired), expired)
        self.assertEqual(self.state["token_requests"], 0)

    def test_unsigned_and_expired_reads_raise_instead_of_returning_zeros(self):
        import rasterio
        from rasterio.errors import RasterioIOError

        with self.gdal_env():
            with self.assertRaisesRegex(RasterioIOError, "409"):
                rasterio.open(f"{self.url}/blob/unsigned.tif")
            with rasterio.open(self.signed("valid.tif")) as src:
                self.assertTrue(self.np.array_equal(src.read(1), self.array))
            self.state["clock_skew"] = dt.timedelta(hours=1)
            with self.assertRaisesRegex(RasterioIOError, "403"):
                rasterio.open(self.signed("expired.tif"))

    def test_lazy_graph_built_with_a_token_fails_after_it_expires(self):
        import rioxarray
        from rasterio.errors import RasterioIOError

        with self.gdal_env():
            lazy = rioxarray.open_rasterio(self.signed("long-run.tif"), chunks={"x": 128, "y": 128})
            self.state["clock_skew"] = dt.timedelta(hours=1)  # the run outlives the token
            with self.assertRaises(RasterioIOError) as caught:
                lazy.isel(band=0, x=slice(384, 512), y=slice(384, 512)).values
        chain, error = [], caught.exception
        while error is not None:
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        text = " | ".join(chain)
        self.assertIn("TIFFReadEncodedTile", text)
        self.assertNotIn("403", text, "a mid-run expiry reads as a TIFF error, not as HTTP 403")


if __name__ == "__main__":
    unittest.main()
