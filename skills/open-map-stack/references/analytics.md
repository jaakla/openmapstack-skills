# Analytics

Concrete patterns for vector, network, and mobility analysis, plus routing to
focused domain modules. The general rule: choose the layer (DuckDB / PostGIS /
xarray / specialized tool) by data shape, not by familiarity.

Related analytics modules:
* [Remote Sensing, Raster Analytics & Change Detection](remote-sensing-and-change.md) — Sentinel-2/Landsat reflectance, cloud masking, SAR, change detection, vegetation indices, time-series reductions, and zonal statistics
* [Spatial Statistics, Geostatistics, MCDA & Machine Learning](spatial-statistics-and-ml.md) — Moran's I / LISA / FDR, spatial regression, kriging, multi-criteria suitability (AHP), and spatial block CV
* [Terrain, Hydrology & Point Clouds](terrain-and-point-clouds.md) — DEM hygiene, terrain derivatives, hydrological conditioning & watersheds, LiDAR/point clouds, and voxel city models
* [Mobility Analysis](mobility-analysis.md) — comparable OD travel times, methodology presets, time windows, and unreachable-trip rules
* [Spatial Graphs](spatial-graphs.md) — building–street, GTFS, OD, and proximity graphs

## Vector analytics

### Spatial joins at scale

For up to ~50M features on a single machine, DuckDB Spatial is the fastest path:

```sql
-- Buildings tagged with their administrative division
SELECT b.id, b.height, d.division_id, d.name
FROM read_parquet('buildings.parquet') b
JOIN read_parquet('divisions.parquet') d
  ON ST_Within(b.geometry, d.geometry);
```

Above that, push to PostGIS with proper GIST indexes, or to Sedona for distributed.

### H3 / S2 cell pre-aggregation

For very large point datasets, aggregate to H3 cells before any expensive join:

```sql
-- DuckDB with h3 extension
SELECT h3_latlng_to_cell(ST_Y(ST_Centroid(geom)), ST_X(ST_Centroid(geom)), 8) AS h3,
       count(*) AS n
FROM big_points
GROUP BY h3;
```

> [!TIP]
> In Python, `h3-pandas` or the core `h3` library are heavily used for applying H3 grids natively to GeoPandas dataframes without round-tripping to a database.

H3 resolution choice (rough guide; average area and edge length vary by latitude and pentagon proximity):

| Resolution | Avg hex area | Avg edge length | Typical use |
|---|---:|---:|---|
| 6 | ~36 km2 | ~3.7 km | regional grid |
| 7 | ~5.2 km2 | ~1.4 km | city district |
| 8 | ~0.74 km2 | ~531 m | neighborhood |
| 9 | ~0.105 km2 | ~201 m | block / facility catchment |
| 10 | ~0.015 km2 | ~76 m | parcel-scale screening |

Most H3 APIs expect latitude, longitude order. When coordinates come from WKB/GeoJSON geometries, use `ST_Y(...)` for latitude and `ST_X(...)` for longitude.

### Clustering

```python
# DBSCAN on coordinates (project first)
from sklearn.cluster import DBSCAN
import geopandas as gpd
import numpy as np

gdf_3301 = gdf.to_crs(3301)
coords = np.column_stack([gdf_3301.geometry.x, gdf_3301.geometry.y])
labels = DBSCAN(eps=200, min_samples=5).fit_predict(coords)
gdf["cluster"] = labels  # -1 means noise
```

```sql
-- KMeans in PostGIS
SELECT id, geom, ST_ClusterKMeans(geom, 10) OVER () AS cluster_id
FROM points;
```

### Urban form (building and street morphology)

Use **momepy** when the question is about built form rather than a single measure: building shape and adjacency, morphological tessellation (a plot proxy around each footprint), aggregation over neighbouring cells, or street-network connectivity indices. Plain GeoPandas is enough for area, perimeter or one ad-hoc ratio. It is not a router, a network downloader or a network cleaner; its cleaning helpers are deprecated and their warnings name the successor.

