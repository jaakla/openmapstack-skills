# Walking access

Use this reference to measure walking access at city scale from a pinned OSM extract. Build the walk network with OSMnx and query it with networkx; use pandana when there are many origins. A Euclidean buffer is never reported as walking access. Walking presets, metrics and unreachable trips are in [mobility-analysis.md](mobility-analysis.md), pinning a dated extract is in [data-sources.md](data-sources.md), and projections are in [formats-and-crs.md](formats-and-crs.md).

## Build the walk network

### Network from OSM in one line

```python
import osmnx as ox
# This geocodes with Nominatim and downloads from Overpass. Both public services expect a
# User-Agent that identifies your application; OSMnx sends its own library name unless told.
ox.settings.http_user_agent = "your-app/1.0 (+https://example.org/your-app)"  # replace
G = ox.graph_from_place("Tallinn, Estonia", network_type="walk")
nodes, edges = ox.graph_to_gdfs(G)
```

> [!WARNING]
> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with `pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into GeoDataFrames or a graph.

For many origins, use **pandana** (contraction hierarchies, very fast on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service).
