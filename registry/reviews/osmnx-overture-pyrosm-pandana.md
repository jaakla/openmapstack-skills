# Hands-on review: OSMnx, overturemaps CLI, Pyrosm, Pandana

Reviewed 2026-12-21 in a clean Python 3.12.14 virtual environment on an 8-core
Linux x86_64 host with NumPy 2.5.5, pandas 3.1.2, GeoPandas 1.2.1, Shapely
2.2.0, PyArrow 26.0.0 and NetworkX 3.7. All four packages installed from
prebuilt PyPI wheels without compilation.

| Tool | Reviewed | Upstream | License | Verdict |
|---|---:|---|---|---|
| `osmnx` | 2.2.0 | `gboeing/osmnx`, commit 2026-12-13 | MIT | `recommended` |
| `overturemaps` | 2.2.0 | `OvertureMaps/overturemaps-py`, commit 2026-12-18 | MIT | `recommended` |
| `pyrosm` | 0.29.1 | `pyrosm/pyrosm`, commit 2026-11-22 | BSD-3-Clause | `situational` |
| `pandana` | 0.8.1 | `UDST/pandana`, commit 2026-11-19 | AGPL-3.0-or-later | `situational` |

---

## OSMnx 2.2.0 (`recommended`)

OSMnx 2.2.0 (PyPI, released 2026-11-18, requires Python `>=3.12`, MIT, not
archived) remains the cleanest Python library for building, simplifying,
projecting and routing on city-scale OSM street networks in NetworkX.

### What was run

- **v1 -> v2 API checks:** `graph_from_bbox(north=..., south=...)` raises
  `TypeError` (v2 requires a single `bbox=(left, bottom, right, top)` tuple).
  `ox.geometries_from_bbox`, `ox.utils_graph` and `ox.speed` all raise
  `AttributeError` (replaced by `features_from_bbox`, `convert` and `routing`
  plus root exports).
- **Local OSM XML graph (`graph_from_xml`):** 9-node, 6-way synthetic Tartu
  grid with `oneway=yes` and mixed `maxspeed` tags.
  - `simplify=False`: 9 nodes, 22 directed edges; `simplify=True`: 5 nodes,
    14 edges (degree-2 corners collapsed cleanly, one-way `4->5` preserved and
    `5->4` absent).
  - `add_edge_speeds` + `add_edge_travel_times`: shortest path by `length`
    took `[1, 4, 7, 8, 9]`, while shortest path by `travel_time` switched to
    the faster `secondary` corridor `[1, 4, 5, 6, 9]`.
  - `project_graph` auto-projected to UTM `EPSG:32635`; `graph_to_gdfs` ->
    `graph_from_gdfs` round-tripped all 9 nodes, 22 edges and CRS identically.
  - `nearest_nodes` returned exact matches in both WGS84 (great-circle
    `12.56 m`) and projected UTM (`10.00 m`).
- **Scale test (offline):** 100×100 synthetic grid (10,000 nodes, 39,600
  directed edges): `2.51 s` build + `add_edge_speeds` + `add_edge_travel_times`,
  `1.98 s` `project_graph`, `1.36 s` `graph_to_gdfs`, `68.8 MB` peak traced
  Python memory.
- **User-Agent (offline, 2026-12-31):** the default `settings.http_user_agent`
  is `OSMnx Python package (https://github.com/gboeing/osmnx)`. After
  `ox.settings.http_user_agent = "your-app/1.0 (+https://example.org/your-app)"`,
  `ox.geocode()` (Nominatim) and `ox.features_from_point()` (Overpass status)
  built requests carrying that value; `requests.Session.send` was stubbed, so
  nothing was sent; `tests/test_osm_network_tools.py` holds it, with the
  library default as the control. The 1.9.4 wheel's source reads the same setting
  (`default_user_agent` is its deprecated alias); it was read, not run.

### Traps observed

1. **v1 tutorial breakage:** `bbox=(left, bottom, right, top)` replaces
   `north/south/east/west`; old submodule paths (`utils_graph`, `speed`,
   `geometries_from_*`) are gone.
