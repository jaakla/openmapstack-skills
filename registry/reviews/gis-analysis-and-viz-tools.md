# Hands-on review: GIS analysis, exploration, and visualization tools

Reviewed 2026-12-30 in a clean Python 3.12.14 virtual environment on Linux x86_64
(`numpy 2.6.0`, `pandas 3.1.2`, `geopandas 1.2.1`, `shapely 2.2.0`, `pyproj 3.8.0`,
`rasterio 1.5.2`, `pyarrow 27.0.0`). Nine of ten packages installed cleanly from
PyPI wheels; `prettymaps` failed to install on Python 3.12 due to contradictory
dependency pins.

| Tool | Reviewed | Upstream | License | Verdict |
|---|---:|---|---|---|
| `whitebox` | 2.3.6 | `opengeos/whitebox-python`, commit 2026-01-31 | MIT | `recommended` |
| `libpysal` | 4.15.1 | `pysal/libpysal`, commit 2026-12-29 | BSD-3-Clause | `recommended` |
| `esda` | 2.10.0 | `pysal/esda`, commit 2026-12-09 | BSD-3-Clause | `recommended` |
| `lonboard` | 0.17.0 | `developmentseed/lonboard`, commit 2026-12-16 | MIT | `situational` |
| `overpy` | 0.7 | `DinoTools/python-overpy`, commit 2025-02-17 (quiet >1 yr) | MIT | `situational` |
| `sedona` (`apache-sedona`) | 1.9.1 | `apache/sedona`, commit 2026-12-29 | Apache-2.0 | `situational` |
| `contextily` | 1.7.1 | `geopandas/contextily`, commit 2026-07-27 | BSD-3-Clause | `situational` |
| `networkx` | 3.7 | `networkx/networkx`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `pandas` | 3.1.2 | `pandas-dev/pandas`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `prettymaps` | 1.4.2 (install failed) | `marceloprates/prettymaps`, commit 2026-07-30 | AGPL-3.0 (repo) / MIT (PyPI metadata) | `not_recommended` |

---

## WhiteboxTools (`whitebox` 2.3.6 — `recommended`)

### What was run

- Built a synthetic 40×40 sloped valley DTM (`EPSG:3301`, 10 m cells) with an
  artificial 2-cell road embankment barrier (+3 m) and ran the documented
  hydrology chain end-to-end in 0.59 s: `breach_depressions_least_cost` →
  `fill_depressions` → `d8_pointer` → `d8_flow_accumulation` →
  `extract_streams` → `jenson_snap_pour_points` → `watershed`.
- Verified snapped Shapefile pour points delineated a 14-cell watershed, while
  passing the same pour points as a `.gpkg` GeoPackage silently wrote no output
  file (`ws_bad.exists() == False`).

### Traps observed

1. **First-use binary download:** instantiating `WhiteboxTools()` downloads a
   pre-compiled platform archive (`WhiteboxTools_linux_amd64.zip` + test data)
   from `whiteboxgeo.com` into `site-packages/whitebox/`. Air-gapped or
   read-only container runs fail unless the binary is pre-bundled or pointed to
   via `set_whitebox_dir()`.
2. **Shapefile-only vector inputs:** `jenson_snap_pour_points` and `watershed`
   require `.shp` inputs; a `.gpkg` path is treated as a raster and fails
   silently without creating an output file.

---

## libpysal 4.15.1 & esda 2.10.0 (`recommended`)

### What was run

- Constructed a 5×5 contiguous metric grid (`EPSG:3301`) plus 1 disconnected
  island polygon (26 polygons total).
- `Queen.from_dataframe(gdf, use_index=True)` detected `w.islands == [25]` and
  emitted a `UserWarning` about 2 disconnected components; `KNN.from_dataframe(gdf, k=4)`
  returned `w.islands == []`.
