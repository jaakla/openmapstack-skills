# Remote Sensing, Raster Analytics & Change Detection

Concrete patterns for optical and SAR satellite preprocessing, reflectance
calibration, cloud masking, multi-date change detection, spectral indices,
time-series reductions, and zonal statistics.

See also:
* [Analytics](analytics.md) — vector analytics, routing/isochrones, mobility and GPS trajectories
* [Spatial Statistics, Geostatistics, MCDA & Machine Learning](spatial-statistics-and-ml.md) — spatial autocorrelation, kriging, suitability modeling, and spatial block CV
* [Terrain, Hydrology & Point Clouds](terrain-and-point-clouds.md) — DEM hygiene, terrain derivatives, hydrology, and LiDAR/point clouds
* [Processing Stack](processing.md) — lazy xarray/Dask execution, reprojection boundaries, and count/class-area regridding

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
rule out), then convert the remaining pixels to reflectance. After the
conversion, 0 is a valid reflectance and masked pixels are NaN, so make NaN the
bands' NoData: a file written with the digital numbers' NoData 0 masks true
zeros and reads cloudy pixels back as valid. Load the items that share
coefficients together, all on one explicit grid, so that each load converts
with one scale and offset:

```python
import rioxarray  # registers .rio, used to set NoData below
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
        # 0 is a reflectance now and masked pixels are NaN: NaN, not 0, is the NoData.
        # The loader set "nodata" to 0, and odc-geo reads it before rioxarray's "_FillValue":
        # set both.
        clear[band] = clear[band].rio.write_nodata(float("nan"), encoded=False).assign_attrs(nodata=float("nan"))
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
* **Project manifest wiring:** in a reproducible project, declare `sources.<k>.observation` (`sensor`, `processing_level`, `processing_baseline`, `acquired_at`, and `harmonized`/`offset_handled`/`allow_cross_season` only when justified) on every compared EO source so `openmapstack verify` automatically runs `methodology.eo_scenes_comparable`, and declare `presentation.map.series` for multi-date panels so `presentation.map_series_shared_breaks` enforces shared class breaks (see [project-spec.md](project-spec.md)).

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
# Set NaN as NoData where the file is written: 0 is a valid index value, and whether
# a reduction keeps the bands' NoData attribute depends on xarray's keep_attrs.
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

### Earth Engine vs local STAC/COG processing

Default to open, locally auditable STAC + COG workflows (`odc-stac`, `rioxarray`, Dask) whenever the area and archive fit local or cloud-VM compute, or when reproducibility and open-stack portability are primary. Decide between server-side **Google Earth Engine (GEE)** and local processing on six factors — and when the choice is balanced, state the deciding factor rather than defaulting blindly:

1. **Archive extent and duration** — multi-year regional/continental stacks favor server-side compositing; single scenes or city-scale studies belong local.
2. **Algorithm expressibility** — masks, reducers, and band math fit server-side graphs; custom Python solvers, specialized geospatial libraries, or arbitrary per-pixel iteration belong local.
3. **Data locality and sensitivity** — restricted, private, or offline datasets cannot be uploaded and stay local regardless of scale.
4. **Interactive vs batch execution** — long server-side reductions exceed interactive timeouts and must be designed as batch exports from the start.
5. **Export volume** — returning compact zonal tables or aggregated summaries favors server-side compute; pulling full-resolution multi-date stacks for local reprocessing cancels the advantage.
6. **Reproducibility cost** — server-side catalogs and defaults evolve without leaving a local byte trace; state this trade-off explicitly whenever recommending GEE.

When a user explicitly chooses GEE, enforce these server-side correctness and provenance rules:

* **Respect the deferred server graph:** never run Python `if`/`for` logic over server-side objects or call `.getInfo()` inside a loop — use server-side `.map()` and filters, probe with small `.first()`/`.limit()` inspections, and move non-trivial outputs to batch exports (`Export.image` / `Export.table`).
* **Always set explicit `scale` and `crs` (or `crsTransform`):** implicit scales can inherit map zoom level and silently compute coarse statistics. Inspect the collection's nominal scale before reducing, avoid `bestEffort=True` in analytical reductions (prefer raising `tileScale` or exporting), and state whether reducers are weighted or unweighted at polygon edges.
* **Mask and calibrate before reducing:** apply cloud/shadow masks and sensor scale/offset factors before compositing or computing indices, mask per-pixel trends by minimum valid observation count, and use spatial block splits (never random point splits) for server-side classification.
* **Emit a sidecar provenance record beside every export:** write a JSON sidecar recording live-verified catalog collection asset IDs and versions, date/spatial filters, mask method and thresholds, reducer parameters (`scale`, `tileScale`, `crsTransform`), export parameters/task ID, run date, and API client version. Verify at least one exported zonal statistic locally against the downloaded raster to catch scale or masking discrepancies.

### Raster correctness checklist

For operation-level laziness, explicit destination grids, bounded async COG
reads and executable examples, see [Processing Stack](processing.md#reprojection-and-materialization-boundaries).
Before computing indices or statistics:

* Confirm band names, units, scale/offset, and NoData from `gdalinfo` or STAC asset metadata, and apply scale and offset before computing indices (for Sentinel-2, see [reflectance from item metadata](#sentinel-2-reflectance-from-item-metadata)).
* Align mixed-resolution bands deliberately. Sentinel-2 B03/B04/B08 are 10m; B11 is 20m, so choose resampling intentionally before NDMI/MNDWI/NDBI.
* Keep categorical bands and masks on nearest-neighbor resampling.
* Preserve CRS and transform after xarray operations; verify `rio.crs`, `rio.transform()`, and output bounds.
* Avoid calling `.values` on large Dask-backed arrays. Check the graph after warping/clipping and at reductions/writes; opening with chunks does not guarantee lazy processing. Budget source tiles, output chunks, masks, intermediates and worker concurrency. Sample training pixels or process by chunks.
