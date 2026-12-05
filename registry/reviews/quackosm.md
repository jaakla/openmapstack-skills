# QuackOSM review

Reviewed 2026-12-04. Verdict: `situational`. The shipped guidance is in
[data-sources.md](../../skills/open-map-stack/references/data-sources.md);
`tests/test_quackosm.py` proves the behaviour it relies on.

## What was run

QuackOSM 0.20.0 from PyPI in a Python 3.12 venv (DuckDB 2.0.1, pyosmium 4.3.2,
GeoPandas 1.2.1, Shapely 2.2.0, PyArrow 26.0.1) on an 8-core x86_64 Linux host
with 16 GB RAM, about 3.5 GB free. Input: a Geofabrik Estonia extract dated
2026-12-01 (125 MB). References for the same filters: pyosmium's libosmium
area assembler (`FileProcessor.with_areas()`), and GDAL 3.12.2's OSM driver
(`ogr2ogr ... multipolygons -spat ... -where "building IS NOT NULL"`).
osmium-tool was not installed on the host, and this GDAL build has no Parquet
driver, so the `ogr2ogr -f Parquet` route in the guidance could not be timed.
Time and memory are `/usr/bin/time -v` wall clock and maximum resident set
size of the largest process; "tree" is the summed RSS of the process group
sampled every 0.3 s, which counts shared pages more than once.

| Job | Tool and settings | Time | Peak RSS (tree) | Temp disk |
|---|---|---|---|---|
| Buildings, Tartu centre box (9,264) | QuackOSM, `--memory-limit` 1 GB | 9.9 s | 1.03 GB (1.0) | 35 MB |
| | QuackOSM, defaults | 12.8 s | 1.04 GB (1.2) | 35 MB |
| | QuackOSM, DuckDB `memory_limit` 500 MB, 2 threads | 13.4 s | 0.76 GB (0.9) | 34 MB |
| | QuackOSM, cached rerun | 1.0 s | 0.23 GB | none |
| | GDAL OSM driver to GeoPackage | 8.0 s | 0.83 GB | 5 MB |
| | pyosmium areas | 27.1 s | 0.48 GB | none |
| `amenity=school`, whole country (556) | QuackOSM, defaults | 10.7 s | 1.04 GB (1.3) | 1 MB |
| | pyosmium areas | 7.1 s | 0.48 GB | none |
| Buildings, whole country (905,080) | QuackOSM, defaults | stopped | (2.4 GB) | 196 MB |
| | QuackOSM, `--memory-limit` 1 GB, `--cpu-limit 2` | 35.7 s | 1.27 GB (1.4) | 199 MB |
| | QuackOSM, DuckDB `memory_limit` 1 GB, 2 threads | 19.2 s | 1.19 GB (1.5) | 275 MB |
| | GDAL OSM driver to GeoPackage | 13.3 s | 0.83 GB | 215 MB |

The default country-wide run was stopped by the review's 2 GB guard, not by
the tool; the kill left the tool's temporary directory in the working
directory. DuckDB's `memory_limit` (passed through
`duckdb_conn_kwargs={"config_kwargs": ...}`) does not bound process memory:
500 MB gave 0.76 GB. `--memory-limit` is the total the tool assumes the
machine has, not a DuckDB setting.

## Correctness

- District buildings: the same 9,264 feature ids as pyosmium and as GDAL,
  zero symmetric-difference area against pyosmium, the same nine holes.
- Schools: the same 556 ids as pyosmium (77 nodes, 476 polygons, 3
  multipolygons), identical geometry.
- Country-wide buildings: all 905,080 geometries valid. GDAL's multipolygon
  layer had 904,911, of which 14 invalid; the difference is 154 tagged nodes
  and 4 unclosed ways, which GDAL puts in other layers, and 11 closed ways
  GDAL left out. Two relations that are invalid in GDAL differ in area by up
  to 0.2 %; all others match.
- Closed ways become polygons by tag rules: a closed `highway` stays a line,
  `area=yes` forces an area, `area=no` a line. Untagged member ways and
  untagged nodes are not emitted. Multipolygon relations keep their holes.
- Output is lon/lat. Exploded output is GeoParquet 1.0.0 with no `crs` key
  (meaning OGC:CRS84) and a bbox; compact output is 1.1.0 with an explicit
  WGS 84 lon/lat CRS. Default is a `tags` map without a tag filter and one
  column per filter key with one.
- A tag filter drops every tag outside the filter, including `name`, unless
  `keep_all_tags` is set. Editing metadata keys such as `source` are dropped
  by default.
- The geometry filter keeps whole features that intersect it; nothing is
  clipped.

## Cache, downloads, versions

- Results go to `files/` under the current directory unless
  `working_directory` is set. The name is the PBF base name, an 8-character
  hash of the tag filter, one of the geometry filter, the tag mode and the
  sort flag. File content, size and time are not part of it: replacing the
  PBF under the same name returned the old result unchanged until
  `ignore_cache` was set. By the source, an explicit output path that exists is reused the same way (not run).
- With a geometry and no file (one run, a box in Monaco, Geofabrik source) it
  downloaded `geofabrik_europe_monaco.osm.pbf` into the working directory and
  an extract index into `~/.cache/osmfinder`. The result name then carries
  only the two hashes, and nothing records the extract date. The run finished
  with exit code 0 after warning that the chosen extract covered 85 % of the
  box.
- The first use with a DuckDB version runs `INSTALL spatial`, which needs the
  network once.
- Requirement is `duckdb>=1.1.2` with no upper bound. The offline test passes
  on DuckDB 1.5.3, 2.0.0 and 2.0.1, so there is no conflict with the versions
  this repository pins and tests.
- The released command line fails at import with typer 0.29
  (`Option() got an unexpected keyword argument 'click_type'`); upstream fixed
  it on 2026-11-24 without a release. The review used `typer<0.29` for
  command-line runs. The Python API is not affected.
- A script that calls the API without an `if __name__ == "__main__":` guard
  failed in one run and printed multiprocessing errors in another.
- Upstream: Apache-2.0, not archived, repository created December 2023, six
  releases in the last eight months, last push 2026-11-24, one main author.

## Limits

One host, one release, one regional extract, a few runs each with no repeats;
other agents shared the machine, so timings are indicative. Not covered:
extracts larger than a small country, behaviour when memory truly runs out,
the other download sources, geocoded and H3/S2/geohash filters, custom SQL
filters, multiple input files, DuckDB database output, osmium-tool
`tags-filter`/`export` timing, Windows and macOS. The test does not run in CI
because the packages are not installed there; it skips.
