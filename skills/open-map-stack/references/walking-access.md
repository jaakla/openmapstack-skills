# Walking access

Use this reference to measure walking access at city scale from a pinned OSM extract. Build the walk network with OSMnx and query it with networkx; use pandana when there are many origins. A Euclidean buffer is never reported as walking access. Walking presets, metrics and unreachable trips are in [mobility-analysis.md](mobility-analysis.md), pinning a dated extract is in [data-sources.md](data-sources.md), and projections are in [formats-and-crs.md](formats-and-crs.md).

## Build the walk network

### Network from OSM in one line

```python
import hashlib
from pathlib import Path

import networkx as nx
import osmnx as ox

EXTRACT = "<pinned extract file>"
ox.settings.cache_folder = "cache/osmnx"  # OSMnx's HTTP cache stays in the output directory
# The walk filter reads these tags. They are not in OSMnx's default list.
ox.settings.useful_tags_way = ox.settings.useful_tags_way + [
    "foot", "sidewalk", "sidewalk:both", "sidewalk:left", "sidewalk:right"]

pin = {
    "source_url": "<source URL>",
    "extract_date": "<extract date>",
    "sha256": hashlib.sha256(Path(EXTRACT).read_bytes()).hexdigest(),
}
G = ox.graph_from_xml(EXTRACT, bidirectional=True, simplify=False, retain_all=True)

# OSMnx's own walk filter. A way is dropped when one of its tags has one of these values.
WALK_EXCLUDED = {
    "highway": ["abandoned", "bus_guideway", "construction", "cycleway", "motorway", "motorway_link",
                "no", "planned", "platform", "proposed", "raceway", "razed", "rest_area", "services"],
    "foot": ["no"], "access": ["private"], "service": ["private"], "area": ["yes"],
    "sidewalk": ["separate"], "sidewalk:both": ["separate"],
    "sidewalk:left": ["separate"], "sidewalk:right": ["separate"],
}


def walkable(tags):
    if "highway" not in tags:  # graph_from_xml makes an edge of every way, buildings too
        return False
    excluded = [key for key, values in WALK_EXCLUDED.items() if tags.get(key) in values]
    # A private way that allows walkers (foot=yes) stays.
    return not excluded or (excluded == ["access"] and tags.get("foot") == "yes")


G.remove_edges_from([(u, v, k) for u, v, k, tags in G.edges(keys=True, data=True) if not walkable(tags)])
G.remove_nodes_from(list(nx.isolates(G)))
G = ox.simplify_graph(G)
# The walk network: a rerun loads this file with ox.load_graphml instead of parsing the extract again.
ox.save_graphml(G, "cache/walk.graphml")
```

`graph_from_xml` applies no `network_type`. The filter, `bidirectional=True` and `retain_all=True` are therefore part of the method. Without `bidirectional=True`, a one-way street is one-way for walkers too. With `retain_all=False`, OSMnx keeps only the largest component, and it drops the others before the filter runs. A destination on a dropped component would then snap to a node on another component.

> [!WARNING]
> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with `pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into GeoDataFrames or a graph.
>
> `graph_from_xml` reads OSM XML. Cut the dated extract to the study area, convert it to `.osm` with `osmium-tool`, and record the date and SHA-256 of the extract it came from.

For many origins, use **pandana** (contraction hierarchies, very fast on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service).
