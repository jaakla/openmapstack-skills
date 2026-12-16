# OpenMapStack 0.7.0 release notes

Status: **Prepared for release on 2026-12-21** from `main` at `aae5539`. Changes cover `v0.6.0` through that commit. The coordinated CLI, collection, plugin and four skill versions are `0.7.0`. Version rule: minor, because [#171](https://github.com/jaakla/openmapstack-skills/issues/171) is labelled `capability`. The other issues are labelled `pins` or are corrections; none changes a manifest or schema.

OpenMapStack 0.7.0 adds a mobility-analysis reference for comparable origin–destination travel times and accessibility. It also corrects raster and earth-observation snippets in the shipped guidance, and adds reviewed registry entries for the core raster stack, GDAL's raster utilities and TiTiler. A weekly watch now opens a `pins` issue when a reviewed tool has a newer upstream release or a listed data source moves. No manifest or schema changes.

## Skills and guidance

- **Mobility analysis reference.** `mobility-analysis.md` covers origin–destination travel times and accessibility by walking, cycling and public transport that compare across places, times and runs. It recommends no new routing engine. ([#183](https://github.com/jaakla/openmapstack-skills/pull/183), [#171](https://github.com/jaakla/openmapstack-skills/issues/171))
  - Three named methodology presets: EC 2020, the OECD Local Data Portal and Tallinn 2024. Each is checked against its source, and parameters the source leaves open are marked as not stated.
  - OpenMapStack's own proposals, labelled as such: walking and cycling speeds, public transport limits, every-minute requested departures and nine time profiles.
  - Travel-time metrics, conditional and unconditional quantiles among them, and rules for trips that do not arrive within the horizon. A standard-library function in the reference computes them, and a test runs it on synthetic timetables.

- **Raster and EO snippets corrected.** Every snippet is checked by a test that runs it, and the version before each fix fails the same test. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160), [#158](https://github.com/jaakla/openmapstack-skills/issues/158))
  - `analytics.md`: the NDVI trend now fits a Dataset and rescales the slope to a year. `polyfit` on a datetime coordinate gives a per-nanosecond slope named `<var>_polyfit_coefficients`.
  - `analytics.md`: cloud masking comes before the time-series reductions, and the composite no longer includes the SCL band.
  - `gdaldem` on a geographic DEM needs reprojection first: GDAL before 3.11, a missing CRS, or `-s 111120` away from the equator gives wrong slopes.
  - GRASS 8.4 and later use `--tmp-project`; `--tmp-location` is the 8.3-and-older spelling.
  - `web-delivery.md`: TiTiler is pinned at 2.5.1. Tile URLs need the tile matrix set, the image listens on `$PORT` (default 80), and band-math expressions must be URL-encoded.
  - `data-sources.md`: the current CDSE (`https://stac.dataspace.copernicus.eu/v1`) and Overture (`https://stac.overturemaps.org/catalog.json`) STAC roots. Earth Search serves more than Sentinel-2.

- **Pin a dated OSM extract the provider keeps.** `data-sources.md` used to advise pinning a dated snapshot URL with its SHA-256. A project that followed it could not rerun once Geofabrik deleted the file, which happened to the worked example. A new section, "Pinning a dated extract", says to read the region's directory listing before pinning. It records what Geofabrik's Estonia listing showed on 2026-12-15 as one observation, not a policy: every 1 January extract since 2014, first-of-month extracts for three months, dailies for a week. Pin a 1 January extract when its date suits the question; otherwise keep your own copy of the file with its SHA-256 in storage you control, and record the provider's URL and extract date. `validation-and-ops.md`, `project-spec.md` and `open-map-stack/SKILL.md` say the same, and tests check every shipped copy. ([#187](https://github.com/jaakla/openmapstack-skills/pull/187), [#186](https://github.com/jaakla/openmapstack-skills/issues/186))

- **Decommissioned INSPIRE Geoportal dropped.** The Commission decommissioned the INSPIRE Geoportal by 2026-07-01. `data-sources.md` now names data.europa.eu as the pan-European catalogue and mentions the old host so that agents recognise it in older code. The version watch no longer checks the old host. ([#182](https://github.com/jaakla/openmapstack-skills/pull/182), [#178](https://github.com/jaakla/openmapstack-skills/issues/178))

## Tool registry and version updates

- **New reviewed entries for raster work:**
  - `gdal-raster` (GDAL 3.13.4 command-line utilities) and `titiler` (2.5.1), with opt-in tests run by `raster-tools-review.yml`. ([#160](https://github.com/jaakla/openmapstack-skills/pull/160))
  - `rasterio` 1.5.2, `rioxarray` 0.25.2, `odc-stac` 0.5.3, `pystac-client` 0.9.1, `exactextract` 0.3.0 and `planetary-computer` 1.0.0, with 29 offline checks run by `raster-stack-review.yml`. ([#165](https://github.com/jaakla/openmapstack-skills/pull/165), [#159](https://github.com/jaakla/openmapstack-skills/issues/159))
- **Weekly version watch.** Every Monday `version-watch.yml` does two things. It looks up the live latest release of each registry tool and opens or updates one `pins` issue per newer version. It also checks that the data-source roots in `registry/watch.yaml` still answer, and opens an issue when one moves or disappears. The registry changes only in the pull request that closes the issue, after the entry's evidence passes against the new version. ([#168](https://github.com/jaakla/openmapstack-skills/pull/168), [#162](https://github.com/jaakla/openmapstack-skills/issues/162))
- **Version updates from the first watch run** ([run 49520168601](https://github.com/jaakla/openmapstack-skills/actions/runs/49520168601)), each merged after its pre-test passed:
  - **City2Graph** 1.1.0 → 1.2.0, re-reviewed with the shipped `spatial-graphs.md` examples (`tests.test_city2graph_examples`). ([#179](https://github.com/jaakla/openmapstack-skills/pull/179), [#172](https://github.com/jaakla/openmapstack-skills/issues/172))
  - **pyosmium** 4.3.1 → 4.4.0 in the registry, re-reviewed with the routing evidence tests. The worked example, regenerated for #186, still pins 4.3.1; moving it is left to [#164](https://github.com/jaakla/openmapstack-skills/issues/164). ([#180](https://github.com/jaakla/openmapstack-skills/pull/180), [#176](https://github.com/jaakla/openmapstack-skills/issues/176))
  - **manby** 0.2.10 → 0.2.20, re-reviewed with the Tippecanoe 2.82.0 parity test. Since 0.2.11, manby reprojects a FlatGeobuf file from its header CRS. ([#181](https://github.com/jaakla/openmapstack-skills/pull/181), [#173](https://github.com/jaakla/openmapstack-skills/issues/173))
  - Left for the next release: tylertoo 0.9.2, a minor step below 1.0 with breaking default-output changes ([#177](https://github.com/jaakla/openmapstack-skills/issues/177)); osmium-tool 1.19.1, which needs a new install method ([#174](https://github.com/jaakla/openmapstack-skills/issues/174)); and overturemaps, which needs a full review ([#175](https://github.com/jaakla/openmapstack-skills/issues/175)).

## Examples, evals and maintenance

- **Release checklist and version rule** in `docs/maintainers/release.md`, used for this release. ([#167](https://github.com/jaakla/openmapstack-skills/pull/167), [#163](https://github.com/jaakla/openmapstack-skills/issues/163))
- **`main` green again after the 2026-12-14 merges.** The watch checks the current STAC roots, and `gdal-raster` and `titiler` have a lookup source. A test now fails when a registry entry has none. The shipped files describe earlier snippets by issue ("shipped before #158"), not by release version, so the release checklist's old-version check finds only the version bump sites. ([#170](https://github.com/jaakla/openmapstack-skills/pull/170), [#169](https://github.com/jaakla/openmapstack-skills/issues/169))
- **Worked example re-pinned to the 1 January 2026 OSM extract.** Geofabrik deleted the September 2026 extract the example pinned. The outputs were regenerated as a replay of the same 2026-12-03 sources, so only the network changed. Summed walkshed areas moved by 0.1–1.0 % per band, one of 519 candidate parcels changed its school band, and no finding changed. The regeneration exposed a defect: rounding coordinates for the browser collapsed sliver rings in four exported catchment variants, making them invalid. The pipeline now drops a ring that rounding leaves with zero area, computed exactly on the rounding grid. A test covers one-point, two-point and collinear collapses, and fails with a guard that only counts points. ([#188](https://github.com/jaakla/openmapstack-skills/pull/188), [#186](https://github.com/jaakla/openmapstack-skills/issues/186))
- **`verify --rerun` no longer stalls on large polygon rings.** Outputs and tables that are byte-identical across the two runs skip normalisation, except SQLite and GeoPackage files and files with `-wal` or `-journal` sidecars. Ring canonicalisation now takes linear time and produces the same order as before. ([#185](https://github.com/jaakla/openmapstack-skills/pull/185), [#157](https://github.com/jaakla/openmapstack-skills/issues/157))
- **The live benchmark runs only when started by hand.** `eval-benchmark.yml` no longer runs weekly: there is no live-eval budget, and the scheduled run was red on unconfigured providers and expired credentials. It keeps its manual trigger, and a test checks that it has no other. The release checklist no longer lists it among the red checks that do not block. ([#184](https://github.com/jaakla/openmapstack-skills/pull/184), [#112](https://github.com/jaakla/openmapstack-skills/issues/112))
- **`claude-review` runs on pull requests from the team bot.** ([#166](https://github.com/jaakla/openmapstack-skills/pull/166), [#161](https://github.com/jaakla/openmapstack-skills/issues/161))
- Documentation and homepage wording after the 0.6.0 publication. ([#156](https://github.com/jaakla/openmapstack-skills/pull/156))

## Upgrade notes

1. **No breaking manifest or schema changes.** Projects made with 0.6.0 need no changes.
2. Refresh the installed skills and the CLI together at `0.7.0`.

## Release verification

- `sync_skill_assets.py --check`: exits 0. `tool_registry.py check`: ok.
- `due`: 13 items, none of them blocking:
  - eight tools never reviewed: contextily, networkx, osmnx, overturemaps, pandana, pandas, prettymaps and pyrosm;
  - four whose reviewed version differs from the latest release: osm2geojson, osmium-tool ([#174](https://github.com/jaakla/openmapstack-skills/issues/174)), tylertoo ([#177](https://github.com/jaakla/openmapstack-skills/issues/177)) and tippecanoe, whose lookup reports 2.79.0, older than the reviewed 2.82.0;
  - osmpythontools, whose upstream has been quiet since 2025-07-05.
- The old-version check prints nothing.
- Unit suite, run as the CI gate under coverage on Python 3.12.14: 1360 tests, OK (158 skipped). Coverage 82 %; the floor is 70 %.
- CI on the release pull request [#189](https://github.com/jaakla/openmapstack-skills/pull/189), at `42d1895`, all passed:
  - `fixture-evals` and `duckdb-compatibility` on DuckDB 1.5.3 and 2.0.x, plus `tylertoo-integration` and `manby-parity` ([run](https://github.com/jaakla/openmapstack-skills/actions/runs/49917632158));
  - `worked-example` ([run](https://github.com/jaakla/openmapstack-skills/actions/runs/49917632123)): `validate` 43 passed, 0 failed; `verify` 58 passed, 5 not testable, 0 failed; the QGIS render passed;
  - `city2graph-integration` ([run](https://github.com/jaakla/openmapstack-skills/actions/runs/49917631974));
  - `validate-manifests` ([run](https://github.com/jaakla/openmapstack-skills/actions/runs/49917632085)).
- Publication: `publish.yml` ([run](...)) and `pages.yml` ([run](...)). The post-release install reports `0.7.0`.
- Known red checks that did not block: the scheduled `example.yml` run ([#164](https://github.com/jaakla/openmapstack-skills/issues/164)). Its last run, on 2026-12-14, failed before #188 re-pinned the extract.
- No live or paid model evaluation was run for this release.

Prior release: [v0.6.0 notes](release-0.6.0.md).
