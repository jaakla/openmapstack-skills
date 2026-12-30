# Hands-on review: core foundational Python & desktop GIS stack

Reviewed 2026-12-30. Python packages (`geopandas`, `shapely`, `pyproj`,
`scikit-learn`, `numpy`, `requests`) were verified in a clean Python 3.12.14
virtual environment on Linux x86_64; QGIS was verified via OpenMapStack's
containerized `qgis/qgis:3.44-trixie` CI suite (`qgis-layer-tree.yml`, run
`52764837564`, 27 PyQGIS tests passing on 2026-12-30).

| Tool | Reviewed | Upstream | License | Verdict |
|---|---:|---|---|---|
| `geopandas` | 1.2.1 | `geopandas/geopandas`, commit 2026-12-26 | BSD-3-Clause | `recommended` |
| `shapely` | 2.2.0 | `shapely/shapely`, commit 2026-12-21 | BSD-3-Clause | `recommended` |
| `pyproj` | 3.8.0 | `pyproj4/pyproj`, commit 2026-12-23 | MIT | `recommended` |
| `scikit-learn` | 1.10.0 | `scikit-learn/scikit-learn`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `numpy` | 2.6.0 | `numpy/numpy`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `requests` | 2.34.2 | `psf/requests`, commit 2026-12-28 | Apache-2.0 | `recommended` |
| `qgis` | 3.44.17 (LTS CI `3.44-trixie`) | `qgis/QGIS`, latest `4.4.1` (2026-12-18), commit 2026-12-24 | GPL-2.0-or-later | `recommended` |

---

## GeoPandas 1.2.1 (`recommended`)

- **Tested:** GeoParquet write/read round-trip (`EPSG:3301`, 25 polygons,
  preserving CRS), plus geographic `.area` check on `EPSG:4326` (emitted 1
  `UserWarning` while still returning square-degree numbers).
- **Traps:** `.area`/`.length`/`.buffer` on geographic CRS do not raise — they
  silently compute planar degree units behind a `UserWarning`; `sjoin` requires
  matching CRSs; GeoParquet I/O requires `pyarrow`; in-memory DataFrame model
  hits RAM limits well before DuckDB Spatial or PostGIS.

## Shapely 2.2.0 (`recommended`)

- **Tested:** Verified self-intersecting bowtie polygon (`is_valid == False`)
  repaired cleanly via `shapely.make_valid()` to a valid `MultiPolygon`.
- **Traps:** Completely CRS-unaware planar GEOS engine (treats lon/lat as flat
  Euclidean coordinates — never buffer or measure area in degrees); invalid
  geometries can raise `GEOSException` in overlays unless cleaned with
  `make_valid()`; prefer vectorized Shapely 2.x array APIs over Python loops.

## pyproj 3.8.0 (`recommended`)

- **Tested:** Compared `Transformer.from_crs("EPSG:4326", "EPSG:3301")`
  (authority order: `(lat, lon) -> (Northing, Easting)`) vs `always_xy=True`
  (`(26.729, 58.378) -> (659616.7, 6474083.0)`). Passing `(lon, lat)` without
  `always_xy=True` silently returned `(3767234.0, 4229315.9)` thousands of km
  away! Verified ellipsoidal geodesic `Geod(ellps="WGS84").inv` between Tallinn
  and Tartu (`163.92 km`).
- **Traps:** `Transformer.from_crs` defaults to `always_xy=False`, following
  authority axis order (lat/lon for `EPSG:4326`, Northing/Easting for
  `EPSG:3301` and several national grids) — always pass `always_xy=True` when
  working with `(x/lon, y/lat)` geometry tuples; high-accuracy datum shifts may
  depend on PROJ transformation grids.

## scikit-learn 1.10.0 (`recommended`)

- **Tested:** Executed 5-fold `GroupKFold` over 10 spatial blocks wrapped in
  `Pipeline([StandardScaler, RandomForestClassifier])`, asserting strict group
  disjointness across every train/test fold (`mean_acc = 1.000 ± 0.000` on
  linearly separable synthetic test features).
- **Traps:** Standard `train_test_split` and `KFold` leak nearby spatial
  observations across folds and inflate metrics; always split by spatial block
  (`GroupKFold` / `StratifiedGroupKFold`) and fit scalers/imputers inside
  `Pipeline` so test statistics never leak.

## NumPy 2.6.0 (`recommended`)

- **Tested:** Verified `NaN` propagation (`arr.mean()` returns `NaN` vs
  `np.nanmean(arr) == 2.0`) and `float32` Sentinel-2 BOA offset arithmetic
  (`np.float32(1000.0) * np.float32(1e-4) + np.float32(-0.1) == np.float32(-7.450581e-09)`,
  whereas shifting before scaling `(1000 - 1000) * 1e-4 == 0.0`).
- **Traps:** `float32` scale-then-offset introduces small negative noise on
  zero reflectance (shift before scaling); standard reductions propagate `NaN`
  (use `nan*` functions or mask NoData explicitly); integer dtypes cannot store
  `NaN`.

## requests 2.34.2 (`recommended`)

- **Tested:** Verified `requests.Session.request` signature confirms
  `timeout=None` by default, and checked `Request.prepare()`.
- **Traps:** `timeout` defaults to `None` (network calls can hang forever —
  always pass an explicit `timeout=`); HTTP 4xx/5xx responses do not raise
  unless `raise_for_status()` is called; no built-in retry/backoff for 429/5xx
  without configuring a `urllib3.Retry` adapter.

## QGIS 3.44.17 LTS (`recommended`; upstream latest `4.4.1`)

- **Tested:** Verified continuously via `.github/workflows/qgis-layer-tree.yml`
  running `qgis/qgis:3.44-trixie` (`3.44.17` LTS) against
  `tests/test_qgis_layer_ids.py` and `tests/test_qgis_layers_created.py` (CI
  run `52764837564`, 27 PyQGIS tests passed on 2026-12-30), plus
  `tests/evals/test_qgis_assertions.py` and `openmapstack/checks/qgis.py`.
  Upstream also ships QGIS `4.4.1` (`final-4_4_1`, 2026-12-18); CI tracks the
  `3.44` LTR line until QGIS 4 stabilizes across Linux packaging.
- **Traps:** Short or hand-edited layer IDs can be replaced by QGIS on project
  load (`qgis.layer_ids_survive_load`); relative `./data/...` paths must be
  verified by reopening `.qgz` from another working directory; check
  `QgsProject.write()`'s boolean return value; CARTO raster XYZ basemaps now
  require an API key (use an unauthenticated regional/open raster basemap).