2. **Silent bbox order hazards:** Passing swapped `(lat, lon)` coordinates
   where `min < max` is still a valid bounding box elsewhere on Earth and
   queries Overpass silently; `utils_geo.bbox_to_poly((26.73, 58.38, 26.72, 58.37))`
   silently reorders inverted corners instead of raising.
3. **`graph_from_xml` does not filter highway tags:** Adding a closed
   `building=yes` way to the OSM XML produced 4 extra nodes and 8 extra edges
   under `retain_all=True` (dropped only incidentally when `retain_all=False`
   discarded the disconnected component). Filter OSM XML to roads first.
4. **`add_edge_speeds` imputation and failure:** With zero `maxspeed` tags on
   the graph, `add_edge_speeds(G)` raises `ValueError` unless `hwy_speeds` or
   `fallback` is supplied. When some edges carry `maxspeed`, untagged highway
   types inherit the graph-wide mean across other highway types (in the
   simplified test, untagged `residential` got `41.25 kph`).
5. **Memory and live Overpass:** Graphs live entirely in Python/NetworkX RAM
   (unsuitable for country extracts) and default `graph_from_bbox` hits live
   Overpass (`settings.use_cache=True` caches responses in `./cache` without
   snapshot pinning).
6. **Library User-Agent by default:** the public Nominatim and Overpass
   services expect a User-Agent that names the application (`overpass-api.de`
   refused `requests`' default with HTTP 406 on 2026-12-30, see the overpy
   entry). OSMnx sends its own library name unless `settings.http_user_agent`
   is set before the first network call.

---

## overturemaps CLI 2.2.0 (`recommended`)

`overturemaps` 2.2.0 (PyPI & GitHub `OvertureMaps/overturemaps-py`, released
2026-12-18, requires Python `>=3.11`, MIT, not archived) provides the official
CLI (`download`, `releases`, `gers`, `changelog`) and Python helpers
(`record_batch_reader`, `geodataframe`) with STAC shard pruning enabled by
default (`--stac`).

### What was run

- **`releases` subcommands:** `overturemaps releases latest` returned
  `2026-12-16.0`; `overturemaps releases list` returned only two releases
  (`2026-12-16.0`, `2026-11-18.0`).
- **Live downloads (central Tartu bbox `26.7215,58.3795,26.7245,58.3810`):**
  - Default latest GeoParquet (`-f geoparquet -t building`): 45 building
    polygons in `3.77 s`, GeoParquet `1.1.0`, `bbox` covering column present,
    CRS `OGC:CRS84`, `overture-schema: 2.1.0`.
  - Pinned release GeoJSON (`-f geojson -t place --release 2026-12-16.0`): 115
    places in `~1.5 s`, CRS `EPSG:4326`.
  - `overturemaps releases check -o buildings_latest.parquet`: reported
    `Current release: 2026-12-16.0 / Latest release: 2026-12-16.0 / ✓ Up to date`.
- **Expired release check:** `--release 2024-01-01.0` exited with code `2` and
  an explicit GDPR ~60-day retention message explaining that only the last two
  monthly releases stay available.
- **Empty ocean bbox (`-140.0,0.0,-139.99,0.01`):** exited `0` and wrote a
  0-row Parquet file plus a `.state` sidecar.
- **Python API:** `overturemaps.geodataframe("building", bbox=...)` returned
  the same 45 rows in `3.26 s`, but with `gdf.crs is None`.

### Traps observed

1. **Unpinned default release & 60-day expiry:** Omitting `--release` tracks
   the latest monthly release silently. Even with `--release` pinned, older
   releases expire after ~60 days, so reproducible projects must materialize
   and checksum downloaded subsets under `data/source/`.
2. **Sidecar `.state` files:** Every CLI `download` writes `<output>.state`
   JSON next to the target file.
3. **Python API drops CRS:** `overturemaps.geodataframe()` calls
   `GeoDataFrame.from_arrow(reader)` and returns `crs=None` even though CLI
   GeoParquet output carries `OGC:CRS84`. Set `EPSG:4326` / `OGC:CRS84`
   explicitly when using the Python helper.
4. **Silent empty downloads:** An empty bbox exits `0` with 0 rows; verify row
   counts downstream.
5. **`--no-stac` full scan:** Disabling STAC pruning scans the entire S3
   dataset for that theme/type.

