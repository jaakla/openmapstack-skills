"""Pinned local Valhalla graph and per-facility pedestrian isochrones."""

from __future__ import annotations

import datetime
import hashlib
import http.client
import importlib.metadata
import json
import logging
import math
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


log = logging.getLogger("tartu-routing")


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return "sha256:" + checksum.hexdigest()


def check_dependencies(settings: dict) -> None:
    for package, expected in settings["versions"].items():
        try:
            actual = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError as error:
            raise RuntimeError("Install the example's requirements.txt before running pedestrian routing") from error
        if actual != expected:
            raise RuntimeError(f"Routing requires {package}=={expected}; found {actual}")


# A connection that fails is tried this many times in all, waiting longer each time.
DOWNLOAD_ATTEMPTS = 4
DOWNLOAD_WAIT_S = 10


def _log_addresses(url: str) -> None:
    """Log every address the host resolves to, and whether a connection to each opens.

    A failed connection reports only the error of the last address tried, so a
    host with IPv4 and IPv6 addresses can fail with an IPv6 error that hides
    why IPv4 failed. This names each address and its own result.
    """
    parts = urllib.parse.urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except OSError as error:
        log.warning("  %s does not resolve: %s", parts.hostname, error)
        return
    for family, kind, protocol, _, address in addresses:
        try:
            with socket.socket(family, kind, protocol) as probe:
                probe.settimeout(10)
                probe.connect(address)
            log.warning("  %s %s: connects", family.name, address[0])
        except OSError as error:
            log.warning("  %s %s: %s", family.name, address[0], error)


def _download(url: str, target: Path) -> None:
    """Write `url` to `target`, retrying a connection that fails or is cut.

    A connection that closes early reads as a clean, short body, so the bytes
    received are compared with the announced Content-Length and a shortfall is
    retried like a failed connection. An answer from the server that is an
    error is never retried: a 404 means the dated extract was deleted, and the
    run should say so at once. A partial file is never left at `target`.
    """
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=180) as response, target.open("wb") as output:
                headers = getattr(response, "headers", None)
                announced = headers.get("Content-Length") if headers is not None else None
                received = 0
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    received += len(chunk)
            if announced is not None and received != int(announced):
                raise ConnectionError(f"the connection closed after {received} of {announced} bytes")
            return
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
            target.unlink(missing_ok=True)
            reason = getattr(error, "reason", error)
            log.warning("Attempt %d of %d to download %s failed: %s", attempt, DOWNLOAD_ATTEMPTS, url, reason)
            _log_addresses(url)
            if attempt == DOWNLOAD_ATTEMPTS:
                raise
            time.sleep(DOWNLOAD_WAIT_S * attempt)


def fetch_network(root: Path, source: dict) -> dict:
    target = root / source["pin"]["path"]
    expected = source["pin"]["sha256"]
    if target.exists():
        log.info("Using the OSM network already on disk, no download: %s", target.name)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".download")
        log.info("Downloading pinned OSM network: %s", source["source_url"])
        try:
            _download(source["source_url"], temporary)
            if digest(temporary) != expected:
                raise RuntimeError("OSM snapshot checksum mismatch; refusing a different routing network")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    if digest(target) != expected:
        raise RuntimeError("Cached OSM snapshot checksum mismatch")
    retrieved = datetime.datetime.fromtimestamp(target.stat().st_mtime, datetime.timezone.utc).isoformat()
    return {
        "key": "pedestrian_network", "role": "routing_input",
        "file": target.name, "format": "OSM PBF", "table_name": "OSM network",
        "source_url": source["source_url"], "portal_page": source["portal_page"],
        "download_timestamp": retrieved, "version": source["version"]["identifier"],
        "published_at": source["version"]["published_at"], "sha256": expected,
        "size_bytes": target.stat().st_size, "rows": None, "n_columns": 0, "columns": [],
    }


# Bump when the set of extracted objects changes; it is part of the extract's cache key.
EXTRACT_VERSION = 1