```python
import momepy

buildings = buildings.to_crs(buildings.estimate_utm_crs()).explode(ignore_index=True)  # local metric CRS, single polygons
buildings["elongation"] = momepy.elongation(buildings)
buildings["orientation"] = momepy.orientation(buildings)

problems = momepy.CheckTessellationInput(buildings)             # collapsing, splitting, overlapping
buildings = buildings.drop(problems.overlap.index)              # or repair them
limit = momepy.buffered_limit(buildings)
cells = momepy.morphological_tessellation(buildings, clip=limit)
cells = cells.set_crs(buildings.crs, allow_override=True)
assert cells.index.sort_values().equals(buildings.index.sort_values())
assert abs(cells.area.sum() - limit.area) < 1e-6 * limit.area   # no gaps, no overlaps
```

Traps:

* **The API is plain functions returning Series.** Tutorials written for the earlier class-based API (`momepy.Tessellation(...).tessellation`, `momepy.Elongation(...).series`) fail on current releases. Port them; check the installed version's API reference rather than recalling signatures.
* **Shape measures do not warn on geographic coordinates** and return wrong numbers silently. Project first.
* **Measures built on the minimum rotated rectangle** (elongation, orientation, rectangularity) are not exact at national-grid coordinate magnitudes, and some footprints have several equally small rectangles, so a value can jump between valid answers. Compare with a tolerance, never for equality; translate to a local origin (`buildings.translate(...)`) when results must be reproducible or checked against an independent computation.
* **Multipart footprints**: some measures raise, others measure the parts as one shape. Explode first.
* **Check every tessellation**: one cell per building, cell areas summing to the clip area, no overlapping cells, CRS still set. Overlapping footprints and exactly axis-parallel regular layouts (synthetic or CAD-like data) can return overlapping cells without a warning. Enclosed tessellation repeats the index of a building that straddles two enclosures and adds negative-index cells for empty enclosures, so a join back on the index is not one-to-one. Memory grows with building count; tessellate per enclosure or tile for a whole city.
* **Street graphs join lines at endpoints only.** OSM ways are not split at junctions, so a graph built from raw ways falls apart into fragments. Split ways at shared nodes first and check the component count; noding by geometric union also connects bridges and tunnels to what they cross.

### OSM POIs need spatial dedup before counting

OSM's tagging conventions mean a single real-world POI is frequently encoded as multiple features. A school typically has the campus polygon tagged `amenity=school`, plus each individual building inside it, plus sometimes entrance nodes — every one of which `osmium tags-filter nwr/amenity=school` will return. Naive counts of "schools in Tartu" come back ~5× higher than the real number for this reason. Bus stops are similar (`highway=bus_stop` node + `public_transport=platform` polygon + `public_transport=stop_position` node for the same shelter).

**Rule of thumb: dedup every category by snap-to-grid in a metric CRS before treating it as a POI set.** Grid size depends on category footprint:

| Category | Grid size in metric CRS |
|---|---|
| schools | 100 m (campus-sized) |
| kindergartens | 80 m |
| pharmacies | 30 m |
| groceries | 30 m |
| healthcare | 50 m |
| public-transport stops | 30 m |

DuckDB Spatial pattern (Estonia / EPSG:3301):

```sql
WITH binned AS (
  SELECT *,
    CAST(ST_X(geom_3301) / 80 AS INTEGER) AS gx,
    CAST(ST_Y(geom_3301) / 80 AS INTEGER) AS gy
  FROM raw_pois
)
SELECT
  gx, gy,
  -- prefer a representative with a non-empty name
  FIRST(osm_id ORDER BY (CASE WHEN name = '' THEN 1 ELSE 0 END), length(name) DESC) AS osm_id,
  FIRST(name   ORDER BY (CASE WHEN name = '' THEN 1 ELSE 0 END), length(name) DESC) AS name,
  ST_Centroid(ST_Union_Agg(geom_3301)) AS centroid_3301
FROM binned
GROUP BY gx, gy;
```

Spot-check the output: counts should match local intuition (Tartu has ~25 primary/secondary schools; if the dedup leaves 188, the grid is too tight or the filter is too loose).

### Geocoding

For global, product-facing, high-volume, or quality-sensitive geocoding, reverse geocoding, place search, address validation, or postcode lookup, read `services-and-scale.md` before choosing a local tool.

