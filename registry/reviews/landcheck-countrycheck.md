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

Re-reviewed 2026-12-28 for `landcheck 0.1.2` and `countrycheck 0.2.0`; that
section comes first. The sections after it are the 2026-12-21 review of
`0.1.1` and still describe the bundled data, which did not change.

## Re-review 2026-12-28: landcheck 0.1.2 and countrycheck 0.2.0

Verdict for both stays `situational`. Both releases (PyPI 2026-12-25; the
release notes also name npm; upstream PR #31) answer the three issues this review filed. No
point answer of LandCheck changed. CountryCheck changed only the `iso2`
sentinel and the `kind` of the Caspian Sea, as its changelog says. The
authorship note above applies to this re-review too: the changes were read
from the upstream changelog and the installed code, and then checked by
running them, not taken from the release notes.

### Changelog

From `CHANGELOG.md` and the GitHub releases `landcheck-v0.1.2` and
`countrycheck-v0.2.0`:

- **countrycheck 0.2.0, behaviour changes:** `iso2` in results is `None`
  instead of `""` for the seven `X*` codes; the raw `countries` table is
  unchanged. Cells wholly inside the Caspian Sea (`XCA`) have `kind='water'`
  instead of `'country'`; the code is still `XCA`. (#28)
- **Both, added:** JavaScript `check` and `isLand`/`country` also accept
  `{ lon, lat }` or `{ lng, lat }`. (#29) Python is unchanged apart from
  docstrings that name the axis order.
- **Both, fixed:** batch and polyline calls without the optional
  dependencies raise an `ImportError` that names `landcheck[batch]` or
  `countrycheck[batch]`. (#30)
- npm ranges such as `^0.1.1` do not include countrycheck 0.2.0.

### What was run

Four throwaway Python 3.12.14 venvs: `landcheck==0.1.2` and
`countrycheck==0.2.0` standalone, the same with the `[batch]` extra
(`numpy 2.5.5`, `t3grid 0.1.1`), and both arrangements again at `0.1.1` as
control. Upstream `jaakla/trifold` is MIT licensed, not archived, last commit
2026-12-25.

- **Package contents.** The bundled `landsea_L10.tfls` and
  `countries_L10.tfcs` and the shared `_fastloc.py` are byte-identical to
  `0.1.1` (same SHA-256). Only each package's `__init__.py` changed, and the
  diff is the changelog: the `iso2 or None` mapping, the `water` kind for
  `XCA` interior cells, the guarded imports with the new error, and
  docstrings.
- **The shipped guidance, as written in `analytics.md`.**
  `lc.is_land(lon=24.7536, lat=59.4370)` gives `True`;
  `lc.check(lon=-0.1276, lat=51.5072)` and `cc.check(lon=-0.1276, lat=51.5072)`
  give exactly the reprs the guidance prints (`cell='TFA95BM'`);
  `cc.country(lon=24.7536, lat=59.4370)` gives `'EST'`; `cc.countries` lists
  256 entries. Same on `0.1.1`.
- **Global sweep.** 64,440 points on a 1-degree grid, both packages, old
  against new: LandCheck identical at every point; CountryCheck differs at
  46 points, all in the `X*` fields: 39 `XCA` interior points
  `('', 'country')` to `(None, 'water')`, and 7 `XPI`, `XSP`, `XNC`, `XCA`,
  `XKO` points whose `iso2` went from `''` to `None` with the same kind.
- **Batch.** With the extra, `is_land_batch` and `country_batch` agree with
  the scalar calls on 20,000 of 20,000 random points, at ~8 µs/point for
  200,000 points (~26 µs/call scalar, unchanged).

### Real coordinates, `(lon, lat)` keyword calls

| Point | LandCheck 0.1.2 | CountryCheck 0.2.0 | Against 0.1.1 |
|---|---|---|---|
| Tartu town hall `(26.7225, 58.3806)` | `land` | `EST`, `country` | same |
| Tallinn harbour `(24.7660, 59.4440)` | `land` | `EST`, `country` | same |
| Baltic ~2 km N of Tallinn `(24.7536, 59.4700)` | `coast`, `land_fraction=0.90625` | `EST`, `country` | same |
| Baltic ~15 km N of Tallinn `(24.7536, 59.5800)` | `sea` | `EST`, `country` | same |
| Vatican City `(12.4534, 41.9029)` | `land` | `ITA`, `border`, `0.96875` | same |
| Monaco `(7.4246, 43.7384)` | `coast`, `land_fraction=0.03125` | `MCO`, `border`, `0.53125` | same |
| Gibraltar `(-5.3536, 36.1408)` | `sea` | `GIB`, `border`, `0.96875` | same |
| Lake Peipus `(27.5, 58.65)` | `land`, `confidence=1.0` | `RUS`, `country` | same |
| Lake Superior `(-87.5, 47.7)` | `land` | `USA`, `country` | same |
| Caspian Sea `(51.0, 42.0)` | `sea` | `XCA`, `iso2=None`, `water` | was `iso2=''`, `country` |
| Caspian edge cell `T5AZHG6` | | `XCA`, `iso2=None`, `border`, `0.78125` | was `iso2=''` |
| Kosovo `(21.1655, 42.6629)` | `land` | `XKO`, `iso2=None`, `country`; `cc.iso2()` is `None` | was `iso2=''` |
| Mid-Atlantic `(-30, 30)` | `sea` | `None`, `none` | same |
| Fiji either side of 180° | `sea` / `land` | `FJI` / `FJI` | same |
| Poles | `sea` / `coast` | `None` / `ATA` | same |
| Tallinn swapped `(59.4370, 24.7536)` | `sea`, `confidence=1.0` | `None`, `none` | same |
| Tartu swapped `(58.3806, 26.7225)` | | `IRN`, `country`, `confidence=1.0` | same |
| Latitude 95, longitude 200, NaN | `ValueError` | `ValueError` | same |

### Traps after the release

- **Axis order:** not fixed in Python, and cannot be: swapped values are
  valid coordinates. Tartu swapped gives Iran with full confidence. Keyword
  arguments remain the guard; the guidance already says so.
- **`X*` codes:** the `""`/`None` mismatch between `check().iso2` and
  `iso2()` is gone, but the raw `countries` table still holds `''`, and
  `country()`/`country_batch()` still return `XCA` for the Caspian Sea.
  The guidance's "treat an empty or `None` `iso2` as missing" still covers
  both.
- **Microstates and inland lakes:** unchanged (the data did not change).
- **Batch and polyline:** both still need the `[batch]` extra. On `0.1.1`
  the polyline calls work once the extra is installed too (the same segments
  as `0.1.2`/`0.2.0`, apart from the `X*` fields), so the old "fails on standalone installs" trap was a
  missing-extra error with an unhelpful message; the release fixes the
  message. The message names `t3grid` and the `trifold` module it installs.
  The PyPI distribution named `trifold` is an unrelated project (version
  `0.5.0`, a `trifold/` package without `api`); installing it does not help
  and would collide with `t3grid`'s module.

### Upstream documentation drift (not a regression)

The README polyline examples print outputs that neither `0.1.1` nor the new
releases produce. Berlin–Warsaw–Vilnius gives `DEU border 82`,
`POL border 677`, `BLR border 35`, `LTU country 120` (README: `DEU country 86`,
`POL country 667`, `BLR border 50`, `LTU country 112`; the 914.8 km total
matches). The LandCheck mid-Atlantic–Iberia line gives two segments
(`sea 1820`, `coast 723`), not the README's three; the two-segment answer
follows the README's own merging rule. The shipped guidance does not quote
these outputs.

### Shipped guidance

No sentence in `skills/open-map-stack/references/analytics.md` is wrong for
the new versions, and every call it shows returns what it prints. One
sentence in each passage is less exact than it could be: "verify polyline
support on the installed release before relying on it". The polyline calls
need the same `[batch]` extra as the batch calls. Changing it is optional and
would go in its own pull request, because it changes shipped guidance.

### Limits of the re-review

Python only, Linux x86_64, bundled L10 data. The npm `0.1.2`/`0.2.0`
packages and their `{ lon, lat }` object form were not run (no npm install in
this review). The optional refinement files were not tested.

## What was run (2026-12-21, 0.1.1)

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

All three were closed on 2026-12-25 by upstream PR #31; see the re-review above.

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

## Limits of the 0.1.1 review

Tested Python `0.1.1` on Linux x86_64 with the default bundled L10 datasets
only. Not executed: the npm JavaScript runtime, optional refinement files
(`load_refinement`; the README describes `coastal_osm_L10.tflr` and
`borders_L10.tfcr`, but neither `0.1.1` wheel includes them and the README does not
say where to download them), or `[batch]` vectorized throughput with `numpy`/`t3grid`.
`tests/test_landcheck_countrycheck.py` encodes the Python lookup, edge-case,
and error-handling checks and skips cleanly where the packages are not
installed.