def extract_network(source: Path, target: Path, bounds: list[float]) -> str:
    """Write complete ways touching the bounds, their nodes and applicable restrictions.

    osmium-tool does this in seconds but is an optional system program that can
    need several GiB of memory. Without it, or when it fails, the pure pyosmium
    handlers produce the same objects more slowly in a few hundred MiB.
    """
    program = shutil.which("osmium")
    if program:
        try:
            _extract_with_osmium_tool(program, source, target, bounds)
            return "osmium-tool"
        except (OSError, subprocess.CalledProcessError) as error:
            detail = (getattr(error, "stderr", "") or str(error)).strip().splitlines()[-1:]
            log.warning("osmium-tool extract failed (%s); using the slower pyosmium handlers", " ".join(detail))
    _extract_with_handlers(source, target, bounds)
    return "pyosmium"


def _extract_with_osmium_tool(program: str, source: Path, target: Path, bounds: list[float]) -> None:
    import osmium

    clipped = target.with_name(target.name + ".clipped.osm.pbf")
    try:
        # "smart" is complete_ways plus every member of the listed relation types.
        subprocess.run(
            [program, "extract", "--bbox", ",".join(str(float(value)) for value in bounds),
             "--strategy", "smart", "--option", "types=restriction", "--overwrite", "--no-progress",
             "--output", str(clipped), str(source)],
            check=True, capture_output=True, text=True,
        )
        # The clip keeps every relation with a member inside; routing needs only restrictions.
        restrictions = osmium.filter.TagFilter(("type", "restriction")).enable_for(osmium.osm.RELATION)
        with osmium.SimpleWriter(str(target), overwrite=True) as writer:
            osmium.apply(str(clipped), restrictions, writer)
    finally:
        clipped.unlink(missing_ok=True)
    nodes = ways = relations = 0
    for entity in osmium.FileProcessor(str(target)):
        if entity.is_node():
            nodes += 1
        elif entity.is_way():
            ways += 1
        else:
            relations += 1
            if any(member.type == "r" for member in entity.members):
                raise RuntimeError("Nested restriction relation requires a reference-complete regional extract")
    log.info("Extracted %d nodes, %d ways and %d restrictions", nodes, ways, relations)


def _extract_with_handlers(source: Path, target: Path, bounds: list[float]) -> None:
    os.environ.setdefault("OSMIUM_POOL_THREADS", "1")
    import osmium

    west, south, east, north = bounds

    selected_nodes = set()
    selected_ways = set()
    selected_relations = set()
    required_nodes = set()
    required_ways = set()

    class SelectNodes(osmium.SimpleHandler):
        def node(self, node):
            if node.location.valid() and west <= node.lon <= east and south <= node.lat <= north:
                selected_nodes.add(node.id)

    class SelectWays(osmium.SimpleHandler):
        def way(self, way):
            if any(node.ref in selected_nodes for node in way.nodes):
                selected_ways.add(way.id)
                required_nodes.update(node.ref for node in way.nodes)

        def relation(self, relation):
            touches = any((member.type == "n" and member.ref in selected_nodes)
                          or (member.type == "w" and member.ref in selected_ways) for member in relation.members)
            if relation.tags.get("type") == "restriction" and touches:
                selected_relations.add(relation.id)
                for member in relation.members:
                    if member.type == "n":
                        required_nodes.add(member.ref)
                    elif member.type == "w":
                        required_ways.add(member.ref)
                    else:
                        raise RuntimeError("Nested restriction relation requires a reference-complete regional extract")

    class CompleteWays(osmium.SimpleHandler):
        def way(self, way):
            if way.id in required_ways:
                selected_ways.add(way.id)
                required_nodes.update(node.ref for node in way.nodes)

    SelectNodes().apply_file(str(source))
    SelectWays().apply_file(str(source))
    CompleteWays().apply_file(str(source))
    selected_nodes.update(required_nodes)
    if not required_ways.issubset(selected_ways):
        raise RuntimeError("OSM extract is missing ways referenced by a restriction")
    written_nodes = 0
    with osmium.SimpleWriter(str(target), overwrite=True) as writer:
        for entity in osmium.FileProcessor(str(source)):
            if ((entity.is_node() and entity.id in selected_nodes)
                    or (entity.is_way() and entity.id in selected_ways)
                    or (entity.is_relation() and entity.id in selected_relations)):
                writer.add(entity)
                written_nodes += int(entity.is_node())
    if written_nodes != len(selected_nodes):
        raise RuntimeError("OSM extract is missing nodes referenced by a way or restriction")

    log.info("Extracted %d nodes, %d ways and %d restrictions", len(selected_nodes), len(selected_ways), len(selected_relations))


