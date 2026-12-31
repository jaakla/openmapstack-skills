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
# Unlike OSMnx's, it compares whole values, drops access=no and foot=private, and keeps a closed way
# or a cycleway whose foot tag allows walkers.
WALK_EXCLUDED = {
    "highway": ["abandoned", "bus_guideway", "construction", "cycleway", "motorway", "motorway_link",
                "no", "planned", "platform", "proposed", "raceway", "razed", "rest_area", "services"],
    "foot": ["no", "private"], "access": ["no", "private"], "service": ["private"], "area": ["yes"],
    "sidewalk": ["separate"], "sidewalk:both": ["separate"],
    "sidewalk:left": ["separate"], "sidewalk:right": ["separate"],
}
FOOT_ALLOWED = ["yes", "designated", "permissive"]  # these override access and highway=cycleway


def walkable(tags):
    if "highway" not in tags:  # the extract holds buildings, rivers and other ways too
        return False
    excluded = {key for key, values in WALK_EXCLUDED.items() if tags.get(key) in values}
    if tags.get("foot") in FOOT_ALLOWED:  # a closed way or a shared path that walkers may use
        excluded -= {"access", "highway"} if tags["highway"] == "cycleway" else {"access"}
    return not excluded


G.remove_edges_from([(u, v, k) for u, v, k, tags in G.edges(keys=True, data=True) if not walkable(tags)])
G.remove_nodes_from(list(nx.isolates(G)))
# The walk network: a rerun loads this file with ox.load_graphml instead of parsing the extract again.
ox.save_graphml(G, "cache/walk.graphml")
```

Always pass `bidirectional=True` and `retain_all=True` to `graph_from_xml`, and apply the walk filter after reading. Walkers use a one-way street in both directions. Every walkable component stays, so a destination on a small component is unreachable, not snapped to a node on another component. A cycleway stays in the walk network only when its `foot` tag is yes, designated or permissive: one with no `foot` tag, or with another value such as `destination`, is dropped. Where walkers may use a cycleway unless a sign forbids it, as the traffic rules of some countries allow, that understates walking access: state this limit with the result, and record any change to the filter. Do not simplify the graph with `ox.simplify_graph`: it removes every node that is not a junction or a dead end, and points snap to nodes, so a point beside the middle of a long street would be unsnapped or snapped to a far dead end.

> [!WARNING]
> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with `pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into GeoDataFrames or a graph.
>
> `graph_from_xml` reads OSM XML. Cut the dated extract to the study area and convert it to `.osm` with `osmium-tool`. The `pin` records the download (URL, date and SHA-256), the cut (clip bounds or polygon, `osmium-tool` commands and version) and the `.osm` file read (path and SHA-256). Anyone can then download the extract again, check it, and repeat the cut.

For many origins, use **pandana** (contraction hierarchies, very fast on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service).

