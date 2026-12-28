"""Pedestrian-network evidence and parcel screening in the Tartu example."""

import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack.checks.spatial import connect_spatial


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/tartu-development"


def load_module(name):
    specification = importlib.util.spec_from_file_location(name, EXAMPLE / f"{name}.py")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


class RoutingEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.routing = load_module("routing")
        cls.project = yaml.safe_load((EXAMPLE / "project.yaml").read_text())

    def test_request_models_walking_to_facilities_at_declared_thresholds(self):
        feature = {"properties": {"source_id": "school:test"},
                   "geometry": {"type": "Point", "coordinates": [26.72, 58.37]}}
        settings = self.project["processing"]["routing"]
        request = self.routing.isochrone_request(feature, settings)
        self.assertEqual(request["costing"], "pedestrian")
        self.assertTrue(request["reverse"])
        self.assertTrue(request["polygons"])
        self.assertEqual([contour["time"] for contour in request["contours"]], [15, 20, 25, 30, 40])
        self.assertEqual(request["costing_options"]["pedestrian"]["walking_speed"], 4.8)
        self.assertEqual(request["locations"][0]["radius"], 0)
        self.assertEqual(request["locations"][0]["search_cutoff"], 200)
        self.assertEqual(request["denoise"], 0)

    def test_facilities_near_the_network_boundary_are_rejected(self):
        feature = {"properties": {"source_id": "school:edge"},
                   "geometry": {"type": "Point", "coordinates": [26.3001, 58.3]}}
        with self.assertRaisesRegex(RuntimeError, "boundary"):
            self.routing.isochrone_request(feature, self.project["processing"]["routing"])

    def test_missing_duplicate_and_non_time_contours_are_rejected(self):
        response = {"features": [{"properties": {"contour": minute, "metric": "time"},
                                  "geometry": {"type": "Polygon"}} for minute in [15, 20, 25, 30, 40]]}
        self.assertEqual(len(self.routing.validate_response(response, [15, 20, 25, 30, 40], "school:test")), 5)
        for broken in [response["features"][:-1], response["features"] + response["features"][:1]]:
            with self.assertRaisesRegex(RuntimeError, "Incomplete"):
                self.routing.validate_response({"features": broken}, [15, 20, 25, 30, 40], "school:test")
        response["features"][0]["properties"]["metric"] = "distance"
        with self.assertRaisesRegex(RuntimeError, "Non-time"):
            self.routing.validate_response(response, [15, 20, 25, 30, 40], "school:test")

    def test_engine_warnings_are_not_silently_accepted(self):
        with self.assertRaisesRegex(RuntimeError, "warnings"):
            self.routing.validate_response({"warnings": [{"code": 1}]}, [25], "school:test")

    @unittest.skipUnless(importlib.util.find_spec("pyproj"), "pyproj unavailable")
    def test_facility_with_no_network_snap_fails_instead_of_becoming_a_buffer(self):
        facility = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [26.72, 58.37]},
                    "properties": {"source_id": "school:test", "name": "Test school", "active_source": True}}
        from unittest.mock import Mock

        actor = Mock()
        actor.isochrone.return_value = {"features": []}
        with patch.object(self.routing, "prepare_graph", return_value=(actor, {})):
            with self.assertRaisesRegex(RuntimeError, "network snap"):
                self.routing.facility_isochrones(Path("."), {}, self.project["processing"]["routing"],
                                                 {"features": [facility]})

    def test_cached_network_must_match_the_pinned_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            network = root / "network.osm.pbf"
            network.write_bytes(b"network snapshot")
            source = {"pin": {"path": network.name, "sha256": self.routing.digest(network)},
                      "source_url": "https://example.invalid/snapshot.osm.pbf", "portal_page": "https://example.invalid",
                      "version": {"identifier": "test snapshot", "published_at": "2026-09-01"}}
            with patch("urllib.request.urlopen", side_effect=AssertionError("cached input must not use the network")):
                self.assertEqual(self.routing.fetch_network(root, source)["sha256"], source["pin"]["sha256"])
                network.write_bytes(b"different snapshot")
                with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                    self.routing.fetch_network(root, source)

    def _download_source(self, root, content=b"network snapshot"):
        expected = "sha256:" + hashlib.sha256(content).hexdigest()
        return {"pin": {"path": "network.osm.pbf", "sha256": expected},
                "source_url": "https://download.example.invalid/snapshot.osm.pbf", "portal_page": "https://example.invalid",
                "version": {"identifier": "test snapshot", "published_at": "2026-09-01"}}

    def test_a_connection_error_is_retried_then_the_download_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self._download_source(root)
            unreachable = urllib.error.URLError(OSError(101, "Network is unreachable"))
            answers = [unreachable, TimeoutError("timed out"), io.BytesIO(b"network snapshot")]

            def urlopen(url, timeout):
                answer = answers.pop(0)
                if isinstance(answer, BaseException):
                    raise answer
                return answer

            with patch("urllib.request.urlopen", side_effect=urlopen) as opened, \
                    patch.object(self.routing.time, "sleep") as slept, \
                    patch.object(self.routing, "_log_addresses") as diagnosed, \
                    self.assertLogs("tartu-routing", level="WARNING") as logged:
                record = self.routing.fetch_network(root, source)
            self.assertEqual(record["sha256"], source["pin"]["sha256"])
            self.assertEqual(opened.call_count, 3)
            self.assertEqual([call.args[0] for call in slept.call_args_list], [10, 20])
            self.assertEqual(diagnosed.call_count, 2)
            self.assertIn("Network is unreachable", "\n".join(logged.output))
            self.assertFalse(list(root.glob("*.download")))

    def test_an_http_error_fails_at_once_without_a_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self._download_source(root)
            gone = urllib.error.HTTPError(source["source_url"], 404, "Not Found", None, None)
            with patch("urllib.request.urlopen", side_effect=gone) as opened, \
                    patch.object(self.routing.time, "sleep") as slept:
                with self.assertRaises(urllib.error.HTTPError):
                    self.routing.fetch_network(root, source)
            self.assertEqual((opened.call_count, slept.call_count), (1, 0))
            self.assertFalse((root / "network.osm.pbf").exists())
            self.assertFalse(list(root.glob("*.download")))

    def test_a_connection_that_keeps_failing_gives_up_after_the_last_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self._download_source(root)
            with patch("urllib.request.urlopen", side_effect=ConnectionResetError("reset")) as opened, \
                    patch.object(self.routing.time, "sleep"), patch.object(self.routing, "_log_addresses"), \
                    self.assertLogs("tartu-routing", level="WARNING"):
                with self.assertRaises(ConnectionResetError):
                    self.routing.fetch_network(root, source)
            self.assertEqual(opened.call_count, self.routing.DOWNLOAD_ATTEMPTS)

    def _serve(self, answers):
        """A real local HTTP server: each request takes the next (body, announced length) pair.

        A body shorter than its announced length is sent and the connection closed, as a
        cut download looks to the client: a clean, short read with no error.
        """
        import http.server
        import threading

        served = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body, announced = answers[min(len(served), len(answers) - 1)]
                served.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", str(announced))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/snapshot.osm.pbf", served

    def test_a_cut_download_from_a_real_server_is_retried_then_succeeds(self):
        content = bytes(range(256)) * 12_000  # 3,072,000 bytes
        url, served = self._serve([(content[:1_000_000], len(content))] * 2 + [(content, len(content))])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = {**self._download_source(root, content), "source_url": url}
            with patch.object(self.routing.time, "sleep") as slept, patch.object(self.routing, "_log_addresses"), \
                    self.assertLogs("tartu-routing", level="WARNING") as logged:
                record = self.routing.fetch_network(root, source)
            self.assertEqual(record["sha256"], source["pin"]["sha256"])
            self.assertEqual(len(served), 3)
            self.assertEqual(slept.call_count, 2)
            self.assertIn("closed after 1000000 of 3072000 bytes", "\n".join(logged.output))
            self.assertFalse(list(root.glob("*.download")))

    def test_a_complete_file_with_the_wrong_hash_from_a_real_server_fails_at_once(self):
        content, changed = b"network snapshot" * 1000, b"another snapshot" * 1000
        url, served = self._serve([(changed, len(changed))])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = {**self._download_source(root, content), "source_url": url}
            with patch.object(self.routing.time, "sleep") as slept:
                with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                    self.routing.fetch_network(root, source)
            self.assertEqual((len(served), slept.call_count), (1, 0))
            self.assertFalse((root / "network.osm.pbf").exists())
            self.assertFalse(list(root.glob("*.download")))

    def test_the_address_report_names_each_address_and_its_result(self):
        import socket

        class Probe:
            def __init__(self, family, kind, protocol):
                self.family = family
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def settimeout(self, seconds):
                pass
            def connect(self, address):
                if self.family == socket.AF_INET6:
                    raise OSError(101, "Network is unreachable")

        addresses = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2a01:4f8::1", 443, 0, 0)),
                     (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))]
        with patch.object(self.routing.socket, "getaddrinfo", return_value=addresses), \
                patch.object(self.routing.socket, "socket", Probe), \
                self.assertLogs("tartu-routing", level="WARNING") as logged:
            self.routing._log_addresses("https://download.example.invalid/x.pbf")
        text = "\n".join(logged.output)
        self.assertIn("AF_INET6 2a01:4f8::1: [Errno 101] Network is unreachable", text)
        self.assertIn("AF_INET 192.0.2.1: connects", text)

    def test_extract_is_reused_until_the_snapshot_bounds_or_bytes_change(self):
        calls = []

        def fake_extract(source, target, bounds):
            calls.append(list(bounds))
            target.write_bytes(b"extract %d" % len(calls))
            return "test"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = {"pin": {"path": "network.osm.pbf", "sha256": "sha256:" + "a" * 64}}
            with patch.object(self.routing, "extract_network", fake_extract):
                first = self.routing.cached_extract(root, source, [26.3, 58.2, 27, 58.55])
                self.assertEqual(self.routing.cached_extract(root, source, [26.3, 58.2, 27.0, 58.55]), first)
                self.assertEqual(len(calls), 1)
                # Routing settings and unrelated code are not part of the key; these are.
                other_bounds = self.routing.cached_extract(root, source, [26.3, 58.2, 27, 58.6])
                other_source = self.routing.cached_extract(
                    root, {"pin": {**source["pin"], "sha256": "sha256:" + "b" * 64}}, [26.3, 58.2, 27, 58.55])
                self.assertEqual(len({first, other_bounds, other_source}), 3)
                self.assertEqual(len(calls), 3)
                first.write_bytes(b"tampered")
                self.assertEqual(self.routing.cached_extract(root, source, [26.3, 58.2, 27, 58.55]), first)
                self.assertEqual(len(calls), 4)
                self.assertEqual(first.read_bytes(), b"extract 4")
                self.assertEqual(list(first.parent.glob("*.partial.osm.pbf")), [])

    def test_failed_extract_leaves_nothing_to_reuse(self):
        def failing_extract(source, target, bounds):
            target.write_bytes(b"half written")
            raise RuntimeError("interrupted")

        with tempfile.TemporaryDirectory() as directory:
            source = {"pin": {"path": "network.osm.pbf", "sha256": "sha256:" + "a" * 64}}
            with patch.object(self.routing, "extract_network", failing_extract):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    self.routing.cached_extract(Path(directory), source, [26.3, 58.2, 27, 58.55])
            self.assertEqual(list((Path(directory) / "data/cache/extracts").iterdir()), [])

    EXTRACT_XML = '''<osm version="0.6">
      <node id="10000000001" lat="58.37" lon="26.7"><tag k="barrier" v="gate"/></node>
      <node id="10000000002" lat="58.37" lon="26.0"/>
      <node id="10000000003" lat="58.37" lon="25.9"/>
      <node id="10000000004" lat="58.37" lon="25.8"/>
      <way id="11"><nd ref="10000000001"/><nd ref="10000000002"/><tag k="highway" v="footway"/></way>
      <way id="12"><nd ref="10000000002"/><nd ref="10000000003"/><tag k="highway" v="footway"/></way>
      <way id="13"><nd ref="10000000003"/><nd ref="10000000004"/><tag k="highway" v="footway"/></way>
      <relation id="21"><member type="way" ref="11" role="from"/>
        <member type="node" ref="10000000002" role="via"/>
        <member type="way" ref="12" role="to"/>
        <tag k="type" v="restriction"/><tag k="restriction:foot" v="no_right_turn"/>
      </relation>
      <relation id="22"><member type="way" ref="11" role=""/><member type="way" ref="13" role=""/>
        <tag k="type" v="route"/><tag k="route" v="hiking"/>
      </relation></osm>'''

    def extracted_entities(self, program):
        import osmium

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.osm"
            target = Path(directory) / "extract.osm.pbf"
            source.write_text(self.EXTRACT_XML)
            with patch.object(self.routing.shutil, "which", return_value=program):
                method = self.routing.extract_network(source, target, [26.3, 58.2, 27, 58.55])
            self.assertEqual([path.name for path in Path(directory).iterdir() if path not in (source, target)], [])
            return method, [(entity.type_str(), entity.id, dict(entity.tags),
                             [node.ref for node in entity.nodes] if entity.is_way() else None)
                            for entity in osmium.FileProcessor(str(target))]

    def assert_reference_complete_extract(self, entities):
        # Way 12 lies outside the bounds and is kept only as a restriction member;
        # way 13 and the route relation are not needed for routing.
        self.assertEqual([(kind, identifier) for kind, identifier, _tags, _nodes in entities], [
            ("n", 10000000001), ("n", 10000000002), ("n", 10000000003), ("w", 11), ("w", 12), ("r", 21)])
        self.assertIn(("n", 10000000001, {"barrier": "gate"}, None), entities)
        self.assertIn(("w", 12, {"highway": "footway"}, [10000000002, 10000000003]), entities)
        self.assertIn(("r", 21, {"type": "restriction", "restriction:foot": "no_right_turn"}, None), entities)

    @unittest.skipUnless(importlib.util.find_spec("osmium"), "optional routing extractor unavailable")
    def test_extraction_preserves_boundary_references_restrictions_and_barriers(self):
        method, entities = self.extracted_entities(None)
        self.assertEqual(method, "pyosmium")
        self.assert_reference_complete_extract(entities)

    @unittest.skipUnless(importlib.util.find_spec("osmium"), "optional routing extractor unavailable")
    def test_failing_osmium_tool_falls_back_to_the_same_extract(self):
        with self.assertLogs("tartu-routing", "WARNING") as logs:
            method, entities = self.extracted_entities(shutil.which("false") or "/nonexistent/osmium")
        self.assertEqual(method, "pyosmium")
        self.assertIn("slower pyosmium handlers", logs.output[0])
        self.assert_reference_complete_extract(entities)

    @unittest.skipUnless(importlib.util.find_spec("osmium") and shutil.which("osmium"),
                         "osmium-tool or pyosmium unavailable")
    def test_osmium_tool_and_handlers_extract_the_same_objects(self):
        method, entities = self.extracted_entities(shutil.which("osmium"))
        self.assertEqual(method, "osmium-tool")
        self.assert_reference_complete_extract(entities)
        self.assertEqual(entities, self.extracted_entities(None)[1])


