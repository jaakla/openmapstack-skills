# Processing Stack

For selected existing tools and runnable dlt/Dagster/dbt/Observable/QGIS examples,
see `established-stack.md`. Keep one owner per transformation/dependency;
optional tool runtimes are required only for selected integration work.

The actual mechanics of moving and transforming data: GDAL/OGR for the C-foundation, Python for orchestration and analysis, DuckDB and PostGIS for SQL-side compute, PDAL for point clouds.

## Choosing the right layer

| Task profile | Use |
|---|---|
| Single conversion or reprojection | GDAL/OGR CLI (`gdalwarp`, `ogr2ogr`) |
| Iterative analysis, < 50M features | DuckDB Spatial in a notebook or script |
| Production query layer, multi-user | PostGIS |
| Multi-band raster time series, lazy/dask-backed | xarray + rioxarray + odc-stac |
| Vector wrangling in Python | GeoPandas (Shapely 2.x backend) |
| Truly distributed (>100M features, multi-node) | Apache Sedona |
| Point cloud | PDAL pipelines |

The default mental model: **CLI for one-shots, DuckDB for analytics, PostGIS for serving, Python for glue and ML.**

## Runtime and environment defaults

Use `conda-forge` or containers for GDAL/PROJ/GEOS/QGIS stacks. Pip-only environments are acceptable only when the project already pins and tests the native dependencies.

On macOS, modern Debian/Ubuntu, and Fedora 38+, `pip` against the system Python is blocked by PEP 668 (`error: externally-managed-environment`). Default to a venv for any pipeline you do not run via conda or a container:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Pin DuckDB explicitly. The Homebrew CLI and the PyPI wheel drift by patch release; spatial functions (`ST_SetCRS`, `always_xy := true`, `ST_Read` options) and even base SQL behaviour can differ between, say, 1.5.0 and 1.5.2. If a script uses both interfaces, install the same version in both and exercise the SQL through whichever one you ship — a query that runs fine via `duckdb.connect()` may error on `duckdb` CLI.

Minimum checks before debugging data issues:

```bash
gdalinfo --version
ogrinfo --formats | grep -E 'Parquet|GPKG|FlatGeobuf'
projinfo EPSG:3301
duckdb -c "INSTALL spatial; LOAD spatial; SELECT duckdb_proj_version();"
python -c "import geopandas, shapely, pyproj, rasterio; print(geopandas.__version__)"
```

For reproducible projects, commit an `environment.yml`, `pixi.toml`, or Dockerfile, and record tool versions in the data manifest.

## GDAL / OGR — the foundation

These ship with QGIS and are available on every Linux distribution.

### Inspection

```bash
# Vector
ogrinfo -so input.gpkg                # summary, all layers
ogrinfo -al -so input.gpkg layer_name # one layer's schema, extent, CRS

# Raster
gdalinfo input.tif                    # full metadata, CRS, extent, bands
gdalinfo -stats input.tif             # with computed band statistics
gdalinfo -mm input.tif                # min/max only (faster)
```

### `ogr2ogr` — the universal vector ETL tool

```bash
# Format conversion
ogr2ogr -f Parquet output.parquet input.gpkg

# Reprojection
ogr2ogr -t_srs EPSG:3301 output.gpkg input.gpkg

# Spatial filter (clip to bbox)
ogr2ogr -spat 24.5 59.3 25.0 59.5 output.gpkg input.gpkg

# Attribute filter
ogr2ogr -where "type = 'highway'" output.gpkg input.gpkg

# Combined: reproject, clip, filter, rename layer
ogr2ogr -f Parquet \
  -t_srs EPSG:3301 \
  -spat 24.5 59.3 25.0 59.5 -spat_srs EPSG:4326 \
  -where "amenity IN ('cafe','restaurant')" \
  -nln food_places \
  food.parquet osm-pois.gpkg

# Load to PostGIS (fast bulk import)
ogr2ogr -f PostgreSQL "PG:host=localhost dbname=gis user=postgres" \
  input.gpkg \
  -nln target_table -lco GEOMETRY_NAME=geom -lco FID=id \
  -nlt PROMOTE_TO_MULTI \
  -lco UNLOGGED=ON \
  --config PG_USE_COPY YES
```

`PG_USE_COPY YES` switches to PostgreSQL `COPY` protocol — significantly faster than INSERT for bulk loads.

### `gdalwarp` — raster reprojection and mosaicking

