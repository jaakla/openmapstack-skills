# GDAL raster utilities review

Reviewed 2026-12-12. Verdict: `recommended`. Part of the core raster stack review of
#159; it lands here with the `gdaldem` warning of #158 because guidance about
a tool and its registry entry go in the same change. The other raster tools
are reviewed in `raster-stack.md`.

## What was run

GDAL 3.13.4 command-line tools and Python bindings in
`ghcr.io/osgeo/gdal:ubuntu-small-3.13.4` (digest
`sha256:8e046b5a136714258d371e3b6b56a231832654ed05bf101a116d92db1effa1bf`),
through `tests/test_gdal_raster_cli.py` (7 checks on synthetic rasters).
`.github/workflows/raster-tools-review.yml` runs it in that container. The
slope comparison was also run with GDAL 3.12.2 on the host for #158, with the
same results.

## Results

`gdalwarp` and `gdal raster reproject` give identical pixels, geotransform and
nodata. `gdal_translate -of COG` and `gdal raster convert --of COG` both pass
`validate_cloud_optimized_geotiff.py`. `gdalbuildvrt` and `gdal raster mosaic`
both rebuild a split source exactly.

Slope of a plane with a true slope of 0.5729°, DEM in EPSG:4326 at 58.4°N:

| Command | Median slope |
|---|---|
| `gdaldem slope`, no scale (ratio from the CRS since 3.11) | 0.5729 |
| `gdal raster slope` | 0.5729 |
| `gdaldem slope -s 111120` | 0.30, the cos(latitude) error |
| reprojected to EPSG:3301 first | 0.5719 |
| the same DEM without a CRS | 89.9 |

- Since 3.13 the GTiff driver reports `LAYOUT=COG` from a structural
  heuristic ([NEWS](https://github.com/OSGeo/gdal/blob/v3.13.4/NEWS.md)). A tiled
  GeoTIFF with `gdaladdo` overviews appended after the data reports
  `LAYOUT=COG` but fails the validator. GDAL 3.12.2 does not report it for
  the same file.
- An unsupported creation option, such as `-co TILED=YES` on the COG driver,
  only warns and exits 0.
- The `gdal raster` commands refuse to overwrite an existing output without
  `--overwrite`; `gdal_translate` overwrites silently.
- `gdalwarp` reads averaged overviews by default. On a 64 × 64 raster of ones
  with averaged overviews, a 4 times coarser `-r sum` gives 256 instead of
  4,096, and `-r near` or `-r mode` on classes 10 and 30 can return 20.
  `-ovr NONE` fixes both.
- When only an internal validity mask hides cells and no nodata value is set,
  `gdalwarp` writes them as valid zeros. `-dstnodata` keeps them invalid.
  Both points were checked on GDAL 3.12.2 and are tested in
  `tests/test_gdal_raster_cli.py`.
