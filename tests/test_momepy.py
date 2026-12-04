"""Opt-in momepy QA; runs only where momepy is importable, otherwise skips.

The fixtures are synthetic and written in memory: rotated rectangles with known
dimensions, a regular block of buildings and a street grid. Nothing is
installed or downloaded. Each oracle has a negative control. See
registry/reviews/momepy.md for the review these tests back.
"""
from __future__ import annotations

import math
import unittest
import warnings

try:
    import geopandas as gpd
    import momepy
    import networkx as nx
    import numpy as np
    import shapely
    from shapely import affinity
except ImportError:  # pragma: no cover - exercised only without the tool
    momepy = None

# A location with national-grid sized coordinates (EPSG:3301, Tartu).
GRID_ORIGIN = (659000.123, 6473000.456)


def rectangles(origin=(0.0, 0.0)):
    """144 rectangles with known short side, long side and long-side azimuth."""
    shapes, expected, k = [], [], 0
    for i in range(12):
        for j in range(12):
            short, long_, azimuth = 4 + (k % 5), 9 + (k % 11) * 1.5, (k * 7.3) % 180
            shape = affinity.rotate(shapely.box(-short / 2, -long_ / 2, short / 2, long_ / 2),
                                    -azimuth, origin=(0, 0))
            shapes.append(affinity.translate(shape, origin[0] + i * 40, origin[1] + j * 40))
            expected.append((short, long_, azimuth))
            k += 1
    return gpd.GeoSeries(shapes, crs=3301), np.array(expected)


def deviation_from_cardinal(azimuth):
    folded = np.abs(azimuth) % 90
    return np.where(folded > 45, 90 - folded, folded)


def block(extra=(), angle=17.0):
    """A 6 x 6 block of 10 m square buildings on a 30 m pitch, and its extent.

    The block is turned off the axes: an exactly axis-parallel regular block is
    a degenerate Voronoi input that returned overlapping cells in the review.
    """
    shapes = [shapely.box(10 + 30 * i, 10 + 30 * j, 20 + 30 * i, 20 + 30 * j)
              for i in range(6) for j in range(6)]
    buildings = gpd.GeoSeries([*shapes, *extra], crs=3301).rotate(angle, origin=(90, 90))
    return buildings, affinity.rotate(shapely.box(0, 0, 180, 180), angle, origin=(90, 90))


def street_ways():
    """Five by five streets, each one unsplit 400 m way, as OSM delivers them."""
    ways = [shapely.LineString([(0, 100 * k), (400, 100 * k)]) for k in range(5)]
    ways += [shapely.LineString([(100 * k, 0), (100 * k, 400)]) for k in range(5)]
    return gpd.GeoDataFrame(geometry=ways, crs=3301)


def split_at_junctions(ways):
    parts = shapely.get_parts(ways.union_all())
    return gpd.GeoDataFrame(geometry=list(parts), crs=ways.crs)


