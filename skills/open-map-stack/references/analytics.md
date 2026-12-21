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

### Hotspot detection and spatial statistics

Spatial data violate independence assumptions, so standard tests overstate significance. Always inspect spatial weights and islands, test global autocorrelation before mapping local clusters, and correct for multiple testing before highlighting local hotspots:

```python
import numpy as np
from libpysal.weights import Queen
from esda.moran import Moran, Moran_Local

w = Queen.from_dataframe(gdf, use_index=True)
if w.islands:
    # Unconnected units (islands) distort or break spatial statistics; switch to KNN or document exclusions.
    raise ValueError(f"Spatial weights contain {len(w.islands)} island(s): {w.islands}")
w.transform = "r"

# 1. Global test first (permutation inference, >= 999 permutations)
mi = Moran(gdf["rate_per_1k"], w, permutations=999)

# 2. Local clusters (LISA) with Benjamini-Hochberg FDR multiple-testing control
li = Moran_Local(gdf["rate_per_1k"], w, permutations=999)
n = len(li.p_sim)
order = np.argsort(li.p_sim)
ranks = np.empty(n, dtype=int)
ranks[order] = np.arange(1, n + 1)
p_fdr = np.minimum.accumulate((li.p_sim[order] * n / np.arange(1, n + 1))[::-1])[::-1]
gdf["lisa_p_fdr"] = np.clip(p_fdr[ranks - 1], 0.0, 1.0)
gdf["lisa_q"] = np.where(gdf["lisa_p_fdr"] < 0.05, li.q, 0)  # 0=ns, 1=HH, 2=LH, 3=LL, 4=HL
```

Methodological rules:

* **Rates, not raw counts:** for population-based phenomena, compute rates or densities rather than raw counts; apply Empirical Bayes smoothing when small-population units create noisy extreme rates.
* **Weights and MAUP sensitivity:** report the weights definition, parameters, and island handling, and test sensitivity against one alternative weights matrix `W`. When zone boundaries are a choice (grids, districts), test one alternative aggregation level and disclose modifiable areal unit effects (MAUP).
* **Spatial regression:** fit OLS first and inspect residual Moran's I and Lagrange Multiplier (LM) diagnostics before selecting a spatial lag (SAR), spatial error (SEM), or local (GWR/MGWR) model. In SAR, coefficients are not direct marginal effects — report direct and indirect (spillover) effects; in SEM, spatial dependence is nuisance correlation rather than spillover. Report residual Moran's I on the final model; autocorrelated residuals mean the model is still misspecified.

### Geostatistics and spatial interpolation

Use interpolation when estimating a continuous surface from scattered point measurements (stations, wells, soundings) — not for point-density heatmaps or zonal aggregation.

* **Pre-interpolation hygiene:** work in a projected metric CRS; map and resolve duplicate coordinates (identical locations make kriging matrices singular); inspect skewness (apply log or normal-score transforms when needed, and account for back-transform bias rather than naive `exp()`); check for deterministic spatial trends or strong covariates (prefer universal or regression kriging over ordinary kriging when present).
* **Variogram modeling:** treat the variogram as a modeling step, not an uninspected auto-fit. Use a max lag around half the domain diameter with ≥ 30 pairs per bin, check directional variograms for anisotropy, and report nugget, sill, and range. A nugget near the sill means the data barely support spatial interpolation — state that instead of shipping a misleading surface.
* **Deliver uncertainty alongside prediction:** ordinary/universal/regression kriging must ship **both** the prediction raster and the kriging standard-deviation (or variance) companion raster. Mask or flag cells beyond the variogram range or sample hull so extrapolation is never presented at the same confidence as supported areas.
* **Honest validation:** compare against a simple baseline (global mean or IDW — note IDW provides no error model and bullseyes around extremes). Report leave-one-out CV (`ME`, `RMSE`, and standardized RMSE ≈ 1 to verify variance calibration) and, when samples are clustered, spatial block CV as well.

### Multi-criteria suitability (MCDA)

A suitability map without explicit constraints, checked weights, and sensitivity testing is an unverified opinion.