---

## Pyrosm 0.29.1 (`situational`)

Contrary to older 2023-era impressions that Pyrosm stalled at `0.6.x` and broke
on Python 3.12 / Shapely 2, upstream moved to `pyrosm/pyrosm`, is actively
maintained (`0.29.1`, released 2026-11-20, last commit 2026-11-22,
BSD-3-Clause), publishes 26 prebuilt Cython wheels for Python 3.11–3.15 across
Linux/macOS/Windows, and works cleanly with pandas 3.1.2, GeoPandas 1.2.1 and
Shapely 2.2.0. It also adds a CLI (`pyrosm run/validate/find/info/downloads`).

### What was run

- **Bundled `test.osm.pbf` (137 KB):** 2,208 buildings, 749 driving nodes,
  781 driving edges, 23 POIs, all in `EPSG:4326`.
- **Bundled `Helsinki.osm.pbf` (685 KB):**
  - `get_buildings()`: 486 buildings (485 `Polygon`, 1 `MultiPolygon`) in
    `0.23 s`; **12 of 486 were invalid** (`Self-intersection`) with no warning.
  - `get_network(network_type="driving", nodes=True)`: 1,437 nodes and 1,500
    edges in `0.37 s` (`8.8 MB` peak traced Python memory); all 1,500 raw edges
    were 2-vertex segments between consecutive OSM nodes (`length` median
    `8.35 m`, max `119.91 m`).
  - `walking`: 2,407 edges; `cycling`: 1,264 edges; `get_network()` with no
    argument returned 2,407 edges (default is `"walking"`, not `"driving"`).
  - `to_graph(nodes, edges, graph_type="networkx")`: `161` nodes / `321` edges
    in `0.15 s` with defaults (`simplify=True`, `retain_all=False`), vs `202`
    nodes / `370` edges (`retain_all=True`) and `1,283` nodes / `1,939` edges
    (`simplify=False`).
  - `to_graph(..., graph_type="pandana")`: built a `pandana.Network` (161
    nodes, 321 edges) in `0.86 s`, while emitting a `FutureWarning` that the
    pandana backend will be removed in pyrosm 1.0 in favour of `pandarm`.
  - `bounding_box` clipping (`[24.93, 60.165, 24.95, 60.175]`): returned 297
    buildings (identical for Polygon and list inputs) and emitted a
    `UserWarning` that 3 relations crossing the box had incomplete geometry
    unless `complete_relations=True` is passed.
  - Out-of-bounds bbox (`[0.0, 0.0, 0.01, 0.01]`) and `get_boundaries()` on
    Helsinki: returned `None` with a `UserWarning` instead of an empty
    GeoDataFrame.

### Traps observed

1. **Default network type is `"walking"`** and raw network edges are 2-vertex
   segments until simplified via `to_graph(..., simplify=True)`.
2. **Invalid building polygons:** 12/486 bundled Helsinki buildings were
   self-intersecting without warning; run `make_valid` before area or overlay
   operations.
3. **`None` on empty results:** Empty layer or out-of-bounds queries return
   `None` instead of an empty GeoDataFrame.
4. **Incomplete clipped relations:** `bounding_box` clipping returns partial
   multipolygons for boundary-crossing relations unless
   `complete_relations=True`.
5. **Undated auto-downloads:** `get_data` / `get_data_by_area` /
   `get_data_by_bbox` fetch live extracts into a local cache; pass a pinned
   local `.osm.pbf` path for reproducible pipelines.
6. **Pandana backend deprecation:** `graph_type="pandana"` warns of removal in
   1.0.

---

## Pandana 0.8.1 (`situational`)

Pandana 0.8.1 (PyPI & GitHub `UDST/pandana`, released 2026-11-18, last commit
2026-11-19, `AGPL-3.0-or-later`, requires Python `>=3.10`, not archived)
publishes 31 prebuilt wheels covering Python 3.10–3.15 across Linux x86_64/arm64,
macOS and Windows, and ran cleanly on NumPy 2.5.5 and pandas 3.1.2 without
compilation.

### What was run

