# LandCheck and CountryCheck review

Reviewed 2026-12-21. Verdict for both: `situational`. Both packages deliver
fast, zero-dependency, sub-1 MB offline point lookups for coarse global
screening and edge/browser enrichment, with honest `kind` and `confidence`
fields. Both deliberately trade spatial resolution (~7 km L10 Trifold T3
triangles; the README's polyline sampling default of 3.5 km is half a cell edge) for tiny footprint and speed, and version `0.1.1` carries several
concrete API and code-table traps that callers must handle.

**Authorship note:** Both packages come from the repository maintainer's
upstream project (`jaakla/trifold`). This review applies the same empirical
probe standard and trap disclosure used for third-party registry entries.

## What was run

`landcheck==0.1.1` and `countrycheck==0.1.1` (PyPI, both released 2026-10-22;
npm `0.1.1`, `exports: {'.': './js/landcheck.mjs'}` and
`{'.': './js/countrycheck.mjs'}`), installed into an isolated Python 3.12.14
venv with no other third-party packages. Upstream `jaakla/trifold` is MIT
licensed, not archived, last commit 2026-09-25.

Bundled package data:

- `landcheck`: `landsea_L10.tfls` (182,318 bytes; level 10, 153,884 runs,
  5,985,194 interior cells, 168,833 coastal cells, `has_fractions=True`).
- `countrycheck`: `countries_L10.tfcs` (323,506 bytes; level 10, 256 entries,
  222,778 runs, 6,902,015 interior cells, 195,418 border cells,
  `has_shares=True`).

### Point-lookup probe (18 locations and 3 invalid inputs)

| Probe `(lon, lat)` | `LandCheck.check()` | `CountryCheck.check()` | Notes |
|---|---|---|---|
| Tallinn `(24.7536, 59.4370)` | `land=True`, `kind='land'`, `conf=1.0` | `EST` / `EE`, `kind='country'`, `conf=1.0` | Expected |
| Tallinn swapped `(59.4370, 24.7536)` | `land=False`, `kind='sea'`, `conf=1.0` | `None`, `kind='none'`, `conf=1.0` | Silent axis-swap hazard (Arabian Sea) |
| London `(-0.1276, 51.5072)` | `land=True`, `kind='land'`, `conf=1.0` | `GBR` / `GB`, `kind='country'`, `conf=1.0` | Expected |
| Mid-Atlantic `(-30.0, 30.0)` / Null Island `(0, 0)` | `land=False`, `kind='sea'` | `None`, `kind='none'` | Expected |
| Baltic ~2 km N of Tallinn `(24.7536, 59.4700)` | `land=True`, `kind='coast'`, `land_fraction=0.90625` | `EST`, `kind='country'`, `conf=1.0` | L10 cell spans coastline; `kind='coast'` flags uncertainty |
| Baltic ~15 km N of Tallinn `(24.7536, 59.5800)` | `land=False`, `kind='sea'` | `EST`, `kind='country'`, `conf=1.0` | Intentional coastal-waters extension in CountryCheck |
| Fiji antimeridian `(179.9, -16.8)` & `(-179.9, -16.8)` | `sea` / `land` | `FJI` / `FJI` | Antimeridian handled cleanly |
| North Pole `(0, 90)` / South Pole `(0, -90)` | `sea` / `land=True` (`coast`, `0.96875`) | `None` / `ATA` (`AQ`) | Expected |
| Vatican City `(12.4534, 41.9029)` | `land=True` | `ITA` (`kind='border'`, `share=0.96875`) | Smaller than L10 cell; subsumed without refinement |
| Monaco `(7.4246, 43.7384)` | `land=False` (`coast`, `land_fraction=0.03125`) | `MCO` (`border`, `share=0.53125`) | L10 cell mostly water |
| Gibraltar `(-5.3536, 36.1408)` | `land=False` (`sea`, `conf=1.0`) | `GIB` (`border`, `conf=0.96875`) | Narrow peninsula below L10 resolution |
| Lake Peipus `(27.5, 58.65)` & Lake Superior `(-87.5, 47.7)` | `land=True`, `kind='land'`, `conf=1.0` | `RUS` / `USA` | LandCheck masks oceans/seas, not inland freshwater lakes |
| Caspian Sea `(51.0, 42.0)` | `land=False`, `kind='sea'` | `XCA`, `iso2=''`, `name='Caspian Sea'`, `kind='country'` | Non-ISO water code returned with `kind='country'` |
| Kosovo `(21.1655, 42.6629)` | `land=True` | `XKO`, `iso2=''`, `name='Kosovo'`, `kind='country'` | `cc.iso2()` returns `None` while `check().iso2` returns `""` |
| Out-of-range lat/lon or `NaN` | `ValueError` | `ValueError` | Clean input range validation |

### Non-ISO entries in `countries_L10.tfcs`

Scanning all 256 entries in `CountryCheck().countries` found 7 entries using
non-ISO-3166-1 `X*` codes with empty `iso2=''`: `XAD` (Akrotiri and Dhekelia),
`XCA` (Caspian Sea), `XCL` (Clipperton Island), `XKO` (Kosovo), `XNC`
(Northern Cyprus), `XPI` (Paracel Islands), and `XSP` (Spratly Islands).

### Latency, batch, and polyline APIs

- **Single-point latency (10,000 calls, Python 3.12 on Linux x86_64):**
  `LandCheck.is_land`: ~25.9 µs/call; `CountryCheck.country`: ~26.4 µs/call.
- **Batch API (`is_land_batch(lons, lats)` / `country_batch(lons, lats)`):**
  takes separate `lons` and `lats` arrays (not `(lon, lat)` pairs) and
  requires the optional `[batch]` extra (`numpy`, `t3grid>=0.1.1`). Without
  `numpy`, it raises a raw `ModuleNotFoundError`.
- **Polyline API (`check_polyline` / `is_land_polyline` / `country_polyline`):**
  on standalone PyPI `0.1.1` installs, calls `from trifold.api import sample_polyline`
  and fails with `ModuleNotFoundError: No module named 'trifold'`.

### Upstream issues filed

- [jaakla/trifold#28](https://github.com/jaakla/trifold/issues/28) — non-ISO `X*` codes, `""` vs `None` `iso2` sentinel mismatch, and `XCA` (`kind='country'`).
- [jaakla/trifold#29](https://github.com/jaakla/trifold/issues/29) — silent `(lat, lon)` vs `(lon, lat)` swap hazard in positional APIs.
- [jaakla/trifold#30](https://github.com/jaakla/trifold/issues/30) — `check_polyline` broken `trifold` import on standalone PyPI installs and `[batch]` error message.

## Compared with what the skills already cover

- For legal boundaries, microstates, inland lakes, or exact polygon containment,
  use DuckDB Spatial, PostGIS, or GeoPandas against authoritative boundary
  datasets (Natural Earth, geoBoundaries, Overture divisions, national cadastres).
- `landcheck` and `countrycheck` fit a distinct niche: zero-dependency,
  sub-1 MB offline coarse tagging and filtering in Python or JavaScript/browser
  runtimes where shipping hundreds of megabytes of boundary polygons or a native
  GEOS/GDAL stack is impractical.

## Limits of this review

Tested Python `0.1.1` on Linux x86_64 with the default bundled L10 datasets
only. Not executed: the npm JavaScript runtime, optional refinement files
(`load_refinement`; the README describes `coastal_osm_L10.tflr` and
`borders_L10.tfcr`, but neither `0.1.1` wheel includes them and the README does not
say where to download them), or `[batch]` vectorized throughput with `numpy`/`t3grid`.
`tests/test_landcheck_countrycheck.py` encodes the Python lookup, edge-case,
and error-handling checks and skips cleanly where the packages are not
installed.
