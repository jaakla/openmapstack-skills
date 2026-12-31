"""Execute the shipped grid alignment snippet of raster-grids-and-zonal.md (#330).

Opt in with OPENMAPSTACK_RASTER_TESTS=1 after installing
examples/raster-access/requirements.txt. Missing dependencies then fail, never
skip. The test needs rasterio and numpy only: the raster examples workflow
installs no geopandas or odc-stac.

The fixture is a 4 x 4 linear plane on 10 m cells in EPSG:3301 and the same
plane sampled on a grid shifted by half a cell (5 m) east. Both have the same
shape, so only the transform tells them apart. Bilinear interpolation of a
linear plane is exact, so warping the shifted copy back must give the plane
wherever the copy covers a whole cell.

A second fixture has fine geographic cells: 1e-5 degree in EPSG:4326, about a
metre. A fixed tolerance of 1e-5 in CRS units, as Affine.almost_equals uses,
takes a grid shifted by half a cell, by 0.99 cell, or with cells 1.9 times as
large for the same grid (#330 review). Each must be refused, or warped.
Three more cases fail on behaviour where only the text of same_grid caught a
regression before: a shift of 0.3 cell (a tolerance of 0.4 cell takes it), half
a cell of 1e-7 degree (a tolerance of 1e-6 in CRS units is ten such cells), and
the same transform and shape in ETRS89 (EPSG:4258), not WGS 84 (a check without
the CRS takes it).

The other direction: one CRS written two ways (ESRI WKT of EPSG:4326 and EPSG:3301
in an ASCII grid's .prj) and a grid read back from JSON, with a list for its shape,
are the same grid; a PROJ string, which PROJ matches to the wrong code at the default
confidence, is not. A crop, a sub-window on the same lattice, is another grid: refused
without a method, and exact with any.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import unittest

from tests.markdown_blocks import located_block
from tests.test_specialist_tasks import task


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "skills/open-map-stack/references/raster-grids-and-zonal.md"
ALIGN = "Align rasters to one explicit grid"
X0, Y0, CELL, SHIFT = 650000.0, 6470040.0, 10.0, 5.0
NODATA = -9999.0
NODATA_CELL = (2, 2)  # in b.tif
SAME_CRS_CONDITION = 'if not same_crs(a["crs"], b["crs"]) or tuple(a["shape"]) != tuple(b["shape"]):  # JSON gives lists'
SAME_GRID = '''def same_grid(a, b, tolerance=1e-6):
    """Same CRS and shape, and each corner of one grid within tolerance cells of the other's."""
    ''' + SAME_CRS_CONDITION + '''
        return False
    rows, cols = a["shape"]
    ta, tb = a["transform"], b["transform"]
    cell = min(math.hypot(ta.a, ta.d), math.hypot(ta.b, ta.e))
    corners = [(0, 0), (cols, 0), (0, rows), (cols, rows)]
    return all(math.dist(ta @ corner, tb @ corner) <= tolerance * cell for corner in corners)'''
# The rule a6bdc96 shipped: an absolute 1e-5 per transform element, in CRS units.
ABSOLUTE_SAME_GRID = '''def same_grid(a, b):
    return (a["crs"] == b["crs"] and a["transform"].almost_equals(b["transform"])
            and a["shape"] == b["shape"])'''
MASKED_READ = "src.read(1, masked=True)"
# The block's `@` on affine transforms needs affine 3; affine 2.4.0 raises a TypeError.
AFFINE_COMMENT = "# `@` on an affine transform needs affine 3 or later; on affine 2 it raises a TypeError."
AFFINE_RULE = ("The block applies affine transforms with `@`, which needs affine 3 or later: on affine 2 it raises "
               "a TypeError, and rasterio does not require affine 3.")
# The locks of the jobs that run the block: they must hold affine 3 for its `@`.
AFFINE_LOCKS = ("examples/raster-access/requirements.txt", "evals/requirements-raster-stack.txt")
COVERAGE_MASK = "out[coverage < 1 - 1e-6] = np.nan  # partly covered: a value from one side"
# The tested prompt's expected refusal (evals/specialist-tasks/raster-analysis.yaml).
SHIFTED = task("raster-analysis", "raster-shifted-grid-without-target")["expected"]
REFUSAL = SHIFTED["refusal"]
# The fine geographic fixture: 4 x 4 cells of 1e-5 degree in EPSG:4326. Each case is
# b's grid, as (x shift, cell size) in units of a's cell, a's cell in degrees, and b's
# CRS; a and b have the same shape.
GEO_X0, GEO_Y0, GEO_CELL, GEO_CRS = 26.72, 58.38, 1e-5, "EPSG:4326"
FINE_CASES = {
    "half a cell east": (0.5, 1.0, GEO_CELL, GEO_CRS),
    "0.99 cell east": (0.99, 1.0, GEO_CELL, GEO_CRS),
    "cells 1.9 times as large": (0.0, 1.9, GEO_CELL, GEO_CRS),
    "0.3 cell east": (0.3, 1.0, GEO_CELL, GEO_CRS),
    "half a cell of 1e-7 degree east": (0.5, 1.0, 1e-7, GEO_CRS),
    "the same transform in ETRS89": (0.0, 1.0, GEO_CELL, "EPSG:4258"),
}
NOISE = 1e-9  # a shift of 1e-9 cell is float noise: the same grid


def raster_tests(cls):
    return unittest.skipUnless(
        os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
        "optional raster runtime; set OPENMAPSTACK_RASTER_TESTS=1",
    )(cls)


class Drift(Exception):
    """A mutation target is gone: not an oracle failure."""


def alignment_block(replace=()):
    code = located_block(ALIGN, guide=GUIDE)[1]
    for old, new in replace:
        if code.count(old) != 1:
            raise Drift(f"target {old!r} drifted in {ALIGN!r}")
        code = code.replace(old, new)
    return code


def plane(x0):
    """The plane 0.1 x + 0.01 y at the cell centres of a 4 x 4 grid starting at x0."""
    import numpy as np

    xs = x0 + CELL / 2 + CELL * np.arange(4)
    ys = Y0 - CELL / 2 - CELL * np.arange(4)
    return 0.1 * (xs[None, :] - X0) + 0.01 * (Y0 - ys[:, None])


def write(path, values, x0, nodata=None, y0=Y0, cell=CELL, crs="EPSG:3301"):
    import rasterio
    from rasterio.transform import from_origin

    with rasterio.open(path, "w", driver="GTiff", width=4, height=4, count=1, dtype=values.dtype.name,
                       crs=crs, transform=from_origin(x0, y0, cell, cell), nodata=nodata) as dst:
        dst.write(values, 1)


def geo_centres(shift=0.0, size=1.0, base=GEO_CELL):
    """Cell centres (x, y) in degrees of the 4 x 4 fine grid shifted and scaled in units of a cell."""
    import numpy as np

    cell = size * base
    x0 = GEO_X0 + shift * base
    return x0 + cell * (0.5 + np.arange(4)), GEO_Y0 - cell * (0.5 + np.arange(4))


def geo_plane(shift=0.0, size=1.0, base=GEO_CELL):
    """A linear plane, one unit per cell of a's grid east and 0.1 south, at those centres."""
    xs, ys = geo_centres(shift, size, base)
    return (xs[None, :] - GEO_X0) / base + 0.1 * (GEO_Y0 - ys[:, None]) / base


def write_geo(path, shift=0.0, size=1.0, base=GEO_CELL, crs=GEO_CRS):
    write(path, geo_plane(shift, size, base), GEO_X0 + shift * base, y0=GEO_Y0, cell=size * base, crs=crs)


def geo_a(base):
    """a's file for a cell size: a is always on its own grid in EPSG:4326."""
    return f"geo_a_{base:g}.tif"


@raster_tests
class GridAlignmentSnippetTests(unittest.TestCase):
    def setUp(self):
        import numpy as np

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        write("a.tif", plane(X0), X0)
        shifted = plane(X0 + SHIFT)
        shifted[NODATA_CELL] = NODATA
        write("b.tif", shifted, X0 + SHIFT, nodata=NODATA)
        # Codes 1..4 by column, on the shifted grid: a categorical raster.
        write("classes.tif", np.tile(np.arange(1, 5, dtype="uint8"), (4, 1)), X0 + SHIFT, nodata=0)
        self.np = np

    def run_block(self, replace=()):
        namespace = {"__name__": "__alignment_reference__"}
        exec(compile(alignment_block(replace), f"{GUIDE}:align", "exec"), namespace)
        return namespace

    def assert_aligned(self, b):
        """b on a's grid: the plane wherever valid cells of b cover the whole target cell,
        and NaN in each cell they cover only in part."""
        np = self.np
        expected = plane(X0)
        partly = np.zeros((4, 4), bool)
        partly[:, 0] = True  # column 0 lies half outside b
        partly[NODATA_CELL[0], 2:4] = True  # each holds half of b's NoData cell
        self.assertGreater(float(np.nanmin(b)), NODATA / 10, "NoData was warped as a value")
        np.testing.assert_allclose(b[~partly], expected[~partly], rtol=0, atol=1e-9,
                                   err_msg="b warped onto a's grid must be the plane")
        self.assertTrue(bool(np.isnan(b[partly]).all()),
                        f"a partly covered cell got a value from one side: {b[partly]}")

    def test_a_shifted_grid_is_refused_without_a_resampling_method(self):
        """The tested prompt's insufficient-data case: no target grid, no method, no difference."""
        namespace = self.run_block()
        self.assertEqual(SHIFTED["error"], "ValueError")
        with self.assertRaisesRegex(ValueError, REFUSAL) as caught:
            namespace["on_grid"]("b.tif", namespace["grid"])
        message = str(caught.exception)
        for name, x in SHIFTED["grids"].items():  # both grids are named, by their x origin
            with self.subTest(grid=name):
                self.assertIn(repr(float(x)), message, f"the refusal does not name the {name} grid")

    def test_a_shifted_grid_is_warped_with_bilinear_onto_the_explicit_grid(self):
        np = self.np
        namespace = self.run_block()
        self.assertTrue(np.array_equal(namespace["a"], plane(X0)), "a is already on the grid")
        b = namespace["b"]
        self.assertEqual(b.shape, (4, 4))
        self.assert_aligned(b)

    def test_band_nodata_stays_nan(self):
        """On its own grid b is returned as read: its NoData cell is NaN, not -9999."""
        import rasterio

        np = self.np
        namespace = self.run_block()
        with rasterio.open("b.tif") as src:
            own = namespace["grid_of"](src)
        b = namespace["on_grid"]("b.tif", own)
        self.assertTrue(bool(np.isnan(b[NODATA_CELL])), "NoData read as a value")
        self.assertEqual(int(np.isnan(b).sum()), 1)

    def test_a_categorical_raster_under_nearest_keeps_its_codes(self):
        np = self.np
        namespace = self.run_block()
        resampling = namespace["Resampling"]
        nearest = namespace["on_grid"]("classes.tif", namespace["grid"], resampling.nearest)
        self.assertLessEqual(set(np.unique(nearest[~np.isnan(nearest)])), {1.0, 2.0, 3.0, 4.0})
        bilinear = namespace["on_grid"]("classes.tif", namespace["grid"], resampling.bilinear)
        invented = set(np.unique(bilinear[~np.isnan(bilinear)])) - {1.0, 2.0, 3.0, 4.0}
        self.assertTrue(invented, "bilinear invents codes between classes: the table forbids it")

    def test_each_mutation_fails(self):
        mutations = {
            "same_grid compares shape only": (SAME_GRID, 'def same_grid(a, b):\n    return a["shape"] == b["shape"]'),
            "same_grid drops the transform": (
                SAME_GRID, 'def same_grid(a, b):\n    return a["crs"] == b["crs"] and a["shape"] == b["shape"]'),
        }
        for name, change in mutations.items():
            with self.subTest(mutation=name):
                namespace = self.run_block((change,))
                with self.assertRaises(AssertionError):
                    self.assert_aligned(namespace["b"])
                with self.assertRaises(AssertionError):  # combined silently, not refused
                    with self.assertRaisesRegex(ValueError, REFUSAL):
                        namespace["on_grid"]("b.tif", namespace["grid"])
        with self.subTest(mutation="an unmasked read"):
            namespace = self.run_block(((MASKED_READ, "src.read(1)"),))
            with self.assertRaisesRegex(AssertionError, "NoData was warped as a value"):
                self.assert_aligned(namespace["b"])
        with self.subTest(mutation="no coverage mask"):
            # GDAL fills column 0 from one side, off by half a cell of slope (0.1 * 5 m).
            namespace = self.run_block(((COVERAGE_MASK, "pass"),))
            with self.assertRaisesRegex(AssertionError, "a partly covered cell got a value from one side"):
                self.assert_aligned(namespace["b"])
            np = self.np
            np.testing.assert_allclose(namespace["b"][:, 0] - plane(X0)[:, 0], 0.1 * SHIFT, atol=1e-9)


@raster_tests
class FineGeographicGridTests(unittest.TestCase):
    """EPSG:4326 cells of 1e-5 degree: a tolerance in CRS units is as large as a cell (#330)."""

    def setUp(self):
        import numpy as np

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        # The block's own example reads a.tif and b.tif.
        write("a.tif", plane(X0), X0)
        write("b.tif", plane(X0 + SHIFT), X0 + SHIFT)
        for base in {case[2] for case in FINE_CASES.values()}:
            write_geo(geo_a(base), base=base)
        for number, case in enumerate(FINE_CASES.values()):
            write_geo(f"geo_b{number}.tif", *case)
        write_geo("geo_noise.tif", NOISE)
        self.np = np

    def run_block(self, replace=()):
        namespace = {"__name__": "__alignment_reference__"}
        exec(compile(alignment_block(replace), f"{GUIDE}:align", "exec"), namespace)
        return namespace

    def assert_fine_grids_refused_or_warped(self, namespace):
        """Each fine case is another grid: refused without a method, and warped with one.
        Its unwarped array is never returned."""
        import rasterio

        np = self.np
        for number, (name, (shift, size, base, crs)) in enumerate(FINE_CASES.items()):
            with rasterio.open(geo_a(base)) as src:
                grid = namespace["grid_of"](src)
            expected = geo_plane(base=base)
            xs, ys = geo_centres(base=base)
            path = f"geo_b{number}.tif"
            with rasterio.open(path) as src:
                self.assertFalse(namespace["same_grid"](namespace["grid_of"](src), grid),
                                 f"{name}: counted as the same grid")
            with self.assertRaisesRegex(ValueError, REFUSAL, msg=f"{name}: not refused without a method"):
                namespace["on_grid"](path, grid)
            warped = namespace["on_grid"](path, grid, namespace["Resampling"].bilinear)
            # Bilinear is exact on a plane where a's cell centre lies between b's centres.
            bx, by = geo_centres(shift, size, base)
            inside = (((xs >= bx[0]) & (xs <= bx[-1]))[None, :] & ((ys <= by[0]) & (ys >= by[-1]))[:, None])
            self.assertTrue(inside.any(), f"{name}: the fixture checks no cell")
            np.testing.assert_allclose(warped[inside], expected[inside], rtol=0, atol=1e-6,
                                       err_msg=f"{name}: b is not on a's grid")

    def test_each_fine_grid_is_refused_or_warped(self):
        self.assert_fine_grids_refused_or_warped(self.run_block())

    def test_float_noise_is_the_same_grid(self):
        """A shift of 1e-9 cell: the array is returned as read, with no method needed."""
        import rasterio

        np = self.np
        namespace = self.run_block()
        with rasterio.open(geo_a(GEO_CELL)) as src:
            grid = namespace["grid_of"](src)
        with rasterio.open("geo_noise.tif") as src:
            self.assertTrue(namespace["same_grid"](namespace["grid_of"](src), grid))
        self.assertTrue(np.array_equal(namespace["on_grid"]("geo_noise.tif", grid), geo_plane(NOISE)))

    def test_each_mutation_fails(self):
        mutations = {
            "an absolute 1e-5 per element, as a6bdc96 shipped": (SAME_GRID, ABSOLUTE_SAME_GRID),
            "a tolerance in CRS units, not in cells": ("<= tolerance * cell", "<= 1e-5"),
            "the origin only": ("corners = [(0, 0), (cols, 0), (0, rows), (cols, rows)]", "corners = [(0, 0)]"),
            "a tolerance of 1e-6 in CRS units": ("<= tolerance * cell", "<= tolerance"),
            "a tolerance of 0.4 cell": ("tolerance=1e-6", "tolerance=0.4"),
            "no CRS comparison": (SAME_CRS_CONDITION, 'if tuple(a["shape"]) != tuple(b["shape"]):'),
        }
        for name, change in mutations.items():
            with self.subTest(mutation=name):
                namespace = self.run_block((change,))
                with self.assertRaisesRegex(AssertionError, "counted as the same grid"):
                    self.assert_fine_grids_refused_or_warped(namespace)


NO_CRS = "if not a or not b:  # no CRS: CRS.from_user_input would raise CRSError, not refuse"
SAME_CRS = '''def same_crs(a, b):
    """One CRS however it is written: equal except for axis order, or one EPSG code PROJ is sure of."""
    ''' + NO_CRS + '''
        return False
    a, b = CRS.from_user_input(a), CRS.from_user_input(b)
    if a.equals(b, ignore_axis_order=True):
        return True
    code = a.to_epsg(confidence_threshold=90)  # the default, 70, matches PROJ strings to the wrong code
    return code is not None and code == b.to_epsg(confidence_threshold=90)'''
EPSG_CODE = "code = a.to_epsg(confidence_threshold=90)"
EPSG_MATCH = "return code is not None and code == b.to_epsg(confidence_threshold=90)"
# EPSG:3301 as PROJ writes it: no datum name, so PROJ matches it to EPSG:3300 at a confidence of 70.
LOSSY_3301 = ("+proj=lcc +lat_0=57.5175539305556 +lon_0=24 +lat_1=59.3333333333333 +lat_2=58 "
              "+x_0=500000 +y_0=6375000 +ellps=GRS80 +units=m +no_defs")


@raster_tests
class CrsSpellingTests(unittest.TestCase):
    """One grid whose CRS is written two ways is the same grid; a lossy or another CRS is not.

    GDAL writes an ASCII grid's CRS as ESRI WKT in a .prj, as ArcGIS writes it in a
    .aux.xml. Read back, EPSG:4326 differs from the GeoTIFF's CRS in axis order only, and
    EPSG:3301 in names that only PROJ's identification resolves: rasterio's == refuses both.
    A PROJ string has no datum name; PROJ matches the one of EPSG:3301 to EPSG:3300 at a
    confidence of 70, the default threshold of to_epsg.
    """

    def setUp(self):
        from rasterio.shutil import copy

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        write("a.tif", plane(X0), X0)  # the block's own example reads a.tif and b.tif
        write("b.tif", plane(X0 + SHIFT), X0 + SHIFT)
        write_geo("geo.tif")
        for name in ("a", "geo"):
            copy(f"{name}.tif", f"{name}.asc", driver="AAIGrid")

    def run_block(self, replace=()):
        namespace = {"__name__": "__alignment_reference__"}
        exec(compile(alignment_block(replace), f"{GUIDE}:align", "exec"), namespace)
        return namespace

    def assert_spellings(self, namespace):
        import numpy as np
        import rasterio

        for name in ("a", "geo"):
            with rasterio.open(f"{name}.tif") as src:
                grid = namespace["grid_of"](src)
            with rasterio.open(f"{name}.asc") as src:
                self.assertNotEqual(src.crs, grid["crs"], f"{name}.asc: the fixture no longer spells the CRS "
                                    "another way; find another spelling")
                as_read = np.ma.filled(src.read(1, masked=True).astype("float64"), np.nan)
            try:
                values = namespace["on_grid"](f"{name}.asc", grid)
            except ValueError as error:
                self.fail(f"{name}.asc: one CRS written two ways refused: {str(error)[:80]}")
            self.assertTrue(np.array_equal(values, as_read), f"{name}.asc: one CRS written two ways warped")
        with rasterio.open("a.tif") as src:
            grid = namespace["grid_of"](src)
        for code in ("EPSG:3301", "EPSG:3300"):
            self.assertFalse(namespace["same_grid"](dict(grid, crs=LOSSY_3301), dict(grid, crs=code)),
                             f"EPSG:3301 as a PROJ string, with no datum name, counted as {code}")
        recorded = {"crs": "EPSG:3301", "transform": grid["transform"], "shape": list(grid["shape"])}
        self.assertTrue(namespace["same_grid"](grid, recorded), "a grid read back from JSON refused")
        # A raster without a CRS is refused with the block's own message, not a CRSError.
        write("nocrs.tif", plane(X0), X0, crs=None)
        try:
            for missing in (None, ""):
                self.assertFalse(namespace["same_grid"](dict(grid, crs=missing), grid),
                                 f"a grid with CRS {missing!r} counted as the same grid")
            namespace["on_grid"]("nocrs.tif", grid)
        except ValueError as error:
            self.assertIn("nocrs.tif is on another grid", str(error),
                          f"a raster without a CRS: {type(error).__name__} {str(error)[:60]}")
        else:
            self.fail("a raster without a CRS taken as on the grid")

    def test_one_crs_written_two_ways_is_the_same_grid(self):
        self.assert_spellings(self.run_block())

    def test_each_mutation_fails(self):
        mutations = {
            "rasterio ==, as f2b51b3 shipped": (
                (SAME_CRS_CONDITION, 'if a["crs"] != b["crs"] or a["shape"] != b["shape"]:'),),
            "axis order counts": (("ignore_axis_order=True", "ignore_axis_order=False"),),
            "no EPSG identification": ((EPSG_MATCH, "return False"),),
            "to_epsg's default confidence, 70": (
                (EPSG_CODE, "code = a.to_epsg()"), (EPSG_MATCH, "return code is not None and code == b.to_epsg()")),
            "no check for a missing CRS, as 74236fa shipped": ((NO_CRS + "\n        return False", "pass"),),
            "shapes compared as given": (
                ('tuple(a["shape"]) != tuple(b["shape"])', 'a["shape"] != b["shape"]'),),
        }
        for name, changes in mutations.items():
            with self.subTest(mutation=name):
                namespace = self.run_block(changes)
                with self.assertRaises(AssertionError):
                    self.assert_spellings(namespace)


@raster_tests
class FinerGridEdgeTests(unittest.TestCase):
    """The limit the guide states for a finer target grid holds for the shipped on_grid.

    A plane on 6 x 6 cells of 10 m goes onto cells of 2.5 m with bilinear. Inside half a
    source cell of the edge, fully covered cells take a value from one side (GDAL holds the
    edge cell's value across the edge); every cell farther in is exact. If GDAL ever stops
    doing that, the sentence is no longer needed and this test says so.
    """

    def test_bilinear_holds_the_edge_value_only_within_half_a_source_cell(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        write("a.tif", plane(X0), X0)  # the block's own example reads a.tif and b.tif
        write("b.tif", plane(X0 + SHIFT), X0 + SHIFT)
        namespace = {"__name__": "__alignment_reference__"}
        exec(compile(alignment_block(), f"{GUIDE}:align", "exec"), namespace)
        on_grid, resampling = namespace["on_grid"], namespace["Resampling"]

        n, cell, fine, margin = 6, 10.0, 2.5, 20.0
        xs = X0 + cell * (np.arange(n) + 0.5)
        ys = Y0 - cell * (np.arange(n) + 0.5)
        values = 0.1 * (xs[None, :] - X0) + 0.01 * (Y0 - ys[:, None])
        with rasterio.open("s.tif", "w", driver="GTiff", width=n, height=n, count=1, dtype="float64",
                           crs="EPSG:3301", transform=from_origin(X0, Y0, cell, cell), nodata=np.nan) as dst:
            dst.write(values, 1)
        size = int((n * cell + 2 * margin) / fine)
        target = {"crs": rasterio.crs.CRS.from_epsg(3301),
                  "transform": from_origin(X0 - margin, Y0 + margin, fine, fine), "shape": (size, size)}
        out = on_grid("s.tif", target, resampling.bilinear)

        tx, ty = np.meshgrid(X0 - margin + fine * (np.arange(size) + 0.5),
                             Y0 + margin - fine * (np.arange(size) + 0.5))
        expected = 0.1 * (tx - X0) + 0.01 * (Y0 - ty)
        to_edge = np.minimum.reduce([tx - X0, X0 + n * cell - tx, Y0 - ty, ty - (Y0 - n * cell)])
        kept = np.isfinite(out)
        off = kept & (np.abs(np.where(kept, out, 0.0) - expected) > 1e-6)
        inner = kept & (to_edge > cell / 2)
        self.assertGreater(int(off.sum()), 0, "no one-sided cell near the edge: the guide's sentence on finer "
                                              "grids describes behaviour GDAL no longer has")
        self.assertLessEqual(float(to_edge[off].max()), cell / 2, "a one-sided value farther in than half a source cell")
        self.assertTrue(bool(np.all(np.abs(out[inner] - expected[inner]) < 1e-6)),
                        "a cell farther in than half a source cell is not exact")


PAD = 'valid = np.pad(np.isfinite(values).astype("float64"), 1)'
CROP_METHODS = ("nearest", "bilinear", "cubic", "cubic_spline", "lanczos", "average", "mode", "sum")


@raster_tests
class CropTests(unittest.TestCase):
    """A sub-window on the same lattice (a crop) is another grid: refused without a method,
    and with any method on_grid returns exactly the cells of the window (#330 review).

    The source is 8 x 8 cells of 10 m with one NoData cell. The windows: one inside, one
    on the source's top-left corner (the same origin, so only the shape tells them apart),
    and one around the NoData cell."""

    WINDOWS = {"inside": (1, 2, 5, 4), "at the corner": (0, 0, 8, 3), "around NoData": (2, 3, 3, 3)}

    def setUp(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        write("a.tif", plane(X0), X0)  # the block's own example reads a.tif and b.tif
        write("b.tif", plane(X0 + SHIFT), X0 + SHIFT)
        values = np.random.default_rng(330).random((8, 8)) * 100
        values[3, 4] = NODATA
        with rasterio.open("s.tif", "w", driver="GTiff", width=8, height=8, count=1, dtype="float64",
                           nodata=NODATA, crs="EPSG:3301", transform=from_origin(X0, Y0, CELL, CELL)) as dst:
            dst.write(values, 1)
        self.truth = np.where(values == NODATA, np.nan, values)

    def run_block(self, replace=()):
        namespace = {"__name__": "__alignment_reference__"}
        exec(compile(alignment_block(replace), f"{GUIDE}:align", "exec"), namespace)
        return namespace

    def assert_crops(self, namespace):
        import numpy as np
        import rasterio
        from rasterio.windows import Window

        with rasterio.open("s.tif") as src:
            for name, (row, col, height, width) in self.WINDOWS.items():
                window = Window(col, row, width, height)
                grid = {"crs": src.crs, "transform": src.window_transform(window), "shape": (height, width)}
                with self.assertRaisesRegex(ValueError, REFUSAL, msg=f"{name}: a crop taken without a method"):
                    namespace["on_grid"]("s.tif", grid)
                expected = self.truth[row:row + height, col:col + width]
                for method in CROP_METHODS:
                    out = namespace["on_grid"]("s.tif", grid, namespace["Resampling"][method])
                    self.assertTrue(np.array_equal(out, expected, equal_nan=True),
                                    f"{name}, {method}: not an exact crop")

    def test_a_crop_is_refused_without_a_method_and_exact_with_any(self):
        self.assert_crops(self.run_block())

    def test_each_mutation_fails(self):
        mutations = {
            "shapes not compared": ((SAME_CRS_CONDITION, 'if not same_crs(a["crs"], b["crs"]):'),
                                    "at the corner: a crop taken without a method"),
            "no ring of zeros around the coverage": ((PAD, 'valid = np.isfinite(values).astype("float64")'),
                                                     "inside, nearest: not an exact crop"),
        }
        for name, (change, message) in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaisesRegex(AssertionError, re.escape(message)):
                    self.assert_crops(self.run_block((change,)))


class GridAlignmentStructureTests(unittest.TestCase):
    """Run without raster dependencies."""

    def test_the_block_compares_crs_transform_and_shape(self):
        block = alignment_block()
        self.assertIn(SAME_CRS, block)
        self.assertIn(SAME_GRID, block)
        self.assertIn(MASKED_READ, block)
        self.assertLess(block.index("if resampling is None:"), block.index("reproject(values"),
                        "another grid is refused before any warp without a method")
        self.assertIn("src_nodata=np.nan", block)
        self.assertIn("dst_nodata=np.nan", block)
        self.assertIn(COVERAGE_MASK, block)
        self.assertIn("resampling=Resampling.average)", block)
        self.assertLess(block.index("coverage = np.zeros"), block.index(COVERAGE_MASK))

    def test_the_affine_requirement_ships_and_the_locks_meet_it(self):
        """`@` on an Affine raises a TypeError on affine 2.4.0; affine 3 deprecates `*` for it."""
        block = alignment_block()
        self.assertIn(" @ ", block, "the block no longer uses @: drop the affine requirement with it")
        self.assertTrue(block.startswith(AFFINE_COMMENT + "\n"), "the block does not open with the affine requirement")
        self.assertIn(AFFINE_RULE, " ".join(GUIDE.read_text(encoding="utf-8").split()))
        # Guidance that warns against a tool version rests on its registry entry (AGENTS.md).
        self.assertIn("needs affine 3 or later and raises a TypeError on affine 2",
                      (ROOT / "registry/tools/rasterio.yaml").read_text(encoding="utf-8"),
                      "registry/tools/rasterio.yaml records no affine 3 requirement for `@`")
        for lock in AFFINE_LOCKS:
            with self.subTest(lock=lock):
                pins = re.findall(r"^affine==(\d+)\.", (ROOT / lock).read_text(encoding="utf-8"), re.M)
                self.assertEqual(len(pins), 1, f"{lock} pins no affine version")
                self.assertGreaterEqual(int(pins[0]), 3, f"{lock} pins affine {pins[0]}: the block's @ needs affine 3")

    def test_the_rule_ships(self):
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        for needle in ("Two rasters share a grid only when their CRS, transform and shape are all equal.",
                       "Equal shapes are not evidence of alignment",
                       "Measure a transform difference in cells, never in CRS units:",
                       "Compare two CRSs as definitions, not as text.",
                       "or that PROJ identifies as one EPSG code with a confidence of at least 90.",
                       "It also refuses a raster without a CRS, as on another grid.",
                       "Otherwise stop and report the mismatch.",
                       "A sub-window on the same lattice, a crop, has another shape: without a method `on_grid` "
                       "refuses it as on another grid, and with any method it returns an exact crop (`nearest` "
                       "copies the cells, and GDAL gives the same values with the other methods).",
                       "`on_grid` sets such cells to NaN",
                       "On a finer target grid, a fully covered cell within half a source cell of an edge or of "
                       "NoData still gets a value from one side with `bilinear` or `cubic`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
