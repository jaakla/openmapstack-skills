# Sentinel-2 L2A imagery

Sentinel-2 L2A reflectance from item metadata, cloud masking, comparable dates,
normalized-difference indices, time-series reductions and handoff outputs.

See also:
* [Data Sources](data-sources.md) — STAC catalogs and how to search for Sentinel-2 scenes
* [Formats and CRS](formats-and-crs.md) — output formats, CRS choice and reprojection

## Sentinel-2 L2A

### Sentinel-2 reflectance from item metadata

Sentinel-2 L2A assets store digital numbers (DN), not reflectance:
reflectance = DN × scale + offset. From processing baseline 04.00
(25 January 2022), ESA shifts L2A digital numbers up by 1000 so that negative
reflectance can be stored (`BOA_ADD_OFFSET` −1000 in the product metadata). An
index computed on digital numbers is then biased, and a series jumps at that
date while nothing changes on the ground. Take scale and offset from
the item, never from constants in your code:

1. Use the scale and offset the asset declares: in `raster:bands` (STAC 1.0
   raster extension), or as `raster:scale` and `raster:offset` on the asset
   (STAC 1.1).
2. When the asset declares neither, use ESA's encoding for the item's
   processing baseline: reflectance × 10000, plus 1000 from baseline 04.00 on.
3. Never apply an offset that the catalog says it has already applied. Some
   catalogs subtract the 1000 from the pixels and say so in an item property,
   while `raster:bands` still declares offset −0.1.

Asset keys and item properties differ by catalog and change with
reprocessing. Print one live item's assets and properties before you trust
any key. Then set these values from that item, as you set `items` and `bbox`.
`ASSET_KEYS` maps each band role below to the catalog's asset key.
`OFFSET_ALREADY_APPLIED` lists each flag: a property that says, true or false,
whether the pixels are already shifted. `OTHER_OFFSET_PROPERTIES` lists each other
property whose name contains "offset" and that you have read. The function
refuses an item with an unlisted offset property, and a listed flag whose value
is not true or false, such as the text "false". An item without a listed flag
gets the offset it declares.

```python
BASELINE_PROPERTIES = ("s2:processing_baseline", "processing:version")
OFFSET_ALREADY_APPLIED = ()  # fill from a live item's properties
OTHER_OFFSET_PROPERTIES = ()  # offset properties you have read that are not such a flag

def reflectance_coefficients(item, key):
    """Return (scale, offset) such that reflectance = DN * scale + offset."""
    unread = [name for name in item.properties if "offset" in name.lower()
              and name not in OFFSET_ALREADY_APPLIED + OTHER_OFFSET_PROPERTIES]
    if unread:
        raise ValueError(f"{item.id}: {unread[0]} is not read: is the offset already applied?")
    flags = {name: item.properties[name] for name in OFFSET_ALREADY_APPLIED if name in item.properties}
    for name, value in flags.items():
        if not isinstance(value, bool):  # the text "false" is not False
            raise ValueError(f"{item.id}: {name} is {value!r}, not true or false")
    asset = item.assets[key].extra_fields
    band = (asset.get("raster:bands") or [{}])[0]
    scale = asset.get("raster:scale", band.get("scale"))
    offset = asset.get("raster:offset", band.get("offset"))
    if scale is None and offset is not None:
        raise ValueError(f"{item.id}: {key} declares an offset but no scale")
    if scale is None:
        # Nothing declared: ESA's L2A encoding for the item's processing baseline.
        baselines = [item.properties[name] for name in BASELINE_PROPERTIES
                     if name in item.properties]
        if not baselines:
            raise ValueError(f"{item.id}: no scale, offset or processing baseline")
        baseline = tuple(int(part) for part in baselines[0].split("."))
        scale, offset = 1e-4, (-0.1 if baseline >= (4, 0) else 0.0)
    if offset is None:
        offset = 0.0  # a scale without an offset: STAC's default offset is 0
    if any(flags.values()):
        offset = 0.0  # the pixels are already shifted: never apply the offset twice
    return scale, offset
```

**Long series.** Removing the offset does not make scenes from different
processing baselines comparable in every other respect. For a trend that
crosses January 2022, prefer a collection reprocessed at one baseline, such as
ESA's Collection 1, and check that every item declares the same offset.
Prefer NASA's Harmonized Landsat and Sentinel-2 (HLS), at 30 m, when the series
also needs Landsat or a denser revisit.