* **Separate hard constraints from weighted factors:** legal exclusions, water bodies, protected areas, or hard slope limits are binary masks (`0`/`1`) multiplied at the end — never heavily weighted factors that still allow forbidden sites to score moderately well.
* **Common grid and explicit direction:** align all factor rasters to one CRS, extent, cell size, and snap grid (nearest-neighbor for categorical layers, bilinear for continuous). Standardize to a common scale (`0–1`) and explicitly verify each criterion's polarity (e.g., lower slope = higher suitability, shorter road distance = higher suitability); direction inversions are silent killers.
* **AHP consistency gate:** when eliciting pairwise weights via Analytic Hierarchy Process (AHP), compute the principal eigenvector and consistency ratio (`CR`). **Refuse weights with `CR >= 0.10`** — identify the discordant comparisons and require revision before mapping, and report the full comparison matrix, weights, `λ_max`, and `CR`. Aggregate multi-expert matrices by geometric mean before computing weights.
* **Mandatory sensitivity analysis:** perturb each criterion weight (e.g., ±20% one-at-a-time, renormalized) or run stakeholder weight scenarios, and report the share of area that changes suitability class plus a stability map of cells that remain consistent across perturbations.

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

For higher quality, use `s2cloudless` masks where available. Report the percentage of valid (clear) pixels retained per scene, and exclude scenes with very low valid coverage (for example below ~60%) rather than letting sparse residual fragments bias composites. For snow-free vegetation work, also exclude SCL class `11` (snow/ice) when seasonal snow is a confounder.

### Landsat Collection 2 and SAR notes

* **Landsat Collection 2 Level-2:** read scale and offset from item metadata (`reflectance = DN * 0.0000275 - 0.2` for standard optical surface-reflectance bands) and decode `QA_PIXEL` bitfields to mask cloud, cloud shadow, and cirrus before computing indices. Never mix top-of-atmosphere (L1C/L1TP) and surface reflectance (L2A/L2SP) scenes in one composite or comparison.
* **SAR (Sentinel-1 GRD):** preprocess before analysis (orbit file → thermal noise removal → radiometric calibration to σ⁰ → Range-Doppler terrain correction with a DEM → speckle filtering such as Lee/Refined Lee), and analyze filtered σ⁰, never unfiltered backscatter. The scale depends on the operation:
  * **Averages in linear power.** For temporal mean composites, mean backscatter over an area or period, and resampling, average σ⁰ in linear power and convert the result to dB afterwards (`10·log10(mean σ⁰)`). Averaging dB values gives the geometric mean of power instead: powers 1 and 100 average to 17.0 dB in linear power, but their dB values (0 and 20) average to 10 dB.
  * **Change as a log ratio in dB.** For change detection, subtract dB values: `dB₂ − dB₁ = 10·log10(σ⁰₂ / σ⁰₁)` is the log ratio, which treats a doubling the same at any brightness.
  * State the scale of every reported statistic.

### Multi-date change detection and comparability

Separate genuine surface change from four impostors — misregistration, radiometric/baseline drift, phenology, and classification error — before reporting changed area:

