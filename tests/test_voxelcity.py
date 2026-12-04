"""Offline QA of VoxelCity's voxelisation, default heights, provenance and shadows.

Runs only where the `voxcity` distribution is importable (the project is named
VoxelCity; the PyPI distribution and module are `voxcity`). Inputs are a
synthetic footprint table written here; the network is blocked for the whole
class, so nothing is installed or downloaded. See registry/reviews/voxelcity.md.
"""
from __future__ import annotations

import importlib.util
import math
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HAVE_VOXCITY = importlib.util.find_spec('voxcity') is not None

MESH = 5.0          # voxel edge, metres
CELLS = 24          # grid is CELLS x CELLS
LON0, LAT0 = 26.72, 58.38  # south-west corner, Tartu
# Footprints as (west, south, east, north) in whole cells from the SW corner,
# with the height the source carries; 0 stands for "no height tag".
TAGGED = (4, 6, 9, 10, 20.0)
UNTAGGED = (14, 16, 18, 19, 0.0)
DEFAULT_HEIGHT = 10.0


def rectangle():
    """Lon/lat rectangle [SW, NW, NE, SE] that is CELLS*MESH metres on a side."""
    from pyproj import Geod

    geod = Geod(ellps='WGS84')
    side = CELLS * MESH
    _, north, _ = geod.fwd(LON0, LAT0, 0, side)
    east, _, _ = geod.fwd(LON0, LAT0, 90, side)
    return [(LON0, LAT0), (LON0, north), (east, north), (east, LAT0)]


def footprints(rect):
    import geopandas as gpd
    from shapely.geometry import box

    dlon = (rect[3][0] - rect[0][0]) / CELLS
    dlat = (rect[1][1] - rect[0][1]) / CELLS
    rows = []
    for number, (w, s, e, n, height) in enumerate((TAGGED, UNTAGGED), start=1):
        rows.append({'id': number, 'height': height, 'min_height': 0.0, 'is_inner': False,
                     'geometry': box(LON0 + w * dlon, LAT0 + s * dlat, LON0 + e * dlon, LAT0 + n * dlat)})
    return gpd.GeoDataFrame(rows, crs='EPSG:4326')


def expected_heights(untagged_height):
    """Independent height grid, axis 0 northward and axis 1 eastward."""
    import numpy as np

    grid = np.zeros((CELLS, CELLS))
    for w, s, e, n, height in (TAGGED, UNTAGGED):
        grid[s:n, w:e] = height or untagged_height
    return grid


def expected_voxels(heights):
    """Ground layer of land-cover code 1, then round-half-up(height / MESH) building voxels.

    The grid is one ground layer plus ceil(tallest / MESH) layers: no spare air on top.
    """
    import numpy as np

    levels = np.floor(heights / MESH + 0.5).astype(int)
    voxels = np.zeros((CELLS, CELLS, math.ceil(heights.max() / MESH) + 1), dtype=np.int8)
    voxels[:, :, 0] = 1
    for i, j in zip(*np.nonzero(levels)):
        voxels[i, j, 1:1 + levels[i, j]] = -3
    return voxels


def expected_shade(voxels, azimuth, elevation):
    """Ground cells whose ray toward the sun enters a building voxel."""
    import numpy as np

    az, el = math.radians(azimuth), math.radians(elevation)
    step = np.array([math.cos(az) * math.cos(el), math.sin(az) * math.cos(el), math.sin(el)])
    shade = np.zeros((CELLS, CELLS), dtype=bool)
    for i in range(CELLS):
        for j in range(CELLS):
            if voxels[i, j, 1] != 0:
                continue
            start = np.array([i + 0.5, j + 0.5, 1.5])
            for distance in np.arange(0.05, 2 * CELLS, 0.05):
                q = np.floor(start + distance * step).astype(int)
                if (q < 0).any() or (q >= voxels.shape).any():
                    break
                if voxels[tuple(q)] == -3:
                    shade[i, j] = True
                    break
    return shade