- **5×5 synthetic metric grid (100 m spacing, node IDs `1000..1024`):**
  - `twoway=True`: `shortest_path_length(1000, 1024) == 800.0` (both ways).
  - `twoway=False`: `1000 -> 1024 == 800.0`; reverse unreachable `1024 -> 1000`
    returned **`4294967.295`** with a `UserWarning`.
  - `set_pois` + `nearest_pois(..., maxdist=500, num_pois=2, include_poi_ids=True)`:
    matched exact Manhattan distances (`0.0`/`500.0` at corner `1000`, `400.0`/`400.0`
    at center `1012`). For a POI 800 m away with `maxdist=300`, `nearest_pois`
    returned distance `300.0` (clamped to `maxdist`, not `NaN`) with `poi_id=NaN`.
  - `set` + `aggregate(400, type="sum", decay="flat")`: exact sum (`30.0` at
    center from both corners; `0.0` at center for `200 m`).
- **Scale & parity against NetworkX Dijkstra (jittered road-like weights
  `80–140 m`):**

| Grid | Nodes | Undirected edges | CH build | `precompute(3000)` | All-origin `nearest_pois(k=5)` | Max diff vs NetworkX (20 pairs) |
|---|---:|---:|---:|---:|---:|---:|
| 50×50 | 2,500 | 4,900 | 4.42 s | 0.06 s | 0.035 s | `0.001` |
| 100×100 | 10,000 | 19,800 | 7.20 s | 0.19 s | 0.054 s | `0.001` |

- **Edge-case probes:**
  - **WGS84 KDTree snapping at 60°N:** Query `(26.000, 60.000)` with node 1 at
    `(26.012, 60.000)` (`667 m` east, `0.012°`) and node 2 at `(26.000, 60.010)`
    (`1,113 m` north, `0.010°`). `get_node_ids` snapped to **node 2** because
    it uses a 2D Euclidean KDTree on raw `(x, y)` degrees.
  - **Fixed-point quantization:** Two edges of weight `0.0004` returned
    `shortest_path_length == 0.002` (each rounded up to `0.001` in `uint32 * 1000`).
  - **Uniform-weight lattice CH build:** On a regular 100×100 grid with
    identical `100.0` edge weights, CH construction stalled at 70% for `>40 s`
    due to tied shortest-path shortcut fill-in (cancelled; varied weights took
    `7.20 s`).

### Traps observed

1. **Unreachable sentinel `4294967.295`** (`UINT32_MAX / 1000`) instead of
   `inf`/`NaN`.
2. **Clamped `nearest_pois` distances:** Unreachable origins receive `maxdist`
   in the distance column; pass `include_poi_ids=True` and mask `poi_id.isna()`
   before averaging or thresholding.
3. **Euclidean KDTree snapping:** Must pass projected metric `(x, y)`
   coordinates, never raw `EPSG:4326` degrees at mid/high latitudes.
4. **Fixed-point weight quantization:** Sub-`0.001` weights round to `0.001`
   and total path impedance cannot exceed `~4.29e6`.
5. **Uniform-weight lattice slowdown:** Synthetic uniform grids cause heavy CH
   shortcut fill-in; real varied street lengths build quickly.
6. **Licensing and scope:** `AGPL-3.0-or-later` copyleft; static impedance only
   (no transit schedules or turn restrictions).

---

## Limits of this review

- One 8-core Linux x86_64 host, Python 3.12.14, one release set per tool.
- OSMnx live Overpass throughput, rate limits and `features_from_bbox` on real
  city areas were not benchmarked; XML/synthetic graphs were used for
  deterministic testing.
- `overturemaps` live runs covered two themes (`building`, `place`) on one
  small bbox; `--within` GERS division clipping, `gers`, `changelog` and
  multi-gigabyte extracts were not timed.
- Pyrosm was measured on its bundled small PBFs (137 KB and 685 KB), not on a
  multi-hundred-megabyte country extract, and was not cross-checked feature-for-feature
  against libosmium area assembly.
- Pandana was benchmarked up to 10,000 nodes; `save_hdf5`/`from_hdf5` and
  multi-decay aggregations (`linear`, `exp`) were not exercised.
- `tests/test_osm_network_tools.py` runs offline with per-tool skips when
  optional packages are absent, so default CI skips it unless those packages
  are installed.