* **Nominatim** — OSM-based; self-host with `mediagis/nominatim-docker` for any volume
* **Pelias** — multi-source (OSM + WhosOnFirst + OpenAddresses)
* **Photon** — fast OSM-based, autocomplete-friendly

For one-off small jobs, the public Nominatim web service is fine but rate-limited (1 req/sec, attribution required). For anything systematic, self-host.

```python
# Self-hosted Nominatim
import requests
response = requests.get(
    "http://localhost:8080/search",
    params={"q": "Tartu mnt 25, Tallinn", "format": "json", "limit": 1},
    timeout=30,  # requests waits forever without one
)
response.raise_for_status()  # an HTTP error status does not raise by itself
hits = response.json()
```

### LandCheck

Offline, zero-dependency global land-versus-sea point lookup from a sub-1 MB bundled dataset on a coarse Trifold grid, with cells kilometres across, returning a `kind` and confidence score for every answer. Works in Python and JavaScript.

Install: `pip install landcheck` / `npm install landcheck`

```python
from landcheck import LandCheck

lc = LandCheck()
lc.is_land(lon=24.7536, lat=59.4370)          # True (Tallinn)
lc.check(lon=-0.1276, lat=51.5072)
# LandResult(land=True, kind='land', confidence=1.0, land_fraction=1.0,
#            cell='TFA95BM', refined=False)
```

```typescript
import { LandCheck } from "landcheck";
const lc = await LandCheck.fromFile();          // Node.js loads the bundled dataset directly
// OR in a browser:
const lc = await LandCheck.fromUrl("/data/landsea_L10.tfls");
lc.isLand(24.7536, 59.437);                     // true (lon, lat)
lc.check(-0.1276, 51.5072);
// { land: true, kind: 'land', confidence: 1, landFraction: 1,
//   cell: 'TFA95BM', refined: false }
```

Use for fast offline screening and edge/browser filtering; do not use for legal coastlines, precision finer than a grid cell, or inland-water masking. Traps:

* **Coordinate order is `(lon, lat)`.** Pass keyword arguments (`lon=..., lat=...`) in Python so swapped `(lat, lon)` pairs do not silently resolve to another region.
* **Check `kind == 'coast'` and `confidence`.** The grid trades coastal and microstate resolution for speed and small size; fall back to authoritative coastline polygons when exact coastal classification matters.
* **Ocean/sea mask only.** Large inland lakes return `land=True`; use hydrography polygons for inland water.
* **Batch & polyline APIs.** `is_land_batch(lons, lats)` takes separate coordinate sequences and needs the optional `[batch]` extra; verify polyline support on the installed release before relying on it.

### CountryCheck

Offline, zero-dependency global country point lookup from a sub-1 MB bundled dataset on a coarse Trifold grid, with cells kilometres across, returning a `kind` and confidence score for every answer. Works in Python and JavaScript. Country coverage extends into coastal waters so nearshore points resolve to the adjacent country, while open ocean returns `None`.

Install: `pip install countrycheck` / `npm install countrycheck`

```python
from countrycheck import CountryCheck

cc = CountryCheck()
cc.country(lon=24.7536, lat=59.4370)          # 'EST' (Tallinn)
cc.check(lon=-0.1276, lat=51.5072)
# CountryResult(country='GBR', iso2='GB', name='United Kingdom', kind='country',
#               confidence=1.0, share=1.0, cell='TFA95BM', refined=False)
```

```typescript
import { CountryCheck } from "countrycheck";
const cc = await CountryCheck.fromFile();       // Node.js loads the bundled dataset directly
// OR in a browser:
const cc = await CountryCheck.fromUrl("/data/countries_L10.tfcs");
cc.country(24.7536, 59.437);                    // 'EST' (lon, lat)
cc.check(-0.1276, 51.5072);
// { country: 'GBR', iso2: 'GB', name: 'United Kingdom', kind: 'country',
//   confidence: 1, share: 1, cell: 'TFA95BM', refined: false }
```

Use for fast offline global country tagging where tiny footprint and zero native GIS dependencies matter; do not use for legal border determination or for microstates smaller than a grid cell. Traps:

