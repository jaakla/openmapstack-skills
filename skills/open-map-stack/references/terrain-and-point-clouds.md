# Terrain, Hydrology & Point Clouds

Concrete patterns for elevation models, hydrological conditioning and watershed
delineation, LiDAR/point-cloud processing, and 3D voxel city assembly.

See also:
* [Analytics](analytics.md) — vector analytics, routing/isochrones, mobility and GPS trajectories
* [Remote Sensing, Raster Analytics & Change Detection](remote-sensing-and-change.md) — optical/SAR imagery, indices, change detection, and zonal statistics
* [Processing Stack](processing.md) — GDAL and PDAL pipeline mechanics
* [Services & Scale](services-and-scale.md) — hosted elevation APIs and global terrain tiles

## Terrain & hydrology

`gdaldem` covers basics; **WhiteboxTools** is the comprehensive open suite. **GRASS** has the deepest hydrology routines.

For global elevation point queries, elevation profiles in apps, or 3D terrain rendering, prefer prebuilt elevation APIs/terrain tiles when they meet accuracy and licensing needs. See `services-and-scale.md`.

### DEM hygiene before terrain or hydrology

* **DTM vs DSM:** use a bare-earth **DTM** for hydrology, drainage, and terrain slope — a **DSM** (canopy and buildings) routes modeled streams over treetops and roofs. Conversely, use a **DSM** (or DTM + feature heights) for viewshed and solar/shadow analysis; a bare-earth viewshed overstates visibility wherever trees or buildings block sightlines.
* **NoData and voids:** identify and mask explicit NoData values (`-9999`, `-32768`, `3.4e38`) so they never enter statistics or conditioning as deep pits. Fill data voids before hydrological conditioning and record filled areas.
* **Horizontal and vertical units:** reproject geographic DEMs to a projected metric CRS matching vertical units (metres) before computing slope, curvature, or flow. Report cell size with slope statistics (coarser grids flatten steep terrain).
* **Circular aspect:** aspect is angular (`0°–360°`) — never take an arithmetic mean (`350°` and `10°` average to south, not north). Use vector averaging (`atan2(mean(sin(θ)), mean(cos(θ)))`) and mask flat cells (undefined aspect) instead of encoding them as `0°`.

### Quick terrain derivatives via GDAL

`gdaldem` assumes horizontal and vertical units match. Reproject a DEM in a geographic CRS (degrees) to a projected metric CRS before deriving slope or hillshade. Without that, GDAL before 3.11, or a DEM whose CRS is missing, treats degrees as metres and returns near-vertical slopes. A fixed `-s 111120` is right only near the equator; at 58°N it halves east–west gradients. GDAL 3.11+ derives the ratio from a geographic CRS, but its manual warns that results at high latitudes may still be wrong.

```bash
# A metric CRS for the area, here Estonia; nodata keeps the warped corners from becoming cliffs
gdalwarp -t_srs EPSG:3301 -r bilinear -dstnodata -9999 dtm_wgs84.tif dtm.tif
gdaldem slope dtm.tif slope.tif -compute_edges
gdaldem aspect dtm.tif aspect.tif
gdaldem hillshade dtm.tif hillshade.tif -z 1.0 -az 315 -alt 45
gdaldem TPI dtm.tif tpi.tif    # topographic position index
gdaldem roughness dtm.tif roughness.tif
```

Hillshade is a cartographic backdrop, never an analytical input. For viewsheds beyond ~5 km, enable earth curvature and atmospheric refraction correction and declare observer and target heights explicitly.

### Whitebox Tools — hydrological conditioning and watersheds

Condition in order: **fill voids → breach depressions first → fill only remaining pits → flow direction → flow accumulation → streams → snap pour points → watersheds.**

The `whitebox` Python package does not contain the WhiteboxTools program: the first `WhiteboxTools()` downloads it from the WhiteboxTools website into the package's folder without checking a checksum, so an offline or sandboxed run needs the program installed in advance (set `WBT_PATH` to skip the download and pass the program's folder to `wbt.set_whitebox_dir()`).

