"""Opt-in osm2geojson conversion QA; runs only where osm2geojson and Shapely are installed.

Each test writes a small OSM fixture inline, as Overpass JSON and as OSM XML,
and compares the converted geometry with one built directly from the same
coordinates with Shapely. The first group proves the cases the shipped
guidance sends agents to the tool for. The second group pins the silent
failures the guidance warns about: if one of those starts failing, the trap
was fixed upstream and registry/tools/osm2geojson.yaml needs a re-review.
No network, model calls or downloads occur in these tests.
"""
from __future__ import annotations

import copy
import unittest
from xml.sax.saxutils import quoteattr

try:
    import osm2geojson
    from shapely.geometry import LineString, MultiPolygon, Polygon, shape
except ImportError:  # pragma: no cover - exercised only without the optional tool
    osm2geojson = None

FOREST = {'type': 'multipolygon', 'landuse': 'forest'}


def square(x, y, size):
    return [(x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y)]


class Fixture:
    """Builds OSM elements from coordinates; identical points share one node."""

    def __init__(self):
        self.elements = []
        self.points = {}
        # Separate id ranges: one reviewed release confuses equal ids of different types.
        self.next_id = {'node': 0, 'way': 1000, 'relation': 2000}

    def _add(self, kind, **fields):
        self.next_id[kind] += 1
        self.elements.append({'type': kind, 'id': self.next_id[kind], **fields})
        return self.next_id[kind]

    def node(self, x, y, tags=None):
        if tags is not None:
            return self._add('node', lon=x, lat=y, tags=tags)
        if (x, y) not in self.points:
            self.points[(x, y)] = self._add('node', lon=x, lat=y)
        return self.points[(x, y)]

    def way(self, coords, tags=None):
        nodes = [c if isinstance(c, int) else self.node(*c) for c in coords]
        return self._add('way', nodes=nodes, **({'tags': tags} if tags else {}))

    def relation(self, members, tags):
        return self._add('relation', tags=tags, members=[
            {'type': kind, 'ref': ref, 'role': role} for kind, ref, role in members])

    def kept(self, without):
        return [e for e in self.elements if (e['type'], e['id']) not in without]

    def json(self, without=()):
        return {'version': 0.6, 'elements': copy.deepcopy(self.kept(without))}

    def xml(self, without=()):
        lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">']
        for kind in ('node', 'way', 'relation'):
            for el in (e for e in self.kept(without) if e['type'] == kind):
                position = f' lat="{el["lat"]}" lon="{el["lon"]}"' if kind == 'node' else ''
                lines.append(f'<{kind} id="{el["id"]}"{position}>')
                lines += [f'<nd ref="{ref}"/>' for ref in el.get('nodes', [])]
                lines += [f'<member type="{m["type"]}" ref="{m["ref"]}" role="{m["role"]}"/>'
                          for m in el.get('members', [])]
                lines += [f'<tag k={quoteattr(k)} v={quoteattr(v)}/>'
                          for k, v in el.get('tags', {}).items()]
                lines.append(f'</{kind}>')
        return '\n'.join(lines + ['</osm>'])


def convert(fixture, without=(), **options):
    """Features by (type, id) from the JSON path, after checking the XML path agrees."""
    options.setdefault('log_level', 'CRITICAL')  # expected failures are asserted, not logged
    results = []
    for collection in (osm2geojson.json2geojson(fixture.json(without), **options),
                       osm2geojson.xml2geojson(fixture.xml(without), **options)):
        results.append({(f['properties']['type'], f['properties']['id']): f
                        for f in collection['features']})
    from_json, from_xml = results
    if set(from_json) != set(from_xml) or any(
            not shape(from_json[k]['geometry']).equals(shape(from_xml[k]['geometry']))
            for k in from_json):
        raise AssertionError('JSON and XML conversions disagree')
    return from_json


def matches(features, key, expected):
    """The oracle: the feature exists, is valid and covers exactly the expected set."""
    feature = features.get(key)
    if feature is None:
        return False
    geometry = shape(feature['geometry'])
    return geometry.is_valid and geometry.equals(expected)


