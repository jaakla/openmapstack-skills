# Walking access

Use this reference to measure walking access at city scale from a pinned OSM extract. Build the walk network with OSMnx and query it with networkx; use pandana when there are many origins. A Euclidean buffer is never reported as walking access. Walking presets, metrics and unreachable trips are in [mobility-analysis.md](mobility-analysis.md), pinning a dated extract is in [data-sources.md](data-sources.md), and projections are in [formats-and-crs.md](formats-and-crs.md).

## Work in one output directory

Write only the outputs the user asks for. Write them at the path the user names, or else in one new directory that you name in the answer. Keep the provenance record there, with every input you download. Read an input that already exists where it is, and record its path and SHA-256. Make a `cache` directory inside the output directory, and run the snippets below with the output directory as the working directory. Relative paths and caches then stay inside it. Never change, move or delete files around it.

## Build the walk network

### Network from OSM in one line

The method is the whole block below: read the pinned extract, keep the walkable ways, and save the network.

```python
import hashlib
from pathlib import Path

import networkx as nx
import osmnx as ox

EXTRACT = "<pinned extract file>"  # the .osm file cut from the download
ox.settings.cache_folder = "cache/osmnx"  # reading a file downloads nothing; a later OSMnx download caches here
# Keep the tags the walk filter reads on the edges.
ox.settings.useful_tags_way = ox.settings.useful_tags_way + [
    "foot", "sidewalk", "sidewalk:both", "sidewalk:left", "sidewalk:right"]

pin = {
    "source_url": "<source URL>",
    "extract_date": "<extract date>",
    "source_sha256": "<SHA-256 of the download>",
    "clip_bounds": "<clip bounds or polygon file>",  # None when the download is the .osm file
    "osmium_commands": "<osmium-tool commands that cut and converted it>",  # None likewise
    "osmium_version": "<osmium-tool version>",  # None likewise
    "extract_file": EXTRACT,
    "extract_sha256": hashlib.sha256(Path(EXTRACT).read_bytes()).hexdigest(),
}
G = ox.graph_from_xml(EXTRACT, bidirectional=True, simplify=False, retain_all=True)

# A walk filter based on OSMnx's. A way is dropped when one of its tags has one of these values.
# Unlike OSMnx's, it compares whole values, and it keeps a private way or a cycleway that allows walkers.
WALK_EXCLUDED = {
    "highway": ["abandoned", "bus_guideway", "construction", "cycleway", "motorway", "motorway_link",
                "no", "planned", "platform", "proposed", "raceway", "razed", "rest_area", "services"],
    "foot": ["no"], "access": ["private"], "service": ["private"], "area": ["yes"],
    "sidewalk": ["separate"], "sidewalk:both": ["separate"],
    "sidewalk:left": ["separate"], "sidewalk:right": ["separate"],
}


def walkable(tags):
    if "highway" not in tags:  # the extract holds buildings, rivers and other ways too
        return False
    excluded = [key for key, values in WALK_EXCLUDED.items() if tags.get(key) in values]
    if tags["highway"] == "cycleway" and tags.get("foot") in ("yes", "designated"):
        excluded.remove("highway")  # a shared path: walkers may use it
    # A private way that allows walkers (foot=yes) stays.
    return not excluded or (excluded == ["access"] and tags.get("foot") == "yes")


G.remove_edges_from([(u, v, k) for u, v, k, tags in G.edges(keys=True, data=True) if not walkable(tags)])
G.remove_nodes_from(list(nx.isolates(G)))
# The walk network: a rerun loads this file with ox.load_graphml instead of parsing the extract again.
ox.save_graphml(G, "cache/walk.graphml")
```

Always pass `bidirectional=True` and `retain_all=True` to `graph_from_xml`, and apply the walk filter after reading. Walkers use a one-way street in both directions. Every walkable component stays, so a destination on a small component is unreachable, not snapped to a node on another component. Do not simplify the graph with `ox.simplify_graph`: it removes every node that is not a junction or a dead end, and points snap to nodes, so a point beside the middle of a long street would be unsnapped or snapped to a far dead end.

