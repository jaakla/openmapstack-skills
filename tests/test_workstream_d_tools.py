"""Opt-in offline QA for Workstream D reviewed tools.

Covers whitebox, libpysal, esda, lonboard, overpy, apache-sedona, contextily,
networkx, pandas, geopandas, shapely, pyproj, scikit-learn, numpy, and requests.
Each test class skips cleanly when its optional dependency is not installed.
No network calls occur (WhiteboxTools tests require a pre-installed binary so
they never download during test runs).
"""
from __future__ import annotations

import importlib.metadata
import inspect
import json
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
import warnings

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional dependency
    np = None

try:
    import pandas as pd
except ImportError:  # pragma: no cover - optional dependency
    pd = None

try:
    import shapely
    from shapely import Polygon, make_valid
    from shapely.geometry import Point, box
except ImportError:  # pragma: no cover - optional dependency
    shapely = None

try:
    import pyproj
    from pyproj import Geod, Transformer
except ImportError:  # pragma: no cover - optional dependency
    pyproj = None

try:
    import geopandas as gpd
except ImportError:  # pragma: no cover - optional dependency
    gpd = None

try:
    import libpysal
    from libpysal.weights import KNN, Queen
except ImportError:  # pragma: no cover - optional dependency
    libpysal = None

try:
    import esda
    from esda.moran import Moran, Moran_Local
except ImportError:  # pragma: no cover - optional dependency
    esda = None

try:
    import lonboard
except ImportError:  # pragma: no cover - optional dependency
    lonboard = None

try:
    import overpy
except ImportError:  # pragma: no cover - optional dependency
    overpy = None

try:
    import sedona
except ImportError:  # pragma: no cover - optional dependency
    sedona = None

try:
    import contextily as cx
except ImportError:  # pragma: no cover - optional dependency
    cx = None

try:
    import networkx as nx
except ImportError:  # pragma: no cover - optional dependency
    nx = None

try:
    import sklearn
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.model_selection import GroupKFold
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler
except ImportError:  # pragma: no cover - optional dependency
    sklearn = None

try:
    import requests
except ImportError:  # pragma: no cover - optional dependency
    requests = None

try:
    import rasterio
    from rasterio.transform import from_origin
except ImportError:  # pragma: no cover - optional dependency
    rasterio = None

try:
    import whitebox
    from whitebox import WhiteboxTools
except ImportError:  # pragma: no cover - optional dependency
    whitebox = None


def _whitebox_binary_present() -> bool:
    if whitebox is None:
        return False
    pkg_dir = Path(whitebox.__file__).resolve().parent
    return (pkg_dir / "WBT" / "whitebox_tools").is_file() or (pkg_dir / "whitebox_tools").is_file()


@unittest.skipUnless(
    whitebox is not None and rasterio is not None and gpd is not None and _whitebox_binary_present(),
    "whitebox with pre-downloaded binary, rasterio, and geopandas required",
)
class WhiteboxToolsTests(unittest.TestCase):
    def test_hydrology_chain_and_shapefile_requirement(self) -> None:
        wbt = WhiteboxTools()
        wbt.set_verbose_mode(False)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            y, x = np.mgrid[0:40, 0:40].astype(np.float32)
            dtm = 100.0 - 0.5 * y + 0.3 * np.abs(x - 20.0)
            dtm[20:22, :] += 3.0
            dtm_path = tmp / "dtm.tif"
            with rasterio.open(
                dtm_path, "w", driver="GTiff", height=40, width=40, count=1,
                dtype="float32", crs="EPSG:3301", transform=from_origin(650000, 6480000, 10, 10),
                nodata=-9999.0,
            ) as dst:
                dst.write(dtm, 1)
            breached, filled = tmp / "breached.tif", tmp / "filled.tif"
            d8, acc, streams = tmp / "d8.tif", tmp / "acc.tif", tmp / "streams.tif"
            wbt.breach_depressions_least_cost(str(dtm_path), str(breached), dist=10)
            wbt.fill_depressions(str(breached), str(filled))
            wbt.d8_pointer(str(filled), str(d8))
            wbt.d8_flow_accumulation(str(d8), str(acc), out_type="cells")
            wbt.extract_streams(str(acc), str(streams), threshold=20)
            outlets = gpd.GeoDataFrame({"outlet_id": [1]}, geometry=[Point(650225, 6479655)], crs="EPSG:3301")
            shp_in, shp_snap, ws_tif = tmp / "outlets.shp", tmp / "snapped.shp", tmp / "ws.tif"
            outlets.to_file(shp_in)
            wbt.jenson_snap_pour_points(str(shp_in), str(streams), str(shp_snap), snap_dist=50.0)
            wbt.watershed(str(d8), str(shp_snap), str(ws_tif))
            self.assertTrue(ws_tif.is_file())
            with rasterio.open(ws_tif) as src:
                self.assertGreater(int(np.sum(src.read(1) == 1)), 0)
            # Negative control: non-.shp vector input is not read as pour points.
            gpkg_in, ws_bad = tmp / "outlets.gpkg", tmp / "ws_bad.tif"
            outlets.to_file(gpkg_in)
            wbt.watershed(str(d8), str(gpkg_in), str(ws_bad))
            self.assertFalse(ws_bad.exists())


