"""Properties of folium output that the exploration guidance relies on.

Runs only where folium and GeoPandas are installed; ordinary unit discovery
skips it. The tests render small maps to HTML strings and inspect them. Nothing
is installed, downloaded or opened in a browser, and no network is used.
See registry/reviews/folium.md.
"""
from __future__ import annotations

import json
import re
import unittest

try:
    import folium
    import geopandas as gpd
    import shapely
except ImportError:  # pragma: no cover - depends on the optional toolchain
    folium = None

LON, LAT = 26.72, 58.38  # Tartu
OBJECT_ID = re.compile(r'[0-9a-f]{32}')
SELF_CONTAINED = ('<html><head><script>var L = {};</script><style>.m{}</style></head>'
                  '<body><div id="map_1"></div></body></html>')


def render(element):
    return element.get_root().render()


def remote_assets(html):
    """URLs of scripts and stylesheets the page fetches when it is opened."""
    return re.findall(r'<(?:script|link)\b[^>]*?(?:src|href)="(https?://[^"]+)"', html)


def embedded_points(html):
    """Coordinates of the point features serialized into the page."""
    return [(float(x), float(y))
            for x, y in re.findall(r'"coordinates": \[([-0-9.e]+), ([-0-9.e]+)\]', html)]


def points(count, crs=4326):
    frame = gpd.GeoDataFrame(
        {'id': list(range(count)), 'value': [i * 7 % 100 for i in range(count)]},
        geometry=[shapely.Point(LON + 0.001 * (i % 40), LAT + 0.001 * (i // 40)) for i in range(count)],
        crs=4326)
    return frame.to_crs(crs)


@unittest.skipIf(folium is None, 'folium and GeoPandas are not installed')
class FoliumOutputTests(unittest.TestCase):
    def assert_lonlat(self, coordinates):
        self.assertTrue(coordinates)
        for x, y in coordinates:
            self.assertAlmostEqual(x, LON, delta=0.1)
            self.assertAlmostEqual(y, LAT, delta=0.1)

    def test_page_needs_remote_scripts_styles_and_tiles(self):
        html = render(points(3).explore())
        assets = remote_assets(html)
        self.assertTrue(any('leaflet' in url and url.endswith('.js') for url in assets), assets)
        self.assertTrue(any(url.endswith('.css') for url in assets), assets)
        # Far smaller than the Leaflet library: the page links it, it does not inline it.
        self.assertLess(len(html), 60000)
        self.assertIn('https://tile.openstreetmap.org/{z}/{x}/{y}.png', html)
        self.assertIn('OpenStreetMap', html)
        self.assertIn('attribution', html)

    def test_asset_oracle_accepts_a_self_contained_page(self):
        self.assertEqual(remote_assets(SELF_CONTAINED), [])
        with self.assertRaises(AssertionError):
            self.assertTrue(remote_assets(SELF_CONTAINED))

    def test_every_feature_is_embedded_as_geojson_text(self):
        small, large = (len(render(points(n).explore())) for n in (200, 400))
        html = render(points(400).explore())
        self.assertEqual(len(embedded_points(html)), 400)
        # Size follows feature count: there is no tiling or binary encoding.
        self.assertGreater(large - small, 0.8 * 200 * (small / 400))
        self.assertNotIn('pmtiles', html.lower())

    def test_element_ids_differ_between_runs_but_content_does_not(self):
        first, second = render(points(5).explore()), render(points(5).explore())
        self.assertNotEqual(first, second)
        self.assertEqual(OBJECT_ID.sub('ID', first), OBJECT_ID.sub('ID', second))
        # Negative control: the normalized comparison still sees a data change.
        other = render(points(6).explore())
        self.assertNotEqual(OBJECT_ID.sub('ID', first), OBJECT_ID.sub('ID', other))

    def test_geodataframe_with_crs_is_reprojected(self):
        projected = points(3, crs=3301)
        self.assertGreater(projected.geometry.x.min(), 100000)
        self.assert_lonlat(embedded_points(render(projected.explore())))
        layer = folium.GeoJson(projected).add_to(folium.Map())
        self.assert_lonlat(embedded_points(render(layer)))

    def test_raw_projected_geojson_is_plotted_unchanged_without_warning(self):
        import warnings

        document = json.loads(points(3, crs=3301).to_json())
        self.assertIn('crs', document)  # the declared CRS is ignored
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            layer = folium.GeoJson(document).add_to(folium.Map())
            coordinates = embedded_points(render(layer))
        self.assertEqual(len(coordinates), 3)
        self.assertGreater(min(x for x, _ in coordinates), 100000)
        # Negative control: the lon/lat oracle rejects these coordinates.
        with self.assertRaises(AssertionError):
            self.assert_lonlat(coordinates)

    def test_geodataframe_without_crs_gets_no_basemap(self):
        naive = points(3, crs=3301).set_crs(None, allow_override=True)
        html = render(naive.explore())
        self.assertIn('L.CRS.Simple', html)
        self.assertNotIn('tile.openstreetmap.org', html)
        self.assertIn('L.CRS.EPSG3857', render(points(3).explore()))
        with self.assertRaises(ValueError):
            folium.GeoJson(naive)


if __name__ == '__main__':
    unittest.main()
