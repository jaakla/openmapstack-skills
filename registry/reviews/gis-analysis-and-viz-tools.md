# Hands-on review: GIS analysis, exploration, and visualization tools

Reviewed 2026-12-30 in a clean Python 3.12.14 virtual environment on Linux x86_64
(`numpy 2.6.0`, `pandas 3.1.2`, `geopandas 1.2.1`, `shapely 2.2.0`, `pyproj 3.8.0`,
`rasterio 1.5.2`, `pyarrow 27.0.0`). Nine of ten packages installed cleanly from
PyPI wheels; `prettymaps` cannot be installed on Python 3.12 (it requires
`numpy<1.25`). `evals/requirements-python-analysis.txt` pins the reviewed versions
with every dependency, and `python-analysis-tools.yml` runs
`tests/test_python_analysis_tools.py` with them in CI. WhiteboxTools is checked by
the run of the shipped watershed recipe in `raster-examples.yml`.

| Tool | Reviewed | Upstream | License | Verdict |
|---|---:|---|---|---|
| `whitebox` | 2.3.6 | `opengeos/whitebox-python`, commit 2026-01-31 | MIT | `recommended` |
| `libpysal` | 4.15.1 | `pysal/libpysal`, commit 2026-12-29 | BSD-3-Clause | `recommended` |
| `esda` | 2.10.0 | `pysal/esda`, commit 2026-12-09 | BSD-3-Clause | `recommended` |
| `lonboard` | 0.17.0 | `developmentseed/lonboard`, commit 2026-12-16 | MIT | `situational` |
| `overpy` | 0.7 | `DinoTools/python-overpy`, commit 2025-02-17 (quiet >1 yr) | MIT | `situational` |
| `sedona` (`apache-sedona`) | 1.9.1 (installed only) | `apache/sedona`, commit 2026-12-29 | Apache-2.0 | `unreviewed` (#95) |
| `contextily` | 1.7.1 | `geopandas/contextily`, commit 2026-07-27 | BSD-3-Clause | `situational` |
| `networkx` | 3.7 | `networkx/networkx`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `pandas` | 3.1.2 | `pandas-dev/pandas`, commit 2026-12-30 | BSD-3-Clause | `recommended` |
| `prettymaps` | 1.4.2 (not installable on 3.12) | `marceloprates/prettymaps`, commit 2026-07-30 | AGPL-3.0 (repo) / MIT (PyPI metadata) | `not_recommended` |

---

## WhiteboxTools (`whitebox` 2.3.6 — `recommended`)

### What was run

The evidence is the run of the shipped watershed recipe of
`terrain-and-point-clouds.md` (#311): `tests/test_whitebox_hydrology_recipe.py`
in the `whitebox-hydrology` job of `raster-examples.yml`. The job installs
`evals/requirements-whitebox.txt` and the WhiteboxTools program (v2.4.0) from an
archive checked against a pinned SHA-256, so the wrapper never downloads a
program of its own.

- On a synthetic 60×41 valley (`EPSG:3301`, 10 m cells) the recipe's flow
  accumulation, its stream cells and the 1671-cell watershed of the snapped
  outlet equal an independent D8 calculation in numpy.
- Control: without `pntr=True`, `d8_flow_accumulation` reads the D8 pointer as
  elevations; the recipe then finds no stream and a watershed of a few cells.
  An earlier draft of this review reported such a 14-cell watershed as success.
- Control: without `set_working_dir()`, in the program folder as unpacked from
  the archive, every tool returns 0 and writes nothing.
- CI run `52800205838` (head of pull request 312) passed. Rerun locally on
  2026-12-30 with the same archive: 5 tests passed.
- A separate local run gave `watershed` the same outlet as a GeoPackage: it
  returned 0 and wrote no output, while the Shapefile copy gave 1671 cells.

### Traps observed

1. **The program is not in the package:** the first `WhiteboxTools()` downloads
   it into the package folder without checking a checksum. Offline or sandboxed
   runs need it installed in advance (`WBT_PATH`, `set_whitebox_dir()`).
2. **`pntr=True`:** `d8_flow_accumulation` treats its input as a DEM unless told
   that it is a D8 pointer.
3. **Working directory and exit status:** bare names resolve in the tool's
   working directory, not the script's. That directory persists in
   `settings.json` in the program folder, so without `set_working_dir()` a run
   uses the folder of an earlier run (or the archive author's path): it can
   write nothing, or read and overwrite another project's files, and still
   return 0. A local run on 2026-12-30 showed the second case: a new process
   without `set_working_dir()` overwrote the output of an earlier run in that
   run's folder and wrote nothing in its own. Call `set_working_dir()` in every
   run and check that every output exists.
4. **Shapefile-only vector input:** `jenson_snap_pour_points` and `watershed`
   read pour points as Shapefile only.

Breaching before filling (embankments) is part of the shipped recipe but was not
tested here: the synthetic valley has no pit.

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
  on zero-variance neighborhoods. The test asserts that the correction removes
  cells; if `p_sim` were already adjusted it would remove none.
- `Moran` and `Moran_Local` default to `transformation="r"` and set it on the
  weights object they are given: `w.transform` was `"O"` before and `"R"` after.

### Traps observed

1. **Silent island tolerance (`libpysal`):** contiguity weights (`Queen`/`Rook`)
   allow disconnected islands with only a `UserWarning`; always assert
   `not w.islands` or switch to `KNN` / document exclusions explicitly.
2. **Uncorrected local p-values (`esda`):** `Moran_Local.p_sim` is an
   unadjusted per-feature p-value; apply Benjamini-Hochberg FDR (or equivalent
   multiplicity control) before mapping significant clusters.
3. **Python floor:** both `libpysal 4.15.1` and `esda 2.10.0` require Python
   `>= 3.12`.
4. **Weights changed in place (`esda`):** `Moran` and `Moran_Local`
   row-standardise by default and set that on the weights passed in; weights
   reused afterwards are row-standardised. Pass `transformation=` for another
   scheme and set `w.transform` again before reuse.

---

## Lonboard 0.17.0 (`situational`)

### What was run

- Tested `lonboard.viz(gdf_ll)` and `PolygonLayer.from_geopandas(gdf_grid)` on
  the 25-cell test grid (`EPSG:4326` and `EPSG:3301`), plus `Map.to_html()`.
- Without `pyarrow` installed separately, `viz(gdf)` raised
  `ImportError: pyarrow required for converting GeoPandas to arrow`.
- With `pyarrow 27.0.0` installed, `viz(gdf_ll).to_html(...)` wrote a 4.64 MB
  HTML file. It is not self-contained: it loads scripts from `cdn.jsdelivr.net`
  and `cdnjs.cloudflare.com` and its basemap from `basemaps.cartocdn.com`, so it
  does not render offline. Passing an `EPSG:3301` GeoDataFrame triggered a
  warning and auto-reprojection (`Lonboard is only able to render data in EPSG:4326 projection`).

### Traps observed

1. **`pyarrow` not pulled by default:** GeoPandas interop fails until `pyarrow`
   is installed alongside `lonboard`.
2. **EPSG:4326 rendering only:** projected GeoDataFrames are reprojected
   automatically, with a warning.
3. **Exploratory surface only:** `to_html()` writes several megabytes even for a
   few features, still needs the network to render, and is not a substitute for
   a canonical MapLibre + PMTiles project dashboard.

---

## Overpy 0.7 (`situational`)

### What was run

- Parsed offline Overpass JSON payloads via `overpy.Overpass().parse_json(str)`.
  Verified `node.lat`/`node.lon` are returned as `decimal.Decimal` objects and
  that passing a Python `dict` raises `TypeError` (expects `str`/`bytes`).
- Verified that `way.get_nodes()` on a way whose member nodes were omitted
  from the Overpass response raises `overpy.exception.DataIncomplete`:
  `resolve_missing` defaults to `False` and then no request is made; only
  `resolve_missing=True` sends one (`urlopen` stubbed, nothing sent).
- Read the `Overpass()` signature: `max_retry_count` and `retry_timeout` exist,
  and `max_retry_count` is 0 unless set. There is no header option, and
  `query()` hands `urlopen` a bare URL, so urllib's default `User-Agent` goes out.
  With an opener installed by `urllib.request.install_opener()` whose
  `addheaders` carry a `User-Agent`, `query()` sent that one instead (a capturing
  handler stopped the request before anything was sent).
- Ran the shipped `data-sources.md` "Overpass via Python" block with
  `requests.post` stubbed: an HTTP 200 answer carrying a runtime-error `remark`
  raises in `parse_json()` and leaves no file; a good answer is saved; a rerun
  reads the file and sends nothing.
- One live check, on 2026-12-30 from one host: two POSTs of a one-node query to
  `overpass-api.de` with `requests 2.34.2` (not overpy). The default
  `python-requests/2.34.2` User-Agent got HTTP 406; an identifying one got 200.
  overpy's own `query()` was not sent live.

### Traps observed

1. **Live Overpass only & quiet upstream:** queries hit live Overpass API
   endpoints (rate-limited, unpinned), and `query()` returns parsed objects
   only, so a run keeps no copy of the response unless the caller fetches and
   saves it and parses the saved bytes. Upstream has had no release since
   2023-12-04 and no commit since 2025-02-17 (>1 year quiet).
2. **Retries are opt-in:** one attempt per query unless `max_retry_count` is set.
3. **`Decimal` coordinates & incomplete ways:** coordinates arrive as `Decimal`
   (cast to `float` for geometry/JSON serializers), and queries that omit
   `>; out skel qt;` raise `DataIncomplete` from `get_nodes()`.
   `resolve_missing=False` is the default and makes no request; only
   `resolve_missing=True` asks the server, one extra `query()` per way.
4. **Default client name refused:** `query()` sends urllib's default
   `User-Agent`. overpy has no option of its own for it; only a process-wide
   urllib opener (`install_opener`) changes it. On 2026-12-30, seen from one host,
   `overpass-api.de` answered the default `requests` client name with HTTP 406
   and an identifying `User-Agent` with 200. Fetch with your own client and
   `User-Agent`, then `parse_json()` the bytes.
5. **A failed answer can be HTTP 200:** a query timeout can come back as 200
   with a `remark`; `parse_json()` raises on it, so parse before saving.

---

## Apache Sedona (`apache-sedona` 1.9.1 — `unreviewed`)

Not reviewed. `apache-sedona 1.9.1` was installed from PyPI: the top-level
`sedona` module imports but has no `__version__`, and
`from sedona.spark import SedonaContext` raises `ImportError` without PySpark.
That shows how the package is installed, not how Sedona performs on a task the
skills cover, so the entry stays `unreviewed`. The hands-on review, with a local
Spark run and a comparison with SedonaDB, is #95.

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

- A directed toy graph whose edge costs are stored as `length`, as OSMnx
  stores them: the direct edge A→C is one hop of 500, the route A→B→C two hops
  of 100. `nx.shortest_path(G, "A", "C")`, `nx.dijkstra_path(G, "A", "C")` and
  `nx.astar_path(G, "A", "C")` all returned `["A", "C"]`; with
  `weight="length"` both `shortest_path` and `dijkstra_path` returned
  `["A", "B", "C"]`.

### Traps observed

1. **The cost must be named:** `shortest_path` counts hops unless `weight=` is
   passed. `dijkstra_path` and `astar_path` default to `weight="weight"`, and an
   edge without that attribute costs 1, so on a graph whose costs have another
   name they also return the fewest hops, with no warning.
2. **In-memory Python objects:** pure-Python dict-of-dicts graphs consume high
   RAM and CPU on large regional/country road networks; prefer Valhalla, OSRM,
   `pandana`, or `r5py` for large routing workloads.

---

## pandas 3.1.2 (`recommended`)

### What was run

Compared pandas 3.1.2 with 2.3.3 on Python 3.12:

| Check | 3.1.2 | 2.3.3 |
|---|---|---|
| dtype of `["x", "y"]` | `str` | `object` |
| `col = df["b"]; col.iloc[0] = 42` | `df` unchanged | `df` changed, `SettingWithCopyWarning` |
| `df[df["b"] > 0]["b"] = 99` | `df` unchanged, `ChainedAssignmentError` warning | `df` unchanged, no warning |
| `sub = df[df["b"] > 0]; sub["b"] = 99` | `df` unchanged | `df` unchanged |

The last row was the first draft's Copy-on-Write test; it gives the same result
on both versions, so it showed nothing about pandas 3. The test now checks the
first three rows, each of which fails on 2.3.3.

### Traps observed

1. **Copy-on-Write always on:** a Series or frame taken from another never
   writes back to it, and chained assignment leaves the parent unchanged with
   only a `ChainedAssignmentError` warning; use `df.loc[mask, "col"] = val`.
2. **String dtype:** code checking `dtype == object` for string columns fails
   on the default `str` dtype.

---

## PrettyMaps 1.4.2 (`not_recommended`)

### What was run

- Attempted to install `prettymaps` into the clean Python 3.12.14 environment
  via `uv pip install prettymaps` and inspected `prettymaps 1.4.2` PyPI
  metadata (`https://pypi.org/pypi/prettymaps/1.4.2/json`) and GitHub repo
  metadata (`marceloprates/prettymaps`).
- `prettymaps 1.4.2` declares `requires_python: >=3.11` alongside
  `numpy<1.25,>=1.20`, `matplotlib>=3.9.0`, `scikit-learn>=1.6.1`,
  `scikit-image>=0.25.2`, `osmnx<2.0,>=1.9.3`, `opencv-python>=4.11.0.86`,
  `streamlit>=1.42.2`, and `vsketch>=1.0.0`.
- On Python 3.12 the resolver backtracked to `prettymaps 1.3.2` and failed to
  build `numpy==1.24.4` (`ModuleNotFoundError: No module named 'distutils'`).
  numpy 1.24 publishes no Python 3.12 wheel, and a second attempt on 2026-12-30
  could not import its build backend.
- On Python 3.12 the resolve already fails before any build: `uv pip compile
  --python-version 3.12` reports the requirements unsatisfiable, because the
  required `opencv-python>=4.11.0.86` needs `numpy>=1.26` on 3.12 (and later
  releases need `numpy>=2`).
- The pins are consistent on Python 3.11: `uv pip compile` for 3.11
  resolves 1.4.2 cleanly (`numpy 1.24.4`, `matplotlib 3.10.9`,
  `scikit-learn 1.9.1`, `osmnx 1.9.3`). Not installed or run on 3.11.
- `osmnx<2.0,>=1.9.3` on its own resolves on Python 3.12 (`osmnx 1.9.4`,
  `numpy 1.26.4`, `uv pip compile` on 2026-12-30): the OSMnx ceiling is not
  what blocks 3.12; NumPy is.

### Traps observed

1. **Resolves only on Python 3.11:** `numpy<1.25` cannot be installed on Python 3.12 or
   later; on 3.12 the resolve already fails, because its required
   `opencv-python>=4.11` needs `numpy>=1.26` there. 1.4.2 resolves only on
   3.11 (resolved, not installed); it also holds `osmnx<2.0`, which on its own
   resolves on 3.12 and is not the cause.
2. **Bloated unrelated dependency tree:** pulls `streamlit`, `opencv-python`,
   `ipykernel`, and `vsketch` for static map plots.
3. **License discrepancy:** GitHub repository declares `AGPL-3.0`, whereas
   PyPI package metadata still states `MIT License`.