- On the 25-cell contiguous gradient, `Moran(val, w, permutations=999)` returned
  `I = 0.7493`, `p_sim = 0.0010`. `Moran_Local(val, w, permutations=999, seed=42)`
  flagged 16 raw cells (`p_sim < 0.05`) vs 13 after Benjamini-Hochberg FDR
  correction, and emitted a `RuntimeWarning: invalid value encountered in divide`
  on zero-variance neighborhoods.

### Traps observed

1. **Silent island tolerance (`libpysal`):** contiguity weights (`Queen`/`Rook`)
   allow disconnected islands with only a `UserWarning`; always assert
   `not w.islands` or switch to `KNN` / document exclusions explicitly.
2. **Uncorrected local p-values (`esda`):** `Moran_Local.p_sim` is an
   unadjusted per-feature p-value; apply Benjamini-Hochberg FDR (or equivalent
   multiplicity control) before mapping significant clusters.
3. **Python floor:** both `libpysal 4.15.1` and `esda 2.10.0` require Python
   `>= 3.12`.

---

## Lonboard 0.17.0 (`situational`)

### What was run

- Tested `lonboard.viz(gdf_ll)` and `PolygonLayer.from_geopandas(gdf_grid)` on
  the 25-cell test grid (`EPSG:4326` and `EPSG:3301`), plus `Map.to_html()`.
- Without `pyarrow` installed separately, `viz(gdf)` raised
  `ImportError: pyarrow required for converting GeoPandas to arrow`.
- With `pyarrow 27.0.0` installed, `viz(gdf_ll).to_html(...)` wrote a 4.64 MB
  self-contained HTML file. Passing an `EPSG:3301` GeoDataFrame triggered a
  warning and auto-reprojection (`Lonboard is only able to render data in EPSG:4326 projection`).

### Traps observed

1. **`pyarrow` not pulled by default:** GeoPandas interop fails until `pyarrow`
   is installed alongside `lonboard`.
2. **EPSG:4326 rendering only:** projected GeoDataFrames are silently
   reprojected on the fly with a warning.
3. **Exploratory surface only:** `to_html()` embeds the JS bundle (~4.6 MB even
   for 25 features) and is not a substitute for a canonical MapLibre + PMTiles
   project dashboard.

---

## Overpy 0.7 (`situational`)

### What was run

- Parsed offline Overpass JSON payloads via `overpy.Overpass().parse_json(str)`.
  Verified `node.lat`/`node.lon` are returned as `decimal.Decimal` objects and
  that passing a Python `dict` raises `TypeError` (expects `str`/`bytes`).
- Verified that calling `way.get_nodes(resolve_missing=False)` on a way whose
  member nodes were omitted from the Overpass response raises
  `overpy.exception.DataIncomplete`.

### Traps observed

1. **Live Overpass only & quiet upstream:** queries hit live Overpass API
   endpoints (rate-limited, unpinned); upstream has had no release since
   2023-12-04 and no commit since 2025-02-17 (>1 year quiet).
2. **`Decimal` coordinates & incomplete ways:** coordinates arrive as `Decimal`
   (cast to `float` for geometry/JSON serializers), and queries that omit
   `>; out skel qt;` trigger `DataIncomplete` or extra network fetches unless
   `resolve_missing=False` is guarded.

---

## Apache Sedona (`apache-sedona` 1.9.1 — `situational`)

### What was run

- Installed `apache-sedona 1.9.1` from PyPI and inspected module layout and
  runtime entry points.
- Verified top-level `sedona` imports cleanly but exposes no `__version__`
  attribute (`importlib.metadata.version("apache-sedona") == "1.9.1"`), while
  `from sedona.spark import SedonaContext` immediately raises
  `ImportError: Apache Sedona requires PySpark. Please install PySpark before using Sedona spark.`

### Traps observed

1. **Heavy distributed runtime required:** `apache-sedona` does not bundle
   `pyspark`, a JVM, or the matching Spark/Sedona JARs. Do not reach for Sedona
   below ~100M features where DuckDB Spatial or PostGIS runs in-process without
   cluster overhead.
2. **Version introspection:** `sedona` has no top-level `__version__`; query
   `importlib.metadata.version("apache-sedona")`.

---

