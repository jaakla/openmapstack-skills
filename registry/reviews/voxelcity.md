# VoxelCity review

Reviewed 2026-12-04. VoxelCity (`kunifujiwara/VoxelCity`; the PyPI distribution,
module and CLI are `voxcity`) 1.9.0 on Python 3.12.14, Linux x86_64, CPU only,
no Earth Engine or other credentials on the host. Verdict: **situational**.
The shipped guidance is in
[terrain-and-point-clouds.md](../../skills/open-map-stack/references/terrain-and-point-clouds.md#voxel-city-models-for-microclimate-simulation);
`tests/test_voxelcity.py` holds the offline checks.

## Install

`uv pip install voxelcity` fails: no such distribution. `uv pip install voxcity`
resolved without conflicts (`uv pip check` clean) to 222 packages and a 2.3 GB
environment. The largest parts are VTK (pyvista), llvmlite (numba), pyarrow and
the Google API client; `earthengine-api` and `geemap` are hard dependencies even
when unused. Taichi (GPU) is an optional extra and was not installed.
`import voxcity` is lazy (19 MB RSS); a model build peaks near 0.5 GB.

## What ran

Area: a 300 m square centred on 26.7225 E, 58.3801 N (Tartu old town), 5 m
voxels. Every run stayed at or below 0.50 GB peak RSS.

| Run | Sources | Result |
|---|---|---|
| CLI `generate` | OSM buildings, land cover, trees; flat terrain | Failed after 133 s, exit 1: three concurrent Overpass queries met HTTP 502/429, two of the three built-in endpoints were unreachable |
| Python API, `parallel_download=False` | same | 60 x 60 x 7 voxels in 67 s (network wait), two queries served from the cache |
| Python API | OSM buildings (cached), ESA WorldCover, canopy-height tiles and Copernicus DEM over anonymous HTTPS | 60 x 60 x 13 voxels in 5 s |
| Python API | Earth Engine names for land cover, canopy and terrain | Exit 0 in 46 s with OSM land cover, zero canopy and flat terrain; see provenance |
| CLI `export` | OBJ, ENVI-met INX + EDB, PALM static driver, MagicaVoxel, NetCDF, GeoTIFF | All written in 6 s; CityLES export also ran from Python |
| Simulation | direct solar map, sky view factor, green view index | 2.5 s (first call, JIT), 2.1 s, 3.5 s |

## Checks against independent results

- **Grid.** Rectangle edges measured on the WGS 84 ellipsoid: 300.000 m
  (west, east), 300.011 m (south), 299.989 m (north); 60 cells each way. Cells
  are an affine lon/lat grid aligned to true north, indexed north, east, up from
  the south-west corner. In EPSG:3301 the same rectangle is rotated 2.32 degrees
  from grid north, about 12 m across the model, so the arrays do not align with
  L-EST rasters.
- **Footprints.** Buildings were taken from the Estonia extract of 2026-12-01
  with GDAL's OSM driver (75 intersecting the area) and tested at cell centres:
  1,152 building cells against VoxelCity's 1,291, intersection over union 0.88,
  falling to 0.21-0.27 for a flipped or transposed grid and 0.61-0.63 for a
  one-cell shift. All 147 extra cells follow from its rule for overlapping
  footprints: a cell is a building when one footprint covers more than 30% of
  it. Built area is 32,271 m2 against 28,792 m2 in the source, +12%.
- **Heights.** A `height` tag is used as is; otherwise levels x 3 m. Of 92
  fetched footprints 32 had neither and became 10 m (255 of 1,291 building
  cells). The default is logged at INFO (`ComplementHeight=10`, "32 of the
  total 92 ... did not have height data") and the building table keeps a
  `height_source` column, but the saved model attributes do not record the
  default. Building voxels per column equal round-half-up(height / voxel size)
  in every cell.
- **Shadows.** With trees removed, the direct-beam map for a sun at azimuth
  160, elevation 20 matched an independent ray march in all 2,309 ground cells
  (861 shaded); lit cells were DNI x sin(elevation). With the sun on the
  opposite side agreement was 0.59.

## Provenance, cache and licences

The saved HDF5 holds the rectangle, voxel size, rotation, axis order and four
source names. It holds no snapshot date, dataset version, licence, URL or
default height. In the run that asked for Earth Engine sources without
credentials, the file names the requested terrain and canopy sources although
the data are flat and empty; only the land-cover fallback is recorded as what
was used. The fallbacks are INFO log lines, not warnings or errors.

Vector downloads are pickled under `~/.voxcity/cache` (or `VOXCITY_CACHE_DIR`),
keyed by the exact arguments, and never expire. Rasters go to the work
directory, a temporary folder by default in the CLI.

The code is MIT. Fetched data carry their own terms: OSM is ODbL; the
automatic choice for Estonia is OSM plus Microsoft footprints, canopy-height
tiles and FABDEM, and FABDEM is CC BY-NC-SA. Copernicus GLO-30 is a surface
model, so it already contains buildings.

## Maintenance

MIT, not archived, 637 stars, last push 2026-11-26, two open issues, a test
workflow and 198 files under `tests/`. 171 PyPI releases since December 2024,
most recently 1.9.0 on 2026-10-31, three to twelve in most months of 2026. One
author has 1,450 of about 1,465 commits.

## Limits of this review

One host, one release, one 300 m area with flat or 30 m terrain. Not covered:
Earth Engine sources, the GPU simulators, rotated rectangles, CityGML input,
models larger than a few blocks, time-integrated solar with weather files,
and whether ENVI-met, PALM or CityLES accept the exported files. The reference
footprints are three days older than the live OSM data and exclude
`building:part` features; two extra cells trace to that. The surface-model
remark rests on the dataset definition and the observed 36-73 m range, not on
a comparison with a terrain model.