```python
import tempfile
from pathlib import Path

import geopandas as gpd
from whitebox import WhiteboxTools

wbt = WhiteboxTools()
# Bare file names are read and written in the tool's working directory, which is not
# the script's: set it.
wbt.set_working_dir(str(Path.cwd()))

# 1. Breach barriers (road embankments/culverts) before filling remaining sinks
wbt.breach_depressions_least_cost("dtm.tif", "breached.tif", dist=25)
wbt.fill_depressions("breached.tif", "filled.tif")

# 2. D8 flow direction and accumulation (use D-infinity / MFD for hillslope dispersal / TWI)
wbt.d8_pointer("filled.tif", "d8.tif")
# pntr=True: the input is a D8 pointer. Without it the tool reads the direction codes as
# elevations and every later step (streams, snapping, watersheds) is wrong.
wbt.d8_flow_accumulation("d8.tif", "flowacc.tif", out_type="cells", pntr=True)

# 3. Stream threshold is a modeling choice: calibrate against mapped streams and test alternatives
wbt.extract_streams("flowacc.tif", "streams.tif", threshold=1000)

# 4. Snap pour points to the modeled stream channel before delineating watersheds.
#    These two tools read and write vector data as Shapefile only, so keep the outlets
#    in the project GeoPackage and give the tools a temporary Shapefile copy.
#    The outlets must be in the DTM's CRS: snap_dist is in its map units.
outlets = gpd.read_file("outlets.gpkg", layer="outlets")  # integer outlet_id
with tempfile.TemporaryDirectory() as tmp:
    pour_pts = str(Path(tmp) / "outlets.shp")
    snapped = str(Path(tmp) / "snapped_outlets.shp")
    outlets[["outlet_id", "geometry"]].to_file(pour_pts)
    wbt.jenson_snap_pour_points(pour_pts, "streams.tif", snapped, snap_dist=30.0)
    wbt.watershed("d8.tif", snapped, "watersheds.tif")
    # A tool that fails still returns 0: stop here if any output is missing.
    outputs = ["filled.tif", "d8.tif", "flowacc.tif", "streams.tif", snapped, "watersheds.tif"]
    missing = [p for p in outputs if not Path(p).exists()]
    if missing:
        raise RuntimeError(f"WhiteboxTools wrote no {missing}; read its messages above")
    # Watershed value n is the area draining to record n (1-based) of the snapped
    # file, which keeps the order and outlet_id of `outlets`. Keep it in the GeoPackage.
    gpd.read_file(snapped).to_file("outlets.gpkg", layer="snapped_outlets")
```

Traps to flag and verify:

* **Pure filling across road embankments** creates large artificial flat lakes with arbitrary flow paths — prefer least-cost breaching first, and do not blindly condition away genuine closed basins (karst, prairie potholes, reservoirs); model real sinks explicitly and disclose them.
* **Unsnapped pour points** routinely land one cell off the modeled channel and silently produce a 1–3 cell "watershed". Always snap pour points, inspect the snap distances, and cross-check delineated watershed areas against authoritative basin boundaries and stream overlays on imagery.
* **Pour points in another vector format:** WhiteboxTools reads vector input as Shapefile only. `watershed` opens any pour-point path that does not end in `.shp` as a raster, so a GeoPackage path is not read as points. Convert to a temporary Shapefile, as above.
* **`fill_depressions` crashing at random:** the WhiteboxTools program's FillDepressions (and the fill step of BreachDepressionsLeastCost, which has the same code) sometimes panics with `Error unwrapping 'output'`, a race between its own threads that holding it to one thread does not prevent, and writes no output; the output check above then stops the script, and running it again on the same input is the remedy.
* **A project path containing `-cd`, `-wd` or `-working_directory`:** the WhiteboxTools program deletes these strings anywhere in its working-directory path, so `set_working_dir("/data/site-cdf")` makes every tool read and write in `/data/sitef` (or, when that folder does not exist, write nothing, with a message that names a missing file but not the path). Run the recipe from a folder whose full path contains none of them.
* **Arbitrary stream thresholds:** never present a single accumulation threshold as "the" stream network without calibrating against a reference hydrography layer or showing threshold sensitivity.

### GRASS for serious hydrology

`r.watershed`, `r.terraflow`, `r.stream.extract` — all more rigorous than GDAL's basics. Run one-shot scripts with `grass --tmp-project dtm.tif --exec script.py`, which creates a temporary project in the DEM's CRS, or via the `grass-session` Python package. `--tmp-project` needs GRASS 8.4+; on 8.3 and older use `--tmp-location`, which 8.4+ still accepts with a deprecation warning.

## Point cloud analytics

### Standard workflow

