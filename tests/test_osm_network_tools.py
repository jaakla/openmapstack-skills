"""Opt-in offline QA for OSMnx, overturemaps, Pyrosm and Pandana.

Each test class skips cleanly when its optional package is not installed.
No network requests or downloads occur in any test; every oracle includes a
negative control. See registry/reviews/osmnx-overture-pyrosm-pandana.md for
the review these tests back.
"""
from __future__ import annotations

import inspect
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import warnings

try:
    import osmnx as ox
except ImportError:  # pragma: no cover - optional dependency
    ox = None

try:
    import overturemaps
    from overturemaps import core as overture_core
except ImportError:  # pragma: no cover - optional dependency
    overturemaps = None
    overture_core = None

try:
    import pyrosm
    from pyrosm import OSM as PyrosmOSM, get_data as pyrosm_get_data
except ImportError:  # pragma: no cover - optional dependency
    pyrosm = None
    PyrosmOSM = None
    pyrosm_get_data = None

try:
    import networkx as nx
    import numpy as np
    import pandas as pd
    import pandana
except ImportError:  # pragma: no cover - optional dependency
    pandana = None


SYNTHETIC_OSM_XML = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="openmapstack-test">
  <node id="1" lat="58.3780" lon="26.7200"/>
  <node id="2" lat="58.3780" lon="26.7230"/>
  <node id="3" lat="58.3780" lon="26.7260"/>
  <node id="4" lat="58.3800" lon="26.7200"/>
  <node id="5" lat="58.3800" lon="26.7230"/>
  <node id="6" lat="58.3800" lon="26.7260"/>
  <node id="7" lat="58.3820" lon="26.7200"/>
  <node id="8" lat="58.3820" lon="26.7230"/>
  <node id="9" lat="58.3820" lon="26.7260"/>
  <way id="101">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/>
    <tag k="highway" v="residential"/>
    <tag k="maxspeed" v="30"/>
  </way>
  <way id="102">
    <nd ref="4"/><nd ref="5"/><nd ref="6"/>
    <tag k="highway" v="secondary"/>
    <tag k="oneway" v="yes"/>
    <tag k="maxspeed" v="50"/>
  </way>
  <way id="103">
    <nd ref="7"/><nd ref="8"/><nd ref="9"/>
    <tag k="highway" v="residential"/>
  </way>
  <way id="104">
    <nd ref="1"/><nd ref="4"/><nd ref="7"/>
    <tag k="highway" v="tertiary"/>
    <tag k="maxspeed" v="40"/>
  </way>
  <way id="105">
    <nd ref="2"/><nd ref="5"/><nd ref="8"/>
    <tag k="highway" v="residential"/>
  </way>
  <way id="106">
    <nd ref="3"/><nd ref="6"/><nd ref="9"/>
    <tag k="highway" v="secondary"/>
    <tag k="maxspeed" v="50"/>
  </way>
