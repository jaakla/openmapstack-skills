# Analytics

Concrete patterns for vector, raster, terrain, network, and point cloud analysis. The general rule: choose the layer (DuckDB / PostGIS / xarray / specialized tool) by data shape, not by familiarity.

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

### Hotspot detection

PySAL covers spatial autocorrelation as following:

```python
from libpysal.weights import Queen
from esda.moran import Moran_Local

w = Queen.from_dataframe(gdf)
w.transform = "r"
li = Moran_Local(gdf["value"], w)
gdf["lisa_p"] = li.p_sim
gdf["lisa_q"] = li.q  # quadrant: 1=HH, 2=LH, 3=LL, 4=HL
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
r = requests.get(
    "http://localhost:8080/search",
    params={"q": "Tartu mnt 25, Tallinn", "format": "json", "limit": 1},
).json()
```
### LandCheck
Is this lat/long point on land or in the sea can get answered anywhere on Earth in ~1–13 µs, fully offline, from a small (below 1MB)  bundled dataset,  with a confidence value for every answer. Works with Python and JavaScript. 

Install: `pip install landcheck` / `npm install landcheck`

```python
from landcheck import LandCheck

lc = LandCheck()
lc.is_land(24.7536, 59.4370)          # True   (lon, lat — Tallinn)
lc.check(-0.1276, 51.5072)
# LandResult(land=True, kind='land', confidence=1.0, land_fraction=1.0,
#            cell='TFA95BM', refined=False)
```

```typescript
import { LandCheck } from "./landcheck/js/landcheck.mjs";
const lc = await LandCheck.fromFile();          // NodeJs takes bundled data directly
// OR:
const lc = await LandCheck.fromUrl("/data/landsea_L10.tfls"); // browser needs to load data file online
lc.isLand(24.7536, 59.437);           // true
lc.check(-0.1276, 51.5072);
// { land: true, kind: 'land', confidence: 1, landFraction: 1,
//   cell: 'TFA95BM', refined: false }
```

### CountryCheck

Which country is this lat/long point in gets answered anywhere on Earth in ~1–13 µs, fully offline, from a small below 1MB bundled dataset — with a confidence value for every answer. Works with Python and JavaScript. Country polygons are extended with coastal waters, so points slightly offshore still resolve to the nearest coastal country; open ocean returns "no country".

Install: `pip install countrycheck` / `npm install countrycheck`

```python
from countrycheck import CountryCheck   

cc = CountryCheck()
cc.country(24.7536, 59.4370)          # 'EST'   (lon, lat — Tallinn)
cc.check(-0.1276, 51.5072)
# CountryResult(country='GBR', iso2='GB', name='United Kingdom', kind='country',
#               confidence=1.0, share=1.0, cell='TFA95BM', refined=False)
```

```typescript
import { CountryCheck } from "./countrycheck/js/countrycheck.mjs";
const cc = await CountryCheck.fromFile();          // NodeJs takes bundled data directly
// OR:
const cc = await CountryCheck.fromUrl("/data/countries_L10.tfcs"); // browser needs to load data file online
cc.country(24.7536, 59.437);          // 'EST'
cc.check(-0.1276, 51.5072);
// { country: 'GBR', iso2: 'GB', name: 'United Kingdom', kind: 'country',
//   confidence: 1, share: 1, cell: 'TFA95BM', refined: false }
```
## Raster analytics

### Sentinel-2 reflectance from item metadata

Sentinel-2 L2A assets store digital numbers (DN), not reflectance:
reflectance = DN × scale + offset. From processing baseline 04.00
(25 January 2022), ESA shifts L2A digital numbers up by 1000 so that negative
reflectance can be stored (`BOA_ADD_OFFSET` −1000 in the product metadata). An
index computed on digital numbers is then biased, and a series jumps at that
date while nothing changes on the ground. Take scale and offset from
the item, never from constants in your code:

1. Use the scale and offset the asset declares: in `raster:bands` (STAC 1.0
   raster extension), or as `raster:scale` and `raster:offset` on the asset
   (STAC 1.1).
2. When the asset declares neither, use ESA's encoding for the item's
   processing baseline: reflectance × 10000, plus 1000 from baseline 04.00 on.
3. Never apply an offset that the catalog says it has already applied. Earth
   Search's `sentinel-2-l2a` subtracts the 1000 from the pixels of baseline
   04.00 and later scenes and sets `earthsearch:boa_offset_applied: true`, but
   still declares offset −0.1 in `raster:bands`.