* **Comparability preconditions:** verify matching sensor, matching processing level (surface reflectance, never TOA vs BOA), matching processing baseline (or harmonized collection; see [reflectance from item metadata](#sentinel-2-reflectance-from-item-metadata)), and sub-pixel co-registration (half a pixel of shift creates edge-shaped phantom change). Intersect cloud/shadow masks across all compared dates so only mutually valid pixels are analyzed, and report the mutually valid overlap percentage.
* **Phenology / season mismatch:** do not report a defensible two-date changed-hectares claim from mismatched seasons (for example May vs September vegetation scenes measure seasonality, not deforestation). Withhold the area claim and require matched-season scenes, seasonal composites, or a season-aware time-series method (BFAST/LandTrendr/CCDC family).
* **Defensible thresholding and sensitivity:** choose change thresholds explicitly (`μ ± k·σ`, Otsu when bimodal, or supervised calibration on labeled change/no-change samples), never by eye. Report changed area at `k - 0.5` and `k + 0.5` — if the conclusion flips, report the detection as fragile.
* **Post-classification comparison (PCC):** classification errors compound across dates. Avoid differencing two independently produced legacy maps; use one consistent classifier and legend across dates, apply a consistent minimum mapping unit, and inspect the full **from→to transition matrix** (physically impossible transitions reveal classification error).
* **Per-pixel trends and multiple testing:** for dense time series, prefer robust monotonic trend estimators (Mann-Kendall + Sen's slope) masked by minimum valid observations, and apply multiple-testing control (FDR) across pixels before mapping "significant" trends.
* **Error-adjusted area estimation (Olofsson protocol):** change is typically rare, so raw changed-pixel counts from a map are biased area estimates. Validate with **stratified sampling** (change/no-change or per-transition strata), report per-class user's and producer's accuracy, and report **error-adjusted area estimates with confidence intervals**.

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

### Classification and spatial machine learning

Spatial observations are autocorrelated: adjacent pixels, chips, or polygons are near-duplicates. **Never evaluate a spatial predictive model with a random train/test split** — random splits leak nearby observations across train and test sets and inflate accuracy/IoU dramatically.

```python
import geopandas as gpd
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import f1_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

# 1. Assign spatial block IDs in a projected metric CRS (block_m >= autocorrelation range).
#    Use centroids so this works for both point and polygon training samples.
block_m = 5_000
pts = samples.to_crs(analysis_crs).geometry.centroid
samples["block_id"] = (
    np.floor(pts.x / block_m).astype(int).astype(str)
    + "_"
    + np.floor(pts.y / block_m).astype(int).astype(str)
)

# 2. Fit all preprocessing (scalers/encoders/imputers) inside the CV pipeline on train folds only.
pipe = Pipeline([
    ("scale", StandardScaler()),
    ("clf", RandomForestClassifier(n_estimators=100, random_state=42)),
])
X = samples[feature_cols].to_numpy()
y = samples["label"].to_numpy()

fold_scores = []
for train_idx, test_idx in GroupKFold(n_splits=5).split(X, y, groups=samples["block_id"]):
    pipe.fit(X[train_idx], y[train_idx])
    fold_scores.append(f1_score(y[test_idx], pipe.predict(X[test_idx]), average="macro"))
```

Rules for spatial ML and Earth-observation deep learning:

* **Baseline first:** run a simple baseline (e.g., Random Forest on spectral bands + indices, or a calibrated index threshold) before reaching for deep learning. Characterize label count, labeled area, geographic spread, and class imbalance before choosing an architecture.
* **Leakage audit:** split by geographic block, scene, or region (`GroupKFold` / `StratifiedGroupKFold`); for spatio-temporal tasks, block in both space and time. Verify zero spatial overlap between train and test chips or polygons, and document block size and fold assignments.
* **Metrics and error maps:** report per-class F1/IoU (not overall accuracy alone, which hides rare-class failure), cross-fold uncertainty (`mean ± std` or CI), and a **spatial error map** showing where misclassifications cluster. For large-area classification area totals, apply stratified error-adjusted area estimation rather than counting raw predicted pixels.
* **Raster inference hygiene:** for large scenes, predict by chunks rather than materializing a full stack with `.values`. For deep learning (e.g., **TorchGeo**, **segment-geospatial**), run sliding-window inference with 25–50% overlap and center-crop or feathered blending to avoid tile seams, preserve the source geotransform and CRS on write, and evaluate metrics *after* post-processing (sieving, polygon regularization).

## Terrain & hydrology

`gdaldem` covers basics; **WhiteboxTools** is the comprehensive open suite. **GRASS** has the deepest hydrology routines.

For global elevation point queries, elevation profiles in apps, or 3D terrain rendering, prefer prebuilt elevation APIs/terrain tiles when they meet accuracy and licensing needs. See `services-and-scale.md`.

### DEM hygiene before terrain or hydrology

* **DTM vs DSM:** use a bare-earth **DTM** for hydrology, drainage, and terrain slope — a **DSM** (canopy and buildings) routes modeled streams over treetops and roofs. Conversely, use a **DSM** (or DTM + feature heights) for viewshed and solar/shadow analysis; a bare-earth viewshed overstates visibility wherever trees or buildings block sightlines.
* **NoData and voids:** identify and mask explicit NoData values (`-9999`, `-32768`, `3.4e38`) so they never enter statistics or conditioning as deep pits. Fill data voids before hydrological conditioning and record filled areas.
* **Horizontal and vertical units:** reproject geographic DEMs to a projected metric CRS matching vertical units (metres) before computing slope, curvature, or flow. Report cell size with slope statistics (coarser grids flatten steep terrain).
* **Circular aspect:** aspect is angular (`0°–360°`) — never take an arithmetic mean (`350°` and `10°` average to south, not north). Use vector averaging (`atan2(mean(sin(θ)), mean(cos(θ)))`) and mask flat cells (undefined aspect) instead of encoding them as `0°`.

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

Hillshade is a cartographic backdrop, never an analytical input. For viewsheds beyond ~5 km, enable earth curvature and atmospheric refraction correction and declare observer and target heights explicitly.

### Whitebox Tools — hydrological conditioning and watersheds

Condition in order: **fill voids → breach depressions first → fill only remaining pits → flow direction → flow accumulation → streams → snap pour points → watersheds.**

```python
import tempfile
from pathlib import Path

import geopandas as gpd
from whitebox import WhiteboxTools

wbt = WhiteboxTools()

# 1. Breach barriers (road embankments/culverts) before filling remaining sinks
wbt.breach_depressions_least_cost("dtm.tif", "breached.tif", dist=25)
wbt.fill_depressions("breached.tif", "filled.tif")

# 2. D8 flow direction and accumulation (use D-infinity / MFD for hillslope dispersal / TWI)
wbt.d8_pointer("filled.tif", "d8.tif")
wbt.d8_flow_accumulation("d8.tif", "flowacc.tif", out_type="cells")

# 3. Stream threshold is a modeling choice: calibrate against mapped streams and test alternatives
wbt.extract_streams("flowacc.tif", "streams.tif", threshold=1000)

# 4. Snap pour points to the modeled stream channel before delineating watersheds.
#    These two tools read and write vector data as Shapefile only, so keep the outlets
#    in the project GeoPackage and give the tools a temporary Shapefile copy.
#    The outlets must be in the DTM's CRS: snap_dist is in its map units.
outlets = gpd.read_file("outlets.gpkg", layer="outlets")  # integer outlet_id
with tempfile.TemporaryDirectory() as tmp:
    pour_pts = str(Path(tmp) / "outlets.shp")
    snapped = str(Path(tmp) / "snapped_outlets.shp")
    outlets[["outlet_id", "geometry"]].to_file(pour_pts)
    wbt.jenson_snap_pour_points(pour_pts, "streams.tif", snapped, snap_dist=30.0)
    wbt.watershed("d8.tif", snapped, "watersheds.tif")
    # Watershed value n is the area draining to record n (1-based) of the snapped
    # file, which keeps the order and outlet_id of `outlets`. Keep it in the GeoPackage.
    gpd.read_file(snapped).to_file("outlets.gpkg", layer="snapped_outlets")
```

Traps to flag and verify:

* **Pure filling across road embankments** creates large artificial flat lakes with arbitrary flow paths — prefer least-cost breaching first, and do not blindly condition away genuine closed basins (karst, prairie potholes, reservoirs); model real sinks explicitly and disclose them.
* **Unsnapped pour points** routinely land one cell off the modeled channel and silently produce a 1–3 cell "watershed". Always snap pour points, inspect the snap distances, and cross-check delineated watershed areas against authoritative basin boundaries and stream overlays on imagery.
* **Pour points in another vector format:** WhiteboxTools reads vector input as Shapefile only. `watershed` opens any pour-point path that does not end in `.shp` as a raster, so a GeoPackage path is not read as points. Convert to a temporary Shapefile, as above.
* **Arbitrary stream thresholds:** never present a single accumulation threshold as "the" stream network without calibrating against a reference hydrography layer or showing threshold sensitivity.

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
> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with `pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into GeoDataFrames or a graph.

For accessibility analysis (population within X minutes), use **pandana** (contraction hierarchies, very fast for many origins on a static network; it snaps points by planar distance, so pass projected coordinates, and check its licence before using it in a hosted service) or **r5py** (multi-modal with transit).

## Point cloud analytics

### Standard workflow

1. **Inspect** — `pdal info input.laz --summary` (and `--stats`) — record point count, point density (pts/m²), horizontal **and vertical** CRS/datum, return structure, and whether vendor classification is present. Never assume CRS or trust vendor ground classification blindly (audit 2–3 cross-sections over dense canopy, bridges, and steep slopes).
2. **Denoise before ground classification** — run `filters.outlier` (statistical/radius) *before* `filters.smrf` or CSF. Low noise points below true ground corrupt morphological ground filters.
3. **Tile with buffers** — for large point-cloud collections, process tiles with an overlap buffer (~2× filter/window radius) and drop the buffer on write so tile-edge seams do not appear in derivatives.
4. **Extract DTM** — ground points (`Classification[2:2]`) → TIN or raster minimum. Match output resolution to point density (`resolution >= ~1 / sqrt(density)`); do not fabricate a 0.5 m DTM from 1 pt/m² returns.
5. **Extract DSM** — first returns / highest-point binning (never last returns).
6. **Compute CHM** — `max(DSM - DTM, 0)` (clamp negative values to 0); for forestry canopies, use a pit-free CHM algorithm to avoid within-crown pits.
7. **Per-feature heights** — zonal statistics of HAG/CHM over building footprints (e.g., p90 roof HAG or median CHM).

### Vertical datum and sensor discipline

* **Resolve, transform, and write the vertical datum into output metadata:** ellipsoidal and orthometric heights differ by the local geoid undulation (tens of metres in many regions). Stating the vertical datum in prose is insufficient — write the compound/vertical CRS, the **geoid model name and version** (e.g., EGM2008, GEOID18), and the transformation pipeline into the file header (LAS/LAZ VLR, GeoTIFF CRS) or a machine-readable sidecar alongside the output. Never publish an elevation-change or subsidence claim across acquisitions with unresolved vertical datums.
* **Photogrammetric (SfM) clouds are not LiDAR:** drone SfM point clouds lack multi-return canopy penetration (a "DTM" over forest is a canopy surface), carry correlated noise, and can exhibit doming from camera calibration error. Always declare the sensor type and never apply LiDAR penetration or return-number claims to SfM clouds.

### Building height per footprint (concrete recipe)

```bash
# 1. Inspect header, density, horizontal & vertical CRS
pdal info input.laz --summary

# 2. Generate DTM (denoise with filters.outlier BEFORE filters.smrf, resolution supported by density)
pdal pipeline dtm-pipeline.json    # filters.outlier -> filters.smrf -> range[2:2] -> writers.gdal

# 3. Generate DSM (first returns / max elevation)
pdal pipeline dsm-pipeline.json    # filters.outlier -> writers.gdal max

# 4. CHM clamped at >= 0 (use pit-free CHM for forestry canopies)
gdal_calc.py -A dsm.tif -B dtm.tif --outfile=chm.tif --calc="maximum(A-B, 0)"

# 5. Median CHM per building footprint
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

### Observed GPS trajectories and privacy

For observed timestamped movement tracks `(object_id, timestamp, x, y, [accuracy])` — distinct from hypothetical network routing — enforce CRS, time-base, cleaning order, and disclosure controls:

* **Projected CRS and UTC time base first:** reproject tracks to a metric CRS before applying any stop radius or speed threshold, and normalize timestamps to timezone-aware UTC (naive local times across DST boundaries silently add or drop an hour on dwell durations). Report fix count, time span, and median sampling interval per object before choosing parameters.
* **Cleaning order (report fixes in → out at each step):** deduplicate identical `(object_id, timestamp)` fixes → filter high-HDOP/low-accuracy fixes → iteratively filter physically impossible speeds for the mode → split trajectories at temporal gaps (e.g., > 5× median interval; never interpolate across tunnels or power-off gaps) → apply smoothing only *after* outlier removal.
* **Stops, map matching, and density bias:** run sensitivity checks (e.g., ±50%) on stop radius and minimum dwell duration; ensure stop diameter exceeds GPS noise. For road-referenced distance or street flows, HMM map-match first (and report match confidence and unmatched share) rather than summing raw jittery segments, which inflates path length. Distinguish trip-based density from raw fix-density (fixes overweight slow/dwelling objects).
* **Privacy and disclosure control (non-optional):** individual trajectories are personal data and are highly re-identifiable from home/work anchors. Aggregate before sharing (zones/cells with `>= k` distinct objects, suppressing cells `< k`, typically `k = 5–10`), truncate trip ends near residential origins/destinations, and never publish raw individual traces without explicit clearance. Record the anonymization method and threshold `k` in the deliverable.

## Quick selection guide

| Question shape | Tool |
|---|---|
| "How many X within Y of Z?" | DuckDB or PostGIS spatial join |
| "Hotspots / clusters / spatial regression?" | DBSCAN (small), H3 aggregation (large), PySAL Moran/LISA with FDR (statistical) |
| "Interpolate continuous surface from points?" | Ordinary/universal/regression kriging with variogram + SD uncertainty raster |
| "Site suitability / weighted overlay?" | Binary constraint mask + standardized factors + AHP (CR < 0.10) + sensitivity |
| "Building form, plots, street-network structure?" | momepy on projected, cleaned footprints and split street segments |
| "Time-series / change detection on satellite imagery?" | xarray + odc.stac on harmonized reflectance + Olofsson adjusted area |
| "Travel time / accessibility?" | Valhalla, OSRM, or r5py (see `mobility-analysis.md`) |
| "Observed GPS tracks / stops / OD flows?" | Projected metric CRS + UTC cleaning pipeline + k-anonymity aggregation |
| "Statistics per zone?" | exactextract (fast) or PostGIS ST_SummaryStats |
| "Slope / aspect / hillshade?" | gdaldem (projected metric DTM; circular aspect mean) |
| "Watershed / flow accumulation?" | WhiteboxTools (breach before fill + snapped pour points) or GRASS |
| "Building heights from LiDAR?" | PDAL (`filters.outlier` → `filters.smrf`, vertical datum recorded) + exactextract |
| "Voxel 3D city model for a microclimate simulator?" | VoxelCity on pinned inputs |
| "Land cover classification / spatial ML?" | scikit-learn or TorchGeo with spatial block CV (`GroupKFold`) |