### Cloud masking for Sentinel-2

Mask with the Scene Classification Layer (SCL) of the L2A product and with
each band's own NoData (digital number 0, which a clear SCL class does not
rule out), then convert the remaining pixels to reflectance. After the
conversion, 0 is a valid reflectance and masked pixels are NaN, so make NaN the
bands' NoData: a file written with the digital numbers' NoData 0 masks true
zeros and reads cloudy pixels back as valid. Load the items that share
coefficients together, all on one explicit grid, so that each load converts
with one scale and offset:

```python
import numpy as np
import rioxarray  # registers .rio, used to set NoData below
import xarray as xr

BANDS = ["green", "red", "nir", "swir16"]  # roles for B03, B04, B08, B11
ROLES = BANDS + ["scl"]  # ASSET_KEYS maps each role to the catalog's asset key
grid = {"bbox": bbox, "crs": "EPSG:3301", "resolution": 10}  # the same grid for every load

# SCL classes: 0=NoData, 1=Saturated or defective, 3=CloudShadow, 8=CloudMedium, 9=CloudHigh, 10=ThinCirrus
NOT_CLEAR = [0, 1, 3, 8, 9, 10]

groups = {}
for item in items:
    coefficients = tuple(reflectance_coefficients(item, ASSET_KEYS[band]) for band in BANDS)
    groups.setdefault(coefficients, []).append(item)

scenes = []
for coefficients, group in groups.items():
    # groupby="solar_day": the tiles of one day are one scene, not one each.
    # nodata=0: DN 0 is a gap that another tile of that day fills, whatever the catalog declares.
    ds = odc.stac.load(group, bands=[ASSET_KEYS[b] for b in ROLES], chunks={"x": 1024},
                       groupby="solar_day", nodata=0, **grid)
    ds = ds.rename({ASSET_KEYS[b]: b for b in ROLES})  # back to the roles
    clear_sky = ds.scl.notnull() & ~ds.scl.isin(NOT_CLEAR)  # a missing class is not clear
    clear = ds[BANDS].where(clear_sky)  # mask first: SCL holds class codes
    for band, (scale, offset) in zip(BANDS, coefficients):
        valid = clear[band].where(ds[band] != 0)  # the band's NoData, whatever SCL says
        # Then convert. Shift, then scale: in float32, DN * scale + offset makes DN 1000
        # at offset -0.1 into -7e-9, not 0, and the guards below then treat the same
        # surface differently with and without an offset.
        clear[band] = (valid + offset / scale) * scale
        # 0 is a reflectance now and masked pixels are NaN: NaN, not 0, is the NoData.
        # The loader set "nodata" to 0, and odc-geo reads it before rioxarray's "_FillValue":
        # set both.
        clear[band] = clear[band].rio.write_nodata(float("nan"), encoded=False).assign_attrs(nodata=float("nan"))
    scenes.append(clear)
clean = xr.concat(scenes, dim="time").sortby("time")  # masked reflectance

# Scenes of one area on different days lie about a day apart. Two closer scenes are
# the tiles of one day in two loads: two partial scenes.
MIN_SCENE_GAP = np.timedelta64(12, "h")
for earlier, later in zip(clean.time.values[:-1], clean.time.values[1:]):
    if later - earlier < MIN_SCENE_GAP:
        raise ValueError(f"scenes at {earlier} and {later} are one day in two parts: load its tiles "
                         "together, with one scale and offset")

MIN_CLEAR_SHARE = 0.6  # of the grid's pixels in a scene; a choice to report, not a standard

# Clear-pixel share per scene: the share of the grid's pixels with every band valid
clear_pixel = clean.notnull().to_dataarray("band").all("band")
clear_share = clear_pixel.mean([dim for dim in clear_pixel.dims if dim != "time"]).compute()
if not (clear_share >= MIN_CLEAR_SHARE).any():
    shares = ", ".join(f"{str(time)[:10]} {float(share):.2f}"
                       for time, share in zip(clear_share.time.values, clear_share.values))
    raise ValueError(f"no scene has a clear-pixel share of at least {MIN_CLEAR_SHARE}: {shares}")
clean = clean.isel(time=(clear_share >= MIN_CLEAR_SHARE).values)  # leave out mostly cloudy scenes
```