def holed_square(order=('outer', 'outer', 'inner'), roles=None):
    """A 10x10 outer ring split into two ways, with a 2x2 hole."""
    fx = Fixture()
    ways = [fx.way([(0, 0), (10, 0), (10, 10)]), fx.way([(10, 10), (0, 10), (0, 0)]),
            fx.way(square(4, 4, 2))]
    relation = fx.relation(list(zip(['way'] * 3, ways, roles or order)), FOREST)
    return fx, ways, ('relation', relation), Polygon(square(0, 0, 10), [square(4, 4, 2)])


@unittest.skipUnless(osm2geojson, 'osm2geojson and Shapely are not installed')
class SupportedConversionTests(unittest.TestCase):
    def test_split_outer_ring_with_hole(self):
        fx, _, key, expected = holed_square()
        features = convert(fx)
        self.assertTrue(matches(features, key, expected))
        self.assertEqual(features[key]['geometry']['type'], 'MultiPolygon')
        self.assertEqual(features[key]['properties']['tags'], FOREST)
        # Negative controls: the oracle rejects a wrong expectation and a changed input.
        self.assertFalse(matches(features, key, Polygon(square(0, 0, 10))))
        fx.elements[-1]['members'].pop()
        self.assertFalse(matches(convert(fx), key, expected))

    def test_two_outers_listed_before_the_hole(self):
        fx = Fixture()
        ways = [fx.way(square(0, 0, 4)), fx.way(square(10, 0, 10)), fx.way(square(14, 4, 2))]
        key = ('relation', fx.relation(
            list(zip(['way'] * 3, ways, ['outer', 'outer', 'inner'])), FOREST))
        expected = MultiPolygon([Polygon(square(0, 0, 4)),
                                 Polygon(square(10, 0, 10), [square(14, 4, 2)])])
        self.assertTrue(matches(convert(fx), key, expected))

    def test_boundary_relation_is_an_area_and_route_relation_a_line(self):
        fx = Fixture()
        ring = [fx.way([(0, 0), (10, 0), (10, 10)]), fx.way([(10, 10), (0, 10), (0, 0)])]
        centre = fx.node(5, 5, {'place': 'town'})
        boundary = fx.relation(
            [('way', ring[0], 'outer'), ('way', ring[1], 'outer'), ('node', centre, 'admin_centre')],
            {'type': 'boundary', 'boundary': 'administrative', 'admin_level': '8'})
        road = [fx.way([(20, 0), (25, 0)], {'highway': 'residential'}),
                fx.way([(25, 0), (30, 5)], {'highway': 'residential'})]
        route = fx.relation([('way', road[0], ''), ('way', road[1], '')],
                            {'type': 'route', 'route': 'bus', 'ref': '7'})
        features = convert(fx)
        self.assertTrue(matches(features, ('relation', boundary), Polygon(square(0, 0, 10))))
        self.assertTrue(matches(features, ('relation', route),
                                LineString([(20, 0), (25, 0), (30, 5)])))
        self.assertEqual(features[('relation', route)]['properties']['tags']['ref'], '7')

    def test_closed_way_is_an_area_only_when_its_tags_say_so(self):
        cases = [({'building': 'yes'}, 'Polygon'),
                 ({'landuse': 'forest'}, 'Polygon'),
                 ({'highway': 'pedestrian', 'area': 'yes'}, 'Polygon'),
                 ({'highway': 'pedestrian'}, 'LineString'),
                 ({'junction': 'roundabout', 'highway': 'tertiary'}, 'LineString'),
                 ({'barrier': 'wall'}, 'LineString'),
                 ({'natural': 'coastline'}, 'LineString'),
                 ({'building': 'yes', 'area': 'no'}, 'LineString'),
                 (None, 'LineString')]
        fx = Fixture()
        ways = [fx.way(square(3 * index, 0, 2), tags) for index, (tags, _) in enumerate(cases)]
        features = convert(fx)
        for index, (way, (tags, kind)) in enumerate(zip(ways, cases)):
            ring = square(3 * index, 0, 2)
            expected = Polygon(ring) if kind == 'Polygon' else LineString(ring)
            with self.subTest(tags=tags):
                self.assertEqual(features[('way', way)]['geometry']['type'], kind)
                self.assertTrue(matches(features, ('way', way), expected))
                self.assertEqual(features[('way', way)]['properties'].get('tags'), tags)

    def test_unclosed_area_way_stays_a_line(self):
        fx = Fixture()
        coords = [(0, 0), (10, 0), (10, 10), (0, 10)]
        way = fx.way(coords, {'building': 'yes'})
        self.assertTrue(matches(convert(fx), ('way', way), LineString(coords)))

    def test_unfiltered_output_keeps_a_tagged_node_that_a_way_uses(self):
        fx = Fixture()
        crossing = fx.node(5, 0, {'highway': 'crossing'})
        way = fx.way([(0, 0), crossing, (10, 0)], {'highway': 'residential'})
        features = convert(fx, filter_used_refs=False)
        self.assertEqual(features[('node', crossing)]['geometry'],
                         {'type': 'Point', 'coordinates': [5.0, 0.0]})
        self.assertTrue(matches(features, ('way', way), LineString([(0, 0), (5, 0), (10, 0)])))

    def test_strict_mode_raises_when_referenced_elements_are_missing(self):
        fx, ways, key, _ = holed_square()
        nodes = [('node', e['id']) for e in fx.elements if e['type'] == 'node']
        absent = {'one member way': [('way', ways[1])],
                  'all member ways': [('way', w) for w in ways],
                  'all nodes': nodes}
        for name, without in absent.items():
            with self.subTest(missing=name):
                for call, data in ((osm2geojson.json2geojson, fx.json(without)),
                                   (osm2geojson.xml2geojson, fx.xml(without))):
                    with self.assertRaises(Exception):
                        call(data, raise_on_failure=True, log_level='CRITICAL')


