# Core raster stack review

Reviewed 2026-12-12 for #159: rasterio, rioxarray with xarray, odc-stac with
odc-geo, pystac-client, exactextract and planetary-computer. The shipped
guidance already recommends all six; this review records what was checked and
what to watch for. The seventh tool of #159, the GDAL raster utilities, is
reviewed in `gdal-raster.md`, which lands with the `gdaldem` guidance of #158
(pull request #160) as the same-change rule requires.

## What was run

- Python 3.13.15 with `evals/requirements-raster-stack.txt`: rasterio 1.5.2
  (wheel with GDAL 3.12.2), rioxarray 0.25.2 (0.25.3 since the re-review of
  2026-12-28 below), xarray 2026.12.0, odc-stac 0.5.3,
  odc-geo 0.5.4, pystac-client 0.9.1, pystac 1.16.1, exactextract 0.3.0,
  planetary-computer 1.0.0, dask 2026.11.0, geopandas 1.2.1. rioxarray 0.25
  needs Python 3.13; the raster-access example lock stays on 0.23.0 for 3.12.
- The exactextract 0.3.0 command line in `isciences/exactextract:v0.3.0`
  (digest `sha256:23200dfcfe4c9d34bfd9a7ca197b7a32db85ba3274fc0407bdebd0e1cad8e206`);
  the PyPI wheel has no command line.
- `tests/test_raster_stack_review.py` (30 checks) runs offline on synthetic rasters,
  local STAC items and loopback fakes of a STAC API and of the Planetary
  Computer token and blob endpoints. The workflow
  `.github/workflows/raster-stack-review.yml` runs it.
- `evals/raster_stack_live_probe.py` ran against Earth Search, Planetary
  Computer and CDSE on 2026-12-12 22:34 UTC (Tartu, May-August 2026). Its output
  is quoted under each tool.

## rasterio 1.5.2

Window reads equal the array slice and carry the right window transform. A
boundless read fills with the file's nodata. Nodata and an internal per-dataset
mask round-trip, with no `.msk` sidecar. `driver="COG"` writes a COG with
overviews that reads back identically. `reproject` without `dst_nodata` writes
the source nodata outside the footprint.

- A COG opened `r+` raises unless `IGNORE_COG_LAYOUT_BREAK=YES`: rewrite it
  instead of updating it.
- The wheel bundles its own GDAL (3.12.2 for 1.5.2), which can differ from the
  GDAL command line on the same host.
- Checked on 2026-12-29 for #198: rasterio 1.5.2 sets a band's NoData through
  GDAL's double API, also on an `int64` or `uint64` band. A NoData beyond 2^53
  is rounded to the nearest double: `nodata=2**53 + 5` is declared as
  2^53 + 4, so a masked read hides the valid code 2^53 + 4 and counts the
  NoData cells as data. Once that double reaches 1e17, only its leading digit
  is written: `nodata=-2**63` is declared as -9, `2**60` and
  99999999999999999 as 1. A masked read then counts the NoData cells as data
  and hides every valid cell holding that digit, such as class 1. Values a double
  holds exactly below 1e17 (-1e16, `-2**53 - 2`, -9999) are written correctly;
  `gdal_translate -a_nodata` writes -2**63 and 2**60 exactly. Reading a file
  that declares an exact `int64` NoData beyond 2^53, `src.nodata` is a float
  and reports it rounded, while the mask uses the file's exact value.

## rioxarray 0.25.3 + xarray 2026.12.0

Reviewed on 0.25.2; re-reviewed on 0.25.3 on 2026-12-28 for #267. CRS and
transform survive band math. With nodata declared again, `rio.to_raster(driver="COG")`
writes a COG with the CRS and NaN nodata.

- Without `masked=True`, a float result of band math keeps the source nodata
  (0), which now marks a valid NDVI of 0. With `masked=True` the result has no
  nodata at all, and `keep_attrs` does not restore it. Write nodata again before
  saving.
- `rio.reproject` computes the dask graph and returns a NumPy-backed array.
- The `.rio` accessor exists only after `import rioxarray`; `import odc.geo.xr`
  does not register it.
- 0.25 requires Python 3.13.

Re-review of 0.25.3 (2026-12-28, #267). The release notes list five bug fixes
and nothing breaking: clipping integer data without nodata, Zarr convention
identification by uuid, the `_FillValue` of `rio.reproject(nodata=...)`,
`allow_one_dimensional_raster` in `clip_box`, and closing files of a file
opened as several datasets. `tests/test_raster_stack_review.py` ran with the
pinned stack and 0.25.3, and with 0.25.2 as control: 28 passed, and the
exactextract command-line check skipped without its image, on both. The
documented use ran on both versions on a 512 x 512 window (uint16, nodata 0)
of B04 and B08 from the Earth Search scene of the live probe, with a 16 x 16
nodata corner added: an unmasked chunked load, masking 0, scale and offset, the
guarded normalized difference, `write_nodata(nan)` with `encoded=False` and
`True`, and `to_raster(driver="COG")`. On both versions the COG reopens with
layout COG, NaN nodata, EPSG:32635 and the source transform, its NaN mask equals
a rasterio and NumPy oracle, values differ from it within float32 rounding (below 1e-6),
and its pixels are identical between the versions. The traps above hold
on 0.25.3: the index still carries nodata 0 before it is declared again;
`masked=True` band math has no nodata or encoded nodata, also with
`keep_attrs=True`; `rio.reproject` of a chunked input returns NumPy, equal to
a rasterio warp on the same grid; `.rio` appears only after `import rioxarray`;
uv on Python 3.12 cannot install 0.25.3 and resolves `rioxarray` to 0.23.0.

Two results differ between the versions, both as the notes describe:

- `rio.reproject(..., nodata=65535)` of an unmasked array whose nodata is 0
  filled the outside with 65535 on both, but 0.25.2 kept nodata 0, so the
  written file declared 0 and left the fill as valid data. 0.25.3 declares
  and writes 65535.
- `rio.clip` of integer data without nodata filled the outside with 0 and no
  nodata on 0.25.2. 0.25.3 fills it with the dtype's default nodata (65535 for
  uint16) and declares it.

## odc-stac 0.5.3 + odc-geo 0.5.4

Offline items in the Earth Search style (assets `red`/`nir`, `raster:bands`
with scale and offset) and the Planetary Computer style (assets `B04`/`B08`, no
`raster:bands`) both resolve `red` and `B04`. On an aligned grid the load
equals a rasterio read pixel for pixel.

Live, the same scene (S2A, 2026-06-29, tile T35VME) through the alias `red`:

```
earth-search: baseline 05.12, dtype uint16, attrs {'nodata': 0}, raster:bands [{'nodata': 0, 'data_type': 'uint16', 'spatial_resolution': 10, 'scale': 0.0001, 'offset': -0.1}]
planetary-computer: baseline 05.12, dtype float32, attrs {}, raster:bands None
same grid True; identical values True
```

- Scale and offset are never applied. The same digital numbers come with a
  documented offset of -0.1 from one catalogue and none from the other.
- The dtype and nodata follow the catalogue metadata: without `raster:bands` a
  band loads as float32 with NaN, double the memory.
- Items that do not declare the projection extension fail with "Failed to
  auto-guess CRS/resolution", and undeclared `eo:bands` aliases are not found.
- `groupby="solar_day"` merges two scenes either side of UTC midnight, but
  labels the group with the first UTC time (28 June for a solar 29 June).
- Passing the native `crs` and `resolution` explicitly snaps an off-lattice
  source grid to the resolution lattice. The result is 65 × 65 resampled
  pixels instead of the native 64 × 64; `anchor="floating"`, or no explicit
  grid, keeps the native pixels.

## pystac-client 0.9.1

Offline, against a loopback STAC API: item iteration pages to completeness
with and without `numberMatched`; `query` and CQL2 `filter` agree where both
are supported. Live:

```
earth-search: conforms {'query': True, 'filter': False}; query 10, filter 73, unfiltered 73; filter ignored: True; ids without collections: True
planetary-computer: conforms {'query': True, 'filter': True}; query 10, filter 10, unfiltered 69; filter ignored: False; ids without collections: refused: {"error":"Item Search requires collections or a collection filter."}
cdse: conforms {'query': True, 'filter': True}; query 10, filter 10, unfiltered 73; filter ignored: False; ids without collections: refused: {"detail":{"code":"CollectionInQuerryIsMissingError","message":"Search requests
```

- Earth Search does not conform to CQL2 filter. pystac-client only warns
  (`DoesNotConformTo`) and the server returns the unfiltered set. Check
  `conforms_to(ConformanceClasses.FILTER)` or use `query`.
- Planetary Computer and CDSE return no `numberMatched`: `matched()` is `None`,
  so completeness cannot be checked against a count there.
- Searching by `ids` needs `collections` on Planetary Computer and CDSE.
- The default `max_retries=5` does not retry HTTP 429, and a `Retry` with
  `status_forcelist` still does not retry the POST search unless
  `allowed_methods=None`. CDSE answered 429 after a short burst.

## exactextract 0.3.0

A 3 × 3 raster of 10 m cells with values 1-9, and a zone covering four cells
by 0.5, 1.0, 0.4 and 0.8, gives mean 3.0 and count 2.7 (computed by hand: 8.1 /
2.7). With one covered cell as nodata it gives 3.588 and 1.7. The command line
gives the same values.

- `frac` is ordered like `unique`, in the order classes are first met, not
  sorted: read the two together.
- Results with `output="pandas"` are indexed 0..n-1. `zones.join(result)` on a
  zones table with any other index silently gives NaN; use `include_cols`.
- Zones in another CRS only raise a warning, and the result is wrong (count
  about 1e-10).
- The command line picks the writer from the output extension (`.csv`, `.shp`,
  `*json`, `.nc`, `.parquet`, `PG:`). It has no GeoPackage writer, in 0.3.0 or
  on `master`. Without `-f` there is no id column, and the CSV header carries
  an empty field. The default Python output is a list of GeoJSON features.

## planetary-computer 1.0.0

```
planetary-computer: unsigned 409 PublicAccessNotPermitted; token ttl 2699 s (se=2026-12-12T23:20:02Z); signed read (4, 4); expired/tampered 403 AuthenticationFailed
```

Offline, against loopback token and blob endpoints (`PC_SDK_SAS_URL`):
tokens are cached per account and container and are renewed only when less
than 60 s remain. Unsigned and expired reads raise errors; they never return
zeros.

- A token lasts about 45 minutes. A signed href keeps its token: `sign` returns
  any href that already has `st`/`se`/`sp` unchanged, even when expired. Sign
  again from the unsigned href.
- A lazy graph built before the token expired fails mid-run with
  `TIFFReadEncodedTile ... got 0 bytes`, not with a 403: it looks like a corrupt
  file.
- No release since 1.0.0 (July 2023). It uses a class-based Pydantic config,
  which Pydantic 2 deprecates and Pydantic 3 removes.

## Shipped guidance that disagrees with this review

Not changed here, reported for a follow-up issue:

- `formats-and-crs.md` calls `da.rio.reproject(...)` without `import rioxarray`.
  The `ndvi_max.rio.to_raster(...)` snippets, now in `sentinel-2-imagery.md`
  and `processing.md`, import it since #196.
- `raster-grids-and-zonal.md` joined exactextract results with `zones.join(result)`.
  Fixed for #329: the snippet reprojects the zones to the raster CRS and joins
  by a key column; `tests/test_raster_zonal_snippets.py` runs it.
- `terrain-and-point-clouds.md` runs `exactextract ... -o buildings_with_height.gpkg`
  without `-f`; 0.3.0 exits with "Unknown output format".
