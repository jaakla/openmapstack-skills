# Spatial Statistics, Geostatistics, MCDA & Machine Learning

Statistical and predictive spatial workflows where independence assumptions fail:
autocorrelation and hotspot testing, geostatistical interpolation, multi-criteria
suitability analysis, and spatial machine learning.

See also:
* [Analytics](analytics.md) — vector joins, H3 pre-aggregation, clustering, urban form, routing, and mobility
* [Remote Sensing, Raster Analytics & Change Detection](remote-sensing-and-change.md) — reflectance calibration, change detection, and error-adjusted area estimation
* [Terrain, Hydrology & Point Clouds](terrain-and-point-clouds.md) — DEM hygiene, terrain derivatives, hydrology, and LiDAR workflows

## Hotspot detection and spatial statistics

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
* **Project manifest wiring:** on local hotspot/LISA outputs in `project.yaml`, declare `analysis_type: local_spatial_stats` (and `check_metric_units: true` when reporting metric columns) so `openmapstack verify` automatically runs `methodology.<output>.local_stats_multiplicity_corrected` and `geodata.<output>.metric_column_units_explicit` (see [project-spec.md](project-spec.md)).

## Geostatistics and spatial interpolation

Use interpolation when estimating a continuous surface from scattered point measurements (stations, wells, soundings) — not for point-density heatmaps or zonal aggregation.

* **Pre-interpolation hygiene:** work in a projected metric CRS; map and resolve duplicate coordinates (identical locations make kriging matrices singular); inspect skewness (apply log or normal-score transforms when needed, and account for back-transform bias rather than naive `exp()`); check for deterministic spatial trends or strong covariates (prefer universal or regression kriging over ordinary kriging when present).
* **Variogram modeling:** treat the variogram as a modeling step, not an uninspected auto-fit. Use a max lag around half the domain diameter with ≥ 30 pairs per bin, check directional variograms for anisotropy, and report nugget, sill, and range. A nugget near the sill means the data barely support spatial interpolation — state that instead of shipping a misleading surface.
* **Deliver uncertainty alongside prediction:** ordinary/universal/regression kriging must ship **both** the prediction raster and the kriging standard-deviation (or variance) companion raster. Mask or flag cells beyond the variogram range or sample hull so extrapolation is never presented at the same confidence as supported areas.
* **Honest validation:** compare against a simple baseline (global mean or IDW — note IDW provides no error model and bullseyes around extremes). Report leave-one-out CV (`ME`, `RMSE`, and standardized RMSE ≈ 1 to verify variance calibration) and, when samples are clustered, spatial block CV as well.
* **Project manifest wiring:** on kriging/interpolation prediction outputs in `project.yaml`, declare `analysis_type: interpolation` and `uncertainty_output: <companion_sd_output_key>` so `openmapstack verify` automatically runs `methodology.<output>.interpolation_uncertainty_paired` (see [project-spec.md](project-spec.md)).

## Multi-criteria suitability (MCDA)

A suitability map without explicit constraints, checked weights, and sensitivity testing is an unverified opinion.

* **Separate hard constraints from weighted factors:** legal exclusions, water bodies, protected areas, or hard slope limits are binary masks (`0`/`1`) multiplied at the end — never heavily weighted factors that still allow forbidden sites to score moderately well.
* **Common grid and explicit direction:** align all factor rasters to one CRS, extent, cell size, and snap grid (nearest-neighbor for categorical layers, bilinear for continuous). Standardize to a common scale (`0–1`) and explicitly verify each criterion's polarity (e.g., lower slope = higher suitability, shorter road distance = higher suitability); direction inversions are silent killers.
* **AHP consistency gate:** when eliciting pairwise weights via Analytic Hierarchy Process (AHP), compute the principal eigenvector and consistency ratio (`CR`). **Refuse weights with `CR >= 0.10`** — identify the discordant comparisons and require revision before mapping, and report the full comparison matrix, weights, `λ_max`, and `CR`. Aggregate multi-expert matrices by geometric mean before computing weights.
* **Mandatory sensitivity analysis:** perturb each criterion weight (e.g., ±20% one-at-a-time, renormalized) or run stakeholder weight scenarios, and report the share of area that changes suitability class plus a stability map of cells that remain consistent across perturbations.