Asset keys and these properties differ by catalog and change with
reprocessing. On 2026-12-16 the red band was `red` in Earth Search, `B04` in
Planetary Computer (with no declared scale) and `B04_10m` in the Copernicus
Data Space Ecosystem, whose baseline property is `processing:version`. Print
one live item's assets and properties before you trust any key. The snippets
below use Earth Search keys, like the search example in `data-sources.md`;
Earth Search needs no account and no URL signing.

```python
BASELINE_PROPERTIES = ("s2:processing_baseline", "processing:version")
OFFSET_ALREADY_APPLIED = ("earthsearch:boa_offset_applied",)

def reflectance_coefficients(item, key):
    """Return (scale, offset) such that reflectance = DN * scale + offset."""
    asset = item.assets[key].extra_fields
    band = (asset.get("raster:bands") or [{}])[0]
    scale = asset.get("raster:scale", band.get("scale"))
    offset = asset.get("raster:offset", band.get("offset"))
    if scale is None and offset is not None:
        raise ValueError(f"{item.id}: {key} declares an offset but no scale")
    if scale is None:
        # Nothing declared: ESA's L2A encoding for the item's processing baseline.
        baselines = [item.properties[name] for name in BASELINE_PROPERTIES
                     if name in item.properties]
        if not baselines:
            raise ValueError(f"{item.id}: no scale, offset or processing baseline")
        baseline = tuple(int(part) for part in baselines[0].split("."))
        scale, offset = 1e-4, (-0.1 if baseline >= (4, 0) else 0.0)
    if offset is None:
        offset = 0.0  # a scale without an offset: STAC's default offset is 0
    if any(item.properties.get(name) for name in OFFSET_ALREADY_APPLIED):
        offset = 0.0  # the pixels are already shifted: never apply the offset twice
    return scale, offset
```

**Long series.** Removing the offset does not make scenes from different
processing baselines comparable in every other respect. For a trend that
crosses January 2022, prefer a reprocessed collection such as ESA's
Collection 1 (Earth Search `sentinel-2-c1-l2a`; in the items sampled on
2026-12-16, scenes before 2022 were reprocessed with baseline 05.00, and every
item declared the same offset).
Prefer NASA's Harmonized Landsat and Sentinel-2 (HLS), at 30 m, when the series
also needs Landsat or a denser revisit.

### Cloud masking for Sentinel-2

Mask with the Scene Classification Layer (SCL) of the L2A product and with
each band's own NoData (digital number 0, which a clear SCL class does not
rule out), then convert the remaining pixels to reflectance. Load the items
that share coefficients together, all on one explicit grid, so that each load
converts with one scale and offset:

```python
import xarray as xr

BANDS = ["green", "red", "nir", "swir16"]  # Earth Search keys for B03, B04, B08, B11
grid = {"bbox": bbox, "crs": "EPSG:3301", "resolution": 10}  # the same grid for every load

# SCL classes: 0=NoData, 1=Saturated, 3=CloudShadow, 8=CloudMedium, 9=CloudHigh, 10=ThinCirrus
NOT_CLEAR = [0, 1, 3, 8, 9, 10]

groups = {}
for item in items:
    coefficients = tuple(reflectance_coefficients(item, band) for band in BANDS)
    groups.setdefault(coefficients, []).append(item)

scenes = []
for coefficients, group in groups.items():
    ds = odc.stac.load(group, bands=BANDS + ["scl"], chunks={"x": 1024}, **grid)
    clear_sky = ds.scl.notnull() & ~ds.scl.isin(NOT_CLEAR)  # a missing class is not clear
    clear = ds[BANDS].where(clear_sky)  # mask first: SCL holds class codes
    for band, (scale, offset) in zip(BANDS, coefficients):
        valid = clear[band].where(ds[band] != 0)  # the band's NoData, whatever SCL says
        # Then convert. Shift, then scale: in float32, DN * scale + offset makes DN 1000
        # at offset -0.1 into -7e-9, not 0, and the guards below then treat the same
        # surface differently with and without an offset.
        clear[band] = (valid + offset / scale) * scale
    scenes.append(clear)
clean = xr.concat(scenes, dim="time").sortby("time")  # masked reflectance
```

For higher quality, use `s2cloudless` masks where available.