@unittest.skipUnless(HAVE_VOXCITY, 'voxcity is not installed')
class VoxelCityOfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def refuse(*args, **kwargs):
            raise AssertionError('network access attempted in an offline test')

        patcher = mock.patch.object(socket.socket, 'connect', refuse)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.rect = rectangle()
        cls.gdf = footprints(cls.rect)

    def height_grid(self, complement_height):
        from voxcity.geoprocessor.raster import create_building_height_grid_from_gdf_polygon

        return create_building_height_grid_from_gdf_polygon(
            self.gdf, MESH, self.rect, complement_height=complement_height)

    def model(self, complement_height=DEFAULT_HEIGHT):
        import numpy as np
        from voxcity.generator.pipeline import VoxCityPipeline
        from voxcity.generator.voxelizer import Voxelizer

        heights, min_heights, ids, _ = self.height_grid(complement_height)
        flat = np.zeros(heights.shape)
        land_cover = np.zeros(heights.shape, dtype=int)  # class 0 becomes voxel code 1
        voxels = Voxelizer(MESH, 'OpenStreetMap').generate_combined(
            heights, min_heights, ids, land_cover, flat, flat, print_class_info=False)
        return VoxCityPipeline(MESH, self.rect).assemble_voxcity(
            voxels, heights, min_heights, ids, land_cover, flat,
            extras={'building_source': 'synthetic', 'dem_source': 'Flat'})

    def test_grid_is_metric_and_north_east_indexed(self):
        import numpy as np
        from pyproj import Geod

        heights = self.height_grid(DEFAULT_HEIGHT)[0]
        self.assertEqual(heights.shape, (CELLS, CELLS))
        np.testing.assert_array_equal(heights, expected_heights(DEFAULT_HEIGHT))
        # The oracle is orientation-sensitive: a north-south flip must not pass.
        with self.assertRaises(AssertionError):
            np.testing.assert_array_equal(heights[::-1], expected_heights(DEFAULT_HEIGHT))
        sw, nw, ne, se = self.rect
        geod = Geod(ellps='WGS84')
        for a, b in ((sw, nw), (sw, se), (nw, ne)):
            cell = geod.inv(a[0], a[1], b[0], b[1])[2] / CELLS
            self.assertAlmostEqual(cell, MESH, delta=0.005)

    def test_untagged_building_takes_the_default_or_disappears(self):
        import numpy as np

        w, s, e, n, _ = UNTAGGED
        defaulted = self.height_grid(DEFAULT_HEIGHT)[0]
        self.assertTrue((defaulted[s:n, w:e] == DEFAULT_HEIGHT).all())
        heights, _, ids, _ = self.height_grid(None)
        self.assertTrue((heights[s:n, w:e] == 0).all())
        self.assertTrue((ids[s:n, w:e] == 2).all())  # footprint known, volume absent
        np.testing.assert_array_equal(heights, expected_heights(0.0))

    def test_voxels_match_independent_expectation(self):
        import numpy as np

        voxels = self.model().voxels.classes
        expected = expected_voxels(expected_heights(DEFAULT_HEIGHT))
        np.testing.assert_array_equal(voxels, expected)
        self.assertEqual(int((voxels == -3).sum()), 5 * 4 * 4 + 4 * 3 * 2)
        with self.assertRaises(AssertionError):
            np.testing.assert_array_equal(voxels, expected_voxels(expected_heights(0.0)))

    def test_saved_model_records_source_names_only(self):
        import json

        import h5py
        from voxcity.io import save_voxcity

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'model.h5'
            save_voxcity(str(path), self.model())
            with h5py.File(path) as handle:
                self.assertEqual(handle.attrs['axes'], 'north,east,up')
                self.assertEqual(handle.attrs['crs'], 'EPSG:4326')
                extras = json.loads(handle['voxcity'].attrs['extras_json'])
        self.assertEqual(extras['building_source'], 'synthetic')
        recorded = json.dumps(extras).lower()
        for missing in ('licen', 'date', 'timestamp', 'version', 'complement'):
            self.assertNotIn(missing, recorded)

    def test_direct_shadow_matches_independent_ray_march(self):
        import numpy as np
        from voxcity.simulator import get_direct_solar_irradiance_map

        city = self.model()
        azimuth, elevation, dni = 160.0, 25.0, 800.0
        direct = get_direct_solar_irradiance_map(city, azimuth, elevation, dni)
        ground = ~np.isnan(direct)
        np.testing.assert_array_equal(ground, city.buildings.heights == 0)
        shade = expected_shade(city.voxels.classes, azimuth, elevation)
        self.assertGreater(int(shade.sum()), 20)
        np.testing.assert_array_equal(direct[ground] == 0, shade[ground])
        lit = direct[ground & ~shade]
        np.testing.assert_allclose(lit, dni * math.sin(math.radians(elevation)), rtol=1e-6)
        # Sun on the opposite side: the same oracle must reject the result.
        opposite = get_direct_solar_irradiance_map(city, azimuth + 180.0, elevation, dni)
        with self.assertRaises(AssertionError):
            np.testing.assert_array_equal(opposite[ground] == 0, shade[ground])


if __name__ == '__main__':
    unittest.main()