</osm>
"""


@unittest.skipIf(ox is None, "osmnx is not installed")
class OsmnxTests(unittest.TestCase):
    def write_xml(self, root: Path, content: str, name: str = "grid.osm") -> Path:
        path = root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_v2_api_signature_and_removed_v1_symbols(self):
        params = list(inspect.signature(ox.graph_from_bbox).parameters)
        self.assertEqual(params[0], "bbox")
        for removed in ("north", "south", "east", "west"):
            self.assertNotIn(removed, params)
        for legacy in ("geometries_from_bbox", "utils_graph", "speed"):
            self.assertFalse(hasattr(ox, legacy), legacy)

    def test_xml_graph_speeds_travel_times_projection_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = self.write_xml(Path(tmp), SYNTHETIC_OSM_XML)
            raw = ox.graph_from_xml(xml_path, simplify=False)
            simplified = ox.graph_from_xml(xml_path, simplify=True)

        self.assertEqual((raw.number_of_nodes(), raw.number_of_edges()), (9, 22))
        self.assertEqual((simplified.number_of_nodes(), simplified.number_of_edges()), (5, 14))
        # Way 102 is oneway=yes from 4 -> 5 -> 6.
        self.assertTrue(raw.has_edge(4, 5))
        self.assertFalse(raw.has_edge(5, 4))

        timed = ox.add_edge_travel_times(ox.add_edge_speeds(raw.copy()))
        route_len = ox.shortest_path(timed, 1, 9, weight="length")
        route_tt = ox.shortest_path(timed, 1, 9, weight="travel_time")
        self.assertEqual(route_len, [1, 4, 7, 8, 9])
        self.assertEqual(route_tt, [1, 4, 5, 6, 9])

        projected = ox.project_graph(timed)
        self.assertEqual(projected.graph["crs"].to_epsg(), 32635)
        nodes_gdf, edges_gdf = ox.graph_to_gdfs(projected)
        rebuilt = ox.graph_from_gdfs(nodes_gdf, edges_gdf)
        self.assertEqual((rebuilt.number_of_nodes(), rebuilt.number_of_edges()), (9, 22))
        self.assertEqual(rebuilt.graph["crs"].to_epsg(), 32635)

        nn_proj, dist_m = ox.nearest_nodes(
            projected,
            float(nodes_gdf.loc[1].geometry.x) + 10.0,
            float(nodes_gdf.loc[1].geometry.y),
            return_dist=True,
        )
        self.assertEqual(nn_proj, 1)
        self.assertAlmostEqual(dist_m, 10.0, places=3)

    def test_negative_controls_missing_maxspeed_and_non_road_xml_ways(self):
        no_maxspeed = (
            SYNTHETIC_OSM_XML
            .replace('<tag k="maxspeed" v="30"/>', "")
            .replace('<tag k="maxspeed" v="40"/>', "")
            .replace('<tag k="maxspeed" v="50"/>', "")
        )
        with_building = SYNTHETIC_OSM_XML.replace(
            "</osm>",
            """  <node id="20" lat="58.379" lon="26.721"/>
  <node id="21" lat="58.379" lon="26.722"/>
  <node id="22" lat="58.3795" lon="26.722"/>
  <node id="23" lat="58.3795" lon="26.721"/>
  <way id="200">
    <nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="23"/><nd ref="20"/>
    <tag k="building" v="yes"/>
  </way>