class ParcelNetworkScreeningTests(unittest.TestCase):
    def setUp(self):
        if importlib.util.find_spec("pyproj") is None:
            self.skipTest("pyproj unavailable")
        self.connection = connect_spatial()
        if self.connection is None:
            self.skipTest("DuckDB Spatial unavailable")
        self.addCleanup(self.connection.close)
        self.pipeline = load_module("pipeline")
        self.routing = load_module("routing")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.pipeline.DERIVED = root
        self.pipeline.VALIDATION = root

    @staticmethod
    def rectangle(west, east):
        return {"type": "Polygon", "coordinates": [[[west, 58.37], [east, 58.37],
                [east, 58.372], [west, 58.372], [west, 58.37]]]}

    def test_geopackage_header_preserves_wkb_and_rejects_wrong_crs(self):
        payload = struct.pack('<BIdd', 1, 1, 659000, 6473000)
        for byte_order in ['little', 'big']:
            for envelope, length in enumerate([0, 32, 48, 48, 64]):
                flags = (envelope << 1) | (byte_order == 'little')
                header = b'GP\x00' + bytes([flags]) + (3301).to_bytes(4, byte_order)
                self.assertEqual(self.pipeline.cadastre_wkb(header + bytes(length) + payload), payload)
        for broken in [None, b'GP', b'GP\x00\x01' + (4326).to_bytes(4, 'little') + payload,
                       b'GP\x00\x21' + (3301).to_bytes(4, 'little') + payload,
                       b'GP\x00\x09' + (3301).to_bytes(4, 'little')]:
            with self.assertRaises(ValueError):
                self.pipeline.cadastre_wkb(broken)

    def test_cadastre_sqlite_reader_retains_rows_attributes_and_coordinates(self):
        path = Path(self.temporary.name) / 'source.gpkg'
        source = sqlite3.connect(path)
        self.addCleanup(source.close)
        source.execute('CREATE TABLE gpkg_geometry_columns (table_name, column_name, srs_id)')
        source.execute("INSERT INTO gpkg_geometry_columns VALUES ('Tartu maakond', 'geom', 3301)")
        source.execute('CREATE TABLE "Tartu maakond" (fid, tunnus, l_aadress, ov_nimi, ay_nimi, siht1, pindala, geom)')
        geometry = b'GP\x00\x01' + (3301).to_bytes(4, 'little') + struct.pack('<BIdd', 1, 1, 659000, 6473000)
        source.execute('INSERT INTO "Tartu maakond" VALUES (1, "test", "Address", "Tartu linn", "Tartu", "ARIMAA", 25000, ?)', [geometry])
        source.commit()
        for repetition in range(2):
            self.pipeline.load_cadastre(self.connection, path)
            self.assertEqual(self.connection.execute("SELECT typeof(geometry) FROM parcels_raw").fetchone()[0], "GEOMETRY('EPSG:3301')")
            self.assertEqual(self.connection.execute('SELECT cadastral_id, area_m2, ST_X(geometry), ST_Y(geometry) FROM parcels_raw').fetchall(),
                             [('test', 25000, 659000, 6473000)])

    def test_network_overlap_and_outage_determine_tiers_not_nearby_euclidean_points(self):
        contours = {"type": "FeatureCollection", "features": []}
        for amenity, active, east in [("school", True, 26.724), ("kindergarten", False, 26.722)]:
            for minute in [15, 20, 25, 30, 40]:
                contours["features"].append({"type": "Feature", "geometry": self.rectangle(26.72, east),
                    "properties": {"source_id": amenity, "amenity": amenity, "minutes": minute, "active": active}})
        for minute in [15, 20, 25, 30, 40]:
            contours["features"].append({"type": "Feature", "geometry": self.rectangle(26.72, 26.721),
                "properties": {"source_id": "other_kg", "amenity": "kindergarten", "minutes": minute, "active": True}})
        self.connection.execute("CREATE TABLE candidate_parcels (cadastral_id VARCHAR, suitability_tier VARCHAR, geometry GEOMETRY)")
        for identifier, west, east in [("both", 26.7202, 26.7208), ("outage", 26.7212, 26.7218),
                                      ("outside", 26.725, 26.726)]:
            self.connection.execute("INSERT INTO candidate_parcels VALUES (?, '', ST_Transform(ST_GeomFromGeoJSON(?), 'OGC:CRS84', 'EPSG:3301', always_xy := true))",
                                    [identifier, json.dumps(self.rectangle(west, east))])
        with patch.dict(sys.modules, routing=self.routing), patch.object(self.routing, "facility_isochrones", return_value=(contours, {})):
            self.pipeline.calculate_network_access(self.connection, {})
        rows = {row[0]: row[1:] for row in self.connection.execute(
            "SELECT cadastral_id, suitability_tier, isochrone_kg_effective_min, isochrone_kg_baseline_min FROM candidate_parcels"
        ).fetchall()}
        self.assertEqual(rows["both"], (self.pipeline.SUITABILITY_TIERS["candidates_tier1"], 15, 15))
        self.assertEqual(rows["outage"], (self.pipeline.SUITABILITY_TIERS["candidates_tier2"], None, 15))
        self.assertEqual(rows["outside"], (self.pipeline.SUITABILITY_TIERS["candidates_highway"], None, None))
        import pyproj

        easting, northing = pyproj.Transformer.from_crs(4326, 3301, always_xy=True).transform(26.7205, 58.371)
        self.assertTrue(self.connection.execute(
            "SELECT ST_Contains(geometry, ST_Point(?, ?)) FROM facility_isochrones WHERE source_id='school' LIMIT 1",
            [easting, northing],
        ).fetchone()[0])
        nearby = self.connection.execute("SELECT ST_Distance(geometry, ST_Transform(ST_Point(26.72,58.371), 'OGC:CRS84', 'EPSG:3301', always_xy := true)) FROM candidate_parcels WHERE cadastral_id='outside'").fetchone()[0]
        self.assertLess(nearby, 2000)

    def test_large_topology_repairs_are_rejected(self):
        contour = {"type": "FeatureCollection", "features": [{"type": "Feature",
            "properties": {"source_id": "school", "amenity": "school", "minutes": 25, "active": True},
            "geometry": {"type": "Polygon", "coordinates": [[[26.72,58.37], [26.73,58.38],
                [26.72,58.38], [26.73,58.37], [26.72,58.37]]]}}]}
        with patch.dict(sys.modules, routing=self.routing), patch.object(self.routing, "facility_isochrones", return_value=(contour, {})):
            with self.assertRaisesRegex(RuntimeError, "repair exceeds"):
                self.pipeline.calculate_network_access(self.connection, {})

    def test_smaller_contour_cannot_grant_access_missing_from_a_larger_one(self):
        contours = {"type": "FeatureCollection", "features": [{"type": "Feature",
            "properties": {"source_id": "school", "amenity": "school", "minutes": minute, "active": True},
            "geometry": self.rectangle(west, east)} for minute, west, east in [(15,26.72,26.722), (25,26.73,26.732)]]}
        self.connection.execute("CREATE TABLE candidate_parcels AS SELECT 'test' AS cadastral_id, '' AS suitability_tier, ST_Transform(ST_GeomFromGeoJSON(?), 'OGC:CRS84', 'EPSG:3301', always_xy := true) AS geometry", [json.dumps(self.rectangle(26.7201,26.7202))])
        with patch.dict(sys.modules, routing=self.routing), patch.object(self.routing, "facility_isochrones", return_value=(contours, {})):
            with self.assertRaisesRegex(RuntimeError, "not monotonic"):
                self.pipeline.calculate_network_access(self.connection, {})
