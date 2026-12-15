"""The Tartu pipeline's web rounding must not write invalid polygon rings (#186)."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/tartu-development"


def load_pipeline():
    spec = importlib.util.spec_from_file_location("tartu_round_geometry", EXAMPLE / "pipeline.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "duckdb": SimpleNamespace(DuckDBPyConnection=object, __version__="fixture"),
        "pyproj": SimpleNamespace(__version__="fixture"),
    }):
        spec.loader.exec_module(module)
    return module


PIPELINE = load_pipeline()
EXTERIOR = [[26.7, 58.3], [26.71, 58.3], [26.71, 58.31], [26.7, 58.31], [26.7, 58.3]]
# A sliver hole about 0.03 m wide: after rounding to 6 decimals it has 2 distinct points.
SLIVER = [[26.705, 58.305], [26.70500001, 58.305], [26.70500001, 58.30500002], [26.705, 58.305]]
HOLE = [[26.703, 58.303], [26.704, 58.303], [26.704, 58.304], [26.703, 58.303]]


def distinct_points(ring):
    return sum(1 for i, point in enumerate(ring) if i == 0 or point != ring[i - 1])


class RoundGeometryTests(unittest.TestCase):
    def round(self, geometry):
        return PIPELINE._round_geometry(geometry)

    def test_a_hole_that_collapses_is_dropped_and_other_rings_are_kept(self):
        rounded = self.round({"type": "Polygon", "coordinates": [EXTERIOR, SLIVER, HOLE]})
        self.assertEqual(len(rounded["coordinates"]), 2)
        self.assertEqual(rounded["coordinates"][0], EXTERIOR)
        self.assertEqual(rounded["coordinates"][1], HOLE)

    def test_a_part_whose_exterior_collapses_is_dropped(self):
        rounded = self.round({"type": "MultiPolygon", "coordinates": [[EXTERIOR, HOLE], [SLIVER]]})
        self.assertEqual(rounded["coordinates"], [[EXTERIOR, HOLE]])

    def test_every_written_ring_has_four_distinct_points(self):
        rounded = self.round({"type": "MultiPolygon", "coordinates": [[EXTERIOR, SLIVER], [SLIVER], [HOLE]]})
        for part in rounded["coordinates"]:
            for ring in part:
                self.assertGreaterEqual(distinct_points(ring), 4)

    def test_coordinates_are_still_rounded_to_about_ten_centimetres(self):
        rounded = self.round({"type": "Polygon", "coordinates": [[[26.12345678, 58.1], [26.2, 58.1], [26.2, 58.2], [26.12345678, 58.1]]]})
        self.assertEqual(rounded["coordinates"][0][0], [26.123457, 58.1])

    def test_points_and_lines_are_rounded_only(self):
        self.assertEqual(self.round({"type": "Point", "coordinates": [26.12345678, 58.1]})["coordinates"], [26.123457, 58.1])
        line = self.round({"type": "LineString", "coordinates": [[26.1, 58.1], [26.10000001, 58.1]]})
        self.assertEqual(line["coordinates"], [[26.1, 58.1], [26.1, 58.1]])


if __name__ == "__main__":
    unittest.main()