* **Coordinate order is `(lon, lat)`.** Pass keyword arguments (`lon=..., lat=...`) in Python to avoid silent axis swaps.
* **Codes that are not ISO countries, and missing `iso2`.** The bundled code table can contain entries that are not ISO 3166-1 countries (disputed territories, water bodies) and entries with no two-letter code. List `cc.countries` on the installed release, treat an empty or `None` `iso2` as missing, and do not assume every returned code is a sovereign state before joining to ISO tables.
* **Check `kind == 'border'` and `share`/`confidence`.** Microstates smaller than a grid cell, such as Vatican City, can resolve to the enclosing country; fall back to authoritative boundary polygons for exact border or microstate assignment.
* **Batch & polyline APIs.** `country_batch(lons, lats)` requires the optional `[batch]` extra; verify polyline support on the installed release before relying on it.

## Network analysis

For building–street relations, GTFS and OD graphs, proximity networks, or
GeoPandas–NetworkX–PyG conversion, read [spatial graphs with City2Graph](spatial-graphs.md).
Keep graph semantics, source IDs, direction and cost units explicit; use the
routing engines below when the task requires route serving or scheduled journeys.
For OD travel times and accessibility that must compare across modes, places or
times of day, follow [mobility analysis](mobility-analysis.md): it fixes the
presets, time windows, metrics and unreachable-trip rules, and the engines below
compute the trips.

### Choosing a routing engine

Run `openmapstack doctor --json` before committing to a local routing engine — it probes `valhalla_build_tiles` on a tiny synthetic OSM graph in under a second so you do not spend iterations debugging a broken wheel or missing `libatomic1`.

For city/country analysis, choose from the method ladder:
1. **Local Valhalla (`pyvalhalla` or Docker)** — default when `doctor` confirms `valhalla` works and turn restrictions, pedestrian costing profiles, or multi-modal accuracy matter. Clip to the buffered AOI once and cache the extract by `(source_sha256, bounds)`. Note that `valhalla_build_tiles` is fast on a clipped city extract (~1–3 s) even with `-j 1`, and tile bytes can vary across builds.
2. **DuckDB `ST_ReadOSM()` + plain-graph Dijkstra + concave hull** — valid, fast (~1–3 s, zero native routing binaries) method for bounded city-scale walking catchments when Valhalla is unavailable or unnecessary. Explicitly document walking speed, included `highway` classes, and the optimistic-bound assumption (no turn/crossing/elevation penalties). When building a corridor polygon in DuckDB Spatial, buffer individual street segments *before* `ST_Union_Agg` (or use `ST_ConcaveHull` on reached nodes) — avoid calling `ST_Buffer` on a large dissolved `MultiLineString`, which can stall GEOS.
3. **Hosted APIs / SaaS** — preferred for global production routing, traffic-aware ETAs, large matrices, or strict SLAs. See `services-and-scale.md`.

| Engine | Strengths | Drawbacks |
|---|---|---|
| **OSRM** | Fastest car routing, simple HTTP API, mature Docker image | Single profile per instance |
| **Valhalla** | Multi-modal, dynamic costing options, isochrones built in, tile-based architecture, working Docker image provided | Takes time to setup |
| **GraphHopper** | Multi-modal, strong public-transit support, JVM | Can be memory-hungry |
| **OpenRouteService** | Hosted + self-host, multi-modal, isochrones, matrix | Hosted has rate limits |
| **pgRouting** | Routing UDF inside PostGIS, integrates with rest of DB | Slower than dedicated engines for large graphs |
| **r5py** | Multi-modal accessibility (transit + walk + bike) for research | Java under the hood, batch-oriented |

### Self-host pattern (Valhalla example)

Let the container fetch directly the extract itself via `tile_urls`:

```bash
docker run -dt --name valhalla -p 8002:8002 \
  -v $PWD/custom_files:/custom_files \
  -e tile_urls=https://download.geofabrik.de/europe/estonia-latest.osm.pbf \
  ghcr.io/valhalla/valhalla-scripted:latest
```

```python
import requests
response = requests.post("http://localhost:8002/route", json={
    "locations": [
        {"lat": 59.437, "lon": 24.754},  # Tallinn
        {"lat": 58.378, "lon": 26.729},  # Tartu
    ],
    "costing": "auto",
}, timeout=60)
response.raise_for_status()
route = response.json()
```

### Valhalla matrix limits — read this before sizing batches