```bash
# Reproject + resample
gdalwarp -t_srs EPSG:3301 -tr 10 10 -r bilinear input.tif output.tif

# Cut to a polygon
gdalwarp -cutline aoi.gpkg -crop_to_cutline input.tif clipped.tif

# Mosaic many tiles
gdalwarp -of COG -co COMPRESS=DEFLATE tile_*.tif mosaic.tif

# Or build a virtual mosaic without copying (often the right move):
gdalbuildvrt mosaic.vrt tile_*.tif
gdal_translate -of COG mosaic.vrt mosaic_cog.tif
```

### Resampling method selection

| Data type | Method |
|---|---|
| Continuous (elevation, temperature, reflectance) | `bilinear` (default), `cubic`, `cubicspline`, `lanczos` |
| Categorical (land cover classes, masks) | `near` or `mode` (`gdalwarp -ovr NONE -dstnodata <unused code> -r near` or `mode`) |
| Aggregating (high-res → low-res continuous) | `average` |
| Counts per cell (population, events, volume) | `sum` (`Resampling.sum` / `gdalwarp -ovr NONE -ot Float64 -dstnodata nan -r sum`) |

Never use `bilinear` on categorical data — it invents interpolated class values that don't exist.

#### Regridding counts

- Load count rasters with their mask (`read(1, masked=True)`), turn invalid cells into `NaN`, and apply band `scales`/`offsets` before summing, regridding, or converting density; `read(1)` ignores internal validity masks when no nodata value is set and silently inflates totals while `diff` stays 0. A masked read hides only what the file itself marks invalid: a sentinel the file does not declare, or one its own mask marks as valid, is summed as data while `diff` stays 0, so check the file's NoData against the source's documentation.
- Neither rasterio nor `gdalwarp` combines every kind of mask: rasterio can ignore an alpha band, and `gdalwarp` ignores an internal mask when a nodata value is also set. For such files, read the array, set cells invalid in any mask to `NaN`, and continue with the snippet.
- Density (such as people per km²) is not a count: for totals, mask invalid cells to `NaN` and multiply by source cell area in the density's own unit on the source grid before regridding (resample density as a continuous rate only for rate outputs).
- Regrid counts with `Resampling.sum` or `gdalwarp -ovr NONE -ot Float64 -dstnodata nan -r sum` (never `average` or `bilinear`; without `-ovr NONE`, `gdalwarp` can read averaged overviews and drop counts; without `-dstnodata`, areas masked only by an internal mask become real zeros; it also sums raw values, so use the snippet below for a band with a scale or offset).
- Compare the `float64` valid total before and after, report the difference, and do not use the result until any material difference is explained: `Resampling.sum` splits partly overlapping cells by their overlap in grid coordinates (in a geographic CRS that is degrees, not ground area) and is not guaranteed exact — totals can drop across CRSs (even on padded grids), on aligned grids in a geographic CRS where GDAL drops half-pixels on coinciding cell edges, or by tiny slivers at unpadded projected edges.
- `Resampling.sum` is warp-only (not `DatasetReader.read()` or `build_overviews()`); use a `float64` destination and explicit `src_nodata`/`dst_nodata` as safeguards.

```python
import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.warp import Resampling, reproject

with rasterio.open(src_path) as src:
    if ColorInterp.alpha in src.colorinterp:
        raise ValueError("alpha band: set cells with alpha 0 to NaN first")
    src_counts = np.ma.filled(src.read(1, masked=True).astype("float64"), np.nan) * src.scales[0] + src.offsets[0]
    src_transform, src_crs = src.transform, src.crs
if not np.isfinite(src_counts).any():
    raise ValueError("source has no valid cells")
dst_counts = np.full(dst_shape, np.nan, dtype="float64")
reproject(src_counts, dst_counts, src_transform=src_transform, src_crs=src_crs, src_nodata=np.nan,
          dst_transform=dst_transform, dst_crs=dst_crs, dst_nodata=np.nan, resampling=Resampling.sum)
src_total = float(np.nansum(src_counts, dtype="float64"))
dst_total = float(np.nansum(dst_counts, dtype="float64"))
diff = dst_total - src_total
```

#### Class area