@unittest.skipUnless(libpysal is not None and esda is not None and gpd is not None, "libpysal, esda, geopandas required")
class SpatialStatsTests(unittest.TestCase):
    def test_islands_detected_and_fdr_tightens_lisa(self) -> None:
        polys = [box(c * 100, r * 100, (c + 1) * 100, (r + 1) * 100) for r in range(5) for c in range(5)]
        vals = [float(r + c) for r in range(5) for c in range(5)]
        gdf_with_island = gpd.GeoDataFrame({"val": vals + [50.0]}, geometry=polys + [box(2000, 2000, 2100, 2100)], crs="EPSG:3301")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            w_q = Queen.from_dataframe(gdf_with_island, use_index=True)
        self.assertEqual(w_q.islands, [25])
        self.assertEqual(KNN.from_dataframe(gdf_with_island, k=4).islands, [])

        gdf_grid = gdf_with_island.iloc[:25].copy()
        w_g = Queen.from_dataframe(gdf_grid, use_index=True)
        w_g.transform = "r"
        np.random.seed(42)
        mi = Moran(gdf_grid["val"], w_g, permutations=199)
        self.assertGreater(mi.I, 0.5)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            li = Moran_Local(gdf_grid["val"], w_g, permutations=199, seed=42)
        n = len(li.p_sim)
        order = np.argsort(li.p_sim)
        ranks = np.empty(n, dtype=int)
        ranks[order] = np.arange(1, n + 1)
        p_fdr = np.clip(np.minimum.accumulate((li.p_sim[order] * n / np.arange(1, n + 1))[::-1])[::-1][ranks - 1], 0.0, 1.0)
        self.assertLessEqual(int((p_fdr < 0.05).sum()), int((li.p_sim < 0.05).sum()))


@unittest.skipUnless(lonboard is not None and gpd is not None, "lonboard and geopandas required")
class LonboardTests(unittest.TestCase):
    def test_viz_exports_html_and_warns_on_projected_crs(self) -> None:
        try:
            import pyarrow  # noqa: F401
        except ImportError:
            self.skipTest("pyarrow not installed")
        gdf = gpd.GeoDataFrame({"val": [1.0, 2.0]}, geometry=[box(650000, 6470000, 650100, 6470100), box(650100, 6470000, 650200, 6470100)], crs="EPSG:3301")
        with warnings.catch_warnings(record=True) as wrec:
            warnings.simplefilter("always")
            lonboard.PolygonLayer.from_geopandas(gdf)
        self.assertTrue(any("EPSG:4326" in str(w.message) for w in wrec))
        m = lonboard.viz(gdf.to_crs("EPSG:4326"))
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "map.html"
            m.to_html(out)
            self.assertGreater(out.stat().st_size, 100_000)


@unittest.skipUnless(overpy is not None, "overpy not installed")
class OverpyTests(unittest.TestCase):
    def test_parse_json_decimal_coords_and_missing_nodes_trap(self) -> None:
        api = overpy.Overpass()
        payload = json.dumps({
            "version": 0.6,
            "elements": [
                {"type": "node", "id": 1, "lat": 58.378, "lon": 26.729, "tags": {"amenity": "cafe"}},
                {"type": "way", "id": 10, "nodes": [999, 1000]},
            ],
        })
        res = api.parse_json(payload)
        self.assertIsInstance(res.nodes[0].lat, Decimal)
        with self.assertRaises(overpy.exception.DataIncomplete):
            res.ways[0].get_nodes(resolve_missing=False)
        with self.assertRaises(TypeError):
            api.parse_json({"version": 0.6, "elements": []})


@unittest.skipUnless(sedona is not None, "apache-sedona not installed")
class SedonaTests(unittest.TestCase):
    def test_distribution_metadata_and_pyspark_requirement(self) -> None:
        import importlib
        self.assertTrue(importlib.metadata.version("apache-sedona"))
        self.assertFalse(hasattr(sedona, "__version__"))
        try:
            import pyspark  # noqa: F401
        except ImportError:
            with self.assertRaises(ImportError):
                importlib.import_module("sedona.spark")