Valhalla 3.5.1+ enforces **two** caps on `/sources_to_targets`, and the pair cap is usually the binding one:

| Limit | Default (`pedestrian`) | What it gates |
|---|---|---|
| `service_limits.pedestrian.max_matrix_locations` | 50 | Total `len(sources) + len(targets)` per call |
| `service_limits.pedestrian.max_matrix_location_pairs` | 2500 | `len(sources) × len(targets)` per call |

If you only raise `max_matrix_locations` (e.g. to 2000 to fit a 100×100 batch) the call will still 400 because 100 × 100 = 10 000 exceeds the pair cap. Plan batches around the **pair product**: 50 × 50 = 2500 pairs is the largest legal default-friendly call. Edit `custom_files/valhalla.json` (the config Valhalla writes into the mounted volume) and restart the container if you need a higher pair cap.

### Isochrones

Valhalla has `/isochrone`; OpenRouteService has `/v2/isochrones`. Both return GeoJSON polygons.

### Per-POI isochrones beat per-origin matrix for accessibility audits

For the very common question *"is service category X reachable from each origin within N minutes?"* over many origins, the textbook approach is a `sources × targets` matrix. In practice this is usually the wrong choice:

* The matrix scales as `O(origins × targets)`. With 10 000 buildings and 600 PT stops × 7 categories you blow past Valhalla's pair cap and need thousands of HTTP calls.
* You only need a boolean per (origin, category), not a continuous walk-time. The isochrone polygon already encodes that.
* The isochrone polygons are also the right map layer for a "gap map" visualisation — you get the analytic input and the cartography in one pass.

Suggested scalable pattern:

```
1. K = total POIs across all categories (often ~1000s — small)
2. for each POI: POST /isochrone {time:N, costing:pedestrian}
   → store the polygon, tagged with the category
3. Spatial join in DuckDB / PostGIS: building has_<cat> = 1
   iff its centroid lies in ANY polygon of category <cat>
4. score = sum(has_<cat>) across categories
```

For example small city like Tartu (~10 000 residential buildings, 7 categories, ~1500 POIs total) this runs in <5 seconds against a local Valhalla, vs. the hours a naive matrix would take. `r5py` remains the right tool when you genuinely need transit schedules and multi-modal cost; the per-POI-isochrone shortcut is for walk/bike-only audits where the scheduling complexity isn't the point.

Reserve the matrix when you need the actual time/distance values (nearest-school analyses, commute time histograms), not just coverage booleans.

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

For accessibility analysis (population within X minutes), use **pandana** (contraction hierarchies, very fast for many origins on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service) or **r5py** (multi-modal with transit).

## Mobility / accessibility analysis

A common end-to-end pattern for population analysis: "what fraction of population is within N minutes of facility type X by transit?"

Data sources and methods:
```
1. Population raster (e.g. WorldPop or GHSL)
2. Facility points (Overture places, filtered)
3. r5py multi-modal isochrones from each facility
4. Union isochrones, rasterize at population grid resolution
5. Sum population inside vs outside
```