@unittest.skipUnless(osm2geojson, 'osm2geojson and Shapely are not installed')
class SilentFailureTests(unittest.TestCase):
    """Known wrong or missing output that raises nothing; the guidance depends on these."""

    def test_missing_members_give_partial_or_no_geometry_by_default(self):
        fx, ways, key, expected = holed_square()
        nodes = [('node', e['id']) for e in fx.elements if e['type'] == 'node']
        half = convert(fx, without=[('way', ways[1])])
        self.assertIn(key, half)
        self.assertFalse(matches(half, key, expected))
        self.assertLess(shape(half[key]['geometry']).area, expected.area)
        unholed = convert(fx, without=[('way', ways[2])])
        self.assertTrue(matches(unholed, key, Polygon(square(0, 0, 10))))
        self.assertEqual(convert(fx, without=nodes), {})

    def test_unclosed_ring_is_closed_silently_even_in_strict_mode(self):
        fx = Fixture()
        ways = [fx.way([(0, 0), (10, 0), (10, 10)]), fx.way([(10, 10), (0, 10)])]
        key = ('relation', fx.relation([('way', w, 'outer') for w in ways], FOREST))
        features = convert(fx, raise_on_failure=True)
        self.assertTrue(matches(features, key, Polygon(square(0, 0, 10))))

    def test_hole_listed_between_two_outers_is_lost(self):
        fx = Fixture()
        first, second, hole = (fx.way(square(0, 0, 4)), fx.way(square(10, 0, 10)),
                               fx.way(square(14, 4, 2)))
        key = ('relation', fx.relation(
            [('way', first, 'outer'), ('way', hole, 'inner'), ('way', second, 'outer')], FOREST))
        expected = MultiPolygon([Polygon(square(0, 0, 4)),
                                 Polygon(square(10, 0, 10), [square(14, 4, 2)])])
        features = convert(fx, raise_on_failure=True)
        self.assertFalse(matches(features, key, expected))
        self.assertEqual(shape(features[key]['geometry']).area, expected.area + 4)

    def test_island_inside_a_hole_is_lost(self):
        fx = Fixture()
        outer, hole, island = (fx.way(square(0, 0, 20)), fx.way(square(5, 5, 10)),
                               fx.way(square(8, 8, 2)))
        key = ('relation', fx.relation(
            [('way', outer, 'outer'), ('way', hole, 'inner'), ('way', island, 'outer')], FOREST))
        expected = MultiPolygon([Polygon(square(0, 0, 20), [square(5, 5, 10)]),
                                 Polygon(square(8, 8, 2))])
        features = convert(fx, raise_on_failure=True)
        self.assertFalse(matches(features, key, expected))
        self.assertEqual(shape(features[key]['geometry']).area, expected.area - 4)

    def test_members_without_roles_drop_the_relation(self):
        fx, _, key, _ = holed_square(roles=('', '', ''))
        self.assertNotIn(key, convert(fx))


if __name__ == '__main__':
    unittest.main()
