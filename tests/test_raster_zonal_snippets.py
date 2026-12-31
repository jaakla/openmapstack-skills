"""Execute the shipped zonal statistics snippet of raster-grids-and-zonal.md (#329).

Opt in with OPENMAPSTACK_RASTER_STACK_TESTS=1 after installing
evals/requirements-raster-stack.txt (it has exactextract). Missing dependencies
then fail, never skip. The snippet runs on a synthetic raster with zones held in
memory, so no data file, network service or model account is needed.

The fixture is the one of ExactextractReview in test_raster_stack_review.py:
3 x 3 cells of 10 m in EPSG:3301, values 1..9. Zone b1 (x 5..20, y 12..30)
covers four cells by 0.5, 1.0, 0.4 and 0.8: mean 8.1 / 2.7 = 3.0, count 2.7.
Zone b2 (x 20..30, y 0..10) is the value-9 cell: mean 9.0, count 1.0. The zones
come in EPSG:4326 with the index [10, 20], which exposes both exactextract
traps: another CRS only warns, and the pandas result is indexed 0..n-1.

HandoffTests (#324) runs the Sentinel-2 handoff of sentinel-2-imagery.md and
gives its files to the alignment and zonal blocks of raster-grids-and-zonal.md.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import unittest
import warnings

from tests.markdown_blocks import located_block
from tests.test_specialist_tasks import task


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "skills/open-map-stack/references/raster-grids-and-zonal.md"
ZONAL = "Zonal statistics — use `exactextract`"
READ = 'zones = gpd.read_file("zones.gpkg")'
REPROJECT = "zones = zones.to_crs(raster_crs)"
MERGE = 'zones = zones.merge(result, on=ZONE_KEY, how="left", validate="one_to_one")'
INCLUDE = "    include_cols=[ZONE_KEY],\n"
GUARD = "if zones[ZONE_KEY].isna().any() or zones[ZONE_KEY].duplicated().any():"
ENABLED = os.environ.get("OPENMAPSTACK_RASTER_STACK_TESTS") == "1"
SKIP = "optional raster stack review runtime; set OPENMAPSTACK_RASTER_STACK_TESTS=1"
# The tested prompt's expected statistics (evals/specialist-tasks/raster-analysis.yaml).
EXPECTED = task("raster-analysis", "raster-zone-means-by-key")["expected"]["zones"]
CRS_WARNING = "does not exactly match"
REFUSED = "zone_id must name each zone exactly once"

TAKEN = "if taken:"
COVERAGE = "MIN_COVERAGE = 1e-6"
SLIVER_OPS = '[f"{op}(min_coverage_frac={MIN_COVERAGE})" for op in OPS]'

# Each mutation and the exception or oracle failure it must cause.
MUTATIONS = {
    "zones left in their own CRS": ((REPROJECT, "pass"), AssertionError),
    "joined on the index": ((MERGE, "zones = zones.join(result)"), ValueError),
    "joined on the index, overlap renamed": ((MERGE, 'zones = zones.join(result, rsuffix="_result")'),
                                             AssertionError),
    "key not carried into the result": ((INCLUDE, ""), KeyError),
}


class Drift(Exception):
    """A mutation target is gone: not an oracle failure, so no mutation passes on it."""


def zonal_block(text=None):
    return located_block(ZONAL, text, guide=GUIDE)[1]


def run_zonal(zones, replace=()):
    """Run the shipped block in the current directory, which holds ndvi.tif.

    The read_file line is replaced by the in-memory zones; replace holds
    (old, new) mutations, each of which must match exactly once.
    """
    code = zonal_block()
    for old, new in ((READ, "zones = ZONES.copy()"), *replace):
        if code.count(old) != 1:
            raise Drift(f"target {old!r} drifted in {ZONAL!r}")
        code = code.replace(old, new)
    namespace = {"__name__": "__zonal_reference__", "ZONES": zones}
    exec(compile(code, f"{GUIDE}:zonal", "exec"), namespace)
    return namespace


@unittest.skipUnless(ENABLED, SKIP)
class ZonalSnippetTests(unittest.TestCase):
    def setUp(self):
        import geopandas as gpd
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin
        import shapely

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        values = np.arange(1, 10, dtype="float32").reshape(3, 3)
        with rasterio.open("ndvi.tif", "w", driver="GTiff", width=3, height=3, count=1,
                           dtype="float32", crs="EPSG:3301", transform=from_origin(0, 30, 10, 10)) as dst:
            dst.write(values, 1)
        native = gpd.GeoDataFrame({"zone_id": ["b1", "b2"]}, index=[10, 20], crs="EPSG:3301",
                                  geometry=[shapely.box(5, 12, 20, 30), shapely.box(20, 0, 30, 10)])
        self.zones = native.to_crs("EPSG:4326")

    def assert_statistics(self, zones):
        stats = zones.set_index("zone_id")
        for zone, expected in EXPECTED.items():
            for op, value in expected.items():
                self.assertAlmostEqual(float(stats.loc[zone, op]), value, places=4,
                                       msg=f"{zone} {op}: zones in the raster CRS, joined by key")

    def test_zones_in_another_crs_are_reprojected_and_joined_by_key(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            zones = run_zonal(self.zones)["zones"]
        self.assertEqual(sorted(zones["zone_id"]), ["b1", "b2"])
        self.assert_statistics(zones)
        self.assertEqual(zones.crs.to_epsg(), 3301)
        self.assertEqual([str(w.message) for w in caught if CRS_WARNING in str(w.message)], [],
                         "exactextract warned about another CRS")

    def test_a_missing_or_duplicated_key_is_refused(self):
        for name, keys in (("duplicated", ["b1", "b1"]), ("missing", ["b1", None])):
            zones = self.zones.copy()
            zones["zone_id"] = keys
            with self.subTest(key=name), self.assertRaisesRegex(ValueError, REFUSED):
                run_zonal(zones)

    def test_a_zone_column_named_like_a_statistic_is_refused(self):
        """A "mean" column in the zones: the merge would keep both as mean_x and mean_y."""
        zones = self.zones.copy()
        zones["mean"] = [0.5, 0.7]  # say, a mean from another source
        with self.assertRaisesRegex(ValueError, re.escape("the zones already have columns named ['mean']")):
            run_zonal(zones)
        with self.subTest(mutation="no check"), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            merged = run_zonal(zones, ((TAKEN, "if False:"),))["zones"]
            self.assertIn("mean_x", merged.columns, "without the check both columns are renamed")
            self.assertNotIn("mean", merged.columns)

    def two_band_zonal(self, column, replace=()):
        """The block on a two-band raster, whose statistics exactextract 0.3.0 names per band
        (band_1_mean, band_2_mean), with the zones carrying one more column."""
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        values = np.arange(1, 10, dtype="float32").reshape(3, 3)
        with rasterio.open("two.tif", "w", driver="GTiff", width=3, height=3, count=2, dtype="float32",
                           crs="EPSG:3301", transform=from_origin(0, 30, 10, 10)) as dst:
            dst.write(np.stack([values, 10 * values]))
        zones = self.zones.copy()
        zones[column] = [0.5, 0.7]  # say, a statistic from another source
        return run_zonal(zones, ((RASTER, 'RASTER = "two.tif"'), *replace))["zones"]

    def test_on_two_bands_a_zone_column_named_like_a_band_statistic_is_refused(self):
        """The refusal reads the result's own columns: per band, the clash is band_1_mean, not mean."""
        with self.assertRaisesRegex(ValueError, re.escape("the zones already have columns named ['band_1_mean']")):
            self.two_band_zonal("band_1_mean")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            zones = self.two_band_zonal("mean").set_index("zone_id")
        self.assertEqual(list(zones["mean"]), [0.5, 0.7], "a column that clashes with nothing is kept as it is")
        for band, scale in (("band_1", 1.0), ("band_2", 10.0)):
            self.assertAlmostEqual(float(zones.loc["b1", f"{band}_mean"]), 3.0 * scale, places=4)
        mutations = {
            "no check": (TAKEN, "if False:"),
            "the op names checked, not the result's columns": ("set(result.columns)", "set(OPS)"),
        }
        for name, change in mutations.items():
            with self.subTest(mutation=name), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                merged = self.two_band_zonal("band_1_mean", (change,))
                self.assertIn("band_1_mean_x", merged.columns, "without the check both columns are renamed")
                self.assertNotIn("band_1_mean", merged.columns)

    def sliver_statistics(self, replace=()):
        """#329: one-cell zones drawn on the cell edges in EPSG:3301, handed over in EPSG:4326.

        The round trip moves their edges by about 1e-9 m, so each covers its neighbours
        by about 1e-10 of a cell. The raster is ndvi.tif with the centre cell NoData.
        Returns the statistics per zone key."""
        import geopandas as gpd
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin
        import shapely

        values = np.arange(1, 10, dtype="float32").reshape(3, 3)
        values[1, 1] = np.nan
        with rasterio.open("slivers.tif", "w", driver="GTiff", width=3, height=3, count=1, dtype="float32",
                           nodata=np.nan, crs="EPSG:3301", transform=from_origin(0, 30, 10, 10)) as dst:
            dst.write(values, 1)
        native = gpd.GeoDataFrame({"zone_id": ["corner", "centre"]}, crs="EPSG:3301",
                                  geometry=[shapely.box(0, 20, 10, 30), shapely.box(10, 10, 20, 20)])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            zones = run_zonal(native.to_crs("EPSG:4326"), ((RASTER, 'RASTER = "slivers.tif"'), *replace))["zones"]
        return zones.set_index("zone_id")

    def assert_no_sliver(self, stats):
        import math

        corner, centre = stats.loc["corner"], stats.loc["centre"]
        for op in ("mean", "min", "max"):
            self.assertEqual(float(corner[op]), 1.0, f"corner {op}: a neighbour covered by a sliver counted")
        self.assertAlmostEqual(float(corner["count"]), 1.0, places=6)
        self.assertTrue(math.isnan(float(centre["mean"])),
                        f"centre mean {float(centre['mean'])}: a NoData zone got its neighbours' mean")
        self.assertEqual(float(centre["count"]), 0.0, "a NoData zone covers no valid cell")

    def test_a_sliver_of_a_neighbouring_cell_does_not_count(self):
        self.assert_no_sliver(self.sliver_statistics())

    def test_without_the_minimum_coverage_slivers_count(self):
        for name, change in (("no minimum", (SLIVER_OPS, "OPS")),
                             ("minimum 0", (COVERAGE, "MIN_COVERAGE = 0"))):
            with self.subTest(mutation=name):
                stats = self.sliver_statistics((change,))
                self.assertLess(float(stats.loc["centre", "count"]), 1e-6, "the slivers are this small")
                with self.assertRaisesRegex(AssertionError, "a neighbour covered by a sliver counted"):
                    self.assert_no_sliver(stats)
                stats.loc["corner", ["mean", "min", "max"]] = 1.0
                with self.assertRaisesRegex(AssertionError, "a NoData zone got its neighbours' mean"):
                    self.assert_no_sliver(stats)

    def tiny_statistics(self, replace=()):
        """A zone of 0.2 m x 0.2 m inside the centre cell (value 5) of ndvi.tif: it covers
        4e-4 of that cell, like a small parcel over a coarse raster. In EPSG:3301 already,
        so no reprojection adds a sliver."""
        import geopandas as gpd
        import shapely

        zones = gpd.GeoDataFrame({"zone_id": ["tiny"]}, crs="EPSG:3301", geometry=[shapely.box(14, 14, 14.2, 14.2)])
        return run_zonal(zones, replace)["zones"].set_index("zone_id").loc["tiny"]

    def assert_tiny_zone_counts(self, tiny):
        self.assertEqual(float(tiny["mean"]), 5.0, "a zone smaller than a cell lost its cell")
        self.assertAlmostEqual(float(tiny["count"]), 4e-4, places=9)

    def test_a_zone_smaller_than_a_cell_gets_its_cells_value(self):
        self.assert_tiny_zone_counts(self.tiny_statistics())
        with self.subTest(mutation="a minimum of 0.001, above the zone's 4e-4"):
            with self.assertRaisesRegex(AssertionError, "a zone smaller than a cell lost its cell"):
                self.assert_tiny_zone_counts(self.tiny_statistics(((COVERAGE, "MIN_COVERAGE = 0.001"),)))

    def test_each_mutation_fails(self):
        """The shipped block passes the oracle; each mutation of it fails as stated."""
        for name, (change, error) in MUTATIONS.items():
            with self.subTest(mutation=name), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with self.assertRaises(error):
                    self.assert_statistics(run_zonal(self.zones, (change,))["zones"])
        # Without the guard, a duplicated key reaches the merge, whose own check names
        # no key; without both, the duplicated zones pass silently.
        zones = self.zones.copy()
        zones["zone_id"] = ["b1", "b1"]
        with self.assertRaises(ValueError) as caught:
            run_zonal(zones, ((GUARD, "if False:"),))
        self.assertNotIn(REFUSED, str(caught.exception))
        run_zonal(zones, ((GUARD, "if False:"), (', validate="one_to_one"', "")))


