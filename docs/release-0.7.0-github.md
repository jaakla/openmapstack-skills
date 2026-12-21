OpenMapStack 0.7.0 makes the skills stricter about scientific correctness, fixes raster and earth-observation guidance, and makes installation simpler. The CLI, the collection, the plugin and all four skills are at `0.7.0`. Projects made with 0.6.0 need no migration.

## Highlights

- **Mobility analysis.** A new reference covers origin–destination travel times and accessibility by walking, cycling and public transport, with three published methodology presets (EC 2020, OECD Local Data Portal, Tallinn 2024). ([#183](https://github.com/jaakla/openmapstack-skills/pull/183))
- **Claims are narrowed when their preconditions fail.** The general skill now narrows or withholds a result instead of reporting it, for example change detection across seasons or sensors, hotspots without multiple-testing control, elevation change with unknown vertical datums, or published raw GPS traces. New method sections cover spatial statistics, geostatistics, suitability weights, change detection, spatial machine learning, terrain, point clouds and GPS trajectories. ([#214](https://github.com/jaakla/openmapstack-skills/pull/214))
- **Methodology checks in `verify`.** Seven optional checks for comparable satellite scenes, recorded vertical datums, multiple-testing control, interpolation uncertainty, k-anonymity, shared class breaks across a map series and units in column names. A project switches each one on by declaring it. ([#217](https://github.com/jaakla/openmapstack-skills/pull/217))
- **`verify --rerun` compares GeoTIFF outputs by content:** pixels, CRS, transform, nodata and masks. This needs the new `openmapstack[raster]` extra on Python 3.12 or newer. It also no longer stalls on large polygon rings. ([#193](https://github.com/jaakla/openmapstack-skills/pull/193), [#185](https://github.com/jaakla/openmapstack-skills/pull/185))
- **Install all four skills or just one.** The README and homepage give both commands for each agent, and the CLI instructions install into a virtual environment. ([#206](https://github.com/jaakla/openmapstack-skills/pull/206))
- **"Build this for my area".** A new homepage page gives an editable prompt to repeat a demo for a place you choose. ([#205](https://github.com/jaakla/openmapstack-skills/pull/205))
- **Shorter general skill.** The project contract is seven short rules, the defaults name no country, and the two specialist skills answer bounded questions in a fixed format. ([#218](https://github.com/jaakla/openmapstack-skills/pull/218))

## Corrected guidance

- **Sentinel-2 indices.** Snippets now convert digital numbers to reflectance from each item's metadata and mask clouds first. Indices computed from raw digital numbers can be biased, and a time series can jump at January 2022. ([#196](https://github.com/jaakla/openmapstack-skills/pull/196))
- **Raster totals and class areas.** Regrid counts such as population with `sum`, never `average` or `bilinear`, and compute class areas from pixel area on the native grid. ([#194](https://github.com/jaakla/openmapstack-skills/pull/194))
- **DuckDB Spatial CRS labels.** `ST_Transform` returns a geometry with no CRS label, so a GeoParquet file written from it reads back as `OGC:CRS84` with projected coordinates. The snippets now set the label with `ST_SetCRS`. ([#208](https://github.com/jaakla/openmapstack-skills/pull/208))
- **Other raster and EO fixes:** NDVI trend slope, cloud masking order, `gdaldem` on geographic DEMs, GRASS 8.4 flags, TiTiler 2.5.1 URLs and current STAC roots. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160))
- **Pinning OSM extracts.** Geofabrik deletes most dated extracts after a few months. Pin a 1 January extract or keep your own copy with its SHA-256. ([#187](https://github.com/jaakla/openmapstack-skills/pull/187))
- **PostGIS.** A pattern for metre distances on SRID 4326 tables whose schema cannot change. ([#208](https://github.com/jaakla/openmapstack-skills/pull/208))

## Security

- **The CLI quotes names it takes from a source.** In 0.6.0, a PostGIS column name could carry SQL that `source snapshot` then ran in its local DuckDB session. Update before running `source snapshot` against a table whose column names someone else controls. ([#207](https://github.com/jaakla/openmapstack-skills/pull/207))
- **Text from a source is data, not instructions.** Every skill now treats dataset descriptions, metadata, tag values and catalog files as evidence about the data, and reports any instruction found there to the user. ([#207](https://github.com/jaakla/openmapstack-skills/pull/207))

## Tool registry

- **New reviewed entries:** GDAL 3.13.4 raster utilities, TiTiler 2.5.1, rasterio 1.5.2, rioxarray 0.25.2, odc-stac 0.5.3, pystac-client 0.9.1, exactextract 0.3.0 and planetary-computer 1.0.0. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160), [#165](https://github.com/jaakla/openmapstack-skills/pull/165))
- **Updated:** City2Graph 1.2.0, pyosmium 4.4.0 and manby 0.2.20.
- **Weekly version watch.** It opens an issue when a reviewed tool has a newer release or a listed data source moves. ([#168](https://github.com/jaakla/openmapstack-skills/pull/168))

## Upgrade notes

1. Refresh the installed skills and the CLI together at `0.7.0`.
2. Recalculate earlier results that used the corrected snippets:
   - Sentinel-2 indices, composites and trends computed from raw digital numbers;
   - count totals and class areas from rasters regridded with `average` or `bilinear`, or measured by counting pixels;
   - GeoParquet files that DuckDB wrote from `ST_Transform` output: set the label with `ST_SetCRS` and write them again;
   - watersheds from the 0.6.0 WhiteboxTools recipe, which did not breach depressions or snap pour points.
3. A project that pins a source URL the provider has since removed cannot rerun without its own copy of the file.

Full notes with every change and the release verification: [docs/release-0.7.0.md](https://github.com/jaakla/openmapstack-skills/blob/v0.7.0/docs/release-0.7.0.md). Previous release: [v0.6.0](https://github.com/jaakla/openmapstack-skills/releases/tag/v0.6.0).
