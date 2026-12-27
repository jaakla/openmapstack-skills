# Terrain slope per municipality: a worked raster project

How steep is the terrain surface in three municipalities south of Tartu, Estonia?
This example answers that with one open elevation tile, and shows a whole
reproducible raster project: a pinned raster source, a derived raster declared
in `project.yaml`, zonal statistics as a table, and two views that show the raster.

| | |
|---|---|
| Elevation | Copernicus DEM GLO-30, tile N58 E026, about 31 MB, fetched by the pipeline and pinned by SHA-256 |
| Zones | Kambja, Nõo and Tartu municipalities, Estonian Land and Spatial Development Board, a 190 KB snapshot stored here and pinned by SHA-256 |
| Slope | Horn's method on a 30 m grid in EPSG:3301, in degrees; nodata outside the three municipalities |
| Outputs | `data/derived/slope.tif` (cloud-optimized GeoTIFF), `data/derived/zone-slope.csv`, `dashboard.html`, `project.qgz`, `findings.md` |

## Units

The elevation tile is geographic: its pixels are 1.5 by 1 arc-second, about 24 by
31 m here, and its heights are metres above the EGM2008 geoid. Slope is a ratio of
height to ground distance, so both must be in the same unit. The pipeline first
reprojects elevation onto a 30 m grid in EPSG:3301, where a grid unit is a metre
in both directions, and measures slope there. A gradient taken on the geographic
grid would be wrong, and by a different factor east–west than north–south.

`project.yaml` declares the grid, CRS, nodata value, data type, unit and value
range of the slope raster. `openmapstack verify` reads each back from the file.

## Run it

The pipeline needs `rasterio` and `numpy`; the checks need the `geo` and `raster`
extras.

```bash
pip install ".[geo,raster]" -r examples/terrain-slope/requirements.txt
python examples/terrain-slope/pipeline.py
openmapstack validate examples/terrain-slope/project.yaml
openmapstack verify examples/terrain-slope/project.yaml --rerun
```

The first run downloads the elevation tile into `data/source/`, trying again when
the connection fails or ends before the whole file has arrived. A tile or a zone file whose hash differs from its pin stops
the run; the pipeline never repairs a changed source. Update a pin only after
looking at what changed.

Running the pipeline here rewrites the committed run: `project.yaml`,
`findings.md`, `dashboard.html`, `project.qgz`, both files under `delivery/` and
`validation/latest-report.json` change (they carry the run's time and id), and a
new record appears under `runs/`. The numbers stay the same. To keep the checkout
clean, copy the folder and run the copy:

```bash
cp -r examples/terrain-slope /tmp/terrain-slope && python /tmp/terrain-slope/pipeline.py
```

## The views

- **Dashboard.** The map shows a picture of the slope classes that the pipeline
  renders from the raster: half resolution, Web Mercator, transparent where the
  raster is nodata. The picture is embedded in `dashboard.html`. The legend sits
  over the map on every tab. The browser does not read the GeoTIFF itself.
- **QGIS.** `project.qgz` opens `data/derived/slope.tif` directly, with
  transparent nodata, and the municipality boundaries.

Both views use the class breaks and the opacity declared in `project.yaml`, and
in both a slope exactly on a break belongs to the class below it.

| Dashboard | QGIS |
|---|---|
| ![The dashboard map with the slope picture, the class legend and the municipality boundaries](screenshots/dashboard.jpg) | ![The QGIS project rendering the slope raster with the same classes](screenshots/qgis.jpg) |

The dashboard screenshot is of the committed run. The QGIS one does not change
between runs of the same data and was taken at an earlier one; it is a print layout
rendered by PyQGIS 3.44 without a display, with the project's own layer order;
the notices under it are added by the layout, as the copyright label that shows
them in the QGIS window is not drawn in a layout.

## What it does not show

`findings.md` lists the limits with the result. In short:

- the source is a surface model, so buildings and forest edges count as slope;
- 30 m pixels smooth out short slopes;
- the level depends on the resampling method: cubic convolution gives mean slopes
  6 to 7 % higher than the bilinear method used, nearest neighbour 8 to 10 %
  higher, and the order of the three municipalities stays the same;
- the source flattens lakes and rivers, which count as 0° slope;
- there is no hydrology, and it is one area.

## Sources and licences

Each notice below is shown in the dashboard footer, in `findings.md`, in the
QGIS project (copyright label on the map, project abstract, each layer's
rights) and in the copyright tag of `slope.tif`, as its publisher requires.

- **Elevation.** Copernicus DEM GLO-30 Public, free of charge under the
  [Copernicus DEM licence](https://dataspace.copernicus.eu/explore-data/data-collections/copernicus-contributing-missions/collections-description/COP-DEM).
  The slope raster is adapted from it, so the licence's notice for adapted data
  applies: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and ©
  Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the
  European Union and ESA; all rights reserved
- **Municipal boundaries.** Maa- ja Ruumiamet (Estonian Land and Spatial
  Development Board), administrative and settlement division, export of
  1 November 2026. The
  [dataset page](https://geoportaal.maaruum.ee/eng/spatial-data/administrative-and-settlement-division-p312.html)
  states its own terms: "The use of administrative and settlement units data is
  not restricted, but the reference to the data source (i.e. Estonian Land and
  Spatial Development Board) and validity date must be made!" The notice:
  Administrative and settlement units, Estonian Land and Spatial Development
  Board 01.11.2026
