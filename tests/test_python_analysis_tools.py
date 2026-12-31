"""Offline checks behind the registry reviews of the Python analysis libraries.

Covers libpysal, esda, lonboard, overpy, contextily, networkx, pandas, geopandas,
shapely, pyproj, scikit-learn, numpy and requests: each test reproduces a trap
that the entry in registry/tools/ states. No test touches the network.

Install evals/requirements-python-analysis.txt (Python 3.12) to run them;
`python-analysis-tools.yml` does so in CI and imports every package first, so a
missing package fails there instead of turning into a skip. Without the
packages each class skips.

WhiteboxTools is checked by tests/test_whitebox_hydrology_recipe.py, which runs
the shipped watershed recipe with a pinned, checksummed program.
"""
from __future__ import annotations

import contextlib
import inspect
import json
import os
from decimal import Decimal
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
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
    from sklearn.model_selection import GroupKFold, KFold, cross_val_score
except ImportError:  # pragma: no cover - optional dependency
    sklearn = None

try:
    import requests
except ImportError:  # pragma: no cover - optional dependency
    requests = None


def grid_with_island():
    """A 5 x 5 grid of 100 m squares with a west-east gradient, plus one square far away."""
    polys = [box(c * 100, r * 100, (c + 1) * 100, (r + 1) * 100) for r in range(5) for c in range(5)]
    vals = [float(r + c) for r in range(5) for c in range(5)]
    return gpd.GeoDataFrame({"val": vals + [50.0]}, geometry=polys + [box(2000, 2000, 2100, 2100)], crs="EPSG:3301")