def cached_extract(root: Path, source: dict, bounds: list[float]) -> Path:
    """Clip the pinned snapshot once per (snapshot, bounds, selection rule).

    The key deliberately excludes routing settings and unrelated code, so
    changing contours or the graph build does not repeat the country-file pass.
    """
    identity = {"source_sha256": source["pin"]["sha256"], "bounds": [float(value) for value in bounds],
                "extract_version": EXTRACT_VERSION}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    directory = root / "data/cache/extracts"
    target = directory / f"{key}.osm.pbf"
    evidence_file = directory / f"{key}.json"
    evidence = json.loads(evidence_file.read_text()) if evidence_file.exists() else {}
    if target.exists() and evidence.get("identity") == identity and evidence.get("sha256") == digest(target):
        log.info("Reusing verified network extract %s", target.name)
        return target
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f"{key}.partial.osm.pbf"
    log.info("Extracting complete ways and restrictions within %s", bounds)
    try:
        method = extract_network(root / source["pin"]["path"], temporary, bounds)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    evidence_file.write_text(json.dumps({"identity": identity, "method": method, "sha256": digest(target)}, indent=2))
    return target


def prepare_graph(root: Path, source: dict, settings: dict):
    check_dependencies(settings)
    import valhalla
    identity = {
        "source_sha256": source["pin"]["sha256"], "settings": settings,
        "implementation_sha256": digest(Path(__file__)),
    }
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    cache = root / "data/cache/routing" / fingerprint
    tiles = cache / "tiles"
    tiles.mkdir(parents=True, exist_ok=True)
    config = valhalla.get_config(tile_dir=tiles, tile_extract="")
    config["mjolnir"].update(
        concurrency=1, max_cache_size=67108864, id_table_size=1000000,
        admin="", timezone="", traffic_extract="", landmarks="",
    )
    config["mjolnir"]["data_processing"]["use_admin_db"] = False
    config["service_limits"]["isochrone"]["max_contours"] = len(settings["minutes"])
    config_file = cache / "valhalla.json"
    config_file.write_text(json.dumps(config, indent=2))
    evidence_file = cache / "graph.json"
    existing = json.loads(evidence_file.read_text()) if evidence_file.exists() else {}
    actual_tiles = {str(path.relative_to(cache)): digest(path) for path in sorted(tiles.rglob("*.gph"))}
    if not actual_tiles or existing.get("tiles") != actual_tiles:
        shutil.rmtree(tiles)
        tiles.mkdir()
        extract = cached_extract(root, source, settings["bounds"])
        log.info("Building local Valhalla graph (one worker); log: %s", cache / "build.log")
        # The package launcher finds its programs on PATH, which an unactivated
        # virtual environment does not provide.
        search_path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        with (cache / "build.log").open("w") as output:
            subprocess.run(
                [sys.executable, "-m", "valhalla", "valhalla_build_tiles", "-c", str(config_file),
                 "-j", "1", str(extract)], stdout=output, stderr=subprocess.STDOUT, check=True,
                env={**os.environ, "PATH": search_path},
            )
        actual_tiles = {str(path.relative_to(cache)): digest(path) for path in sorted(tiles.rglob("*.gph"))}
        if not actual_tiles:
            raise RuntimeError("Valhalla produced no graph tiles")
        evidence_file.write_text(json.dumps({"identity": identity, "tiles": actual_tiles}, indent=2))
    log.info("Using pinned pedestrian graph: %d tiles", len(actual_tiles))
    return valhalla.Actor(config), {**identity, "tiles": actual_tiles, "fingerprint": fingerprint}


