"""Opt-in QuackOSM behaviour QA; runs when quackosm and pyosmium are installed.

The tests write a tiny OSM PBF with pyosmium, convert it with QuackOSM and
compare the result with geometries built directly from the fixture
coordinates. They prove the behaviour the shared guidance relies on: polygon
assembly, tag output modes, whole-feature geometry filtering, lon/lat
GeoParquet output and the file-name result cache. Nothing is installed or
downloaded: the tests skip when the packages or a locally installed DuckDB
spatial extension are missing. See registry/reviews/quackosm.md.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

# (way id, south-west corner, side length in degrees, closed, tags)
WAYS = [
    (100, (26.700, 58.370), 0.001, True, {'building': 'yes', 'name': 'Hall'}),
    (101, (26.702, 58.370), 0.001, True, {'highway': 'service'}),
    (102, (26.704, 58.370), 0.001, True, {'highway': 'pedestrian', 'area': 'yes'}),
    (103, (26.706, 58.370), 0.001, False, {'highway': 'residential'}),
    (104, (26.708, 58.370), 0.001, True, {'building': 'yes', 'area': 'no'}),
    (110, (26.710, 58.370), 0.003, True, {}),   # outer ring of relation 200
    (111, (26.711, 58.371), 0.001, True, {}),   # inner ring of relation 200
    (120, (27.500, 59.000), 0.001, True, {'amenity': 'school', 'building': 'yes'}),
]
RELATION_TAGS = {'type': 'multipolygon', 'building': 'school', 'amenity': 'school', 'name': 'Campus'}
SCHOOL_NODE = (26.7005, 58.3725)
NEAR_BOX = (26.69, 58.36, 26.7115, 58.38)   # cuts through relation 200, excludes way 120


def missing_requirement():
    for module in ('quackosm', 'osmium', 'duckdb', 'geopandas', 'shapely'):
        if importlib.util.find_spec(module) is None:
            return f'{module} is not installed'
    import duckdb

    try:  # QuackOSM runs INSTALL spatial itself; only proceed when that is a local no-op.
        duckdb.connect().execute('LOAD spatial')
    except duckdb.Error:
        return 'DuckDB spatial extension is not installed locally'
    return None


def corners(origin, side):
    x, y = origin
    return [(x, y), (round(x + side, 7), y), (round(x + side, 7), round(y + side, 7)),
            (x, round(y + side, 7))]


def write_pbf(path, *, with_hole=True, extra_school=False):
    import osmium
    from osmium.osm import mutable

    nodes, ways = [], []
    for way_id, origin, side, closed, tags in WAYS:
        refs = []
        for location in corners(origin, side):
            nodes.append((len(nodes) + 1, location, {}))
            refs.append(len(nodes))
        ways.append((way_id, refs + refs[:1] if closed else refs, tags))
    nodes.append((len(nodes) + 1, SCHOOL_NODE,
                  {'amenity': 'school', 'name': 'Node school', 'source': 'survey'}))
    if extra_school:
        nodes.append((len(nodes) + 1, (26.7006, 58.3726), {'amenity': 'school'}))
    members = [('w', 110, 'outer')] + ([('w', 111, 'inner')] if with_hole else [])
    path.unlink(missing_ok=True)
    with osmium.SimpleWriter(str(path)) as writer:
        for node_id, location, tags in nodes:
            writer.add_node(mutable.Node(id=node_id, location=location, tags=tags, version=1))
        for way_id, refs, tags in ways:
            writer.add_way(mutable.Way(id=way_id, nodes=refs, tags=tags, version=1))
        writer.add_relation(mutable.Relation(id=200, members=members, tags=RELATION_TAGS, version=1))
    return len(nodes)


def expected_features():
    """Feature id -> geometry, built from the fixture coordinates alone."""
    from shapely.geometry import LineString, Point, Polygon

    ring = {way_id: corners(origin, side) for way_id, origin, side, _, _ in WAYS}
    return {
        'way/100': Polygon(ring[100]),                       # building: area
        'way/101': LineString(ring[101] + ring[101][:1]),    # closed highway: line
        'way/102': Polygon(ring[102]),                       # area=yes forces an area
        'way/103': LineString(ring[103]),                    # open way: line
        'way/104': LineString(ring[104] + ring[104][:1]),    # area=no forces a line
        'way/120': Polygon(ring[120]),
        'relation/200': Polygon(ring[110], [ring[111]]),     # multipolygon with a hole
        f'node/{len(WAYS) * 4 + 1}': Point(SCHOOL_NODE),
    }


@unittest.skipIf(missing_requirement(), missing_requirement() or '')
class QuackOsmTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pbf = self.root / 'tiny.osm.pbf'
        write_pbf(self.pbf)

    def convert(self, **options):
        import geopandas as gpd
        import quackosm

        path = quackosm.convert_pbf_to_parquet(
            self.pbf, working_directory=self.root / 'files', verbosity_mode='silent', **options)
        return path, gpd.read_parquet(path).set_index('feature_id')

    def assert_features(self, frame, expected):
        """The oracle: same feature ids, same geometry type and same shape."""
        self.assertEqual(sorted(frame.index), sorted(expected))
        for feature_id, geometry in expected.items():
            actual = frame.geometry[feature_id]
            self.assertEqual(actual.geom_type, geometry.geom_type, feature_id)
            self.assertTrue(actual.equals(geometry), f'{feature_id}: {actual.wkt}')
        self.assertTrue(frame.geometry.is_valid.all())

    def test_assembles_lines_areas_and_holes_like_the_fixture(self):
        _, frame = self.convert()
        self.assert_features(frame, expected_features())
        self.assertEqual(len(frame.geometry['relation/200'].interiors), 1)
        # Untagged member ways and untagged nodes are not features.
        self.assertFalse({'way/110', 'way/111', 'node/1'} & set(frame.index))

    def test_oracle_rejects_a_missing_hole(self):
        write_pbf(self.pbf, with_hole=False)
        _, frame = self.convert()
        with self.assertRaises(AssertionError):
            self.assert_features(frame, expected_features())

    def test_tag_filter_keeps_only_filter_keys_unless_all_tags_are_requested(self):
        _, filtered = self.convert(tags_filter={'amenity': 'school'})
        self.assertEqual(sorted(filtered.index), ['node/33', 'relation/200', 'way/120'])
        self.assertEqual(list(filtered.columns), ['geometry', 'amenity'])   # name is gone

        _, compact = self.convert(tags_filter={'amenity': 'school'}, keep_all_tags=True)
        self.assertEqual(list(compact.columns), ['tags', 'geometry'])
        tags = dict(compact.tags['relation/200'])
        self.assertEqual(tags['name'], 'Campus')
        # Editing-metadata keys such as source are dropped by default.
        self.assertEqual(dict(compact.tags['node/33']), {'amenity': 'school', 'name': 'Node school'})

        _, wide = self.convert(tags_filter={'amenity': 'school'}, keep_all_tags=True, explode_tags=True)
        self.assertEqual(wide.name['relation/200'], 'Campus')
        self.assertNotIn('tags', wide.columns)

    def test_geometry_filter_selects_whole_intersecting_features(self):
        from shapely.geometry import box

        _, frame = self.convert(geometry_filter=box(*NEAR_BOX))
        expected = expected_features()
        del expected['way/120']
        self.assert_features(frame, expected)   # relation 200 is not clipped at the box edge
        self.assertGreater(frame.total_bounds[2], NEAR_BOX[2])

    def test_output_is_longitude_latitude_geoparquet(self):
        import pyarrow.parquet as pq
        from pyproj import CRS

        for options in ({}, {'explode_tags': True}):
            path, frame = self.convert(**options)
            geo = json.loads(pq.read_schema(path).metadata[b'geo'])
            column = geo['columns'][geo['primary_column']]
            self.assertEqual(column['encoding'], 'WKB')
            # An omitted CRS means OGC:CRS84 in GeoParquet; a stated one must agree.
            self.assertTrue(CRS(frame.crs).equals(CRS('OGC:CRS84')), frame.crs)
            self.assertEqual(frame.geometry[f'node/{len(WAYS) * 4 + 1}'].coords[0], SCHOOL_NODE)

    def test_result_cache_ignores_changed_input_under_the_same_name(self):
        first, before = self.convert(tags_filter={'amenity': 'school'})
        self.assertEqual(first.parent, self.root / 'files')
        self.assertTrue(first.name.startswith('tiny_'))
        written = first.stat().st_mtime_ns

        write_pbf(self.pbf, extra_school=True)   # new content, same file name
        second, stale = self.convert(tags_filter={'amenity': 'school'})
        self.assertEqual(second, first)
        self.assertEqual(second.stat().st_mtime_ns, written)
        self.assertEqual(sorted(stale.index), sorted(before.index))
        self.assertNotIn('node/34', stale.index)

        _, fresh = self.convert(tags_filter={'amenity': 'school'}, ignore_cache=True)
        self.assertIn('node/34', fresh.index)

        # A different filter is a different cache entry.
        other, _ = self.convert(tags_filter={'building': True})
        self.assertNotEqual(other, first)


if __name__ == '__main__':
    unittest.main()
