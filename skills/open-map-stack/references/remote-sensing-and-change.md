# Remote Sensing, Raster Analytics & Change Detection

Concrete patterns for optical and SAR satellite preprocessing, reflectance
calibration, cloud masking, multi-date change detection, spectral indices,
time-series reductions, and zonal statistics.

See also:
* [Analytics](analytics.md) — vector analytics, routing/isochrones, mobility and GPS trajectories
* [Spatial Statistics, Geostatistics, MCDA & Machine Learning](spatial-statistics-and-ml.md) — spatial autocorrelation, kriging, suitability modeling, and spatial block CV
* [Terrain, Hydrology & Point Clouds](terrain-and-point-clouds.md) — DEM hygiene, terrain derivatives, hydrology, and LiDAR/point clouds
* [Processing Stack](processing.md) — lazy xarray/Dask execution and reprojection boundaries
* [Sentinel-2 L2A imagery](sentinel-2-imagery.md) — reflectance from item metadata, cloud masking, comparable dates, vegetation indices, and time-series reductions
* [Raster grids and zonal statistics](raster-grids-and-zonal.md) — resampling, count/class-area regridding, zonal statistics with `exactextract`, and the raster correctness checklist

## Raster analytics

Sentinel-2 L2A work is in [Sentinel-2 L2A imagery](sentinel-2-imagery.md). For higher quality,
use `s2cloudless` masks where available, in addition to the
[Sentinel-2 cloud masking](sentinel-2-imagery.md#cloud-masking-for-sentinel-2).

### Landsat Collection 2 and SAR notes

* **Landsat Collection 2 Level-2:** read scale and offset from item metadata (`reflectance = DN * 0.0000275 - 0.2` for standard optical surface-reflectance bands) and decode `QA_PIXEL` bitfields to mask cloud, cloud shadow, and cirrus before computing indices. Never mix top-of-atmosphere (L1C/L1TP) and surface reflectance (L2A/L2SP) scenes in one composite or comparison.
* **SAR (Sentinel-1 GRD):** preprocess before analysis (orbit file → thermal noise removal → radiometric calibration to σ⁰ → Range-Doppler terrain correction with a DEM → speckle filtering such as Lee/Refined Lee), and analyze filtered σ⁰, never unfiltered backscatter. The scale depends on the operation:
  * **Averages in linear power.** For temporal mean composites, mean backscatter over an area or period, and resampling, average σ⁰ in linear power and convert the result to dB afterwards (`10·log10(mean σ⁰)`). Averaging dB values gives the geometric mean of power instead: powers 1 and 100 average to 17.0 dB in linear power, but their dB values (0 and 20) average to 10 dB.
  * **Change as a log ratio in dB.** For change detection, subtract dB values: `dB₂ − dB₁ = 10·log10(σ⁰₂ / σ⁰₁)` is the log ratio, which treats a doubling the same at any brightness.
  * State the scale of every reported statistic.

### Multi-date change detection and comparability

Separate genuine surface change from four impostors — misregistration, radiometric/baseline drift, phenology, and classification error — before reporting changed area:

* **Comparability and season:** check sensor, processing level and baseline, co-registration, a mutual valid mask and matched seasons as in [comparable dates](sentinel-2-imagery.md#comparable-dates); the same rules apply to other sensors.
* **Defensible thresholding and sensitivity:** choose change thresholds explicitly (`μ ± k·σ`, Otsu when bimodal, or supervised calibration on labeled change/no-change samples), never by eye. Report changed area at `k - 0.5` and `k + 0.5` — if the conclusion flips, report the detection as fragile.
* **Post-classification comparison (PCC):** classification errors compound across dates. Avoid differencing two independently produced legacy maps; use one consistent classifier and legend across dates, apply a consistent minimum mapping unit, and inspect the full **from→to transition matrix** (physically impossible transitions reveal classification error).
* **Per-pixel trends and multiple testing:** for dense time series, prefer robust monotonic trend estimators (Mann-Kendall + Sen's slope) masked by minimum valid observations, and apply multiple-testing control (FDR) across pixels before mapping "significant" trends.
* **Error-adjusted area estimation (Olofsson protocol):** change is typically rare, so raw changed-pixel counts from a map are biased area estimates. Validate with **stratified sampling** (change/no-change or per-transition strata), report per-class user's and producer's accuracy, and report **error-adjusted area estimates with confidence intervals**.
* **Project manifest wiring:** in a reproducible project, declare `sources.<k>.observation` (`sensor`, `processing_level`, `processing_baseline`, `acquired_at`, and `harmonized`/`offset_handled`/`allow_cross_season` only when justified) on every compared EO source so `openmapstack verify` automatically runs `methodology.eo_scenes_comparable`, and declare `presentation.map.series` for multi-date panels so `presentation.map_series_shared_breaks` enforces shared class breaks (see [project-spec.md](project-spec.md)).

### Zonal statistics

In Python, use `exactextract` as in [zonal statistics](raster-grids-and-zonal.md#zonal-statistics--use-exactextract). `exactextract` is significantly faster than `rasterstats` and handles partial pixel coverage correctly (which matters for any AOI smaller than ~100 pixels).

For pure raster-on-raster analytics (slope, viewshed, zonal stats), `xrspatial` (xarray-spatial) is recommended as it integrates natively with Dask and xarray.

In PostGIS:

```sql
SELECT z.id, (ST_SummaryStats(ST_Clip(r.rast, z.geom))).*
FROM zones z, rasters r
WHERE ST_Intersects(r.rast, z.geom);
```