The clear-pixel share of a scene is the share of the grid's pixels in which
every band is valid after masking. Report it per scene, and leave out scenes
below a minimum share, so that sparse fragments do not bias a composite. A
scene is one time step of the load. Where the area crosses a tile boundary, one
pass gives one item per tile, and each covers only part of the grid. The block
loads with `groupby="solar_day"`, so the tiles of one day are one scene. It
loads with `nodata=0`, so that another tile of that day fills a tile's NoData
even where the catalog declares no NoData. The loader orders the tiles of a
day by time, then by item id, and fills each band, and the SCL, on its own.
Where the first tile has a band's NoData, or SCL class 0, and a later tile has
data, the pixel takes that band, or that class, from the later tile and keeps
the first tile's other values. Where both tiles have data, the first tile gives
every band and the class. This is sound because the
tiles of one day are one pass: one measurement, classified in each tile. It assumes that one pass covers the
whole area: an area at the edge of a pass gets a low share from that pass. It
also assumes that the tiles of one day declare the same scale and offset: it
loads each set of coefficients apart, and stops when two scenes lie less than
`MIN_SCENE_GAP` apart. The
minimum is a choice, like `MIN_OBSERVATIONS`; report it with the results.
When no scene reaches the minimum, the block stops and lists each scene's
share. Report that, or widen the dates; do not lower the minimum until a scene
passes. For snow-free vegetation work, also exclude SCL class `11` (snow/ice)
when seasonal snow is a confounder. The list keeps class `2` (dark areas and
shadows) as clear; exclude it too when shadow matters.

### Comparable dates

Before you compare two dates, check both of these:

* **Comparability preconditions:** verify matching sensor, matching processing level (surface reflectance, never TOA vs BOA), matching processing baseline (or harmonized collection; see [reflectance from item metadata](#sentinel-2-reflectance-from-item-metadata)), and sub-pixel co-registration (half a pixel of shift creates edge-shaped phantom change). Intersect cloud/shadow masks across all compared dates so only mutually valid pixels are analyzed, and report the mutually valid overlap percentage.
* **Phenology / season mismatch:** do not report a defensible two-date changed-hectares claim from mismatched seasons (for example May vs September vegetation scenes measure seasonality, not deforestation). Withhold the area claim and require matched-season scenes, seasonal composites, or a season-aware time-series method (BFAST/LandTrendr/CCDC family).

### Vegetation indices and band math

Compute indices on masked reflectance (`clean`, above), never on digital
numbers. xarray makes this trivial — no need for `gdal_calc.py` for anything
Python-side. Reflectance can be negative over dark surfaces: a negative band
gives an index outside −1 to 1, and a band sum near zero gives a huge one, and
either can win a maximum composite. Mask both, which also drops some very dark
pixels, such as deep water and shadow. A catalog may clip negative reflectance
to a small positive value, and the sign test cannot find those pixels there.
Check a live item over dark water, and use a collection that keeps negative
values when very dark surfaces matter. The threshold below is a choice; report
it with the results.

```python
import rioxarray  # registers .rio, used for the write below

MIN_BAND_SUM = 0.01  # reflectance; a choice to report, not a standard

def normalized_difference(a, b):
    """(a - b) / (a + b), masked where a band is negative or a + b < MIN_BAND_SUM."""
    total = a + b
    return ((a - b) / total).where((a >= 0) & (b >= 0) & (total >= MIN_BAND_SUM))

ndvi = normalized_difference(clean.nir, clean.red)        # vegetation
ndwi = normalized_difference(clean.green, clean.nir)      # open water (McFeeters)
mndwi = normalized_difference(clean.green, clean.swir16)  # open water, urban-resistant
ndmi = normalized_difference(clean.nir, clean.swir16)     # vegetation moisture (Gao NDWI)
ndbi = normalized_difference(clean.swir16, clean.nir)     # built-up

ndvi_max = ndvi.max(dim="time")
# Set NaN as NoData where the file is written: 0 is a valid index value, and whether
# a reduction keeps the bands' NoData attribute depends on xarray's keep_attrs.
ndvi_max = ndvi_max.rio.write_nodata(float("nan"), encoded=False)
ndvi_max.rio.to_raster("ndvi_max.tif", driver="COG")
```

### Time-series reductions

Mask first, then composite: a median of unmasked scenes keeps persistent cloud, shadow and NoData.
A pixel that is clear in only one or two scenes still gets a median and a
slope, so mask pixels with fewer clear observations than a minimum. A clear
observation is a scene in which every band of the pixel is valid after
masking. Count them per pixel and export the count with the composite: 0 is a
count, not NoData. The minimum is a choice, like `MIN_BAND_SUM`; report it
with the results.

```python
MIN_OBSERVATIONS = 3  # clear scenes per pixel; a choice to report, not a standard

# Clear observations per pixel: scenes in which every band is valid after masking
clear_count = clean.notnull().to_dataarray("band").all("band").sum("time").astype("uint16")

# Median over time of the masked reflectance (cloud-robust composite), where enough scenes are clear
median = clean.median("time").where(clear_count >= MIN_OBSERVATIONS)

# Anomaly vs long-term mean
anomaly = clean - clean.mean(dim="time")

# Linear trend per pixel. Dataset.polyfit names each output "<var>_polyfit_coefficients".
# On a datetime coordinate xarray fits against nanoseconds since 1970, so the raw slope
# is per nanosecond whatever the coordinate's resolution: rescale it.
NS_PER_YEAR = 365.25 * 86400 * 1e9
ndvi = normalized_difference(clean.nir, clean.red).to_dataset(name="ndvi")  # helper above
enough = ndvi.ndvi.count(dim="time") >= MIN_OBSERVATIONS
fit = ndvi.polyfit(dim="time", deg=1)
ndvi_trend_per_year = fit.ndvi_polyfit_coefficients.sel(degree=1).where(enough) * NS_PER_YEAR
```

### Handoff outputs

Hand the result on as files that a later raster step can use without the
STAC items. A later step starts from these files and does not calibrate them
again. Write:

* the composite (reflectance or an index, both unitless) as a GeoTIFF or COG on
  the load grid, with its CRS and transform, and NaN as NoData;
* the clear-observation count as its own integer file, with no NoData: 0 is a
  count;
* `scenes.json` with each loaded item's id, acquisition time, the clear-pixel
  share of its scene (the tiles of one day share it) and whether the composite
  used it; the two minimums; and the grid:
  CRS, transform, shape (rows, columns) and resolution. A later step rebuilds
  the grid from this file alone.

```python
import json

import rioxarray  # registers .rio

NAN = float("nan")
composite = median.to_dataarray("band").rio.write_crs(grid["crs"])  # one band per role
if composite.rio.resolution() != (grid["resolution"], -grid["resolution"]):
    raise ValueError(f"composite is not on the load grid: {composite.rio.resolution()}")
# NaN, not 0, is the NoData: rioxarray reads "_FillValue", odc-geo reads "nodata"
composite = composite.rio.write_nodata(NAN, encoded=False).assign_attrs(nodata=NAN)
composite.rio.to_raster("composite.tif", driver="COG")

count = clear_count.rio.write_crs(grid["crs"]).rio.write_nodata(None)  # 0 is a count
count.rio.to_raster("clear_count.tif", driver="COG")

def scene_entry(item):
    # STAC times are UTC, and odc-stac drops the time zone. A day's scene carries the
    # time of its first tile: "pad" finds the scene of each later tile of that day,
    # and the tolerance keeps it from taking the scene of an earlier day.
    share = float(clear_share.sel(time=item.datetime.replace(tzinfo=None), method="pad",
                                  tolerance=MIN_SCENE_GAP))
    return {"id": item.id, "datetime": item.datetime.isoformat(),
            "clear_share": round(share, 4), "used": share >= MIN_CLEAR_SHARE}

scene_list = [scene_entry(item) for group in groups.values() for item in group]  # every load, not the last
handoff = {"scenes": sorted(scene_list, key=lambda scene: scene["datetime"]),
           "grid": {"crs": str(grid["crs"]), "transform": list(composite.rio.transform())[:6],
                    "shape": [composite.rio.height, composite.rio.width],
                    "resolution": grid["resolution"]},
           "min_observations": MIN_OBSERVATIONS, "min_clear_share": MIN_CLEAR_SHARE}
with open("scenes.json", "w", encoding="utf-8") as file:
    json.dump(handoff, file, indent=2)
```

### Checklist

* Align mixed-resolution bands deliberately. Sentinel-2 B03/B04/B08 are 10m; B11 is 20m, so choose resampling intentionally before NDMI/MNDWI/NDBI.
  Resample SCL and other masks with nearest-neighbor only: any other method
  mixes class codes and can invent a class, such as 6 between 4 and 8. Choose
  the method per band: `odc.stac.load` takes a mapping from asset key to
  method, such as `{"*": "bilinear", ASSET_KEYS["scl"]: "nearest"}`.