### Vegetation indices and band math

Compute indices on masked reflectance (`clean`, above), never on digital
numbers. xarray makes this trivial — no need for `gdal_calc.py` for anything
Python-side. Reflectance can be negative over dark surfaces: a negative band
gives an index outside −1 to 1, and a band sum near zero gives a huge one, and
either can win a maximum composite. Mask both, which also drops some very dark
pixels, such as deep water and shadow. On 2026-12-16, Earth Search's
`sentinel-2-l2a` had already clipped negative reflectance to 0.0001 in the
scenes checked, so the sign test cannot find those pixels there: use Collection
1 (`sentinel-2-c1-l2a`) when very dark surfaces matter. The threshold below is
a choice; report it with the results.

```python
import rioxarray  # registers .rio, used for the write below

MIN_BAND_SUM = 0.01  # reflectance; a choice to report, not a standard

def normalized_difference(a, b):
    """(a - b) / (a + b), masked where a band is negative or a + b < MIN_BAND_SUM."""
    total = a + b
    return ((a - b) / total).where((a >= 0) & (b >= 0) & (total >= MIN_BAND_SUM))

ndvi = normalized_difference(clean.nir, clean.red)        # vegetation
ndwi = normalized_difference(clean.green, clean.nir)      # open water (McFeeters)
mndwi = normalized_difference(clean.green, clean.swir16)  # open water, urban-resistant
ndmi = normalized_difference(clean.nir, clean.swir16)     # vegetation moisture (Gao NDWI)
ndbi = normalized_difference(clean.swir16, clean.nir)     # built-up

ndvi_max = ndvi.max(dim="time")
# The bands' NoData attribute (0) travels to ndvi_max, but 0 is a valid index value.
ndvi_max = ndvi_max.rio.write_nodata(float("nan"), encoded=False)
ndvi_max.rio.to_raster("ndvi_max.tif", driver="COG")
```

### Time-series reductions

Mask first, then composite: a median of unmasked scenes keeps persistent cloud, shadow and NoData.
A pixel that is clear in only one or two scenes still gets a slope, so mask
pixels with fewer clear observations than a minimum. The minimum is a choice,
like `MIN_BAND_SUM`; report it with the results.

```python
# Median over time of the masked reflectance (cloud-robust composite)
median = clean.median(dim="time")

# Anomaly vs long-term mean
anomaly = clean - clean.mean(dim="time")

# Linear trend per pixel. Dataset.polyfit names each output "<var>_polyfit_coefficients".
# On a datetime coordinate xarray fits against nanoseconds since 1970, so the raw slope
# is per nanosecond whatever the coordinate's resolution: rescale it.
NS_PER_YEAR = 365.25 * 86400 * 1e9
MIN_OBSERVATIONS = 3  # clear scenes per pixel; a choice to report, not a standard
ndvi = normalized_difference(clean.nir, clean.red).to_dataset(name="ndvi")  # helper above
enough = ndvi.ndvi.count(dim="time") >= MIN_OBSERVATIONS
fit = ndvi.polyfit(dim="time", deg=1)
ndvi_trend_per_year = fit.ndvi_polyfit_coefficients.sel(degree=1).where(enough) * NS_PER_YEAR
```

### Zonal statistics — use `exactextract`

`exactextract` is significantly faster than `rasterstats` and handles partial pixel coverage correctly (which matters for any AOI smaller than ~100 pixels).

```python
from exactextract import exact_extract
import geopandas as gpd

zones = gpd.read_file("zones.gpkg")
result = exact_extract(
    "ndvi.tif",
    zones,
    ops=["mean", "stdev", "min", "max", "count"],
    output="pandas",
)
zones = zones.join(result)
```

For pure raster-on-raster analytics (slope, viewshed, zonal stats), `xrspatial` (xarray-spatial) is recommended as it integrates natively with Dask and xarray.

In PostGIS:

```sql
SELECT z.id, (ST_SummaryStats(ST_Clip(r.rast, z.geom))).*
FROM zones z, rasters r
WHERE ST_Intersects(r.rast, z.geom);
```

### Raster correctness checklist