</osm>""",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            g_nomax = ox.graph_from_xml(self.write_xml(root, no_maxspeed, "nomax.osm"), simplify=False)
            with self.assertRaises(ValueError):
                ox.add_edge_speeds(g_nomax)
            g_fb = ox.add_edge_speeds(g_nomax.copy(), fallback=30.0)
            self.assertEqual({d["speed_kph"] for _, _, d in g_fb.edges(data=True)}, {30.0})

            bldg_path = self.write_xml(root, with_building, "bldg.osm")
            # graph_from_xml does not filter highway tags; retain_all=True keeps building ways as edges.
            g_all = ox.graph_from_xml(bldg_path, simplify=False, retain_all=True)
            self.assertIn(20, g_all)
            self.assertGreater(g_all.number_of_edges(), 22)

    def test_http_user_agent_names_the_nominatim_and_overpass_requests(self):
        # Registry evidence for the osmnx User-Agent trap. Since #333 no shipped snippet makes a live
        # OSMnx call: walking-access.md reads a pinned file.
        # requests.Session.send is stubbed, so nothing leaves the machine.
        import requests

        class Stop(Exception):
            pass

        def sent_user_agents(user_agent):
            seen = {}

            def send(session, request, **kwargs):
                seen[request.url.split("?")[0]] = request.headers.get("User-Agent")
                raise Stop

            saved = (ox.settings.http_user_agent, ox.settings.use_cache)
            try:
                if user_agent is not None:
                    ox.settings.http_user_agent = user_agent
                ox.settings.use_cache = False
                with mock.patch.object(requests.Session, "send", send):
                    for call in (lambda: ox.geocode("Tartu"),
                                 lambda: ox.features_from_point((58.38, 26.72), {"amenity": "cafe"}, dist=50)):
                        with self.assertRaises(Stop):
                            call()
            finally:
                ox.settings.http_user_agent, ox.settings.use_cache = saved
            return seen

        named = "your-app/1.0 (+https://example.org/your-app)"
        seen = sent_user_agents(named)
        self.assertTrue(any("nominatim" in url for url in seen), seen)
        self.assertTrue(any("overpass" in url for url in seen), seen)
        self.assertEqual(set(seen.values()), {named})
        # Control: without the setting, OSMnx sends its own library name.
        default = sent_user_agents(None)
        self.assertTrue(all(value.startswith("OSMnx Python package") for value in default.values()), default)


@unittest.skipIf(overturemaps is None, "overturemaps is not installed")
class OverturemapsTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        cli = Path(sys.executable).with_name("overturemaps")
        cmd = [str(cli), *args] if cli.exists() else [sys.executable, "-m", "overturemaps.cli", *args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)

    def test_cli_help_and_release_pinning_flags(self):
        ver = self.run_cli("--version")
        self.assertEqual(ver.returncode, 0, ver.stderr)
        self.assertIn("overturemaps", ver.stdout.lower())

        dl_help = self.run_cli("download", "--help")
        self.assertEqual(dl_help.returncode, 0, dl_help.stderr)
        for token in ("--bbox", "--release", "--stac", "--no-stac", "geoparquet", "geojson"):
            self.assertIn(token, dl_help.stdout)

        rel_help = self.run_cli("releases", "--help")
        self.assertEqual(rel_help.returncode, 0, rel_help.stderr)
        for sub in ("latest", "list", "check"):
            self.assertIn(sub, rel_help.stdout)

    def test_python_api_defaults_and_adds_no_crs_of_its_own(self):
        types = set(overturemaps.get_all_overture_types())
        self.assertTrue({"building", "place", "segment"} <= types)
        self.assertEqual(overture_core.STAC_CATALOG_URL, "https://stac.overturemaps.org/catalog.json")

        sig = inspect.signature(overturemaps.geodataframe)
        self.assertIsNone(sig.parameters["release"].default)
        self.assertTrue(sig.parameters["stac"].default)

        # With the reader mocked, this shows only that geodataframe() adds no CRS
        # to a stream whose Arrow metadata has none; GeoPandas does the rest. That
        # a live Overture stream comes back with crs=None was observed in the
        # review (registry/reviews/osmnx-overture-pyrosm-pandana.md), not here.
        import pyarrow as pa
        from shapely.geometry import box

        geom_arr = pa.array([box(26.72, 58.38, 26.73, 58.39).wkb], type=pa.binary())
        field = pa.field("geometry", pa.binary(), metadata={b"ARROW:extension:name": b"geoarrow.wkb"})
        batch = pa.RecordBatch.from_arrays(
            [pa.array(["b1"]), geom_arr],
            schema=pa.schema([pa.field("id", pa.string()), field]),
        )
        reader = pa.RecordBatchReader.from_batches(batch.schema, [batch])
        with mock.patch.object(overture_core, "record_batch_reader", return_value=reader):
            gdf = overturemaps.geodataframe("building", bbox=(26.72, 58.38, 26.73, 58.39))
        self.assertEqual(len(gdf), 1)
        self.assertIsNone(gdf.crs)


@unittest.skipIf(pyrosm is None, "pyrosm is not installed")
class PyrosmTests(unittest.TestCase):
    def test_bundled_pbf_reads_buildings_networks_and_graphs(self):
        osm = PyrosmOSM(pyrosm_get_data("helsinki_pbf"))
        buildings = osm.get_buildings()
        self.assertEqual(len(buildings), 486)
        self.assertEqual(buildings.crs.to_epsg(), 4326)
        # Trap verified in review: bundled Helsinki buildings contain self-intersecting polygons.
        self.assertGreater(int((~buildings.is_valid).sum()), 0)

        nodes, edges = osm.get_network(network_type="driving", nodes=True)
        self.assertEqual((len(nodes), len(edges)), (1437, 1500))
        # Default network_type is walking, not driving.
        default_edges = osm.get_network()
        walking_edges = osm.get_network(network_type="walking")
        self.assertEqual(len(default_edges), len(walking_edges))
        self.assertNotEqual(len(default_edges), len(edges))

        g_simplified = osm.to_graph(nodes, edges, graph_type="networkx", simplify=True)
        g_raw = osm.to_graph(nodes, edges, graph_type="networkx", simplify=False)
        self.assertLess(g_simplified.number_of_nodes(), g_raw.number_of_nodes())

    def test_bbox_clipping_and_empty_query_returns_none(self):
        pbf = pyrosm_get_data("helsinki_pbf")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            clipped = PyrosmOSM(pbf, bounding_box=[24.93, 60.165, 24.95, 60.175]).get_buildings()
        self.assertGreater(len(clipped), 0)
        self.assertLess(len(clipped), 486)

        # Negative control: out-of-bounds bbox returns None with a UserWarning, not an empty GeoDataFrame.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            empty = PyrosmOSM(pbf, bounding_box=[0.0, 0.0, 0.01, 0.01]).get_buildings()
        self.assertIsNone(empty)
        self.assertTrue(any(issubclass(w.category, UserWarning) for w in caught))


@unittest.skipIf(pandana is None, "pandana is not installed")
class PandanaTests(unittest.TestCase):
    def build_grid(self, *, twoway: bool = True):
        n = 5
        coords = [(i * 100.0, j * 100.0) for i in range(n) for j in range(n)]
        node_ids = np.arange(1000, 1000 + len(coords), dtype=np.int64)
        nodes = pd.DataFrame({"x": [c[0] for c in coords], "y": [c[1] for c in coords]}, index=node_ids)
        rows = []
        for i in range(n):
            for j in range(n):
                u = node_ids[i * n + j]
                if i + 1 < n:
                    rows.append((u, node_ids[(i + 1) * n + j], 100.0))
                if j + 1 < n:
                    rows.append((u, node_ids[i * n + (j + 1)], 100.0))
        edges = pd.DataFrame(rows, columns=["u", "v", "dist"])
        net = pandana.Network(nodes["x"], nodes["y"], edges["u"], edges["v"], edges[["dist"]], twoway=twoway)
        return net, nodes, edges

    def test_shortest_path_pois_and_aggregation_match_exact_grid(self):
        net, _, edges = self.build_grid(twoway=True)
        net.precompute(1000.0)

        g = nx.Graph()
        for row in edges.itertuples(index=False):
            g.add_edge(int(row.u), int(row.v), weight=float(row.dist))
        self.assertAlmostEqual(
            net.shortest_path_length(1000, 1024),
            nx.shortest_path_length(g, 1000, 1024, weight="weight"),
            places=3,
        )

        net.set_pois("clinics", 500.0, 2, pd.Series([0.0, 400.0]), pd.Series([0.0, 400.0]))
        nearest = net.nearest_pois(500.0, "clinics", num_pois=2, include_poi_ids=True)
        self.assertEqual(nearest.loc[1000, 1], 0.0)
        self.assertEqual(nearest.loc[1012, 1], 400.0)
        self.assertEqual(nearest.loc[1012, 2], 400.0)

        net.set(pd.Series([1000, 1024]), variable=pd.Series([10.0, 20.0]), name="pop")
        self.assertEqual(net.aggregate(200.0, type="sum", decay="flat", name="pop").loc[1012], 0.0)
        self.assertEqual(net.aggregate(400.0, type="sum", decay="flat", name="pop").loc[1012], 30.0)

    def test_negative_controls_unreachable_sentinel_maxdist_clamp_snapping_and_quantization(self):
        # 1. One-way unreachable returns sentinel 4294967.295 (UINT32_MAX / 1000), not inf/NaN.
        net_1w, _, _ = self.build_grid(twoway=False)
        self.assertEqual(net_1w.shortest_path_length(1000, 1024), 800.0)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            unreachable = net_1w.shortest_path_length(1024, 1000)
        self.assertAlmostEqual(unreachable, 4294967.295, places=3)
        self.assertTrue(any(issubclass(w.category, UserWarning) for w in caught))

        # 2. POI outside maxdist returns maxdist (not NaN), while poi_id is NaN.
        net_1w.precompute(300.0)
        net_1w.set_pois("far", 300.0, 1, pd.Series([0.0]), pd.Series([0.0]))
        far = net_1w.nearest_pois(300.0, "far", num_pois=1, include_poi_ids=True)
        self.assertEqual(far.loc[1024, 1], 300.0)
        self.assertTrue(pd.isna(far.loc[1024, "poi1"]))

        # 3. WGS84 Euclidean KDTree snapping trap at 60N: 0.012 deg E (~667 m) loses to 0.010 deg N (~1113 m).
        wgs_nodes = pd.DataFrame({"x": [26.012, 26.000], "y": [60.000, 60.010]}, index=[1, 2])
        wgs_edges = pd.DataFrame({"u": [1], "v": [2], "dist": [1300.0]})
        net_wgs = pandana.Network(wgs_nodes["x"], wgs_nodes["y"], wgs_edges["u"], wgs_edges["v"], wgs_edges[["dist"]])
        self.assertEqual(int(net_wgs.get_node_ids(pd.Series([26.000]), pd.Series([60.000])).iloc[0]), 2)

        # 4. Fixed-point weight quantization: weights below 0.001 round up to 0.001.
        q_nodes = pd.DataFrame({"x": [0.0, 1.0, 2.0], "y": [0.0, 0.0, 0.0]}, index=[1, 2, 3])
        q_edges = pd.DataFrame({"u": [1, 2], "v": [2, 3], "dist": [0.0004, 0.0004]})
        net_q = pandana.Network(q_nodes["x"], q_nodes["y"], q_edges["u"], q_edges["v"], q_edges[["dist"]])
        self.assertAlmostEqual(net_q.shortest_path_length(1, 3), 0.002, places=6)


if __name__ == "__main__":
    unittest.main()