## contextily 1.7.1 (`situational`)

### What was run

- Inspected `contextily.providers` (937 registered tile provider entries),
  signature defaults of `add_basemap`, and offline tile reprojection via
  `cx.warp_tiles(img, bounds_3857, t_crs="EPSG:3301")`, which cleanly warped a
  64×64 synthetic Web Mercator raster to `(81, 84, 3)` in `EPSG:3301`.

### Traps observed

1. **Default `crs=None` assumes EPSG:3857:** plotting a `EPSG:4326` or local
   projected GeoDataFrame and calling `cx.add_basemap(ax)` without passing
   `crs=gdf.crs` misplaces tiles or fails silently.
2. **Live tile dependency & provider terms:** fetches remote raster tiles at
   render time (breaks offline builds; several providers now require API keys
   or enforce usage limits). Keep for static matplotlib figures only.

---

## NetworkX 3.7 (`recommended`)

### What was run

- Constructed a directed street toy graph with distinct `length_m` and `time_s`
  edge attributes. Verified `nx.shortest_path(G, "A", "C")` returned the 1-hop
  unweighted edge `["A", "C"]`, `weight="length_m"` returned `["A", "C"]`
  (150 m), and `weight="time_s"` switched to the faster 2-hop corridor
  `["A", "B", "C"]` (20 s vs 50 s).

### Traps observed

1. **Unweighted default:** `shortest_path` / `dijkstra_path` ignore edge
   attributes unless `weight=` is passed explicitly.
2. **In-memory Python objects:** pure-Python dict-of-dicts graphs consume high
   RAM and CPU on large regional/country road networks; prefer Valhalla, OSRM,
   `pandana`, or `r5py` for large routing workloads.

---

## pandas 3.1.2 (`recommended`)

### What was run

- Tested pandas 3.1.2 string inference and Copy-on-Write (CoW) behavior:
  `df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})` inferred dedicated `str`
  dtype (no longer `object`), and mutating a filtered slice `sub["b"] = 99`
  left parent `df["b"] == [1, 2]` untouched under pandas 3's always-on CoW.

### Traps observed

1. **pandas 3.x Copy-on-Write & string dtype breaks:** chained assignment
   (`df[mask]["col"] = val`) never mutates the parent frame in pandas 3.x (use
   `df.loc[mask, "col"] = val`), and code checking `dtype == object` for string
   columns fails on the default `str` dtype.

---

## PrettyMaps 1.4.2 (`not_recommended`)

### What was run

- Attempted to install `prettymaps` into the clean Python 3.12.14 environment
  via `uv pip install prettymaps` and inspected `prettymaps 1.4.2` PyPI
  metadata (`https://pypi.org/pypi/prettymaps/1.4.2/json`) and GitHub repo
  metadata (`marceloprates/prettymaps`).
- `prettymaps 1.4.2` declared `requires_python: >=3.11` alongside
  `numpy<1.25,>=1.20`, `matplotlib>=3.9.0`, `scikit-learn>=1.6.1`,
  `scikit-image>=0.25.2`, `osmnx<2.0,>=1.9.3`, `opencv-python>=4.11.0.86`,
  `streamlit>=1.42.2`, and `vsketch>=1.0.0`.
- Resolver backtracked to `prettymaps 1.3.2` and failed to build
  `numpy==1.24.4` on Python 3.12 (`ModuleNotFoundError: No module named 'distutils'`).

### Traps observed

1. **Unsatisfiable pins on Python 3.12+:** `numpy<1.25` conflicts both with
   Python 3.12 (no `distutils`) and with its own `matplotlib>=3.9` /
   `scikit-learn>=1.6` / `scikit-image>=0.25` lower bounds, and forces legacy
   `osmnx<2.0`.
2. **Bloated unrelated dependency tree:** pulls `streamlit`, `opencv-python`,
   `ipykernel`, and `vsketch` for static map plots.
3. **License discrepancy:** GitHub repository declares `AGPL-3.0`, whereas
   PyPI package metadata still states `MIT License`.