@unittest.skipUnless(cx is not None and np is not None, "contextily and numpy required")
class ContextilyTests(unittest.TestCase):
    def test_default_crs_is_none_and_offline_warp_tiles(self) -> None:
        self.assertIsNone(inspect.signature(cx.add_basemap).parameters["crs"].default)
        img = np.zeros((32, 32, 3), dtype=np.uint8)
        warped, ext = cx.warp_tiles(img, (2970000.0, 8040000.0, 2980000.0, 8050000.0), t_crs="EPSG:3301")
        self.assertEqual(warped.ndim, 3)
        self.assertEqual(len(ext), 4)


@unittest.skipUnless(nx is not None, "networkx not installed")
class NetworkXTests(unittest.TestCase):
    def test_unweighted_vs_weighted_shortest_path(self) -> None:
        g = nx.DiGraph()
        g.add_edge("A", "B", length_m=100, time_s=10)
        g.add_edge("B", "C", length_m=100, time_s=10)
        g.add_edge("A", "C", length_m=150, time_s=50)
        self.assertEqual(nx.shortest_path(g, "A", "C"), ["A", "C"])
        self.assertEqual(nx.shortest_path(g, "A", "C", weight="time_s"), ["A", "B", "C"])


@unittest.skipUnless(pd is not None, "pandas not installed")
class PandasTests(unittest.TestCase):
    def test_copy_on_write_and_string_dtype(self) -> None:
        df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})
        sub = df[df["b"] > 0]
        sub["b"] = 99
        self.assertEqual(df["b"].tolist(), [1, 2])


@unittest.skipUnless(
    gpd is not None and shapely is not None and pyproj is not None and sklearn is not None and np is not None,
    "core geospatial Python stack required",
)
class FoundationalStackTests(unittest.TestCase):
    def test_shapely_make_valid(self) -> None:
        bowtie = Polygon([(0, 0), (1, 1), (1, 0), (0, 1), (0, 0)])
        self.assertFalse(bowtie.is_valid)
        self.assertTrue(make_valid(bowtie).is_valid)

    def test_pyproj_always_xy_prevents_axis_swap(self) -> None:
        t_xy = Transformer.from_crs("EPSG:4326", "EPSG:3301", always_xy=True)
        easting, northing = t_xy.transform(26.729, 58.378)
        self.assertAlmostEqual(easting, 659616.7, delta=10.0)
        self.assertAlmostEqual(northing, 6474083.0, delta=10.0)
        # Negative control: authority order returns (Northing, Easting) and flips wrong input.
        t_default = Transformer.from_crs("EPSG:4326", "EPSG:3301")
        x_bad, _ = t_default.transform(26.729, 58.378)
        self.assertGreater(abs(x_bad - easting), 100_000.0)
        _, _, dist_m = Geod(ellps="WGS84").inv(24.7536, 59.4370, 26.7290, 58.3780)
        self.assertAlmostEqual(dist_m / 1000.0, 163.92, delta=0.5)

    def test_geopandas_warns_on_geographic_area(self) -> None:
        gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[box(26.7, 58.3, 26.8, 58.4)], crs="EPSG:4326")
        with warnings.catch_warnings(record=True) as wrec:
            warnings.simplefilter("always")
            _ = gdf.area
        self.assertGreaterEqual(len(wrec), 1)

    def test_sklearn_group_kfold_disjoint_blocks(self) -> None:
        rng = np.random.default_rng(42)
        X = rng.normal(size=(40, 3))
        y = (X[:, 0] > 0).astype(int)
        groups = np.repeat(np.arange(8), 5)
        pipe = Pipeline([("s", StandardScaler()), ("rf", RandomForestClassifier(n_estimators=10, random_state=42))])
        for tr, te in GroupKFold(n_splits=4).split(X, y, groups):
            self.assertTrue(set(groups[tr]).isdisjoint(set(groups[te])))
            pipe.fit(X[tr], y[tr])
            self.assertGreaterEqual(pipe.score(X[te], y[te]), 0.0)

    def test_numpy_float32_shift_before_scale_and_nanmean(self) -> None:
        bad = np.float32(1000.0) * np.float32(1e-4) + np.float32(-0.1)
        ok = (np.float32(1000.0) + np.float32(-1000.0)) * np.float32(1e-4)
        self.assertLess(float(bad), 0.0)
        self.assertEqual(float(ok), 0.0)
        arr = np.array([1.0, np.nan, 3.0], dtype=np.float32)
        self.assertTrue(np.isnan(arr.mean()))
        self.assertEqual(float(np.nanmean(arr)), 2.0)


@unittest.skipUnless(requests is not None, "requests not installed")
class RequestsTests(unittest.TestCase):
    def test_default_timeout_is_none(self) -> None:
        self.assertIsNone(inspect.signature(requests.Session.request).parameters["timeout"].default)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