RASTER = 'RASTER = "ndvi.tif"'
ALIGN = "Align rasters to one explicit grid"
ALIGN_EXAMPLE = '\nwith rasterio.open("a.tif") as src:'  # the block's example use, after the functions
SCENES_TRANSFORM = '"transform": list(composite.rio.transform())[:6],'
COMPOSITE_BANDS = 'composite = median.to_dataarray("band")'
SCENES_SHAPE = '"shape": [composite.rio.height, composite.rio.width],'


def alignment_functions():
    """grid_of, same_grid and on_grid from the shipped alignment block, without its example."""
    code = located_block(ALIGN, guide=GUIDE)[1]
    if code.count(ALIGN_EXAMPLE) != 1:
        raise Drift(f"target {ALIGN_EXAMPLE!r} drifted in {ALIGN!r}")
    namespace = {"__name__": "__alignment_reference__"}
    exec(compile(code[:code.index(ALIGN_EXAMPLE)], f"{GUIDE}:align", "exec"), namespace)
    return namespace


@unittest.skipUnless(ENABLED, SKIP)
class HandoffTests(unittest.TestCase):
    """#324: the Sentinel-2 handoff files are raster-analysis input as written.

    The sentinel-2-imagery.md sections run on synthetic items and write composite.tif,
    clear_count.tif and scenes.json. The shipped on_grid of raster-grids-and-zonal.md
    must take the composite as it is on the grid that scenes.json records, and the
    shipped zonal block must give each keyed zone the mean reflectance of its clear
    pixels that have enough observations, with no second calibration.
    """

    WEST, EAST = "west", "east"
    INSUFFICIENT = (2, 0)  # clear in the first two scenes only
    TRUE_ZERO = (0, 2)  # red reflectance 0 in every scene: a value, not NoData

    def setUp(self):
        import geopandas as gpd
        import shapely

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        # The load grid's cells: 10 m from (649995, 6470025), 3 x 3 (see fake_load).
        x0, y0 = 649995.0, 6470025.0
        native = gpd.GeoDataFrame(
            {"zone_id": [self.WEST, self.EAST]}, index=[10, 20], crs="EPSG:3301",
            geometry=[shapely.box(x0, y0 - 30, x0 + 10, y0), shapely.box(x0 + 10, y0 - 30, x0 + 30, y0)])
        self.zones = native.to_crs("EPSG:4326")
        self.cells = {self.WEST: [(row, 0) for row in range(3)],
                      self.EAST: [(row, col) for row in range(3) for col in (1, 2)]}

    def items_and_truth(self):
        import numpy as np
        from tests.test_raster_reference_snippets import BANDS, SCENES, WITH_OFFSET, pixels, series

        # Offset -0.1 in every scene, so a true 0 is storable and digital numbers are
        # far from reflectance (DN 2000 is reflectance 0.1).
        items, truth = series(WITH_OFFSET)
        for scene in range(2, SCENES):
            pixels(items[scene], "scl")[self.INSUFFICIENT] = 9
            for band in BANDS:
                truth[band][(scene, *self.INSUFFICIENT)] = np.nan
        for scene, item in enumerate(items):
            red = pixels(item, "red")
            red[self.TRUE_ZERO] = 1000  # (0 - offset) / scale
            truth["red"][(scene, *self.TRUE_ZERO)] = 0.0
        return items, truth

    def run_chain(self, handoff=(), raster="composite.tif"):
        """Write the handoff, take it on its recorded grid, run zonal statistics on it."""
        import json
        import numpy as np
        import rasterio
        from affine import Affine
        from rasterio.crs import CRS
        from tests.test_raster_reference_snippets import BANDS, HANDOFF, SECTIONS, run_snippets

        items, truth = self.items_and_truth()
        run_snippets(items, sections=SECTIONS + (HANDOFF,), replace={HANDOFF: handoff} if handoff else None)
        with open("scenes.json", encoding="utf-8") as file:
            recorded = json.load(file)
        # The grid from scenes.json alone: raster-analysis compares CRS, transform and shape.
        self.assertIn("shape", recorded["grid"], "scenes.json records no shape: the grid is not explicit")
        grid = {"crs": CRS.from_user_input(recorded["grid"]["crs"]),
                "transform": Affine(*recorded["grid"]["transform"]), "shape": tuple(recorded["grid"]["shape"])}
        with rasterio.open("composite.tif") as src:
            as_written = np.ma.filled(src.read(1, masked=True).astype("float64"), np.nan)
            self.assertEqual(src.count, len(BANDS), "the composite holds the band roles and nothing else")
            self.assertEqual(set(src.scales), {1.0}, "a later step must not scale the reflectance again")
            self.assertEqual(set(src.offsets), {0.0}, "a later step must not offset the reflectance again")
        values = alignment_functions()["on_grid"]("composite.tif", grid, None)
        np.testing.assert_array_equal(values, as_written, err_msg="on_grid changed the handoff composite")
        zones = run_zonal(self.zones, ((RASTER, f'RASTER = "{raster}"'),))["zones"]
        return zones, truth, recorded["min_observations"]

    def oracle(self, truth, minimum):
        """Per zone and band: the mean of the clear-sky median over the zone's cells that
        have at least `minimum` scenes with every band valid; masked cells add nothing."""
        import numpy as np
        from tests.test_raster_reference_snippets import BANDS

        valid = np.logical_and.reduce([~np.isnan(truth[band]) for band in BANDS])
        enough = valid.sum(axis=0) >= minimum
        expected = {}
        for zone, cells in self.cells.items():
            kept = [cell for cell in cells if enough[cell]]
            expected[zone] = {"count": float(len(kept))}
            for band in BANDS:
                expected[zone][band] = float(np.mean([np.nanmedian(truth[band][(slice(None), *cell)])
                                                      for cell in kept]))
        return expected

    def assert_zone_means(self, zones, truth, minimum):
        from tests.test_raster_reference_snippets import BANDS

        expected = self.oracle(truth, minimum)
        stats = zones.set_index("zone_id")

        def column(number, op):  # exactextract leaves out the band prefix for a single-band raster
            return f"band_{number}_{op}" if f"band_{number}_{op}" in stats else op

        for zone in self.cells:
            for number, band in enumerate(BANDS, start=1):
                self.assertAlmostEqual(
                    float(stats.loc[zone, column(number, "mean")]), expected[zone][band], places=6,
                    msg=f"zone mean of {band} in {zone}: reflectance of the clear cells with enough observations")
                self.assertAlmostEqual(float(stats.loc[zone, column(number, "count")]), expected[zone]["count"],
                                       places=6, msg=f"covered cells of {band} in {zone}")
        means = [column for column in zones.columns if column.endswith("_mean")]
        self.assertEqual(means, [f"band_{number}_mean" for number in range(1, len(BANDS) + 1)],
                         "the count is not a band of the composite")
        self.assertLess(float(zones[means].max().max()), 1.0, "digital numbers, not reflectance")

    def test_the_handoff_composite_is_zonal_input_on_its_recorded_grid(self):
        import numpy as np

        zones, truth, minimum = self.run_chain()
        expected = self.oracle(truth, minimum)
        self.assertEqual(expected[self.WEST]["count"], 2.0, "the fixture leaves one cell out of the west zone")
        self.assertEqual(expected[self.EAST]["red"], np.mean([0.0] + [0.1] * 5), "the true 0 is in the east zone")
        self.assert_zone_means(zones, truth, minimum)

    def test_each_mutation_fails(self):
        from tests.test_raster_reference_snippets import COMPOSITE_NODATA

        nodata_zero = COMPOSITE_NODATA.replace("write_nodata(NAN", "write_nodata(0.0").replace("nodata=NAN", "nodata=0.0")
        shifted = '"transform": list(composite.rio.transform() * composite.rio.transform().translation(0.5, 0))[:6],'
        with self.subTest(mutation="the composite written with NoData 0"):
            with self.assertRaisesRegex(AssertionError, "zone mean of red in east"):
                self.assert_zone_means(*self.run_chain(handoff=(COMPOSITE_NODATA, nodata_zero)))
        with self.subTest(mutation="the count read as data"):
            with self.assertRaisesRegex(AssertionError, "zone mean of green in west"):
                self.assert_zone_means(*self.run_chain(raster="clear_count.tif"))
        with self.subTest(mutation="the count written as a band of the composite"):
            with self.assertRaisesRegex(AssertionError, "the composite holds the band roles and nothing else"):
                self.run_chain(handoff=(COMPOSITE_BANDS, COMPOSITE_BANDS.replace(
                    "median.", 'median.assign(clear_count=clear_count.astype("float32")).')))
        with self.subTest(mutation="scenes.json records another grid than the file's"):
            with self.assertRaisesRegex(ValueError, "composite.tif is on another grid"):
                self.run_chain(handoff=(SCENES_TRANSFORM, shifted))
        with self.subTest(mutation="scenes.json records no shape"):
            with self.assertRaisesRegex(AssertionError, "scenes.json records no shape"):
                self.run_chain(handoff=(SCENES_SHAPE, ""))


