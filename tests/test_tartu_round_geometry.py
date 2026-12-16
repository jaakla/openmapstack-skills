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

# Rings already on the 6-decimal grid, so rounding leaves them unchanged.
EXTERIOR = [[26.7, 58.3], [26.71, 58.3], [26.71, 58.31], [26.7, 58.31], [26.7, 58.3]]
TRIANGLE = [[26.703, 58.303], [26.704, 58.303], [26.704, 58.304], [26.703, 58.303]]  # a valid hole

# Rings that rounding collapses to no area:
ONE_POINT = [[26.705, 58.305], [26.70500001, 58.305], [26.70500001, 58.30500002], [26.705, 58.305]]
TWO_POINTS = [[26.705, 58.305], [26.70501, 58.305], [26.705010004, 58.305000004], [26.705, 58.305]]
COLLINEAR = [[26.705, 58.305], [26.70501, 58.30501], [26.70502, 58.305020004], [26.705, 58.305]]
# Collinear on the grid, but a shoelace sum in floating point gives 2.3e-13, not 0.
COLLINEAR_INEXACT = [[26.702435, 58.305215], [26.702459, 58.305253], [26.702483, 58.305291], [26.702435, 58.305215]]
COLLAPSING = (("one point", ONE_POINT), ("two points", TWO_POINTS), ("collinear", COLLINEAR),
              ("collinear, inexact in floats", COLLINEAR_INEXACT))


class RoundGeometryTests(unittest.TestCase):
    def round(self, geometry):
        return PIPELINE._round_geometry(geometry)

    def test_holes_that_collapse_are_dropped_and_a_valid_triangle_stays(self):
        for name, ring in COLLAPSING:
            with self.subTest(hole=name):
                rounded = self.round({"type": "Polygon", "coordinates": [EXTERIOR, ring, TRIANGLE]})
                self.assertEqual(rounded["coordinates"], [EXTERIOR, TRIANGLE])

    def test_a_part_whose_exterior_collapses_is_dropped(self):
        for name, ring in COLLAPSING:
            with self.subTest(exterior=name):
                rounded = self.round({"type": "MultiPolygon", "coordinates": [[EXTERIOR, TRIANGLE], [ring]]})
                self.assertEqual(rounded["coordinates"], [[EXTERIOR, TRIANGLE]])

    def test_a_polygon_whose_exterior_collapses_is_empty(self):
        self.assertEqual(self.round({"type": "Polygon", "coordinates": [COLLINEAR, TRIANGLE]})["coordinates"], [])

    def test_a_valid_triangle_exterior_is_kept_unchanged(self):
        rounded = self.round({"type": "MultiPolygon", "coordinates": [[TRIANGLE]]})
        self.assertEqual(rounded["coordinates"], [[TRIANGLE]])

    def test_coordinates_are_still_rounded_to_about_ten_centimetres(self):
        rounded = self.round({"type": "Polygon", "coordinates": [[[26.12345678, 58.1], [26.2, 58.1], [26.2, 58.2], [26.12345678, 58.1]]]})
        self.assertEqual(rounded["coordinates"][0], [[26.123457, 58.1], [26.2, 58.1], [26.2, 58.2], [26.123457, 58.1]])

    def test_points_and_lines_are_rounded_only(self):
        self.assertEqual(self.round({"type": "Point", "coordinates": [26.12345678, 58.1]})["coordinates"], [26.123457, 58.1])
        line = self.round({"type": "LineString", "coordinates": [[26.1, 58.1], [26.10000001, 58.1]]})
        self.assertEqual(line["coordinates"], [[26.1, 58.1], [26.1, 58.1]])


if __name__ == "__main__":
    unittest.main()
