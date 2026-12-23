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

The first run downloads the elevation tile into `data/source/`. A tile or a zone
file whose hash differs from its pin stops the run; the pipeline never repairs a
changed source. Update a pin only after looking at what changed.

## The views

- **Dashboard.** The map shows a picture of the slope classes that the pipeline
  renders from the raster: half resolution, Web Mercator, transparent where the
  raster is nodata. The picture is embedded in `dashboard.html`. The legend and
  the picture use the class breaks declared in `project.yaml`. The browser does
  not read the GeoTIFF itself.
- **QGIS.** `project.qgz` opens `data/derived/slope.tif` directly, with the same
  classes and colours and transparent nodata, and the municipality boundaries.

| Dashboard | QGIS |
|---|---|
| ![The dashboard map with the slope picture, the class legend and the municipality boundaries](screenshots/dashboard.jpg) | ![The QGIS project rendering the slope raster with the same classes](screenshots/qgis.jpg) |

Both screenshots are of the committed run. The QGIS one is a print layout
rendered by PyQGIS 3.44 without a display.

## What it does not show

`findings.md` lists the limits with the result. In short: the source is a surface
model, so buildings and forest edges count as slope; 30 m pixels smooth out short
slopes; there is no hydrology; and it is one area.

## Sources and licences

- Copernicus DEM GLO-30 Public. © DLR e.V. 2010-2014 and © Airbus Defence and
  Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA;
  all rights reserved. Free of charge under the
  [Copernicus DEM licence](https://dataspace.copernicus.eu/explore-data/data-collections/copernicus-contributing-missions/collections-description/COP-DEM).
- Municipal boundaries: Maa- ja Ruumiamet, administrative and settlement division,
  export of 1 December 2024, Estonian open data (CC BY 4.0).