Compute class area on the native grid after loading with the validity mask (`read(1, masked=True)`, or turning invalid cells into `NaN`): counting pixels gives wrong areas and shares in a geographic CRS or any non-equal-area projection, and ignoring an internal mask or alpha band counts invalid cells as area (see the mask rule under [regridding counts](#regridding-counts)). Resampling classes with `near` or `mode` (pass `-ovr NONE` to `gdalwarp` so it skips averaged overviews, and `-dstnodata` with an unused code that fits the output data type (widen it with `-ot` if none is free) so cells hidden by an internal mask do not become class 0) keeps the codes valid but changes the class areas. Keep 64-bit class codes in the masked integer array and pass `nodata=None`, so the mask alone marks NoData: converting them to `float64` for `NaN` merges codes of magnitude above 2^53, rasterio reports a file's NoData as a float that cannot hold such a code exactly, and GDAL's warper (`gdalwarp -r near` or `mode`, rasterio `reproject`) rounds codes of magnitude 2^52 or more, so remap such codes to small integers before you regrid them. The geographic branch assumes the WGS84 ellipsoid: on a sphere its areas are off by up to about 1%.

```python
import numpy as np
from rasterio.crs import CRS

def class_area_m2(classes, transform, crs, nodata=None, *, equal_area=False):
    crs = CRS.from_user_input(crs)
    if crs.is_geographic:  # unrotated WGS84 grid
        lat = transform.f + np.arange(classes.shape[0] + 1) * transform.e
        if transform.b != 0 or transform.d != 0 or lat.min() < -90 - 1e-6 or lat.max() > 90 + 1e-6:
            raise ValueError("geographic grid must be unrotated within [-90, 90] deg")
        a, e2 = 6_378_137.0, (1 / 298.257223563) * (2 - 1 / 298.257223563)
        s = np.sin(np.deg2rad(lat))
        q = s / (1 - e2 * s**2) + np.arctanh(np.sqrt(e2) * s) / np.sqrt(e2)
        row_area = 0.5 * a**2 * (1 - e2) * np.deg2rad(abs(transform.a)) * np.abs(np.diff(q))
    elif equal_area and crs.is_projected:  # equal-area projected CRS
        row_area = np.full(classes.shape[0], abs(transform.determinant) * crs.linear_units_factor[1] ** 2)
    else:
        raise ValueError("non-geographic CRS requires equal_area=True after verifying the projection is equal-area")
    data = np.ma.getdata(classes)
    valid = ~np.ma.getmaskarray(classes) & np.isfinite(data)
    if data.dtype.kind in "iu" and isinstance(nodata, (int, np.integer)):
        valid &= data != nodata  # integers compare exactly, also 64-bit codes
    elif nodata is not None and not np.isnan(nodata):
        if data.dtype.kind in "iu" and abs(nodata) >= 2**53:
            raise ValueError("float nodata cannot hold 64-bit codes exactly: pass nodata=None and use the mask")
        valid &= data != nodata
    vals = np.unique(data[valid])
    if vals.dtype.kind == "f" and np.any(vals != np.floor(vals)):
        raise ValueError("class values must be whole numbers")
    return {int(c): float(((data == c) & valid).sum(axis=1) @ row_area) for c in vals}
```

## Python — GeoPandas and Shapely 2

The Shapely 2.0 rewrite (2023) made GeoPandas dramatically faster for vectorized ops. Treat geometry columns as arrays, not as iterables.

### Idiomatic patterns

```python
import geopandas as gpd

gdf = gpd.read_file("input.gpkg")
gdf = gpd.read_parquet("input.parquet")  # GeoParquet

# Push filters into readers when possible
subset = gpd.read_file("input.gpkg", bbox=(24.5, 59.3, 25.0, 59.5), engine="pyogrio")
parquet_subset = gpd.read_parquet("input.parquet", bbox=(24.5, 59.3, 25.0, 59.5))

# Vectorized operations (fast)
gdf["area_m2"] = gdf.to_crs(3301).area
gdf["centroid"] = gdf.geometry.centroid
gdf_buffered = gdf.to_crs(3301).buffer(500).to_crs(4326)

# Spatial join (R-tree-backed automatically in GeoPandas)
joined = gpd.sjoin(points, polygons, how="left", predicate="within")

# Nearest-neighbor join
nearest = gpd.sjoin_nearest(points, lines, distance_col="dist_m")

# Output
gdf.to_parquet("out.parquet")  # GeoParquet
gdf.to_file("out.gpkg", driver="GPKG")
```

### Anti-patterns in Python

```python
# DON'T: row-by-row iteration
for idx, row in gdf.iterrows():
    row["new"] = row.geometry.area  # slow

# DO: vectorized
gdf["new"] = gdf.geometry.area

# DON'T: nested loops for spatial joins
for p in points.geometry:
    for poly in polys.geometry:
        if poly.contains(p): ...

# DO: sjoin
gpd.sjoin(points, polys, predicate="within")
```

## Apache Sedona — distributed processing

When data exceeds one machine's memory and a Spark cluster is already available, Apache Sedona adds spatial types and SQL to Spark. Try DuckDB Spatial or PostGIS on a larger machine first. Installing the `apache-sedona` Python package does not install PySpark or set up Spark. The sketch below shows the shape of a Sedona job and is untested: check it against the Sedona documentation for your Spark and Sedona versions.

```python
from sedona.spark import SedonaContext

config = SedonaContext.builder().appName("sedona-app").getOrCreate()
sedona = SedonaContext.create(config)

# Read GeoParquet
df = sedona.read.format("geoparquet").load("s3://bucket/huge_dataset.parquet")
df.createOrReplaceTempView("points")

# Distributed spatial join
result = sedona.sql("""
    SELECT p.*, poly.name 
    FROM points p, polygons poly 
    WHERE ST_Within(p.geometry, poly.geometry)
""")
```

## Python — xarray + rioxarray for raster

Use xarray for labelled multidimensional arrays, rioxarray for raster metadata
and appropriate rasterio-backed operations, and odc-stac for STAC loading.
**Lazy opening is not lazy execution.** Inspect the array/task graph before and
after reprojection, clipping, reductions and writing. Metadata inspection may
read headers; it must not be confused with loading the pixel array.

### Reprojection and materialization boundaries

For a small raster that fits the stated memory budget, `.rio.reproject()` is an
explicit eager operation. Opening it with `chunks=` does not make that warp
Dask-backed. For actual Dask reprojection, use a verified odc-geo or pyresample
path; [rioxarray documents this boundary](https://vylor.github.io/rioxarray/stable/rioxarray.html#rioxarray.raster_array.RasterArray.reproject).
Retain GDAL/rasterio for mature conversion, warping and writing rather than
assuming a new reader supplies all three.

The runnable [bounded raster example](../examples/raster-access/README.md) uses
`subset.odc.reproject(destination_grid, resampling=..., src_nodata=..., dst_nodata=..., chunks=...)`
with an explicit `GeoBox`: CRS, affine transform, shape and therefore resolution
and pixel registration. It selects a source window before graph construction,
including the resampling support needed around the AOI. Keep the source open
until execution. Verify that the warped array retains a Dask graph, then compute
only a budgeted output or use a verified chunked writer. `.values`, `.compute()`,
`.persist()`, and output writes are execution/memory boundaries, not evidence of
bounded resource use. Polygon clipping can also materialize; crop by a derived
window first and check the selected clipping implementation.

Pass the **in-memory** source nodata explicitly (for example NaN after masked
loading), and explicitly retain output nodata metadata before writing. Matching
grids alone does not ensure matching warp results: align transformation tolerance
and interpolation/aggregation settings in chunked and full-source checks.
Approximate transforms can select different class pixels at chunk boundaries;
the example uses exact transformation and documents its sampling-scale policy.

Choose chunks from storage block layout, dtype, bands, operation buffers and
worker concurrency, not a fixed byte-size rule. Align to storage tiles where
useful, but profile reprojection dependencies and output chunks separately.
Validate pixels, mask and transform against an independent rasterio/GDAL oracle;
check chunk edges, and use nearest/mode for categorical data.

### Optional concurrent COG reading

[async-geotiff](https://developmentseed.org/async-geotiff/latest/) with
[obstore](https://developmentseed.org/obstore/latest/) is an optional read path
for concurrent COG windows. It does not warp, resample, write, or automatically
choose an overview. Inspect the available levels, choose original resolution or
an explicit overview, and express each window in that level's pixel coordinates.

The [same runnable example](../examples/raster-access/README.md) bounds active
window reads, pixels per window, deadlines and transport retries, and consumes
results in batches. These bounds do not cap internal HTTP requests or decoded
tile memory: budget whole intersecting tiles, metadata prefetch, bands and
buffers. Preserve CRS, window transform, nodata/masks and scale/offset. Its
window records include raw `raster` samples with per-band `scales` and `offsets`:
`RasterArray` alone does not expose that calibration. Apply scale/offset only to
valid samples or preserve them for the downstream consumer. The underlying
`RasterArray.mask` uses True for valid pixels; `.as_masked()` converts to NumPy's
opposite mask convention. Do not turn missing codecs or failed reads into
empty/zero success. Verify decoder support on the selected runtime.

Assess [geoutils](https://geoutils.readthedocs.io/) for a concrete operation using
its current documentation and an executable check. A planned accessor or Dask
feature is not an installed capability. Keep existing tools when their verified
behavior already meets the need.

### STAC → xarray (the canonical satellite ingest pattern)

```python
from pystac_client import Client
import odc.stac
import planetary_computer
import rioxarray  # registers .rio, used for the write below

client = Client.open(
    "https://planetarycomputer.microsoft.com/api/stac/v1",
    modifier=planetary_computer.sign_inplace,
)
items = client.search(
    collections=["sentinel-2-l2a"],
    bbox=[24.5, 59.3, 25.0, 59.5],
    datetime="2025-06-01/2025-08-31",
    query={"eo:cloud_cover": {"lt": 20}},
).item_collection()

ds = odc.stac.load(
    items,
    bands=["B04", "B08", "SCL"],  # red, nir, scene classification
    chunks={"x": 1024, "y": 1024},
    resolution=10,
    crs="EPSG:3301",
    bbox=[24.5, 59.3, 25.0, 59.5],
)

# Mask, then convert, then composite, as in remote-sensing-and-change.md ("Cloud masking for
# Sentinel-2"): cloud, shadow and NoData classes in SCL, then each band's NoData (0),
# then each item's scale and offset (reflectance_coefficients, normalized_difference:
# remote-sensing-and-change.md). One pair per band must fit every item; if not, load in groups.
clear = ds.SCL.notnull() & ~ds.SCL.isin([0, 1, 3, 8, 9, 10])  # a missing class is not clear
(coefficients,) = {tuple(reflectance_coefficients(item, band) for band in ("B04", "B08"))
                   for item in items}
red, nir = ((ds[band].where(clear & (ds[band] != 0)) + offset / scale) * scale  # shift, then scale
            for band, (scale, offset) in zip(("B04", "B08"), coefficients))

# Lazy NDVI per timestep
ndvi = normalized_difference(nir, red)
# Explicit eager boundary: this selected AOI/output must fit the memory budget.
# For larger outputs use a verified chunked/streaming write path above.
ndvi_max = ndvi.max(dim="time").compute()
ndvi_max = ndvi_max.rio.write_nodata(float("nan"), encoded=False)  # 0 is a valid NDVI
ndvi_max.rio.to_raster("ndvi_max.tif", driver="COG")
```

`stackstac` is a leaner alternative; `odc-stac` is more featureful and is generally preferred.

## DuckDB Spatial — the analytics workhorse

DuckDB with the spatial and httpfs extensions is the most consequential addition to the open GIS stack in years. Single-binary install, embedded, reads GeoParquet over HTTP, has `ST_*` functions.

### Setup

```sql
INSTALL spatial; LOAD spatial;
INSTALL httpfs; LOAD httpfs;   -- for S3/HTTP reads
INSTALL h3 FROM community; LOAD h3;  -- for H3 indexing
```

### Reading

```sql
-- Local GeoParquet
SELECT count(*), ST_Extent(ST_Extent_Agg(geometry))
FROM read_parquet('buildings.parquet');

-- Remote S3 with predicate pushdown on bbox
-- Replace OVERTURE_RELEASE with a currently retained Overture release.
SELECT id, names.primary AS name
FROM read_parquet(
  's3://overturemaps-us-west-2/release/OVERTURE_RELEASE/theme=places/type=place/*.parquet'
)
WHERE bbox.xmax >= 24.5 AND bbox.xmin <= 25.0
  AND bbox.ymax >= 59.3 AND bbox.ymin <= 59.5;

-- GeoPackage / Shapefile / FlatGeobuf via ST_Read
SELECT * FROM ST_Read('input.gpkg');
```

For GeoParquet sources with bbox columns, use overlap as the scan gate, not containment. When a target boundary exists, add the exact spatial predicate (`ST_Intersects`, `ST_Within`, etc.) after the bbox gate; bbox-only filters are fast but rectangular.

### DuckDB Spatial — failure modes worth knowing in advance

* **CRS labels must match exactly.** DuckDB Spatial 1.5+ refuses `ST_Intersects(EPSG:4326, OGC:CRS84)` even though the coordinates are identical. `ST_Read` labels GeoJSON `EPSG:4326`, GeoParquet keeps the label its writer stored, and `ST_Read` of an Esri Shapefile preserves whatever the `.prj` says. Check `typeof(geom)` and normalise on read: `ST_SetCRS(geom, 'OGC:CRS84')` (or `'EPSG:4326'` — pick one and stick to it). `ST_Transform(geom, 'OGC:CRS84', 'EPSG:3301', always_xy := true)` uses its source argument without checking it against the label, so name the CRS the coordinates are in. Its result has no label: wrap it in `ST_SetCRS(…, 'EPSG:3301')` before writing it. See `formats-and-crs.md` for the rule in full.
* **A `GEOMETRY` column round-trips; WKB bytes do not.** A `GEOMETRY` column written to Parquet comes back typed `GEOMETRY('<its label>')`; use it directly, without `ST_GeomFromWKB`. A column written as `ST_AsWKB(geometry) AS geom_wkb` comes back as `BLOB`: parse it with `ST_GeomFromWKB` and set its label. This bites whenever the writing and reading happen in different scripts.
* **`ST_Read` on osmium-exported GeoJSON often crashes on duplicate column names.** OSM features carry tags like `clc:code` that osmium can emit twice; DuckDB rejects the file with *“table 'st_read' has duplicate column name 'clc:code'”*. Two workarounds: pre-clean with `ogr2ogr -select 'name,leisure,landuse,…' clean.geojson dirty.geojson`, or read via `pyogrio.read_dataframe(path, columns=[…])` with an explicit allowlist and hand the geometry back to DuckDB through `register()`.
* **OSM tag names need quoting.** Many tags are SQL reserved words (`natural`, `cross`) or contain colons (`addr:street`, `garden:type`). Always double-quote them in DuckDB SQL: `"natural"`, `"garden:type" AS garden_type`. Forgetting one of these produces a confusing `Parser Error: syntax error at or near ","`.

### Spatial operations in SQL

```sql
-- Buildings within 200m of a road.
-- Transform lon/lat input to a metric CRS first; ST_DWithin is planar.
-- ST_Transform drops the label: set it, so an exported result keeps EPSG:3301.
WITH b AS (
  SELECT id, ST_SetCRS(ST_Transform(geometry, 'EPSG:4326', 'EPSG:3301', always_xy := true), 'EPSG:3301') AS geom
  FROM buildings
),
r AS (
  SELECT id, ST_SetCRS(ST_Transform(geom, 'EPSG:4326', 'EPSG:3301', always_xy := true), 'EPSG:3301') AS geom
  FROM roads
)
SELECT b.*
FROM b
JOIN r ON ST_DWithin(b.geom, r.geom, 200);

-- Aggregate to H3 cells at resolution 9
SELECT h3_latlng_to_cell(ST_Y(ST_Centroid(geom)), ST_X(ST_Centroid(geom)), 9) AS h3,
       count(*) AS n
FROM places GROUP BY h3;

-- Export
COPY (SELECT * FROM analysis_result)
TO 'out.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
```

### Persistence

```bash
# Persistent DB so tables survive between sessions
duckdb my_gis.duckdb
```

## PostGIS — production query layer

When data needs to live in a queryable, multi-user database with mature tooling, PostGIS remains the standard.

### Setup

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_raster;       -- if needed
CREATE EXTENSION IF NOT EXISTS pgrouting;            -- for routing
CREATE EXTENSION IF NOT EXISTS h3;                   -- via h3-pg
```

### Indexing — non-negotiable at scale

```sql
-- Every geometry column needs a GIST index
CREATE INDEX idx_buildings_geom ON buildings USING GIST (geom);

-- For very large append-only tables ordered spatially, BRIN is cheap
CREATE INDEX idx_pings_geom ON pings USING BRIN (geom) WITH (pages_per_range = 32);

-- Check that indexes are used
EXPLAIN ANALYZE SELECT * FROM buildings WHERE ST_Intersects(geom, ST_MakeEnvelope(...));
```

### Common patterns

```sql
-- Spatial join
SELECT b.id, d.name AS district
FROM buildings b
JOIN districts d ON ST_Within(b.geom, d.geom);

-- Distance-based with meters: either store/project a metric geometry column,
-- or use geography for lon/lat point/radius queries.
SELECT b.id
FROM buildings b
WHERE ST_DWithin(
  b.geom::geography,
  ST_SetSRID(ST_MakePoint(24.75, 59.44), 4326)::geography,
  500
);

-- Cluster
SELECT id, ST_ClusterKMeans(geom, 10) OVER () AS cluster_id
FROM points;

-- Vector tile generation in SQL
SELECT ST_AsMVT(tile, 'layer_name', 4096, 'geom')
FROM (
  SELECT id, name,
         ST_AsMVTGeom(geom, ST_TileEnvelope(z, x, y), 4096, 64, true) AS geom
  FROM features
  WHERE geom && ST_TileEnvelope(z, x, y)
) AS tile;
```

`ST_AsMVT` + `ST_TileEnvelope` is the modern in-database tile-generation pattern; pair with Martin or pg_tileserv to serve.

## PDAL — point cloud pipelines

PDAL pipelines are JSON specs. Compose readers, filters, and writers.

### Ground classification + DTM generation

Denoise *before* running ground classification (`filters.outlier` before `filters.smrf`): low noise points below ground corrupt morphological ground filters. Match output `resolution` to point density (`>= ~1 / sqrt(density)`), process tiled collections with buffered edges (~2× window radius, dropped on write), and verify/record horizontal **and vertical** CRS/datum (plus geoid model when transforming ellipsoidal to orthometric heights) in the output metadata.

```json
{
  "pipeline": [
    "input.laz",
    {
      "type": "filters.outlier",
      "method": "statistical",
      "mean_k": 8,
      "multiplier": 2.5
    },
    {
      "type": "filters.smrf",
      "scalar": 1.2,
      "slope": 0.2,
      "threshold": 0.45,
      "window": 16.0
    },
    {
      "type": "filters.range",
      "limits": "Classification[2:2]"
    },
    {
      "type": "writers.gdal",
      "filename": "dtm.tif",
      "resolution": 1.0,
      "output_type": "min",
      "data_type": "float32"
    }
  ]
}
```

Run with `pdal pipeline pipeline.json`.

### Fast format conversion

```bash
pdal translate input.las output.laz                   # uncompressed → compressed
pdal translate input.laz output.copc.laz \
  --writers.copc.filename=output.copc.laz             # → COPC
pdal info input.laz                                   # metadata
pdal info input.laz --stats                           # with stats
```

## Common pipeline shapes

### "Source → DuckDB → analysis → tile / serve"

```
Overture S3 GeoParquet
  → DuckDB query with bbox filter and explicit metric CRS for distance/area
  → ST_AsMVT in DuckDB or write GeoParquet → tippecanoe
  → PMTiles
  → Martin / static S3
  → MapLibre
```

### "Sentinel STAC → xarray → COG → tiles"

```
pystac-client search (cloud<20%)
  → odc.stac.load (lazy, dask)
  → compute index (NDVI, NDWI, etc.)
  → reduce time dim
  → rio-cogeo write
  → TiTiler dynamic tiling, OR pre-tile to PMTiles
```

### "OSM → PostGIS → application"

```
Geofabrik PBF
  → osm2pgsql --slim -G
  → GIST indexes on geom
  → application queries via SQL
  → optional MVT via Martin or pg_tileserv
```

## Pipeline shell-scripting hygiene

Bash is fine for orchestrating tools (`ogr2ogr`, `tippecanoe`, `osmium`, etc.), but inlining substantial Python inside a shell script via `$(cat <<'PY' … PY)` heredocs interacts badly with apostrophes in the embedded code and is hard to debug. Default to *separate* `.py` files invoked from the shell script:

```bash
# in scripts/run.sh
.venv/bin/python scripts/extract_pois.py
ogr2ogr -f Parquet ... pois.parquet
tippecanoe -o pois.pmtiles ...
```

Reserve heredocs for short SQL or for trivial Python that has no quoting risk.

## Performance reminders

* GIST/R-tree indexing is mandatory above ~10k features
* Push joins to the database, not Python
* Plan raster chunks from actual storage tiles, band/dtype size, buffers and concurrent tasks; see the raster execution boundaries above.
* For Overture S3 queries, the `bbox` struct column enables predicate pushdown — filter on it
* Materialized views in PostGIS for expensive recurring queries
* Verify each expensive xarray operation stays lazy when required; a Dask input alone does not prove bounded reprojection or writing.