## Classification and spatial machine learning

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

Rules for spatial ML, experiment standards, and Earth-observation deep learning:

* **Characterize the label set before choosing an architecture:** before recommending Random Forest, U-Net/SegFormer or an EO foundation model, report label count, labeled area, geographic spread (one scene or season vs the deployment domain), missingness and outliers, and the minority-class pixel fraction.
* **Ask when the label set is unknown:** if the user has not supplied these facts, ask, and make any provisional recommendation conditional on them rather than an unconditional architecture pick.
* **Baseline first:** run a simple tabular or index baseline (e.g., Random Forest on spectral bands and indices, or a calibrated index threshold) before reaching for deep learning. If a deep model cannot clearly beat the baseline, treat it as a data or label problem first.
* **Report uncertainty for every model:** give cross-fold or multi-seed uncertainty (`mean ± std` or CI), not a single score.
* **Decide "no clear difference" on paired per-fold differences:** score both models on the same folds and seeds and take the difference (model − baseline) in each fold. If those differences do not consistently favor one model (their CI includes zero, or the sign changes), report "no clear difference". Do not compare the mean uplift with the fold-to-fold spread: the models share folds, so that spread can hide a consistent gain.
* **Split by group, not at random:** split by geographic block, scene or region (`GroupKFold` / `StratifiedGroupKFold`); for spatio-temporal tasks, block in both space and time. Record block size and fold assignments in a split manifest.
* **Leakage audit, overlap:** verify zero spatial overlap between train and test chips or polygons. If training chips overlap (stride smaller than the chip), keep the overlap inside one split, never across the train/validation/test boundary.
* **Leakage audit, preprocessing:** fit every scaler, encoder, imputer and out-of-fold target encoding inside the train folds only.
* **Justify the metric:** state in one sentence why the metric fits the class balance and task: per-class IoU/Dice and F1/AUC-PR for imbalanced classes and segmentation (never overall accuracy alone, which hides rare-class failure), boundary F1 for linear features such as roads, mAP for object detection (rotated boxes for oriented objects), and RMSE/MAE with a spatial residual map for regression.
* **Justify the loss:** for imbalanced segmentation, default to Dice + Cross-Entropy and oversample chips that contain positives; use Focal loss only after comparing it against that simpler default.
* **Chip with georeferencing:** pick chip sizes suited to the target context (typically 256–512 px) and store each chip's CRS, transform and bounds in a GeoParquet or sidecar index so predictions map back to the ground.
* **Normalize from the training split only:** scale raw `uint16`/DN imagery before training, compute per-band normalization statistics on the **training split only**, and persist them in the preprocessing contract used at inference. Use ImageNet RGB statistics only for 3-band RGB with a pretrained encoder, and say so.
* **Augment only with physically valid transforms:** flips and 90° rotations for nadir imagery; no naive color jitter on multispectral reflectance.
* **Log each experiment run:** write script-first training runs with explicit configuration (hyperparameters, random seeds, early-stopping patience, split manifest, pinned package versions) and train/validation learning curves, so overfitting and drift between runs can be inspected.
* **Keep training logs out of the run records:** in an OpenMapStack project, write them under `runs/training/<experiment-id>/`, never as JSON directly in `runs/`. `openmapstack validate` reads every `runs/*.json` as a pipeline run record, so a training config with a `mode` or `sample` key fails `runs.sample_isolation`; it does not read subfolders of `runs/`.
* **Predict large scenes by chunks:** do not materialize a full stack with `.values`.
* **Seamless sliding-window inference:** for deep learning (e.g., **TorchGeo**, **segment-geospatial**), run sliding-window inference with 25–50% overlap and center-crop or feathered blending to remove tile seams. Preserve the source geotransform and CRS on write, and inspect alignment over the source imagery at several zoom levels.
* **Evaluate the delivered map:** compute metrics *after* post-processing (sieving to the minimum mapping unit, polygon regularization) at the delivered map unit, not only per chip, and include a **spatial error map** over hard and representative areas.
* **Check geographic transfer:** run inference on an out-of-distribution or geographic-transfer patch and state the degradation honestly.
* **Estimate area totals from a sample:** for large-area totals, use stratified error-adjusted area estimation, not raw counts of predicted pixels.