pandana gives wrong results without an error in three ways, and the [pandana block](#many-origins-with-pandana) handles each. A pair with no path gets the length 4294967.295 and only a warning: treat it as no path, never as a time. `nearest_pois` gives a node that finds no destination within the search distance that distance as its time, so with the time limit as the search distance an origin with no path counts as covered: keep only the times that come with a destination id. `get_node_ids` and `set_pois` snap a point to the nearest node at any distance, and with `mapping_distance` they drop the points beyond it without a mark: snap as [below](#snap-origins-and-destinations) and count the unsnapped points apart. Report a pandana result only after the pandana block's check has passed, and report the share it checked: networkx recomputes every snapped origin's walk to a sample of snapped destinations fixed by a seed, so a fault confined to a destination outside the sample is not caught.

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

Project the graph to a metric CRS before you snap. Choose the CRS as in [formats-and-crs.md](formats-and-crs.md), and record it. Read the origins and destinations where they are, and record their paths and SHA-256. Each needs a stable `id` column with no repeated value: the results are kept by id, so two origins that share an id both get the shorter of their two walks, and two destinations that share one lose one destination's walks. The block stops on a repeated id. Each point snaps to the nearest node within `SNAP_MAX_M`. A point with no node that close is unsnapped. Count it apart: never drop it and never snap it further. Points snap to nodes, not to streets, so a point beside a long street can be farther from both its nodes than from the street. Choose `SNAP_MAX_M` with the node spacing in mind, and record it. Snapping is a straight line that crosses rivers, railways and fences: a point on one bank can snap to a node on the far bank and take that bank's walking times, so state this limit and check the points that snap across one.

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
    repeated = points["id"][points["id"].duplicated()].unique().tolist()
    if repeated:  # the results are kept by id
        raise ValueError(f"{path}: each id must be unique, repeated: {repeated}")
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
ROUTER = {"name": "networkx", "version": nx.__version__}
```

### Many origins with pandana

The networkx block searches the whole network once for each destination and keeps every time it finds, so its run time and memory grow with the destinations times the nodes of `G`, and its loop over the origins adds time that grows with the origins times the destinations. Watch the node count, the destination count, the origin count and the memory of the run. pandana finds the destinations within the time limit of every node in one search. Its memory grows with the nodes times the destinations, because `nearest_pois` returns a row for every node and two columns for every destination, and with the origins times the destinations, because the block keeps a time for every pair. Exact times beyond the limit are computed pair by pair, one query for each pair: from each origin that reaches nothing within the limit to every destination, and to each destination that no origin reaches within it from every origin. So when many origins reach nothing within the limit, the block costs more time and memory than the networkx one. Run this block in the place of the networkx one when that block is too slow or too large and most origins reach a destination within the limit; when many origins reach nothing within it, keep the networkx block. pandana's maintenance is in doubt: pyrosm deprecates its pandana export, calling pandana unmaintained and incompatible with the current NumPy on Windows, so check that pandana installs and runs on the target platform before you rely on it. pandana builds its contraction hierarchy with one thread per core by default; on a busy shared host that was many times slower than one thread, so there set `OMP_NUM_THREADS` to one before pandana is first imported. The block snaps nothing itself: it routes from the nodes the snap block chose. It fills `best_origin`, `best_destination` and `reached` as the networkx block does, so the blocks after it run unchanged. pandana cuts every edge's time down to a whole millisecond, so its times run short by up to a millisecond per edge, and a walk that ends just past the limit can count as within it. Before the result is used, networkx recomputes every snapped origin's walk to a sample of snapped destinations on the same cut edge times, and the block stops when a time it reports or a status within the limit disagrees with networkx by more than `TOLERANCE_S`. The sample is `CHECK_DESTINATIONS` snapped destinations drawn with the seed `CHECK_SEED`, or every snapped destination when there are no more. It catches a fault that runs through pandana's results, as its no-path value and its fill value do, but not a fault confined to a destination outside the sample, so the record states the destinations checked out of the destinations routed, and the answer reports that share.

```python
import math

import numpy as np
import pandana
import pandas as pd

NO_PATH = 4294967.295  # pandana's length for a pair with no path (UINT32_MAX / 1000): never a time
TOLERANCE_S = 0.01  # nearest_pois gives its times in single precision
CHECK_DESTINATIONS = 5  # destinations whose walks networkx recomputes before the result is used
CHECK_SEED = 0  # fixes the sample, so a rerun checks the same destinations
LIMIT_S = TIME_LIMIT_MIN * 60
speed = WALK_KMH / 3.6

# The same projected network and edge times; of parallel edges the fastest counts.
# One frame with a fresh index: pandana joins the weights to the edges by index.
xy = pd.DataFrame.from_dict(dict(G.nodes(data=True)), orient="index")[["x", "y"]]
edges = (nx.to_pandas_edgelist(G)[["source", "target", "travel_time"]]
         .groupby(["source", "target"], as_index=False).min())
net = pandana.Network(xy["x"], xy["y"], edges["source"], edges["target"], edges[["travel_time"]], twoway=False)

routed = origins[origins["snapped"]].reset_index(drop=True)
targets = destinations[destinations["snapped"]].reset_index(drop=True)
o_nodes, d_nodes = routed["node"].to_numpy("int64"), targets["node"].to_numpy("int64")
o_walk, d_walk = routed["snap_m"].to_numpy() / speed, targets["snap_m"].to_numpy() / speed


def lengths(from_nodes, to_nodes):
    seconds = np.array(net.shortest_path_lengths(from_nodes, to_nodes), dtype=float)
    seconds[seconds >= NO_PATH] = np.inf  # no walking path
    return seconds


times = np.full((len(routed), len(targets)), np.inf)  # origin x destination, both walks to and from the nodes
if len(targets):
    at = xy.loc[d_nodes].reset_index(drop=True)  # each destination at its own node's coordinates
    if (net.get_node_ids(at["x"], at["y"]).to_numpy() != d_nodes).any():
        raise RuntimeError("pandana would place a destination on another node at the same coordinates")
    net.set_pois("destinations", LIMIT_S, len(targets), at["x"], at["y"])
    near = net.nearest_pois(LIMIT_S, "destinations", num_pois=len(targets), include_poi_ids=True).loc[o_nodes]
    ranks = range(1, len(targets) + 1)
    seconds, poi = near[list(ranks)].to_numpy(), near[[f"poi{k}" for k in ranks]].to_numpy()
    found = ~np.isnan(poi)  # no id: nothing found there, and the time is the search distance, not a walk
    row, rank = np.nonzero(found)
    j = poi[row, rank].astype(int)
    times[row, j] = seconds[row, rank] + o_walk[row] + d_walk[j]
within = times <= LIMIT_S
# Beyond the limit, exact times only where a status or a best time needs them.
lost = np.nonzero(~within.any(axis=1))[0]  # origins that reach no destination within the limit
times[lost] = (lengths(np.repeat(o_nodes[lost], len(targets)), np.tile(d_nodes, len(lost)))
               .reshape(len(lost), len(targets)) + o_walk[lost, None] + d_walk)
far = np.nonzero(~within.any(axis=0))[0]  # destinations that no origin reaches within the limit
times[:, far] = (lengths(np.repeat(o_nodes, len(far)), np.tile(d_nodes[far], len(routed)))
                 .reshape(len(routed), len(far)) + o_walk[:, None] + d_walk[far])

# Check pandana before the result is used: networkx recomputes every snapped origin's walk to a sample of snapped
# destinations, on the edge times pandana uses: cut down to a whole 0.001 s, and 0.001 s below that. A destination
# outside the sample is not checked.
for u, v, k, data in G.edges(keys=True, data=True):
    data["pandana_time"] = max(math.floor(data["travel_time"] * 1000), 1) / 1000
reverse = G.reverse(copy=False)
check = np.random.default_rng(CHECK_SEED).choice(len(targets), size=min(CHECK_DESTINATIONS, len(targets)),
                                                replace=False)
for j in check:
    exact = nx.single_source_dijkstra_path_length(reverse, int(d_nodes[j]), weight="pandana_time")
    expected = np.array([exact.get(int(n), np.inf) for n in o_nodes]) + o_walk + d_walk[j]
    got = lengths(o_nodes, np.full(len(o_nodes), d_nodes[j])) + o_walk + d_walk[j]
    both = np.isfinite(expected) & np.isfinite(got)
    have = np.isfinite(times[:, j])  # the times the block reports, from nearest_pois and pair by pair
    clear = np.abs(expected - LIMIT_S) > TOLERANCE_S  # not a tie with the limit
    if ((np.isinf(expected) != np.isinf(got)).any() or (np.abs(got[both] - expected[both]) > TOLERANCE_S).any()
            or (np.abs(times[have, j] - expected[have]) > TOLERANCE_S).any()
            or ((expected <= LIMIT_S) != within[:, j])[clear].any()):
        raise RuntimeError(f"pandana and networkx disagree on the walks to {targets['id'][j]}: "
                           "do not report this result")

best_origin = {o: math.inf for o in origins["id"]} | dict(zip(routed["id"], times.min(axis=1, initial=np.inf)))
best_destination = ({d: math.inf for d in destinations["id"]}
                    | dict(zip(targets["id"], times.min(axis=0, initial=np.inf))))
reached = {o: 0 for o in origins["id"]} | dict(zip(routed["id"], within.sum(axis=1)))
ROUTER = {"name": "pandana", "version": pandana.__version__, "tolerance_s": TOLERANCE_S, "seed": CHECK_SEED,
          "destinations": len(targets),  # the snapped destinations routed; the check covers the ones below
          "checked_destinations": sorted(targets["id"].iloc[check].tolist())}
```

### Status and reachable fraction

Either routing block fills `best_origin`, `best_destination` and `reached`; the status of each point follows from them.

```python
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

Destinations handed over from an OSM extraction come with its provenance record. Set `DESTINATIONS_PROVENANCE` to that file, or to `None` when there is none. The record below copies it whole under `destinations_provenance`. The receiving task keeps the tag filter and does not decide the tags again. Each handed-over destination keeps its `merged_count`, the number of raw OSM features it stands for, in the destinations output; `reachable_destinations` counts destinations, not raw features.

```python
import json
import os

DESTINATIONS_PROVENANCE = "<destinations provenance file>"  # or None

outputs = {"origins": "access.geojson", "destinations": "destinations-access.geojson", "record": "provenance.json"}
read = [path for path in (EXTRACT, ORIGINS, DESTINATIONS, DESTINATIONS_PROVENANCE) if path]
# The same file, not the same path: a file system that ignores case, a link.
clash = [name for name in outputs.values()
         if Path(name).exists() and any(os.path.samefile(name, path) for path in read)]
if clash:  # an input kept in this directory under an output's name
    raise FileExistsError(f"an output would overwrite an input: {clash}")

columns = ["id", "status", "best_time_s", "snap_m", "geometry"]
kept = [column for column in ["merged_count"] if column in destinations]  # from an OSM extraction
for frame, name, extra in ((origins, outputs["origins"], ["reachable_destinations"]),
                           (destinations, outputs["destinations"], kept)):
    out = frame[columns[:-1] + extra + ["geometry"]].copy()
    out["best_time_s"] = out["best_time_s"].where(out["best_time_s"] < math.inf)
    out.to_crs("EPSG:4326").to_file(name, driver="GeoJSON")

provenance = {
    **pin,
    "walk_filter": {"drop_when": WALK_EXCLUDED, "keep_when_foot": FOOT_ALLOWED,
                    "foot_overrides": ["access", "highway=cycleway"]},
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
    "router": ROUTER,  # networkx, or pandana with its check: the destinations recomputed out of those routed
    "license": "ODbL-1.0",
    "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "attribution_url": "https://www.openstreetmap.org/copyright",
}
Path(outputs["record"]).write_text(json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")
```
