# OpenMapStack 0.6.1 release notes

Status: **Draft for the release on 2026-12-21.** Freeze on 2026-12-17 from `main` at `<sha>`. Changes cover `v0.6.0` through that commit. The coordinated CLI, collection, plugin and four skill versions are `0.6.1`. Version rule: patch, because the issues in the release are labelled `pins` or carry no version-rule label (corrections), and none is labelled `capability`.

OpenMapStack 0.6.1 corrects raster and earth-observation snippets in the shipped guidance, and adds reviewed registry entries for the core raster stack, GDAL's raster utilities and TiTiler. A weekly watch now opens a `pins` issue when a reviewed tool has a newer upstream release or a listed data source moves. No manifest or schema changes.

## Skills and guidance

- **Raster and EO snippets corrected.** Every snippet is checked by a test that runs it, and the version before each fix fails the same test. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160), [#158](https://github.com/jaakla/openmapstack-skills/issues/158))
  - `analytics.md`: the NDVI trend now fits a Dataset and rescales the slope to a year. `polyfit` on a datetime coordinate gives a per-nanosecond slope named `<var>_polyfit_coefficients`.
  - `analytics.md`: cloud masking comes before the time-series reductions, and the composite no longer includes the SCL band.
  - `gdaldem` on a geographic DEM needs reprojection first: GDAL before 3.11, a missing CRS, or `-s 111120` away from the equator gives wrong slopes.
  - GRASS 8.4 and later use `--tmp-project`; `--tmp-location` is the 8.3-and-older spelling.
  - `web-delivery.md`: TiTiler is pinned at 2.5.1. Tile URLs need the tile matrix set, the image listens on `$PORT` (default 80), and band-math expressions must be URL-encoded.
  - `data-sources.md`: the current CDSE (`https://stac.dataspace.copernicus.eu/v1`) and Overture (`https://stac.overturemaps.org/catalog.json`) STAC roots. Earth Search serves more than Sentinel-2.

## Tool registry and version updates

- **New reviewed entries for raster work:**
  - `gdal-raster` (GDAL 3.13.4 command-line utilities) and `titiler` (2.5.1), with opt-in tests run by `raster-tools-review.yml`. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160))
  - `rasterio` 1.5.2, `rioxarray` 0.25.2, `odc-stac` 0.5.3, `pystac-client` 0.9.1, `exactextract` 0.3.0 and `planetary-computer` 1.0.0, with 29 offline checks run by `raster-stack-review.yml`. ([#165](https://github.com/jaakla/openmapstack-skills/pull/165), [#159](https://github.com/jaakla/openmapstack-skills/issues/159))
- **Weekly version watch.** Every Monday `version-watch.yml` does two things. It looks up the live latest release of each registry tool and opens or updates one `pins` issue per newer version. It also checks that the data-source roots in `registry/watch.yaml` still answer, and opens an issue when one moves or disappears. The registry changes only in the pull request that closes the issue, after the entry's evidence passes against the new version. ([#168](https://github.com/jaakla/openmapstack-skills/pull/168), [#162](https://github.com/jaakla/openmapstack-skills/issues/162))
- <Version updates from the watch's `pins` issues whose pre-test passes before the freeze: **<tool>** <old> → <new>, re-reviewed with <evidence>. ([#n](...))>

## Examples, evals and maintenance

- **Release checklist and version rule** in `docs/maintainers/release.md`, used for this release. ([#167](https://github.com/jaakla/openmapstack-skills/pull/167), [#163](https://github.com/jaakla/openmapstack-skills/issues/163))
- **`main` green again after the 2026-12-14 merges.** The watch checks the current STAC roots, and `gdal-raster` and `titiler` have a lookup source. A test now fails when a registry entry has none. The shipped files describe earlier snippets by issue ("shipped before #158"), not by release version, so the release checklist's old-version check finds only the version bump sites. ([#170](https://github.com/jaakla/openmapstack-skills/pull/170), [#169](https://github.com/jaakla/openmapstack-skills/issues/169))
- **`claude-review` runs on pull requests from the team bot.** ([#166](https://github.com/jaakla/openmapstack-skills/pull/166), [#161](https://github.com/jaakla/openmapstack-skills/issues/161))
- Documentation and homepage wording after the 0.6.0 publication. ([#156](https://github.com/jaakla/openmapstack-skills/pull/156))

## Upgrade notes

1. **No breaking manifest or schema changes.** Projects made with 0.6.0 need no changes.
2. Refresh the installed skills and the CLI together at `0.6.1`.

## Release verification

- `sync_skill_assets.py --check`: <result>. `tool_registry.py check`: <result>; `due`: <overdue tools or none>.
- Unit suite: <N tests, result>.
- CI on the release pull request #n:
  - `fixture-evals` and `duckdb-compatibility` on DuckDB 1.5.3 and 2.0.x ([run](...));
  - `tylertoo-integration` and `manby-parity` ([run](...));
  - `worked-example` ([run](...));
  - `city2graph-integration` ([run](...));
  - `validate-manifests` ([run](...)).
- Publication: `publish.yml` ([run](...)) and `pages.yml` ([run](...)). The post-release install reports `0.6.1`.
- Known red checks that did not block: <rows of the release checklist table, or none>.
- No live or paid model evaluation was run for this release.

Prior release: [v0.6.0 notes](release-0.6.0.md).