> [!WARNING]
> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with `pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into GeoDataFrames or a graph.
>
> `graph_from_xml` reads OSM XML. Cut the dated extract to the study area and convert it to `.osm` with `osmium-tool`. The `pin` records the download (URL, date and SHA-256), the cut (clip bounds or polygon, `osmium-tool` commands and version) and the `.osm` file read (path and SHA-256). Anyone can then download the extract again, check it, and repeat the cut.

For many origins, use **pandana** (contraction hierarchies, very fast on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service).

## Preset, speed and time limit

Use a preset from [mobility-analysis.md](mobility-analysis.md), and record every value you override. The speed below is the reference walking profile of its general proposals, labelled `oms_general_v1`. The time limit is a choice: state it. Walking time on an edge is its length divided by the walking speed. Do not use `add_edge_speeds` or `add_edge_travel_times` for walking: they impute vehicle `maxspeed` values.

```python
PRESET = "oms_general_v1"
PROFILE = "reference"
WALK_KMH = 4
TIME_LIMIT_MIN = 15

for u, v, k, data in G.edges(keys=True, data=True):
    data["travel_time"] = data["length"] / (WALK_KMH / 3.6)  # seconds
```

## Snap origins and destinations

Project the graph to a metric CRS before you snap. Choose the CRS as in [formats-and-crs.md](formats-and-crs.md), and record it. Read the origins and destinations where they are, and record their paths and SHA-256. Each needs a stable `id` column. Each point snaps to the nearest node within `SNAP_MAX_M`. A point with no node that close is unsnapped. Count it apart: never drop it and never snap it further. Points snap to nodes, not to streets, so a point beside a long street can be farther from both its nodes than from the street. Choose `SNAP_MAX_M` with the node spacing in mind, and record it. Snapping is a straight line that crosses rivers, railways and fences: a point on one bank can snap to a node on the far bank and take that bank's walking times, so state this limit and check the points that snap across one.

```python
import geopandas as gpd

METRIC_CRS = "<metric CRS>"
SNAP_MAX_M = 100
ORIGINS = "<origins file>"
DESTINATIONS = "<destinations file>"

G = ox.project_graph(G, to_crs=METRIC_CRS)
nodes = ox.graph_to_gdfs(G, edges=False)[["geometry"]].rename_axis("node").reset_index()
inputs = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in (ORIGINS, DESTINATIONS)}


def snap(path):
    points = gpd.read_file(path).to_crs(METRIC_CRS)
    joined = gpd.sjoin_nearest(points, nodes, how="left", max_distance=SNAP_MAX_M, distance_col="snap_m")
    joined = joined[~joined.index.duplicated()]  # a tie between two nodes gives two rows
    return joined.drop(columns="index_right").astype({"node": "Int64"})


origins = snap(ORIGINS)
destinations = snap(DESTINATIONS)
origins["snapped"] = origins["node"].notna()
destinations["snapped"] = destinations["node"].notna()
```

## Reachable destinations and coverage

Run Dijkstra from each destination on the reversed graph: it gives the walking time from every node to that destination. Pass `weight="travel_time"`: without it, networkx counts edges. The walking time also counts the straight-line walks from the origin to its node and from the destination's node to the destination, at the same speed. A destination with no walking path from an origin is unreachable from it, whatever its straight-line distance. A Euclidean buffer is never walking access.

Each origin is `covered` when it reaches a destination on foot within the time limit, `beyond_limit` when it reaches one only in more time, `unreachable` when it has a walking path to no destination, and `unsnapped` when it has no node. `reachable_destinations` counts the destinations within the limit. Each destination is `reachable`, `beyond_limit` or `unreachable` from the snapped origins, or `unsnapped`. The reachable fraction is covered origins over snapped origins. Report the unsnapped count next to it, as the [unreachable rules](mobility-analysis.md#unreachable-trips) ask.

```python
import math

LIMIT_S = TIME_LIMIT_MIN * 60
reverse = G.reverse(copy=False)
to_destination = {  # (node -> seconds to the destination's node, for nodes with a walking path; snap distance)
    d.id: (nx.single_source_dijkstra_path_length(reverse, int(d.node), weight="travel_time"), d.snap_m)
    for d in destinations[destinations["snapped"]].itertuples()
}
best_origin = {o: math.inf for o in origins["id"]}
best_destination = {d: math.inf for d in destinations["id"]}
reached = {o: 0 for o in origins["id"]}
for o in origins[origins["snapped"]].itertuples():
    for d, (seconds, destination_snap_m) in to_destination.items():
        t = seconds.get(int(o.node), math.inf)  # math.inf: no walking path
        t += (o.snap_m + destination_snap_m) / (WALK_KMH / 3.6)  # the walks between each point and its node
        best_origin[o.id] = min(best_origin[o.id], t)
        best_destination[d] = min(best_destination[d], t)
        reached[o.id] += t <= LIMIT_S