1. **Inspect** — `pdal info input.laz --summary` (and `--stats`) — record point count, point density (pts/m²), horizontal **and vertical** CRS/datum, return structure, and whether vendor classification is present. Never assume CRS or trust vendor ground classification blindly (audit 2–3 cross-sections over dense canopy, bridges, and steep slopes).
2. **Denoise before ground classification** — run `filters.outlier` (statistical/radius) *before* `filters.smrf` or CSF. Low noise points below true ground corrupt morphological ground filters.
3. **Tile with buffers** — for large point-cloud collections, process tiles with an overlap buffer (~2× filter/window radius) and drop the buffer on write so tile-edge seams do not appear in derivatives.
4. **Extract DTM** — ground points (`Classification[2:2]`) → TIN or raster minimum. Match output resolution to point density (`resolution >= ~1 / sqrt(density)`); do not fabricate a 0.5 m DTM from 1 pt/m² returns.
5. **Extract DSM** — first returns / highest-point binning (never last returns).
6. **Compute CHM** — `max(DSM - DTM, 0)` (clamp negative values to 0); for forestry canopies, use a pit-free CHM algorithm to avoid within-crown pits.
7. **Per-feature heights** — zonal statistics of HAG/CHM over building footprints (e.g., p90 roof HAG or median CHM).

### Vertical datum and sensor discipline

* **Resolve, transform, and write the vertical datum into output metadata:** ellipsoidal and orthometric heights differ by the local geoid undulation (tens of metres in many regions). Stating the vertical datum in prose is insufficient — write the compound/vertical CRS, the **geoid model name and version** (e.g., EGM2008, GEOID18), and the transformation pipeline into the file header (LAS/LAZ VLR, GeoTIFF CRS) or a machine-readable sidecar alongside the output. Never publish an elevation-change or subsidence claim across acquisitions with unresolved vertical datums.
* **Photogrammetric (SfM) clouds are not LiDAR:** drone SfM point clouds lack multi-return canopy penetration (a "DTM" over forest is a canopy surface), carry correlated noise, and can exhibit doming from camera calibration error. Always declare the sensor type and never apply LiDAR penetration or return-number claims to SfM clouds.
* **Project manifest wiring:** on elevation rasters (DEM/DTM/DSM/CHM) and point-cloud outputs in `project.yaml`, declare `outputs.<k>.vertical_datum` (`crs`, optional `geoid_model`, and `sidecar_path` when using a JSON sidecar) so `openmapstack verify` automatically runs `methodology.<output>.vertical_datum_recorded` against the real output header or sidecar (see [project-spec.md](project-spec.md)).

### Building height per footprint (concrete recipe)

```bash
# 1. Inspect header, density, horizontal & vertical CRS
pdal info input.laz --summary

# 2. Generate DTM (denoise with filters.outlier BEFORE filters.smrf, resolution supported by density)
pdal pipeline dtm-pipeline.json    # filters.outlier -> filters.smrf -> range[2:2] -> writers.gdal

# 3. Generate DSM (first returns / max elevation)
pdal pipeline dsm-pipeline.json    # filters.outlier -> writers.gdal max

# 4. CHM clamped at >= 0 (use pit-free CHM for forestry canopies)
gdal_calc.py -A dsm.tif -B dtm.tif --outfile=chm.tif --calc="maximum(A-B, 0)"

# 5. Median CHM per building footprint
exactextract -p buildings.gpkg -r chm.tif -s "median" \
  -o buildings_with_height.gpkg
```

### Voxel city models for microclimate simulation

When the deliverable is a gridded 3D city model (buildings, tree canopy, land cover and terrain as voxels) for a microclimate simulator such as ENVI-met, PALM or CityLES, or a first shadow / sky-view map of a few blocks, **VoxelCity** (installed and imported as `voxcity`) builds and exports it on CPU, and its OpenStreetMap and open-raster sources need no account. It is an assembler, not a height source: where LiDAR heights exist, derive them with the recipe above and feed them in. Do not use it for parcel-level solar yield or as evidence of building heights.

* **Pin the inputs yourself.** Its own downloads query live services, cache responses without expiry, and the saved model keeps source names only: no snapshot date, licence or version. For reproducible work build the footprint, land-cover, terrain and canopy inputs from pinned sources and voxelise those; record every source and its licence in the project, since each fetched dataset has its own and automatic source choice can pick a non-commercial one.
* **Missing heights become a fixed default.** Footprints without a height or level count get one default height, or no volume at all in the lower-level functions. Count them, replace them from surveyed data where possible, and report the share.
* **Sources behind an Earth Engine login fail soft.** Without credentials the run still succeeds with flat terrain or no canopy, and the saved model names the source that was requested. Name every source explicitly and check that terrain and canopy are not constant.
* **The grid is geographic, not national.** Cells are metric but aligned to true north from the south-west corner, indexed north, east, up; they do not line up with rasters on a projected national grid. A surface model used as terrain already contains the buildings.
* **Coarse voxels overstate built area.** A cell can count as building when a footprint covers only part of it. Compare built area with the source footprints before reporting density, and choose the voxel size for the simulator, not for speed.