def benjamini_hochberg(p):
    """Benjamini-Hochberg adjusted p-values, in the input order."""
    n = len(p)
    order = np.argsort(p)
    adjusted = np.minimum.accumulate((p[order] * n / np.arange(1, n + 1))[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.clip(adjusted, 0.0, 1.0)
    return out


@unittest.skipUnless(libpysal is not None and esda is not None and gpd is not None, "libpysal, esda, geopandas required")
class SpatialStatsTests(unittest.TestCase):
    def test_contiguity_weights_keep_an_island_that_knn_does_not(self) -> None:
        gdf = grid_with_island()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            w_q = Queen.from_dataframe(gdf, use_index=True)
        self.assertEqual(w_q.islands, [25])
        self.assertEqual(KNN.from_dataframe(gdf, k=4).islands, [])

    def test_moran_row_standardises_the_weights_it_is_given(self) -> None:
        # Moran and Moran_Local default to transformation="r" and set it on the weights
        # object passed in, so the caller's weights are row-standardised afterwards.
        grid = grid_with_island().iloc[:25].copy()
        for statistic in (Moran, Moran_Local):
            with self.subTest(statistic=statistic.__name__):
                self.assertEqual(inspect.signature(statistic).parameters["transformation"].default, "r")
                w = Queen.from_dataframe(grid, use_index=True)
                self.assertEqual(w.transform, "O")
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    statistic(grid["val"], w, permutations=0)
                self.assertEqual(w.transform, "R")

    def test_local_moran_p_values_are_unadjusted(self) -> None:
        grid = grid_with_island().iloc[:25].copy()
        w_g = Queen.from_dataframe(grid, use_index=True)
        w_g.transform = "r"
        np.random.seed(42)
        self.assertGreater(Moran(grid["val"], w_g, permutations=199).I, 0.5)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            local = Moran_Local(grid["val"], w_g, permutations=999, seed=42)
        raw = local.p_sim < 0.05
        corrected = benjamini_hochberg(local.p_sim) < 0.05
        # If p_sim were already adjusted, the correction would change nothing.
        self.assertLess(int(corrected.sum()), int(raw.sum()))
        self.assertFalse((corrected & ~raw).any())


@unittest.skipUnless(lonboard is not None and gpd is not None, "lonboard and geopandas required")
class LonboardTests(unittest.TestCase):
    def test_projected_data_warns_and_the_html_loads_remote_scripts(self) -> None:
        gdf = gpd.GeoDataFrame({"val": [1.0, 2.0]}, geometry=[box(650000, 6470000, 650100, 6470100), box(650100, 6470000, 650200, 6470100)], crs="EPSG:3301")
        with warnings.catch_warnings(record=True) as wrec:
            warnings.simplefilter("always")
            lonboard.PolygonLayer.from_geopandas(gdf)
        self.assertTrue(any("EPSG:4326" in str(w.message) for w in wrec))
        m = lonboard.viz(gdf.to_crs("EPSG:4326"))
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "map.html"
            m.to_html(out)
            html = out.read_text(encoding="utf-8")
        # The file is large, yet not self-contained: it does not render offline.
        self.assertGreater(len(html), 1_000_000)
        script_hosts = set(re.findall(r'<script[^>]*\ssrc="https://([^/"]+)', html))
        self.assertGreaterEqual(len(script_hosts), 2, f"to_html() loads scripts from {sorted(script_hosts)}")
        # assertTrue, not assertIn: a failure must not print the 4.6 MB page.
        self.assertTrue("basemaps.cartocdn.com" in html, "to_html() names no hosted CARTO basemap")


REPO_ROOT = Path(__file__).resolve().parents[1]


class _Stop(Exception):
    """Raised by a stand-in for the network, so nothing is ever sent."""


@contextlib.contextmanager
def _chdir(path):
    before = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)


@unittest.skipUnless(overpy is not None and requests is not None, "overpy and requests required")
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

    def test_retries_are_opt_in(self) -> None:
        self.assertIn("max_retry_count", inspect.signature(overpy.Overpass).parameters)
        self.assertEqual(overpy.Overpass().max_retry_count, 0)
        self.assertEqual(overpy.Overpass(max_retry_count=3).max_retry_count, 3)

    def test_query_has_no_user_agent_option_of_its_own(self) -> None:
        # query() hands urlopen a bare URL string, so urllib's default User-Agent goes out,
        # and the constructor has no header option. A request is caught, never sent.
        self.assertFalse({"headers", "user_agent"} & set(inspect.signature(overpy.Overpass).parameters))
        sent = []

        def fake_urlopen(url, data=None, *args, **kwargs):
            sent.append(url)
            raise _Stop

        with mock.patch.object(overpy, "urlopen", fake_urlopen), self.assertRaises(_Stop):
            overpy.Overpass().query("node(1);out;")
        self.assertEqual(len(sent), 1)
        self.assertIsInstance(sent[0], str)

    def test_only_a_process_wide_urllib_opener_changes_its_user_agent(self) -> None:
        # The shipped text says overpy has no option of its own, not that nothing can change
        # it: an installed urllib opener's headers reach query(). Handlers stop before sending.
        import urllib.request

        seen = {}

        class Capture(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
            def http_open(self, req):
                seen.update(req.header_items())
                raise _Stop

            https_open = http_open

        opener = urllib.request.build_opener(Capture)
        opener.addheaders = [("User-Agent", "your-app/1.0 (+https://example.org/your-app)")]
        saved = urllib.request._opener
        urllib.request.install_opener(opener)
        try:
            with self.assertRaises(_Stop):
                overpy.Overpass().query("node(1);out;")
        finally:
            urllib.request.install_opener(saved)
        self.assertEqual(seen.get("User-agent"), "your-app/1.0 (+https://example.org/your-app)")

    def test_resolve_missing_is_off_by_default_and_only_true_asks_the_server(self) -> None:
        self.assertIs(inspect.signature(overpy.Way.get_nodes).parameters["resolve_missing"].default, False)
        payload = json.dumps({"version": 0.6, "elements": [{"type": "way", "id": 10, "nodes": [999]}]})
        sent = []

        def fake_urlopen(url, data=None, *args, **kwargs):
            sent.append(data)
            raise _Stop

        with mock.patch.object(overpy, "urlopen", fake_urlopen):
            way = overpy.Overpass().parse_json(payload).ways[0]
            with self.assertRaises(overpy.exception.DataIncomplete):
                way.get_nodes()
            self.assertEqual(sent, [])
            with self.assertRaises(_Stop):
                way.get_nodes(resolve_missing=True)
        self.assertEqual(len(sent), 1)

    def test_the_shipped_overpass_block_never_caches_a_failed_answer(self) -> None:
        # data-sources.md "Overpass via Python", run with requests.post replaced. Overpass can
        # report a query timeout as HTTP 200 with a remark: nothing may be saved then.
        text = (REPO_ROOT / "skills/open-map-stack/references/data-sources.md").read_text(encoding="utf-8")
        block = re.search(r"### Overpass via Python\n\n```python\n(.*?)```", text, re.S).group(1)
        remark = {"version": 0.6, "elements": [], "remark": "runtime error: Query timed out in \"query\" at line 3 after 61 seconds."}
        good = {"version": 0.6, "elements": [{"type": "node", "id": 1, "lat": 58.38, "lon": 26.72, "tags": {"amenity": "cafe"}}]}
        sent = []

        def run(body: dict) -> dict:
            def fake_post(url, **kwargs):
                sent.append(kwargs.get("headers"))
                return mock.Mock(content=json.dumps(body).encode(), raise_for_status=lambda: None)

            namespace: dict = {}
            with mock.patch("requests.post", fake_post):
                exec(compile(block, "data-sources.md", "exec"), namespace)
            return namespace

        with tempfile.TemporaryDirectory() as tmp, _chdir(tmp):
            with self.assertRaises(overpy.exception.OverpassRuntimeError):
                run(remark)
            self.assertFalse(Path("overpass-cafes.json").exists(), "a failed answer was cached")
            first = run(good)
            self.assertTrue(Path("overpass-cafes.json").exists())
            self.assertEqual(len(first["result"].nodes), 1)
            again = run(remark)  # a rerun reads the saved file and asks nothing
            self.assertEqual(again["sha256"], first["sha256"])
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(h and h.get("User-Agent") for h in sent), sent)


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
    def test_path_functions_ignore_a_cost_not_named_weight(self) -> None:
        # Costs stored under another name, as OSMnx stores `length`: the direct edge is
        # one hop of 500, the route through B two hops of 100.
        g = nx.DiGraph()
        g.add_edge("A", "B", length=100)
        g.add_edge("B", "C", length=100)
        g.add_edge("A", "C", length=500)
        self.assertEqual(nx.shortest_path(g, "A", "C"), ["A", "C"])
        # dijkstra_path and astar_path default to weight="weight"; an edge without that
        # attribute costs 1, so they also return the fewest hops, without a warning.
        self.assertEqual(inspect.signature(nx.dijkstra_path).parameters["weight"].default, "weight")
        self.assertEqual(nx.dijkstra_path(g, "A", "C"), ["A", "C"])
        self.assertEqual(nx.astar_path(g, "A", "C"), ["A", "C"])
        self.assertEqual(nx.shortest_path(g, "A", "C", weight="length"), ["A", "B", "C"])
        self.assertEqual(nx.dijkstra_path(g, "A", "C", weight="length"), ["A", "B", "C"])


@unittest.skipUnless(pd is not None, "pandas not installed")
class PandasTests(unittest.TestCase):
    """Behaviour of pandas 3: each assertion fails on pandas 2.3."""

    def test_strings_are_not_object_dtype(self) -> None:
        df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})
        self.assertFalse(df["a"].dtype == object)

    def test_a_column_taken_from_a_frame_never_writes_back(self) -> None:
        df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})
        column = df["b"]
        column.iloc[0] = 42
        self.assertEqual(df["b"].tolist(), [1, 2])

    def test_chained_assignment_warns_and_leaves_the_frame_unchanged(self) -> None:
        df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})
        with warnings.catch_warnings(record=True) as wrec:
            warnings.simplefilter("always")
            df[df["b"] > 0]["b"] = 99
        self.assertEqual(df["b"].tolist(), [1, 2])
        self.assertTrue(any(issubclass(w.category, pd.errors.ChainedAssignmentError) for w in wrec))
        df.loc[df["b"] > 0, "b"] = 99
        self.assertEqual(df["b"].tolist(), [99, 99])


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

    def test_geopandas_sjoin_across_crss_warns_and_finds_nothing(self) -> None:
        points = gpd.GeoDataFrame({"id": [1]}, geometry=[Point(26.729, 58.378)], crs="EPSG:4326")
        polygons = gpd.GeoDataFrame({"name": ["Tartu"]}, geometry=[box(655000, 6470000, 665000, 6480000)], crs="EPSG:3301")
        with warnings.catch_warnings(record=True) as wrec:
            warnings.simplefilter("always")
            joined = gpd.sjoin(points, polygons, predicate="within")
        self.assertTrue(any("CRS mismatch" in str(w.message) for w in wrec))
        self.assertEqual(len(joined), 0)
        self.assertEqual(len(gpd.sjoin(points.to_crs(polygons.crs), polygons, predicate="within")), 1)

    def test_sklearn_random_folds_leak_what_grouped_folds_do_not(self) -> None:
        # Twenty spatial blocks, ten samples each, close together; the label belongs to
        # the block. A random split puts neighbours of every test sample in training.
        rng = np.random.default_rng(42)
        centres = rng.uniform(0, 1000, size=(20, 2))
        labels = rng.integers(0, 2, size=20)
        groups = np.repeat(np.arange(20), 10)
        X = centres[groups] + rng.normal(0, 5, size=(len(groups), 2))
        y = labels[groups]
        for train, test in GroupKFold(n_splits=5).split(X, y, groups):
            self.assertTrue(set(groups[train]).isdisjoint(set(groups[test])))
        model = RandomForestClassifier(n_estimators=50, random_state=0)
        random_split = cross_val_score(model, X, y, cv=KFold(n_splits=5, shuffle=True, random_state=0)).mean()
        grouped = cross_val_score(model, X, y, cv=GroupKFold(n_splits=5), groups=groups).mean()
        self.assertGreater(random_split, 0.9)
        self.assertGreater(random_split - grouped, 0.25)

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

    def test_an_error_status_raises_only_when_asked(self) -> None:
        response = requests.Response()
        response.status_code, response.url, response.reason = 503, "https://example.org/api", "Service Unavailable"
        self.assertFalse(response.ok)  # reading the response raised nothing
        with self.assertRaises(requests.HTTPError):
            response.raise_for_status()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