`r5py` handles steps 3–5; it's the go-to for multi-modal accessibility with realistic transit schedules (GTFS).
Always load the population raster by the mask and scale/offset rules in [regridding counts](processing.md#regridding-counts), also when you do not regrid: a plain `read(1)` can count masked cells as people. Sum population on its native grid: regridding can move people across the isochrone boundary even when the overall total is unchanged. If the raster stores density, or you must regrid it, follow the rest of that section and compare the inside and outside totals too.

### Observed GPS trajectories and privacy

For observed timestamped movement tracks `(object_id, timestamp, x, y, [accuracy])` — distinct from hypothetical network routing — enforce CRS, time-base, cleaning order, and disclosure controls:

* **Projected CRS and UTC time base first:** reproject tracks to a metric CRS before applying any stop radius or speed threshold, and normalize timestamps to timezone-aware UTC (naive local times across DST boundaries silently add or drop an hour on dwell durations). Report fix count, time span, and median sampling interval per object before choosing parameters.
* **Cleaning order (report fixes in → out at each step):** deduplicate identical `(object_id, timestamp)` fixes → filter high-HDOP/low-accuracy fixes → iteratively filter physically impossible speeds for the mode → split trajectories at temporal gaps (e.g., > 5× median interval; never interpolate across tunnels or power-off gaps) → apply smoothing only *after* outlier removal.
* **Stops, map matching, and density bias:** run sensitivity checks (e.g., ±50%) on stop radius and minimum dwell duration; ensure stop diameter exceeds GPS noise. For road-referenced distance or street flows, HMM map-match first (and report match confidence and unmatched share) rather than summing raw jittery segments, which inflates path length. Distinguish trip-based density from raw fix-density (fixes overweight slow/dwelling objects).
* **Privacy and disclosure control (non-optional):** individual trajectories are personal data and are highly re-identifiable from home/work anchors. Aggregate before sharing (zones/cells with `>= k` distinct objects, suppressing cells `< k`, typically `k = 5–10`), truncate trip ends near residential origins/destinations, and never publish raw individual traces without explicit clearance. Record the anonymization method and threshold `k` in the deliverable.
* **Project manifest wiring:** on aggregated trajectory outputs in `project.yaml`, declare `analysis_type: trajectory_aggregate` and `disclosure_control` (`min_k`, `count_column`, `endpoints_truncated`) — plus `check_metric_units: true` for metric columns — so `openmapstack verify` automatically runs `methodology.<output>.privacy_k_anonymity` and `geodata.<output>.metric_column_units_explicit` (see [project-spec.md](project-spec.md)).

## Quick selection guide

| Question shape | Tool | Reference |
|---|---|---|
| "How many X within Y of Z?" | DuckDB or PostGIS spatial join | [Spatial joins at scale](#spatial-joins-at-scale) |
| "Hotspots / clusters / spatial regression?" | DBSCAN (small), H3 aggregation (large), PySAL Moran/LISA with FDR (statistical) | [Clustering](#clustering) & [spatial-statistics-and-ml.md](spatial-statistics-and-ml.md) |
| "Interpolate continuous surface from points?" | Ordinary/universal/regression kriging with variogram + SD uncertainty raster | [spatial-statistics-and-ml.md](spatial-statistics-and-ml.md) |
| "Site suitability / weighted overlay?" | Binary constraint mask + standardized factors + AHP (CR < 0.10) + sensitivity | [spatial-statistics-and-ml.md](spatial-statistics-and-ml.md) |
| "Building form, plots, street-network structure?" | momepy on projected, cleaned footprints and split street segments | [Urban form](#urban-form-building-and-street-morphology) |
| "Time-series / change detection on satellite imagery?" | xarray + odc.stac on harmonized reflectance + Olofsson adjusted area | [remote-sensing-and-change.md](remote-sensing-and-change.md) |
| "Travel time / accessibility?" | Valhalla, OSRM, or r5py (see `mobility-analysis.md`) | [Network analysis](#network-analysis) & [mobility-analysis.md](mobility-analysis.md) |
| "Observed GPS tracks / stops / OD flows?" | Projected metric CRS + UTC cleaning pipeline + k-anonymity aggregation | [Observed GPS trajectories](#observed-gps-trajectories-and-privacy) |
| "Statistics per zone?" | exactextract (fast) or PostGIS ST_SummaryStats | [remote-sensing-and-change.md](remote-sensing-and-change.md) |
| "Slope / aspect / hillshade?" | gdaldem (projected metric DTM; circular aspect mean) | [terrain-and-point-clouds.md](terrain-and-point-clouds.md) |
| "Watershed / flow accumulation?" | WhiteboxTools (breach before fill + snapped pour points) or GRASS | [terrain-and-point-clouds.md](terrain-and-point-clouds.md) |
| "Building heights from LiDAR?" | PDAL (`filters.outlier` → `filters.smrf`, vertical datum recorded) + exactextract | [terrain-and-point-clouds.md](terrain-and-point-clouds.md) |
| "Voxel 3D city model for a microclimate simulator?" | VoxelCity on pinned inputs | [terrain-and-point-clouds.md](terrain-and-point-clouds.md) |
| "Land cover classification / spatial ML?" | scikit-learn or TorchGeo with spatial block CV (`GroupKFold`) | [spatial-statistics-and-ml.md](spatial-statistics-and-ml.md) |
