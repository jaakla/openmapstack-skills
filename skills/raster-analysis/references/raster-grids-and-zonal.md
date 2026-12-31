# Raster grids and zonal statistics

Resampling, regridding counts and class area on an explicit grid, aligning
rasters to one grid, zonal statistics in Python, and a raster correctness
checklist.

See also:
* [Formats and CRS](formats-and-crs.md) — output formats, CRS choice and reprojection

## Raster grids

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

### Align rasters to one explicit grid

Two rasters share a grid only when their CRS, transform and shape are all
equal. Compare them before any cell-wise operation, such as a difference, a
ratio or a mask. Equal shapes are not evidence of alignment: a raster shifted
by half a cell has the same shape, and combining the arrays gives wrong values
without an error. Measure a transform difference in cells, never in CRS units:
a fixed tolerance such as 1e-5 is a whole cell on a grid of 1e-5 degree cells.
`same_grid` accepts two transforms when each corner of one grid lies within a
millionth of a cell of the other's. Compare two CRSs as definitions, not as
text. An ESRI `.prj` or `.aux.xml` beside a raster writes EPSG:4326 or
EPSG:3301 in another form than GeoTIFF keys do, and rasterio's `==` then says
they differ. `same_crs` accepts two CRSs that are equal except for axis order,
or that PROJ identifies as one EPSG code with a confidence of at least 90. A
PROJ string has no datum name: PROJ matches the string of EPSG:3301 to
EPSG:3300 with a confidence of only 70, so `same_crs` refuses that raster.
It also refuses a raster without a CRS, as on another grid.
When the grids differ, warp the raster onto
one explicit grid with a method from the
[table above](#resampling-method-selection), and record the grid and the method
with the results. Otherwise stop and report the mismatch. A sub-window on the
same lattice, a crop, has another shape: without a method `on_grid` refuses it
as on another grid, and with any method it returns an exact crop (`nearest`
copies the cells, and GDAL gives the same values with the other methods).
A target cell that valid source cells cover only in part, at the edge or next to NoData, gets a
value from one side. `on_grid` sets such cells to NaN: it warps the valid area
by its average and keeps only fully covered cells. On a finer target grid, a
fully covered cell within half a source cell of an edge or of NoData still gets
a value from one side with `bilinear` or `cubic`: GDAL holds the edge cell's
value across the edge. Leave that band out, or report it with the results.
The block applies affine transforms with `@`, which needs affine 3 or later:
on affine 2 it raises a TypeError, and rasterio does not require affine 3.

```python
# `@` on an affine transform needs affine 3 or later; on affine 2 it raises a TypeError.
import math

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.warp import Resampling, reproject

def grid_of(src):
    """The grid of an open raster: CRS, transform and shape."""
    return {"crs": src.crs, "transform": src.transform, "shape": (src.height, src.width)}

def same_crs(a, b):
    """One CRS however it is written: equal except for axis order, or one EPSG code PROJ is sure of."""
    if not a or not b:  # no CRS: CRS.from_user_input would raise CRSError, not refuse
        return False
    a, b = CRS.from_user_input(a), CRS.from_user_input(b)
    if a.equals(b, ignore_axis_order=True):
        return True
    code = a.to_epsg(confidence_threshold=90)  # the default, 70, matches PROJ strings to the wrong code
    return code is not None and code == b.to_epsg(confidence_threshold=90)

def same_grid(a, b, tolerance=1e-6):
    """Same CRS and shape, and each corner of one grid within tolerance cells of the other's."""
    if not same_crs(a["crs"], b["crs"]) or tuple(a["shape"]) != tuple(b["shape"]):  # JSON gives lists
        return False
    rows, cols = a["shape"]
    ta, tb = a["transform"], b["transform"]
    cell = min(math.hypot(ta.a, ta.d), math.hypot(ta.b, ta.e))
    corners = [(0, 0), (cols, 0), (0, rows), (cols, rows)]
    return all(math.dist(ta @ corner, tb @ corner) <= tolerance * cell for corner in corners)

def on_grid(path, grid, resampling=None):
    """Band 1 as float64 on grid, NaN where invalid. Another grid needs a resampling method."""
    with rasterio.open(path) as src:
        values = np.ma.filled(src.read(1, masked=True).astype("float64"), np.nan)
        source = grid_of(src)
    if same_grid(source, grid):
        return values
    if resampling is None:
        raise ValueError(f"{path} is on another grid: {source} is not {grid}")
    out = np.full(grid["shape"], np.nan)
    reproject(values, out, src_transform=source["transform"], src_crs=source["crs"], src_nodata=np.nan,
              dst_transform=grid["transform"], dst_crs=grid["crs"], dst_nodata=np.nan,
              resampling=resampling)
    # The share of each target cell that valid source cells cover. One ring of zeros
    # around the source makes the area outside it count as not covered.
    valid = np.pad(np.isfinite(values).astype("float64"), 1)
    coverage = np.zeros(grid["shape"])
    reproject(valid, coverage, src_transform=source["transform"] @ source["transform"].translation(-1, -1),
              src_crs=source["crs"], dst_transform=grid["transform"], dst_crs=grid["crs"],
              resampling=Resampling.average)
    out[coverage < 1 - 1e-6] = np.nan  # partly covered: a value from one side
    return out

with rasterio.open("a.tif") as src:
    grid = grid_of(src)  # the explicit grid: record it with the results
a = on_grid("a.tif", grid)
b = on_grid("b.tif", grid, Resampling.bilinear)  # continuous values: see the table
```

### Zonal statistics — use `exactextract`

`exactextract` weights each cell by the share of it the polygon covers, which matters for small zones.

Two traps give wrong numbers without an error:

* Zones in another CRS than the raster only raise a warning, and the
  statistics are wrong. Reproject the zones to the raster CRS first.
* The pandas result has its own index, 0 to n−1, not the zones' index. Joining
  on the index puts statistics on the wrong zones or leaves them empty. Carry a
  key column into the result and join on that key. Each zone needs exactly one
  key value. A zone column with the name of a statistic, such as `mean`, would
  become `mean_x` beside `mean_y`: the block refuses it.

A third trap comes from the reprojection: it moves zone edges by rounding, so a
zone can cover a neighbouring cell by a sliver, such as 1e-10 of the cell. That
cell then sets the zone's min or max, and a zone whose own cells are NoData gets
the neighbour's mean. Count a cell only where the zone covers at least
`MIN_COVERAGE` of it. A zone that covers less than that of every cell it
touches gets no statistics, the same as a zone over NoData. Keep the minimum
far below the share of a cell that the smallest zone covers. The minimum is a
choice; report it with the results.

```python
from exactextract import exact_extract
import geopandas as gpd
import rasterio

RASTER = "ndvi.tif"
ZONE_KEY = "zone_id"  # a column that names each zone exactly once
MIN_COVERAGE = 1e-6  # share of a cell the zone must cover; a choice to report, not a standard
OPS = ["mean", "stdev", "min", "max", "count"]

zones = gpd.read_file("zones.gpkg")
if zones[ZONE_KEY].isna().any() or zones[ZONE_KEY].duplicated().any():
    raise ValueError(f"{ZONE_KEY} must name each zone exactly once")
with rasterio.open(RASTER) as src:
    raster_crs = src.crs
zones = zones.to_crs(raster_crs)  # another CRS only warns and gives wrong statistics
result = exact_extract(
    RASTER,
    zones,
    ops=[f"{op}(min_coverage_frac={MIN_COVERAGE})" for op in OPS],  # no slivers
    include_cols=[ZONE_KEY],
    output="pandas",
)
taken = sorted(set(result.columns) & set(zones.columns) - {ZONE_KEY})
if taken:  # the merge would rename both to mean_x and mean_y
    raise ValueError(f"the zones already have columns named {taken}: rename them first")
zones = zones.merge(result, on=ZONE_KEY, how="left", validate="one_to_one")
```

### Raster correctness checklist

Before computing indices or statistics:

* Confirm band names, units, scale/offset, and NoData from `gdalinfo` or STAC asset metadata, and apply scale and offset before computing indices.
* Keep categorical bands and masks on nearest-neighbor resampling.
* Preserve CRS and transform after xarray operations; verify `rio.crs`, `rio.transform()`, and output bounds.
* Avoid calling `.values` on large Dask-backed arrays. Check the graph after warping/clipping and at reductions/writes; opening with chunks does not guarantee lazy processing. Budget source tiles, output chunks, masks, intermediates and worker concurrency. Sample training pixels or process by chunks.
