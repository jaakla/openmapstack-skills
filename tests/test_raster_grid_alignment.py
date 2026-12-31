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
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from tests.test_raster_reference_snippets import located_block
from tests.test_specialist_tasks import task


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "skills/open-map-stack/references/raster-grids-and-zonal.md"
ALIGN = "Align rasters to one explicit grid"
X0, Y0, CELL, SHIFT = 650000.0, 6470040.0, 10.0, 5.0
NODATA = -9999.0
NODATA_CELL = (2, 2)  # in b.tif
SAME_GRID = ('return (a["crs"] == b["crs"] and a["transform"].almost_equals(b["transform"])\n'
             '            and a["shape"] == b["shape"])')
MASKED_READ = "src.read(1, masked=True)"
COVERAGE_MASK = "out[coverage < 1 - 1e-6] = np.nan  # partly covered: a value from one side"
# The tested prompt's expected refusal (evals/specialist-tasks/raster-analysis.yaml).
SHIFTED = task("raster-analysis", "raster-shifted-grid-without-target")["expected"]
REFUSAL = SHIFTED["refusal"]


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


def write(path, values, x0, nodata=None):
    import rasterio
    from rasterio.transform import from_origin

    with rasterio.open(path, "w", driver="GTiff", width=4, height=4, count=1, dtype=values.dtype.name,
                       crs="EPSG:3301", transform=from_origin(x0, Y0, CELL, CELL), nodata=nodata) as dst:
        dst.write(values, 1)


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
            "same_grid compares shape only": (SAME_GRID, 'return a["shape"] == b["shape"]'),
            "same_grid drops the transform": (
                SAME_GRID, 'return a["crs"] == b["crs"] and a["shape"] == b["shape"]'),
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


class GridAlignmentStructureTests(unittest.TestCase):
    """Run without raster dependencies."""

    def test_the_block_compares_crs_transform_and_shape(self):
        block = alignment_block()
        self.assertIn(SAME_GRID, block)
        self.assertIn(MASKED_READ, block)
        self.assertLess(block.index("if resampling is None:"), block.index("reproject(values"),
                        "another grid is refused before any warp without a method")
        self.assertIn("src_nodata=np.nan", block)
        self.assertIn("dst_nodata=np.nan", block)
        self.assertIn(COVERAGE_MASK, block)
        self.assertIn("resampling=Resampling.average)", block)
        self.assertLess(block.index("coverage = np.zeros"), block.index(COVERAGE_MASK))

    def test_the_rule_ships(self):
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        for needle in ("Two rasters share a grid only when their CRS, transform and shape are all equal.",
                       "Equal shapes are not evidence of alignment",
                       "Otherwise stop and report the mismatch.",
                       "`on_grid` sets such cells to NaN"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
