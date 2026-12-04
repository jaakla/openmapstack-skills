"""Offline proof of the OSMPythonTools traps behind its registry verdict.

Skips unless OSMPythonTools is importable. Nothing is installed or downloaded:
`urllib.request.urlopen` is replaced by a recorder that serves small responses
written here, and the cache goes to a temporary directory. The tests pin
behaviour of the reviewed release (see registry/reviews/osmpythontools.md); a
failure after an upgrade means the entry needs a re-review, not a test fix.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error

try:
    from OSMPythonTools.api import Api  # noqa: F401  (registers OSMPythonTools.api)
    from OSMPythonTools.cachingStrategy import JSON, CachingStrategy
    from OSMPythonTools.element import Element
    from OSMPythonTools.overpass import Overpass, overpassQueryBuilder
except ImportError:  # pragma: no cover - exercised only without the tool
    Overpass = None

BBOX = [58.376, 26.715, 58.384, 26.73]
STATUS = 'Connected as: 1\nCurrent time: 2026-12-04T10:00:00Z\nRate limit: 2\n2 slots available now.\n'
# Seven decimals, as OSM stores them.
OUTER = [(26.7200001, 58.3800001), (26.7240004, 58.3800001), (26.7240004, 58.3840004),
         (26.7200001, 58.3840004), (26.7200001, 58.3800001)]
INNER = [(26.7210001, 58.3810001), (26.7210001, 58.3820002), (26.7220002, 58.3820002),
         (26.7220002, 58.3810001), (26.7210001, 58.3810001)]
# What the editing API serves for the outer way: a later, larger edit.
OUTER_NOW = [(26.7200001, 58.3800001), (26.7250005, 58.3800001), (26.7250005, 58.3850005),
             (26.7200001, 58.3850005), (26.7200001, 58.3800001)]


def overpass_geometry(ring):
    return [{'lat': lat, 'lon': lon} for lon, lat in ring]


def overpass_response(elements, remark=None):
    body = {'version': 0.6, 'generator': 'fixture', 'elements': elements,
            'osm3s': {'timestamp_osm_base': '2026-12-01T00:00:00Z'}}
    if remark:
        body['remark'] = remark
    return json.dumps(body)


def way_xml(way_id, ring):
    """`way/<id>/full` as the OSM editing API returns it."""
    nodes = ''.join(f'<node id="{way_id * 100 + i}" lat="{lat}" lon="{lon}"/>'
                    for i, (lon, lat) in enumerate(ring[:-1]))
    refs = [way_id * 100 + i for i in range(len(ring) - 1)] + [way_id * 100]
    return (f'<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">{nodes}<way id="{way_id}">'
            + ''.join(f'<nd ref="{ref}"/>' for ref in refs) + '</way></osm>')


def rounded(ring, digits=6):
    return [[round(lon, digits), round(lat, digits)] for lon, lat in ring]


def same_ring(got, expected):
    """Same closed ring, whatever the start vertex or direction."""
    got, expected = [tuple(p) for p in got[:-1]], [tuple(p) for p in expected[:-1]]
    if len(got) != len(expected):
        return False
    doubled = got + got
    return any(doubled[i:i + len(got)] in (expected, expected[::-1]) for i in range(len(got)))


class FakeResponse(io.BytesIO):
    def info(self):
        return mock.Mock(get_content_charset=lambda default: default)


@unittest.skipUnless(Overpass, 'OSMPythonTools is not installed')
class OSMPythonToolsTrapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / 'cache'
        CachingStrategy.use(JSON, cacheDir=str(self.cache))
        self.addCleanup(CachingStrategy.use, JSON)
        # The shared default `settings` dict is the leak under test; start clean.
        self.leaked = Overpass._queryString.__defaults__[3]
        self.leaked.clear()
        self.addCleanup(self.leaked.clear)
        self.calls, self.routes = [], {}
        patcher = mock.patch('urllib.request.urlopen', side_effect=self.urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def urlopen(self, request, *args, **kwargs):
        url = getattr(request, 'full_url', request)
        self.calls.append(url)
        for suffix, body in self.routes.items():
            if url.endswith(suffix):
                if isinstance(body, Exception):
                    raise body
                return FakeResponse(body.encode())
        raise OSError(f'network denied in test: {url}')

    def building_query(self):
        return overpassQueryBuilder(bbox=BBOX, elementType=['way', 'relation'],
                                    selector='"building"', includeGeometry=True)

    def test_query_builder_output(self):
        self.assertEqual(
            self.building_query(),
            '(way["building"](58.376,26.715,58.384,26.73);'
            'relation["building"](58.376,26.715,58.384,26.73);); out body geom;')
        self.assertEqual(Overpass().queryString(self.building_query(), timeout=30)[0][:23],
                         '[timeout:30][out:json];')

    def test_cache_ignores_endpoint_and_never_expires(self):
        way = {'type': 'way', 'id': 10, 'tags': {'building': 'yes'}, 'geometry': overpass_geometry(OUTER)}
        self.routes = {'/status': STATUS, '/interpreter': overpass_response([way])}
        first = Overpass(endpoint='http://one.invalid/api/').query(self.building_query())
        self.assertEqual(self.calls, ['http://one.invalid/api/status', 'http://one.invalid/api/interpreter'])
        self.assertEqual([path.name[:9] for path in self.cache.iterdir()], ['overpass-'])

        # Another server, another timeout and changed upstream data: still the old answer.
        self.calls.clear()
        self.routes['/interpreter'] = overpass_response([])
        replay = Overpass(endpoint='http://two.invalid/api/').query(self.building_query(), timeout=900)
        self.assertEqual(self.calls, [])
        self.assertEqual((replay.countElements(), first.countElements()), (1, 1))
        self.assertEqual(replay.cacheTimestamp(), first.cacheTimestamp())

        # Control: with the cache entry gone the changed answer is what comes back.
        for path in self.cache.iterdir():
            path.unlink()
        self.assertEqual(Overpass(endpoint='http://two.invalid/api/').query(self.building_query()).countElements(), 0)

    def test_date_setting_leaks_into_later_queries(self):
        query = self.building_query()
        self.assertNotIn('[date:', Overpass().queryString(query)[0])  # control: clean before
        self.assertIn('[date:"2020-01-01T00:00:00Z"]',
                      Overpass().queryString(query, date='2020-01-01T00:00:00Z')[0])
        # No date asked for, on a new object, yet the old snapshot is still requested.
        self.assertIn('[date:"2020-01-01T00:00:00Z"]', Overpass().queryString(query)[0])
        self.assertNotIn('[date:', Overpass().queryString(query, settings={})[0])  # the workaround

    def test_relation_geometry_comes_from_the_editing_api_not_the_response(self):
        relation = Element(json={'type': 'relation', 'id': 7, 'tags': {'type': 'multipolygon'}, 'members': [
            {'type': 'way', 'ref': 10, 'role': 'outer', 'geometry': overpass_geometry(OUTER)},
            {'type': 'way', 'ref': 11, 'role': 'inner', 'geometry': overpass_geometry(INNER)}]})
        # Without the network the geometry already in the Overpass response is not used.
        with self.assertRaises(Exception):
            relation.geometry()
        self.assertEqual(self.calls, ['http://www.openstreetmap.org/api/0.6/way/10/full'])

        self.routes = {'way/10/full': way_xml(10, OUTER_NOW), 'way/11/full': way_xml(11, INNER)}
        geometry = relation.geometry()
        self.assertEqual(geometry['type'], 'Polygon')
        exterior, hole = geometry['coordinates']
        self.assertTrue(same_ring(hole, rounded(INNER)))
        # The polygon follows the current API state, not the queried snapshot.
        self.assertTrue(same_ring(exterior, rounded(OUTER_NOW)))
        self.assertFalse(same_ring(exterior, rounded(OUTER)))  # also the oracle's negative control

    def test_way_geometry_is_rounded_and_any_closed_way_is_a_polygon(self):
        roundabout = Element(json={'type': 'way', 'id': 12, 'tags': {'junction': 'roundabout'},
                                   'geometry': overpass_geometry(OUTER)})
        geometry = roundabout.geometry()
        self.assertEqual(geometry['type'], 'Polygon')  # a closed line, by its tags
        self.assertEqual(geometry['coordinates'][0], rounded(OUTER))
        self.assertNotEqual(geometry['coordinates'][0], rounded(OUTER, 7))  # source precision is lost

    def test_server_timeout_raises_and_is_not_cached(self):
        remark = 'runtime error: Query timed out in "query" at line 1 after 2 seconds.'
        self.routes = {'/status': STATUS, '/interpreter': overpass_response([], remark)}
        with self.assertLogs('OSMPythonTools', 'ERROR'), self.assertRaisesRegex(Exception, 'error in result'):
            Overpass().query(self.building_query(), timeout=1)
        self.assertEqual(list(self.cache.iterdir()), [])
        # Control: the same empty answer without the remark is accepted.
        self.routes['/interpreter'] = overpass_response([])
        self.assertEqual(Overpass().query(self.building_query()).countElements(), 0)

    def test_busy_status_endpoint_aborts_without_querying(self):
        self.routes = {'/status': urllib.error.HTTPError('http://x/status', 502, 'Bad Gateway', {}, None)}
        with self.assertRaisesRegex(Exception, 'could not fetch or interpret status'):
            Overpass().query(self.building_query())
        self.assertEqual(self.calls, ['http://overpass-api.de/api/status'])


if __name__ == '__main__':
    unittest.main()
