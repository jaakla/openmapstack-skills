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
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
import warnings

from tests.test_raster_reference_snippets import located_block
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

    def test_the_prose_names_both_traps(self):
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("Zones in another CRS than the raster only raise a warning, and the statistics are wrong.",
                      text)
        self.assertIn("Carry a key column into the result and join on that key.", text)


if __name__ == "__main__":
    unittest.main()