@unittest.skipIf(momepy is None, 'momepy (with GeoPandas) is not installed')
class MomepyTests(unittest.TestCase):
    def assert_form(self, shapes, expected, *, ratio_tolerance, degree_tolerance):
        short, long_, azimuth = expected.T
        checks = {
            'elongation': (momepy.elongation(shapes), short / long_, ratio_tolerance),
            'orientation': (momepy.orientation(shapes), deviation_from_cardinal(azimuth), degree_tolerance),
            'longest_axis_length': (momepy.longest_axis_length(shapes), np.hypot(short, long_), 1e-6),
            'rectangularity': (momepy.rectangularity(shapes), np.ones(len(short)), ratio_tolerance),
            'convexity': (momepy.convexity(shapes), np.ones(len(short)), 1e-9),
            'circular_compactness': (momepy.circular_compactness(shapes),
                                     short * long_ / (math.pi * (short ** 2 + long_ ** 2) / 4), 1e-6),
        }
        for name, (got, want, tolerance) in checks.items():
            worst = float(np.abs(np.asarray(got) - want).max())
            self.assertLessEqual(worst, tolerance, name)

    def assert_tessellation(self, buildings, cells, extent):
        # The result can come back without a CRS (seen when a cell needed repair).
        cells = cells.set_crs(buildings.crs, allow_override=True)
        self.assertTrue(cells.index.sort_values().equals(buildings.index))
        self.assertEqual(set(cells.geom_type), {'Polygon'})
        self.assertTrue(cells.is_valid.all())
        self.assertAlmostEqual(cells.area.sum(), extent.area, delta=extent.area * 1e-9)
        self.assertAlmostEqual(cells.union_all().area, extent.area, delta=extent.area * 1e-9)
        left, right = cells.sindex.query(cells.geometry, predicate='intersects')
        pairs = left < right
        shared = cells.geometry.iloc[left[pairs]].intersection(cells.geometry.iloc[right[pairs]], align=False)
        self.assertLessEqual(float(shared.area.max()), 1e-6)
        own = cells.geometry.loc[buildings.index]
        inside = buildings.intersection(own, align=True).area / buildings.area
        self.assertGreaterEqual(inside.min(), 0.99)

    def assert_connected_grid(self, lines):
        graph = momepy.gdf_to_nx(lines, approach='primal', length='mm_len')
        self.assertEqual(nx.number_connected_components(graph), 1)
        self.assertEqual((graph.number_of_nodes(), graph.number_of_edges()), (25, 40))
        return graph

    def test_function_api_replaced_the_class_api(self):
        for name in ('elongation', 'orientation', 'longest_axis_length', 'morphological_tessellation',
                     'enclosed_tessellation', 'gdf_to_nx', 'nx_to_gdf', 'meshedness'):
            self.assertTrue(callable(getattr(momepy, name)), name)
        if int(momepy.__version__.split('.')[0]) >= 1:
            for name in ('Elongation', 'Orientation', 'Tessellation', 'Blocks', 'sw_high'):
                self.assertFalse(hasattr(momepy, name), name)

    def test_form_metrics_match_known_rectangles(self):
        shapes, expected = rectangles()
        self.assert_form(shapes, expected, ratio_tolerance=1e-9, degree_tolerance=1e-6)

    def test_form_metrics_at_national_grid_coordinates(self):
        """Rectangle-based measures stay usable, and exact once moved to a local origin."""
        shapes, expected = rectangles(GRID_ORIGIN)
        self.assert_form(shapes, expected, ratio_tolerance=1e-2, degree_tolerance=0.5)
        local = shapes.translate(-GRID_ORIGIN[0], -GRID_ORIGIN[1])
        self.assert_form(local, expected, ratio_tolerance=1e-9, degree_tolerance=1e-6)

    def test_form_oracle_rejects_unprojected_geometry(self):
        shapes, expected = rectangles(GRID_ORIGIN)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            degrees = shapes.to_crs(4326)
            momepy.elongation(degrees)
            momepy.orientation(degrees)
        # No warning: the wrong numbers are silent.
        self.assertEqual([str(item.message) for item in caught], [])
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')  # GeoPandas warns for area, not for these measures
            with self.assertRaises(AssertionError):
                self.assert_form(degrees, expected, ratio_tolerance=1e-2, degree_tolerance=0.5)

    def test_courtyard_and_shared_wall(self):
        ring = shapely.box(0, 0, 20, 20).difference(shapely.box(5, 5, 15, 12))
        shapes = gpd.GeoSeries([ring, shapely.box(20, 4, 30, 16), shapely.box(60, 0, 70, 10)], crs=3301)
        self.assertEqual(momepy.courtyard_area(shapes).round(9).tolist(), [70.0, 0.0, 0.0])
        self.assertEqual(momepy.shared_walls(shapes).round(9).tolist(), [12.0, 12.0, 0.0])

    def test_morphological_tessellation_partitions_the_extent(self):
        buildings, extent = block()
        cells = momepy.morphological_tessellation(buildings, clip=extent)
        self.assert_tessellation(buildings, cells, extent)
        # By symmetry every cell of the regular block is one 30 m pitch square.
        self.assertLess(float(np.abs(cells.area - 900).max()), 9)
        excluded, multipart = momepy.verify_tessellation(cells, buildings)
        self.assertEqual((len(excluded), len(multipart)), (0, 0))

    def test_tessellation_oracle_rejects_overlapping_buildings(self):
        buildings, extent = block(extra=[shapely.box(15, 15, 40, 40)])
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            self.assertGreater(len(momepy.CheckTessellationInput(buildings).overlap), 0)
            cells = momepy.morphological_tessellation(buildings, clip=extent)
        with self.assertRaises(AssertionError):
            self.assert_tessellation(buildings, cells, extent)

    def test_street_graph_needs_ways_split_at_junctions(self):
        ways = street_ways()
        graph = self.assert_connected_grid(split_at_junctions(ways))
        degrees = sorted(degree for _, degree in graph.degree())
        self.assertEqual(degrees, [2] * 4 + [3] * 12 + [4] * 9)
        self.assertEqual({round(data['mm_len'], 9) for _, _, data in graph.edges(data=True)}, {100.0})
        self.assertAlmostEqual(momepy.meshedness(graph, radius=None), 16 / 45)
        self.assertEqual(momepy.cyclomatic(graph, radius=None), 16)
        nodes, edges = momepy.nx_to_gdf(momepy.node_degree(graph))
        self.assertEqual((len(nodes), len(edges), edges.crs.to_epsg()), (25, 40, 3301))
        self.assertEqual(sorted(nodes['degree']), degrees)

    def test_street_oracle_rejects_unsplit_ways(self):
        ways = street_ways()
        raw = momepy.gdf_to_nx(ways, approach='primal', length='mm_len')
        # Endpoints only: the four outer ways meet at the corners, no junction is found.
        self.assertEqual((raw.number_of_edges(), nx.number_connected_components(raw)), (10, 7))
        with self.assertRaises(AssertionError):
            self.assert_connected_grid(ways)


if __name__ == '__main__':
    unittest.main()