For operation-level laziness, explicit destination grids, bounded async COG
reads and executable examples, see [Processing Stack](processing.md#reprojection-and-materialization-boundaries).
Before computing indices or statistics:

* Confirm band names, units, scale/offset, and NoData from `gdalinfo` or STAC asset metadata, and apply scale and offset before computing indices (for Sentinel-2, see [reflectance from item metadata](#sentinel-2-reflectance-from-item-metadata)).
* Align mixed-resolution bands deliberately. Sentinel-2 B03/B04/B08 are 10m; B11 is 20m, so choose resampling intentionally before NDMI/MNDWI/NDBI.
* Keep categorical bands and masks on nearest-neighbor resampling.
* Preserve CRS and transform after xarray operations; verify `rio.crs`, `rio.transform()`, and output bounds.
* Avoid calling `.values` on large Dask-backed arrays. Check the graph after warping/clipping and at reductions/writes; opening with chunks does not guarantee lazy processing. Budget source tiles, output chunks, masks, intermediates and worker concurrency. Sample training pixels or process by chunks.

### Classification

For land cover classification on raster stacks, scikit-learn fits well:

```python
import xarray as xr
from sklearn.ensemble import RandomForestClassifier

# Stack bands as features. For full scenes, sample pixels or train chunk-wise;
# do not materialize a continental stack with `.values`.
features = xr.concat([ds.B02, ds.B03, ds.B04, ds.B08], dim="band").transpose(..., "band")
X = features.values.reshape(-1, features.sizes["band"])  # only for small AOIs
X_train = ...  # sampled labelled pixels
y_train = ...  # from labelled samples

clf = RandomForestClassifier(n_estimators=100).fit(X_train, y_train)
y_pred = clf.predict(X)
classified = y_pred.reshape(features.shape[:-1])
```

For deep learning on EO data, **TorchGeo** ships pretrained models on Sentinel-2 and Landsat. **segment-geospatial** (samgeo) wraps Segment Anything for satellite imagery — useful for footprint extraction.

## Terrain & hydrology

`gdaldem` covers basics; **WhiteboxTools** is the comprehensive open suite. **GRASS** has the deepest hydrology routines.

For global elevation point queries, elevation profiles in apps, or 3D terrain rendering, prefer prebuilt elevation APIs/terrain tiles when they meet accuracy and licensing needs. See `services-and-scale.md`.

### Quick terrain derivatives via GDAL

`gdaldem` assumes horizontal and vertical units match. Reproject a DEM in a geographic CRS (degrees) to a projected metric CRS before deriving slope or hillshade. Without that, GDAL before 3.11, or a DEM whose CRS is missing, treats degrees as metres and returns near-vertical slopes. A fixed `-s 111120` is right only near the equator; at 58°N it halves east–west gradients. GDAL 3.11+ derives the ratio from a geographic CRS, but its manual warns that results at high latitudes may still be wrong.

```bash
# A metric CRS for the area, here Estonia; nodata keeps the warped corners from becoming cliffs
gdalwarp -t_srs EPSG:3301 -r bilinear -dstnodata -9999 dtm_wgs84.tif dtm.tif
gdaldem slope dtm.tif slope.tif -compute_edges
gdaldem aspect dtm.tif aspect.tif
gdaldem hillshade dtm.tif hillshade.tif -z 1.0 -az 315 -alt 45
gdaldem TPI dtm.tif tpi.tif    # topographic position index
gdaldem roughness dtm.tif roughness.tif
```

### Whitebox Tools — broader analysis

```python
from whitebox import WhiteboxTools
wbt = WhiteboxTools()

wbt.fill_depressions("dtm.tif", "filled.tif")
wbt.d8_pointer("filled.tif", "d8.tif")
wbt.d8_flow_accumulation("d8.tif", "flowacc.tif", out_type="cells")
wbt.extract_streams("flowacc.tif", "streams.tif", threshold=1000)
wbt.watershed("d8.tif", "outlets.shp", "watersheds.tif")
```

### GRASS for serious hydrology

`r.watershed`, `r.terraflow`, `r.stream.extract` — all more rigorous than GDAL's basics. Run one-shot scripts with `grass --tmp-project dtm.tif --exec script.py`, which creates a temporary project in the DEM's CRS, or via the `grass-session` Python package. `--tmp-project` needs GRASS 8.4+; on 8.3 and older use `--tmp-location`, which 8.4+ still accepts with a deprecation warning.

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
r = requests.post("http://localhost:8002/route", json={
    "locations": [
        {"lat": 59.437, "lon": 24.754},  # Tallinn
        {"lat": 58.378, "lon": 26.729},  # Tartu
    ],
    "costing": "auto",
}).json()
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
G = ox.graph_from_place("Tallinn, Estonia", network_type="walk")
nodes, edges = ox.graph_to_gdfs(G)
```

> [!WARNING]
> `osmnx` builds the graph entirely in memory. It will crash for large regions like a whole country. For large network extracts, use `pyrosm` or parse PBFs with `pyosmium`.

For accessibility analysis (population within X minutes), use **pandana** (contraction hierarchies, very fast for many origins) or **r5py** (multi-modal with transit).

## Point cloud analytics

### Standard workflow

1. **Inspect** — `pdal info input.laz --stats` — confirm classification status, density, extent.
2. **Classify ground** if not already — PDAL `filters.smrf` (Simple Morphological Filter) is the standard.
3. **Extract DTM** — ground points → raster minimum or TIN.
4. **Extract DSM** — all returns → raster maximum.
5. **Compute CHM** — DSM − DTM = canopy height model.
6. **Per-feature heights** — zonal statistics of CHM over building footprints.

### Building height per footprint (concrete recipe)

```bash
# 1. Generate DTM (ground only, 1m resolution)
pdal pipeline dtm-pipeline.json    # uses filters.smrf + writers.gdal min

# 2. Generate DSM (all returns)
pdal pipeline dsm-pipeline.json    # writers.gdal max

# 3. CHM
gdal_calc.py -A dsm.tif -B dtm.tif --outfile=chm.tif --calc="A-B"

# 4. Median CHM per building footprint
exactextract -p buildings.gpkg -r chm.tif -s "median" \
  -o buildings_with_height.gpkg
```

### Voxel city models for microclimate simulation

When the deliverable is a gridded 3D city model (buildings, tree canopy, land cover and terrain as voxels) for a microclimate simulator such as ENVI-met, PALM or CityLES, or a first shadow / sky-view map of a few blocks, **VoxelCity** (installed and imported as `voxcity`) builds and exports it on CPU, and its OpenStreetMap and open-raster sources need no account. It is an assembler, not a height source: where LiDAR heights exist, derive them with the recipe above and feed them in. Do not use it for parcel-level solar yield or as evidence of building heights.

* **Pin the inputs yourself.** Its own downloads query live services, cache responses without expiry, and the saved model keeps source names only: no snapshot date, licence or version. For reproducible work build the footprint, land-cover, terrain and canopy inputs from pinned sources and voxelise those; record every source and its licence in the project, since each fetched dataset has its own and automatic source choice can pick a non-commercial one.
* **Missing heights become a fixed default.** Footprints without a height or level count get one default height, or no volume at all in the lower-level functions. Count them, replace them from surveyed data where possible, and report the share.
* **Sources behind an Earth Engine login fail soft.** Without credentials the run still succeeds with flat terrain or no canopy, and the saved model names the source that was requested. Name every source explicitly and check that terrain and canopy are not constant.
* **The grid is geographic, not national.** Cells are metric but aligned to true north from the south-west corner, indexed north, east, up; they do not line up with rasters on a projected national grid. A surface model used as terrain already contains the buildings.
* **Coarse voxels overstate built area.** A cell can count as building when a footprint covers only part of it. Compare built area with the source footprints before reporting density, and choose the voxel size for the simulator, not for speed.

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

## Quick selection guide

| Question shape | Tool |
|---|---|
| "How many X within Y of Z?" | DuckDB or PostGIS spatial join |
| "Hotspots / clusters of X?" | DBSCAN (small), H3 aggregation (large), PySAL LISA (statistical) |
| "Building form, plots, street-network structure?" | momepy on projected, cleaned footprints and split street segments |
| "Time-series of vegetation / water / built-up?" | xarray + odc.stac on Sentinel-2 |
| "Travel time / accessibility?" | Valhalla, OSRM, or r5py |
| "Statistics per zone?" | exactextract (fast) or PostGIS ST_SummaryStats |
| "Slope / aspect / hillshade?" | gdaldem |
| "Watershed / flow accumulation?" | WhiteboxTools or GRASS |
| "Building heights from LiDAR?" | PDAL + exactextract over CHM |
| "Voxel 3D city model for a microclimate simulator?" | VoxelCity on pinned inputs |
| "Land cover classification?" | scikit-learn or TorchGeo on Sentinel stacks |