class ZonalSnippetStructureTests(unittest.TestCase):
    """Run without raster dependencies."""

    def test_the_block_reprojects_before_extracting_and_joins_by_key(self):
        block = zonal_block()
        self.assertIn(REPROJECT, block)
        self.assertLess(block.index(REPROJECT), block.index("exact_extract("),
                        "zones are reprojected to the raster CRS before exact_extract")
        self.assertIn(INCLUDE, block)
        self.assertIn(MERGE, block)
        self.assertNotIn(".join(result)", block, "the pandas result is indexed 0..n-1: join by key")
        self.assertLess(block.index(GUARD), block.index(MERGE), "the key is checked before the join")
        self.assertIn(TAKEN, block, "zone columns named like a statistic are refused")
        self.assertLess(block.index(TAKEN), block.index(MERGE), "taken column names are refused before the join")

    def test_the_prose_names_the_traps(self):
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("Zones in another CRS than the raster only raise a warning, and the statistics are wrong.",
                      text)
        self.assertIn("Carry a key column into the result and join on that key.", text)
        self.assertIn("Count a cell only where the zone covers at least `MIN_COVERAGE` of it.", text)
        self.assertIn("A zone that covers less than that of every cell it touches gets no statistics, the same as "
                      "a zone over NoData. Keep the minimum far below the share of a cell that the smallest zone "
                      "covers.", text)

    def test_every_statistic_has_the_minimum_coverage(self):
        block = zonal_block()
        self.assertIn(COVERAGE, block)
        self.assertIn(f"ops={SLIVER_OPS},", block)
        self.assertEqual(block.count("ops="), 1, "every statistic comes from the one call")


if __name__ == "__main__":
    unittest.main()