def status(best, snapped, within):
    if not snapped:
        return "unsnapped"
    if best <= LIMIT_S:
        return within
    return "unreachable" if best == math.inf else "beyond_limit"


origins["best_time_s"] = origins["id"].map(best_origin)
origins["reachable_destinations"] = origins["id"].map(reached)
origins["status"] = [status(t, s, "covered") for t, s in zip(origins["best_time_s"], origins["snapped"])]
destinations["best_time_s"] = destinations["id"].map(best_destination)
destinations["status"] = [status(t, s, "reachable")
                          for t, s in zip(destinations["best_time_s"], destinations["snapped"])]

snapped = int(origins["snapped"].sum())
unsnapped = len(origins) - snapped
covered = int((origins["status"] == "covered").sum())
reachable_fraction = covered / snapped if snapped else None
```

## Write with provenance

Write the origins to `access.geojson` and the destinations to `destinations-access.geojson`, with their status, and then the provenance record. An input you download stays unchanged in the output directory, so no output takes an input's path: the block stops before it would write over one. A time with no walking path is written as null; its status says why. The record states the preset, speed, time limit, reachable fraction and unsnapped count with the pinned extract, the inputs and the attribution.

Destinations handed over from an OSM extraction come with its provenance record. Set `DESTINATIONS_PROVENANCE` to that file, or to `None` when there is none. The record below copies it whole under `destinations_provenance`. The receiving task keeps the tag filter and does not decide the tags again.

```python
import json

DESTINATIONS_PROVENANCE = "<destinations provenance file>"  # or None

outputs = ["access.geojson", "destinations-access.geojson", "provenance.json"]
read = {Path(path).resolve() for path in (EXTRACT, ORIGINS, DESTINATIONS, DESTINATIONS_PROVENANCE) if path}
clash = [name for name in outputs if Path(name).resolve() in read]
if clash:  # an input kept in this directory under an output's name
    raise FileExistsError(f"an output would overwrite an input: {clash}")

columns = ["id", "status", "best_time_s", "snap_m", "geometry"]
for frame, name, extra in ((origins, "access.geojson", ["reachable_destinations"]),
                           (destinations, "destinations-access.geojson", [])):
    out = frame[columns[:-1] + extra + ["geometry"]].copy()
    out["best_time_s"] = out["best_time_s"].where(out["best_time_s"] < math.inf)
    out.to_crs("EPSG:4326").to_file(name, driver="GeoJSON")

provenance = {
    **pin,
    "walk_filter": {"drop_when": WALK_EXCLUDED, "keep_private_with_foot_yes": True,
                    "keep_cycleway_with_foot": ["yes", "designated"]},
    "preset": PRESET,
    "profile": PROFILE,
    "walking_speed_kmh": WALK_KMH,
    "time_limit_min": TIME_LIMIT_MIN,
    "snap_max_m": SNAP_MAX_M,
    "metric_crs": METRIC_CRS,
    "origins_file": ORIGINS,
    "origins_sha256": inputs[ORIGINS],
    "destinations_file": DESTINATIONS,
    "destinations_sha256": inputs[DESTINATIONS],
    "destinations_provenance": (json.loads(Path(DESTINATIONS_PROVENANCE).read_text(encoding="utf-8"))
                                if DESTINATIONS_PROVENANCE else None),
    "origins": len(origins),
    "snapped": snapped,
    "unsnapped": unsnapped,
    "covered": covered,
    "reachable_fraction": reachable_fraction,
    "osmnx_version": ox.__version__,
    "networkx_version": nx.__version__,
    "geopandas_version": gpd.__version__,
    "license": "ODbL-1.0",
    "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "attribution_url": "https://www.openstreetmap.org/copyright",
}
Path("provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")
```