def isochrone_request(feature: dict, settings: dict) -> dict:
    longitude, latitude = feature["geometry"]["coordinates"][:2]
    west, south, east, north = settings["bounds"]
    margin_lat = settings["walking_speed_kmh"] * max(settings["minutes"]) / 60 / 110
    margin_lon = margin_lat / math.cos(math.radians(latitude))
    if not (west + margin_lon < longitude < east - margin_lon
            and south + margin_lat < latitude < north - margin_lat):
        raise RuntimeError(f"Facility {feature['properties']['source_id']} is too close to the routing extract boundary")
    return {
        "locations": [{"lat": latitude, "lon": longitude, "radius": 0,
                       "search_cutoff": settings["max_snap_m"]}],
        "costing": "pedestrian",
        "costing_options": {"pedestrian": {"walking_speed": settings["walking_speed_kmh"],
                                           "use_ferry": 0}},
        "contours": [{"time": minute} for minute in settings["minutes"]],
        "polygons": True, "reverse": True, "denoise": 0, "generalize": 0,
        "show_locations": True, "id": feature["properties"]["source_id"],
    }


def validate_response(response: dict, requested: list[int], source_id: str) -> list[dict]:
    if response.get("warnings"):
        raise RuntimeError(f"Valhalla warnings for {source_id}: {response['warnings']}")
    polygons = [feature for feature in response.get("features", [])
                if feature.get("geometry", {}).get("type") in {"Polygon", "MultiPolygon"}]
    if any(feature["properties"].get("metric") != "time" for feature in polygons):
        raise RuntimeError(f"Non-time isochrone for {source_id}")
    minutes = [feature.get("properties", {}).get("contour") for feature in polygons]
    if sorted(minutes) != sorted(requested):
        raise RuntimeError(f"Incomplete isochrones for {source_id}: expected {requested}, got {minutes}")
    return polygons


def facility_isochrones(root: Path, source: dict, settings: dict, facilities: dict) -> tuple[dict, dict]:
    import pyproj

    actor, graph = prepare_graph(root, source, settings)
    geodesic = pyproj.Geod(ellps="WGS84")
    features = []
    requests = []
    for facility in sorted(facilities["features"], key=lambda feature: feature["properties"]["source_id"]):
        properties = facility["properties"]
        if not properties.get("active_source"):
            continue
        request = isochrone_request(facility, settings)
        log.info("Walking isochrones: %s", properties["name"])
        response = actor.isochrone(request)
        snapped = [point for feature in response.get("features", [])
                   if feature.get("properties", {}).get("type") == "snapped"
                   for point in feature["geometry"]["coordinates"]]
        longitude, latitude = facility["geometry"]["coordinates"][:2]
        distances = [geodesic.inv(longitude, latitude, point[0], point[1])[2] for point in snapped]
        if not distances or any(not math.isfinite(distance) or distance > settings["max_snap_m"] + 1 for distance in distances):
            raise RuntimeError(f"Missing or excessive network snap for {properties['source_id']}")
        for feature in validate_response(response, settings["minutes"], properties["source_id"]):
            output_feature = {"type": "Feature", "geometry": feature["geometry"], "properties": {
                "source_id": properties["source_id"], "name": properties["name"],
                "amenity": properties["amenity"], "active": properties["active"],
                "active_source": properties["active_source"],
                "minutes": feature["properties"]["contour"], "method": "valhalla_pedestrian",
            }}
            features.append(output_feature)
        requests.append({"request": request, "response": response, "snap_distances_m": distances})
    if not features:
        raise RuntimeError("No active source facilities available for routing")
    evidence = {"graph": graph, "requests": requests}
    return {"type": "FeatureCollection", "features": features}, evidence
