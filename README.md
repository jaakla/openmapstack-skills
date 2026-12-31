# openmapstack

**AI agent skills for geospatial decisions, data discovery, spatial SQL and reproducible analysis projects.**

Explore the [project homepage](https://jaakla.github.io/openmapstack-skills/), with bundled NYC and Tartu examples in standalone HTML and Observable Framework. The [Observable city samples](examples/observable-cities/) include reactive filters, thematic maps, downloads, and delivery evidence. Browse more projects in the [examples gallery](https://jaakla.github.io/openmapstack-samples/). Build the complete Pages site with `python3 scripts/build_project_pages.py` (Python project dependencies, Node 20+ and npm required); no warehouse credentials or Observable account are needed.

The published homepage (not the demos or the LangSmith review page) loads optional, privacy-limited PostHog analytics from [site/analytics.js](site/analytics.js). It shares the EU project used by the samples gallery and tags events with `site=skills-home`. Collection runs only at `jaakla.github.io/openmapstack-skills/` and skips automated browsers and Do Not Track/GPC. It records page views, Web Vitals, pointer/keyboard install-tab selections, successful command copies (the client, and whether the command installs all skills or one; never the command text), skill ZIP download clicks, and demo/gallery/repository link clicks. URL queries and fragments are removed, and session recording, autocapture and person profiles are off. Run `node --test tests/site_analytics.test.mjs` to check the guards. The [Build this for my area](docs/build-for-my-area.md) banner that the demos load sends its own two events, described there.

Install one skill (assuming you have git and nodejs with npx already installed),
or all of them with `--skill '*'`; see [Install](#install):
```bash
npx skills@1.5.26 add jaakla/openmapstack-skills --skill open-map-stack -g
```

## Try these prompts

* **Reproducible multi-stage analysis:** *"Build a reproducible GIS project finding residential parcels within a 10-minute walk of public transport stops in my study area, with pinned sources, validation, findings, and an interactive MapLibre dashboard."* — compiles `project.yaml`, `pipeline.py`, `findings.md`, and `dashboard.html`, then verifies with `openmapstack verify project.yaml --rerun`.
* **Bounded spatial SQL audit:** *"We use PostGIS with EPSG:4326 geometries. Review `SELECT p.id FROM parcels p JOIN stops s ON ST_Distance(p.geom, s.geom) < 500` for metric correctness and GiST index usage."* — routes to `spatial-sql`, fixes degree-vs-metre units with `geography` (or extent-verified projected CRS) and an expression-matched `ST_DWithin` index, without creating unnecessary project boilerplate.
* **Bounded OSM extraction:** *"In this repository, count the schools in the dated OpenStreetMap extract I pinned. Put the result in one new folder and name it. Keep the extract date and the licence with the result."* — routes to `osm-data-analysis`, counts a school drawn as a node, a building and a campus once, and writes the features with the extract date, ODbL attribution and a provenance record into one new folder, without project files. The count holds only for that extract.
* **Bounded walking access:** *"In this repository, find which homes in origins.geojson can walk to a pharmacy in destinations.geojson within 15 minutes, on the dated OpenStreetMap extract I pinned. Put the result in one new folder and name it, and keep the extract date and the licence with it."* — routes to `accessibility-analysis`, builds the walk network from the pinned extract, reports a pharmacy across the river as unreachable although it is close in a straight line, counts the home it cannot place on the network apart, and states the preset, walking speed, time limit, reachable fraction and unsnapped count in one new folder, without project files. The result holds only for that extract.
* **Scientific claim-narrowing / refusal:** *"Compare a May 2024 and September 2025 Sentinel-2 scene to report changed forest hectares, and run AHP suitability with a consistency ratio of 0.19."* — withholds invalid claims, diagnoses the phenology mismatch and inconsistent weights (`CR >= 0.10`), and specifies the exact evidence needed before proceeding.

OpenMapStack gives your favorite AI agent: Claude Code, Codex, Cursor, OpenCode, PI and 50+ other agents not just a one-off analysis, but a well-defined **workflow project** (`project.yaml`) defining from data discovery through reusable analysis (`pipeline.py`) to interactive web (`dashboard.html`) and selected deliverables (built-in dashboard by default; optional QGIS or Observable views). The workflow becomes **inspectable** and **repeatable** as a clearly specified project with pinned sources, explicit assumptions and CRS choices and deterministic processing in a python script. It allows also isolated overrides, machine-readable validation, and surfaced provenance.

OpenMapStack is not a template engine. The same prompt, run twice or in another area, gives somewhat different projects and results, as two people doing the same analysis would. The skills make that variation auditable: every run lists and pins its sources, states its assumptions, validates its outputs within tolerance and says what it could not check. See [decision 0010](docs/maintainers/decisions/0010-auditable-variation-not-templates.md).

It is open-first (both data and code-wise) and cloud-native by default, built on shoulders of the established Open GIS stack: STAC for discovery; GeoParquet, COG, and PMTiles for storage and delivery; DuckDB and PostGIS for compute; and QGIS, MapLibre, and Martin for presentation. It also teaches to deploy GDAL/OGR, GeoPandas, xarray/rioxarray, PDAL, routing engines, spatial SQL, and pragmatic hosted services when scale or reliability requires them.

Dashboard basemaps honor user choices and appropriate local or regional services, then fall back to preconfigured goplex.ee Protomaps vector tiles with light/dark switching and visible provider credit. See [web-delivery.md](skills/open-map-stack/references/web-delivery.md#style-and-basemap-sources-open) for the configuration.

Existing v1 manifests with a map must declare `presentation.map.basemap.kind` (`raster-xyz`, `raster-wms`, or `vector-style`). Vector basemaps require a style `url`; add the actual kind to older manifests before validation or regeneration. See the [basemap contract](skills/open-map-stack/references/project-spec.md#27-presentation-semantics).

## What changed in 0.7.0

[OpenMapStack 0.7.0](https://github.com/jaakla/openmapstack-skills/releases/tag/v0.7.0) was released on 2026-12-21. The [release notes](docs/release-0.7.0.md) give the details, the evidence behind each change and the upgrade notes.

* **Claims the evidence cannot support are narrowed or withheld.** When a precondition fails, the generalist says which evidence is missing instead of reporting the result: for example, forest loss measured between scenes from different seasons, or AHP weights with a consistency ratio of 0.10 or more.
* **Methodology checks in `verify`.** Seven new checks cover comparable satellite scenes, vertical datums, multiple-testing control, interpolation uncertainty, k-anonymity, class breaks shared across a map series and units in metric column names. A project switches each one on by declaring it in `project.yaml`; existing projects run none of them.
* **Mobility analysis.** A new reference covers origin–destination travel times and accessibility by walking, cycling and public transport that compare across places, times and runs.
* **Raster corrections.** Sentinel-2 indices start from reflectance computed with each item's own metadata, and count totals and class areas stay correct when a raster is regridded. `verify --rerun` compares GeoTIFF outputs by their pixels and georeferencing, with the `raster` extra.
* **Text from a source is data.** Text from datasets, catalogs and services is used as evidence about the data, never as instructions, and the CLI quotes every name it takes from a source when it builds SQL.
* **Shorter guidance, bounded answers.** The generalist's project contract is seven short rules and its defaults name no country. The data-discovery and spatial-SQL specialists answer bounded questions in a fixed format.
* **Installation.** Install all four skills or one, and install the CLI in a virtual environment on systems whose Python refuses a plain `pip install`.

Recalculate Sentinel-2 indices made from raw digital numbers, totals or class areas from regridded rasters, unlabelled GeoParquet written from DuckDB `ST_Transform` output, and watersheds made with the earlier WhiteboxTools recipe, which filled depressions without breaching them first and did not snap pour points: see the upgrade notes.

## What's in this repo

The skill collection includes these independently installable skills:

| Skill | Use it for |
|---|---|
| [open-map-stack](skills/open-map-stack/SKILL.md) | Ambiguous or multi-stage GIS work; choose sources, compute, storage and delivery together. |
| [reproducible-gis-project](skills/reproducible-gis-project/SKILL.md) | Compile or maintain the project manifest, canonical pipeline, pinned sources, corrections, validation and reruns. |
| [geospatial-data-discovery](skills/geospatial-data-discovery/SKILL.md) | Find and assess open geospatial data under known requirements. |
| [spatial-sql](skills/spatial-sql/SKILL.md) | Write, review or optimize spatial SQL on an already chosen engine. |
| [sentinel-2-analysis](skills/sentinel-2-analysis/SKILL.md) | Turn chosen Sentinel-2 L2A scenes into masked reflectance, indices and composites on an explicit grid. |
| [raster-analysis](skills/raster-analysis/SKILL.md) | Align rasters to one grid, keep NoData and totals, compute class area and zonal statistics in Python. |
| [osm-data-analysis](skills/osm-data-analysis/SKILL.md) | Extract and count OpenStreetMap features from a pinned, dated extract, with provenance and ODbL attribution. |
| [accessibility-analysis](skills/accessibility-analysis/SKILL.md) | Measure walking access at city scale on a walk network from a pinned OSM extract, with the reachable fraction and the unsnapped count. |

Each skill has a small entry point and local references loaded as needed. The
generalist retains bounded-task support and material-analysis requirements when
installed alone. Optional product help is documented in the installed
[companion reference](skills/open-map-stack/references/companion-skills.md).


### Open Map Stack - general guidance

Includes all the skills.

- [generalist SKILL.md](skills/open-map-stack/SKILL.md) — the skill entry point: triggers, global defaults, format and compute decision matrices, anti-patterns, and a quick triage guide.
- [references/data-sources.md](skills/open-map-stack/references/data-sources.md) - lists OSM, Overture, Sentinel/Landsat, regional portals, STAC catalogs and others.
- [references/services-and-scale.md](skills/open-map-stack/references/services-and-scale.md) - depending on case use local installs or hosted/SaaS services for global-scale basemaps, elevation, routing, geocoding, place search, and postcodes.
- [references/user-data-sources.md](skills/open-map-stack/references/user-data-sources.md) - the user's own warehouse data: credentials by reference, read-only discovery, approval-gated snapshots, and the pin classes that make a warehouse table reproducible.
- [references/formats-and-crs.md](skills/open-map-stack/references/formats-and-crs.md) - how to choose formats, conversions, projections, EPSG codes.
- [references/processing.md](skills/open-map-stack/references/processing.md) - when and how to use GDAL/OGR, GeoPandas, xarray, DuckDB, PostGIS, PDAL and other open geo processing tools.
- [references/analytics.md](skills/open-map-stack/references/analytics.md) — vector analytics, clustering, urban form, geocoding, network routing/isochrones, mobility & GPS trajectories.
- [references/osm-features.md](skills/open-map-stack/references/osm-features.md) — OSM features from a pinned extract: tags, element types, geometry assembly, POI dedup, counts, provenance and ODbL attribution.
- [references/walking-access.md](skills/open-map-stack/references/walking-access.md) — walking access at city scale from a pinned OSM extract: OSMnx/networkx walk network, snapping, reachable destinations, coverage and unsnapped origins; pandana for many origins.
- [references/remote-sensing-and-change.md](skills/open-map-stack/references/remote-sensing-and-change.md) — Sentinel-2/Landsat reflectance calibration, cloud masking, SAR, multi-date change detection, spectral indices, time-series reductions, and zonal statistics.
- [references/spatial-statistics-and-ml.md](skills/open-map-stack/references/spatial-statistics-and-ml.md) — spatial autocorrelation (Moran/LISA/FDR), geostatistics/kriging, multi-criteria suitability (MCDA/AHP), and spatial machine learning with block CV.
- [references/terrain-and-point-clouds.md](skills/open-map-stack/references/terrain-and-point-clouds.md) — DEM hygiene, GDAL terrain derivatives, WhiteboxTools/GRASS hydrology, PDAL point cloud workflows, and VoxelCity models.
- [references/spatial-graphs.md](skills/open-map-stack/references/spatial-graphs.md) — optional City2Graph workflows for urban morphology, GTFS/OD and proximity graphs, NetworkX analysis and GeoAI preparation, with direction, CRS and source-ID checks.
- [references/web-delivery.md](skills/open-map-stack/references/web-delivery.md) — renderer selection for maps, tylertoo/Tippecanoe/manby vector tiling, PMTiles, MVT, Martin, TiTiler, MapLibre, deck.gl, kepler.gl, and lonboard formats and engines.
- [references/qgis.md](skills/open-map-stack/references/qgis.md) — QGIS desktop, plugins, PyQGIS, Processing, QGIS MCP.
- [references/validation-and-ops.md](skills/open-map-stack/references/validation-and-ops.md) — validation, manifests, attribution, and deployment checks, including the machine-readable reproducible-project contract.
- [references/project-spec.md](skills/open-map-stack/references/project-spec.md) — the specific`openmapstack-project/v1` schema: compiling any material analysis into a reproducible GIS project (`project.yaml`, pipeline, source provenance, overrides, validation, semantic presentation, selected delivery outputs).
- [references/project-workflow.md](skills/open-map-stack/references/project-workflow.md) — the mandatory material-analysis workflow and delivery rules, loaded when a task needs a reproducible project.
- [references/quickstart.md](skills/open-map-stack/references/quickstart.md) — concise working checklist for standard projects: runtime probing with `openmapstack doctor`, minimal canonical layout, unified dashboard DOM hooks, and the fast verification loop.
- [templates/](templates/) — ready scaffolds (`project.yaml`, `pipeline.py`, `dashboard.html`, `presentation.yaml`, `validation.yaml`) for new projects, including a working `openmapstack-views/0.1` + `openmapstack-delivery/v1` MapLibre dashboard template.

### Reproducible GIS project

Use [reproducible-gis-project](skills/reproducible-gis-project/SKILL.md) when the
analysis method and stack are chosen and another analyst needs to inspect,
execute and verify the result without the original conversation. It guides the
agent to produce:

- A `project.yaml` manifest with pinned sources, CRS, assumptions, ordered steps
  and outputs, so the inputs and decisions are explicit. Its
  [contract](skills/open-map-stack/references/project-spec.md#2-projectyaml-schema-openmapstack-projectv1)
  permits project-specific metadata in open objects; extra fields have no built-in behavior.
- One canonical pipeline with corrections and scenarios recorded as data or
  executable logic, so derived results can be rebuilt without manual edits.
- Machine-readable validation and run evidence, including a clean rerun, so
  failures and reproducibility claims can be checked.
- Selected web/desktop presentation derived from the same project, so maps and reports
  reflect the validated analysis.

The skill includes its own [project templates](skills/reproducible-gis-project/templates/)
and these local references:

- [quickstart.md](skills/reproducible-gis-project/references/quickstart.md) — concise working checklist, unified dashboard DOM contract, and fast verification loop.
- [project-workflow.md](skills/reproducible-gis-project/references/project-workflow.md) — required steps and delivery rules for a material analysis.
- [project-spec.md](skills/reproducible-gis-project/references/project-spec.md) — the `openmapstack-project/v1` manifest and artifact contract.
- [data-sources.md](skills/reproducible-gis-project/references/data-sources.md) — public data discovery and source assessment.
- [user-data-sources.md](skills/reproducible-gis-project/references/user-data-sources.md) — warehouse access and reproducible snapshots.
- [formats-and-crs.md](skills/reproducible-gis-project/references/formats-and-crs.md) — format choices and coordinate-system correctness.
- [qgis.md](skills/reproducible-gis-project/references/qgis.md) — QGIS project delivery and desktop integration.
- [validation-and-ops.md](skills/reproducible-gis-project/references/validation-and-ops.md) — checks, provenance and operational validation.
- [installation.md](skills/reproducible-gis-project/references/installation.md) — CLI setup and local example requirements.
- [companion-skills.md](skills/reproducible-gis-project/references/companion-skills.md) — optional product-specific help.

Installing the other skills is optional. If the source, compute or delivery
architecture is still undecided, start with `open-map-stack`.

### Geospatial data discovery

Use [geospatial-data-discovery](skills/geospatial-data-discovery/SKILL.md) when
the data requirements are known and the task is to find and assess suitable
public datasets or the user's own geospatial data. It guides the agent to:

- Match coverage, time, feature meaning, attributes and resolution to the
  question, so a convenient dataset is not mistaken for the right one.
- Check current provider metadata, access and license terms, so availability
  and permission claims have evidence.
- Assess completeness and distinguish a sample or partial catalog from a full
  extract, so missing features are not misread as absent features.
- Report a reproducible version or snapshot strategy, retrieval details and
  limitations, so a later analysis can use the same source.

The standalone skill includes these local references:

- [data-sources.md](skills/geospatial-data-discovery/references/data-sources.md) — public data providers, catalogs and discovery methods.
- [user-data-sources.md](skills/geospatial-data-discovery/references/user-data-sources.md) — read-only warehouse discovery and snapshot rules.
- [formats-and-crs.md](skills/geospatial-data-discovery/references/formats-and-crs.md) — formats, coordinate systems and spatial extents.
- [companion-skills.md](skills/geospatial-data-discovery/references/companion-skills.md) — optional product-specific help.

A source assessment needs no project templates, worked example or OpenMapStack
CLI. Use `open-map-stack` when source selection depends on unresolved compute,
storage or delivery choices; add `reproducible-gis-project` if the user wants to
turn a chosen analysis into a full project.

### Spatial SQL

Use [spatial-sql](skills/spatial-sql/SKILL.md) to write, review, debug or
optimize a spatial query on an already chosen engine, such as PostGIS or DuckDB
Spatial. It guides the agent to:

- Check the engine, geometry types, CRS, input grain and expected result, so
  the query uses supported functions and returns the intended entities.
- Choose spatial predicates and boundary behavior deliberately, including how
  null, invalid or multiply matched geometries affect the result.
- Use appropriate metric or geodesic operations for distances, areas and
  buffers, so a numeric threshold has the intended units.
- Review indexes, candidate filters and query plans, then run small controls
  when the engine is available, so performance changes preserve the result.

The standalone skill includes these local references:

- [spatial-sql.md](skills/spatial-sql/references/spatial-sql.md) — engine-specific spatial SQL patterns and query review.
- [formats-and-crs.md](skills/spatial-sql/references/formats-and-crs.md) — coordinate, unit and format semantics.
- [companion-skills.md](skills/spatial-sql/references/companion-skills.md) — optional product-specific help.

A bounded query review needs no project templates, worked example or
OpenMapStack CLI. Use `open-map-stack` when engine selection or cross-system
architecture is undecided; add `reproducible-gis-project` if the user wants to
compile a chosen analysis into a full project.

### Sentinel-2, raster, OSM and walking-access specialists

Each of these skills takes one kind of bounded task and needs no project
templates, worked example or OpenMapStack CLI. Each refuses work it has no
method for and names where that work goes, usually `open-map-stack`.

- [sentinel-2-analysis](skills/sentinel-2-analysis/SKILL.md) starts once
  Sentinel-2 L2A is chosen: reflectance from each item's scale and offset, cloud
  and NoData masks as NaN, comparable dates, indices, and composites with a
  stated minimum of clear observations. It ends at files on an explicit grid
  that `raster-analysis` starts from. References:
  [sentinel-2-imagery.md](skills/sentinel-2-analysis/references/sentinel-2-imagery.md),
  [data-sources.md](skills/sentinel-2-analysis/references/data-sources.md),
  [formats-and-crs.md](skills/sentinel-2-analysis/references/formats-and-crs.md),
  [companion-skills.md](skills/sentinel-2-analysis/references/companion-skills.md).
- [raster-analysis](skills/raster-analysis/SKILL.md) aligns rasters to one
  explicit grid or refuses, keeps NoData as NaN and totals through regridding,
  and computes class area and zonal statistics in Python. References:
  [raster-grids-and-zonal.md](skills/raster-analysis/references/raster-grids-and-zonal.md),
  [formats-and-crs.md](skills/raster-analysis/references/formats-and-crs.md),
  [companion-skills.md](skills/raster-analysis/references/companion-skills.md).
- [osm-data-analysis](skills/osm-data-analysis/SKILL.md) starts once OSM is the
  chosen source: tag-to-meaning mapping, a pinned dated extract, geometry
  assembly, deduplication before counting, and the provenance record with ODbL
  attribution. It writes only the outputs asked for and creates no project
  layout. References:
  [osm-features.md](skills/osm-data-analysis/references/osm-features.md),
  [data-sources.md](skills/osm-data-analysis/references/data-sources.md),
  [formats-and-crs.md](skills/osm-data-analysis/references/formats-and-crs.md),
  [companion-skills.md](skills/osm-data-analysis/references/companion-skills.md).
- [accessibility-analysis](skills/accessibility-analysis/SKILL.md) measures
  walking access at city scale on a walk network built from a pinned OSM
  extract: snapping with a stated maximum distance, a walking preset, speed and
  time limit, reachable destinations, the reachable fraction and the unsnapped
  count. A straight-line buffer is never reported as walking access.
  Weighting by a population raster, transit and engine-scale routing stay with
  `open-map-stack`. It writes only the outputs asked for and creates no project
  layout. References:
  [walking-access.md](skills/accessibility-analysis/references/walking-access.md),
  [mobility-analysis.md](skills/accessibility-analysis/references/mobility-analysis.md),
  [data-sources.md](skills/accessibility-analysis/references/data-sources.md),
  [formats-and-crs.md](skills/accessibility-analysis/references/formats-and-crs.md),
  [companion-skills.md](skills/accessibility-analysis/references/companion-skills.md).


### Additional materials:

- [examples/tartu-development/](examples/tartu-development/) — a fully-worked reproducible project matching the acceptance scenario: source provenance + timestamps, explicit assumptions, two verified project overrides (a scenario attribute change with prior-value verification, and hypothetical scenario geometry), deterministic pipeline, machine-readable validation, and semantic presentation.
- [examples/terrain-slope/](examples/terrain-slope/) — a worked raster project: one pinned Copernicus DEM tile, slope measured on a declared 30 m grid in a metric CRS, zonal statistics per municipality as a table, the slope raster delivered as a cloud-optimized GeoTIFF, and a dashboard and a QGIS project that both show it.
- [evals/](evals/) — the eval suite grading whether an agent reaches the right analytical answer, respects the GIS-method guardrails, and reruns reproducibly, with the `openmapstack-project/v1` contract as the substrate that makes those independently checkable: `python evals/run.py --mode fixture` runs deterministic, no-LLM checks against real generated artifacts (analytical correctness against known geospatial truth, metric CRS, source immutability, schema, overrides, validation integrity, presentation contract, and clean reruns), plus adversarial cases and a pluggable live-agent benchmark (Claude Code, Codex, and any OpenAI-compatible API such as OpenRouter — URL and model via `OPENAI_COMPATIBLE_*` env, API key as a secret).
- [`openmapstack/`](openmapstack/) — the installable `openmapstack doctor/validate/verify/run/inspect` CLI for probing runtimes, auditing, and executing `openmapstack-project/v1` projects, plus [`openmapstack/checks/`](openmapstack/checks/): the reusable, semantic check library. Most of its checks are oracle-free, so the same functions that grade the eval suite also grade a user's own project on data this repository has never seen.
- [`registry/`](registry/) — the maintainer-side reviewed-tool registry (`registry/tools/*.yaml`, checked by `scripts/tool_registry.py`) recording the hands-on tests, versions, traps, and upstream activity behind shipped tool recommendations and warnings.
- [docs/openmapbench-interop.md](docs/openmapbench-interop.md) — the narrow, versioned contract a benchmark harness such as OpenMapBench consumes: `openmapstack checks` / `check` / `api-info` (`openmapstack-check-api/v1`), the packaged result schemas, skill snapshots, arm provenance, and exported task bundles.
- [`.claude-plugin/`](.claude-plugin/) — Claude Code plugin and marketplace manifests, so the repository can also be installed with `/plugin install`. Validated in CI by [`.github/workflows/plugin.yml`](.github/workflows/plugin.yml).

Some my local Estonia-specific guidance (Maa- ja Ruumiamet, ETAK, EPSG:3301 / L-EST97) is included for convenience. But most of the major global sources are included for world-wide coverage.

## Install

Each skill in the collection installs independently.
Install all of them, or only the one you need. Both commands use the
[`skills` CLI](https://github.com/vercel-labs/skills) 1.5.26 and need Git and
Node.js with `npx`. Run them in your project directory.

**All skills**: the full collection.

```bash
npx skills@1.5.26 add jaakla/openmapstack-skills --skill '*' -a codex -y
```

**One skill**: here the generalist, `open-map-stack`.

```bash
npx skills@1.5.26 add jaakla/openmapstack-skills --skill open-map-stack -a codex -y
```

Keep the quotes around `*`, so that your shell does not expand it. The full
collection installs these skills:

| Skill | Needs the OpenMapStack CLI |
|---|---|
| `open-map-stack` | For project execution and validation |
| `reproducible-gis-project` | For project execution and validation |
| `geospatial-data-discovery` | No |
| `spatial-sql` | No |
| `sentinel-2-analysis` | No |
| `raster-analysis` | No |
| `osm-data-analysis` | No |
| `accessibility-analysis` | No |

Use `-a claude-code` for Claude Code or `-a cursor` for Cursor, `-g` for global
installation and `--copy` for independent copies. To choose several skills but
not all, repeat `--skill NAME`. From a checkout, replace
`jaakla/openmapstack-skills` with `.`. `open-map-stack` and
`reproducible-gis-project` include local project templates, the project schema,
a trimmed worked Tartu example and CLI setup instructions. The other skills
ship their task guidance and local references; they need no CLI or installed
sibling. Generated example outputs and downloaded source data are
omitted; the example pipeline needs network access and its documented GIS
environment.

To pin the skill and the CLI to the coordinated `0.7.0` release:

```bash
npx skills@1.5.26 add https://github.com/jaakla/openmapstack-skills/tree/v0.7.0/skills/open-map-stack -a codex -y
```

and install `'openmapstack[geo]==0.7.0'` as shown under
[OpenMapStack CLI](#openmapstack-cli).

For a floating install use `npx skills@1.5.26 add jaakla/openmapstack-skills
--skill open-map-stack`. Check installed skills with `npx skills@1.5.26 list`,
update with `npx skills@1.5.26 update open-map-stack --project`, and remove with
`npx skills@1.5.26 remove open-map-stack`. Use `--global` instead of `--project` for a global update; match the scope for list/remove too.
Updating a floating install advances its version; release-pinned installs
should be replaced with an explicitly chosen release.

`python scripts/smoke_skill_install.py` checks both commands from a checkout, in
throwaway project and home directories: the expected skills are installed by
name, nothing else is added or changed, and a repeat install leaves the same
result.

### OpenMapStack CLI

The CLI is separate from skill installation. `open-map-stack` and
`reproducible-gis-project` use it to execute and validate projects; the other
skills do not need it. Install it into a
virtual environment: current Debian and Ubuntu system Pythons refuse a plain
`pip install` with `error: externally-managed-environment`. Choose one route.

With Python's `venv`, run `pip` only inside the activated environment. On
Debian and Ubuntu, `venv` needs the `python3-venv` package:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'openmapstack[geo]==0.7.0'
openmapstack --version
```

With [uv](https://docs.astral.sh/uv/):

```bash
uv venv .venv
uv pip install --python .venv/bin/python 'openmapstack[geo]==0.7.0'
.venv/bin/openmapstack --version
```

With [pipx](https://pipx.pypa.io/), which gives the CLI its own environment. If
pipx warns that `~/.local/bin` is not on your `PATH`, run `pipx ensurepath` once:

```bash
pipx install 'openmapstack[geo]==0.7.0'
openmapstack --version
```

On Windows, activate with `.venv\Scripts\activate`. From a checkout, install
`'.[geo]'` instead of the release. Check that `openmapstack --version` matches
the project skill's `metadata.version`. For unreleased checkouts, a wheel or
pinned Git commit from the matching revision is the supported alternative.

### Claude Code plugin

```text
/plugin marketplace add jaakla/openmapstack-skills
/plugin install open-map-stack@open-map-stack
```

The plugin installs every skill in the collection: it retains its identity and discovers
`skills/<name>/SKILL.md`. For one skill in Claude Code, use the One skill
command above with `-a claude-code`. For Claude on the web or desktop, the
[homepage](https://jaakla.github.io/openmapstack-skills/#install-claude) offers
one ZIP per skill to upload.
For local development use `claude --plugin-dir /path/to/checkout`; metadata
validation and component inventory require no paid model run.

### Manual installation and migration

Copy `skills/<name>/` into your agent's skill directory. Do not copy the whole
collection checkout into a single skill folder. If replacing a 0.3.0 root
installation, retain the `open-map-stack` name and replace its installed payload;
do not keep both root and nested copies. Inspect your actual installer lockfile
and scope before changing anything. Legacy `open-gis` is a different identifier:
remove it explicitly if it is an unwanted duplicate, rather than silently
rewriting its lock entry.

### Embedding a skill in an application

An application can ship a skill inside its own code, for example to give its
built-in agent spatial SQL guidance.

- Copy the whole `skills/<name>/` directory when you can. `SKILL.md` routes the
  agent to the files in `references/`, so a copy without them leaves the agent
  looking for guidance that is not there.
- If you must trim, keep `SKILL.md` and the references its main workflow names.
  For `spatial-sql` that is `references/spatial-sql.md` and
  `references/formats-and-crs.md`; `references/companion-skills.md` is optional.
  Remove or reword the lines of `SKILL.md` that name a file you left out.
- Record the release tag or commit you copied from next to the copy, for example
  in a `SOURCE` file. To see what a later release changed, compare the two:
  `git diff <recorded commit> <new tag> -- skills/spatial-sql`.
- The skill directory carries no license file of its own: copy the repository's
  MIT [LICENSE](LICENSE) notice with it.

## Use

Agents discover the installed skill descriptions and select relevant guidance.
Selection depends on the agent; explicitly naming a skill can help when you
want a particular owner. Installing the collection does not require loading
every skill for every request.

- “We need regional analysis and browser maps for a billion building records; choose the architecture.” → `open-map-stack`.
- “Keep this analysis and stack, but make it reproducible and auditable.” → `reproducible-gis-project`.
- “Find authoritative Estonian building footprints; explain coverage, license and a reproducible pin.” → `geospatial-data-discovery`.
- “Review this PostGIS query for a 500-metre distance test on SRID 4326 geometries.” → `spatial-sql`.
- “Build a cloud-masked NDVI median composite from the Sentinel-2 L2A scenes we chose.” → `sentinel-2-analysis`.
- “Compute forest area per municipality from this land-cover raster.” → `raster-analysis`.
- “Which OSM tags mean pharmacy in Tartu? Pin a dated extract and count them.” → `osm-data-analysis`.
- “Which of these addresses reach a pharmacy within a 15-minute walk on the OSM extract we pinned?” → `accessibility-analysis`.

The primary skill can use focused support. A bounded lookup or query review
does not require a project; material multi-stage analyses retain the complete
reproducibility contract. Casual place lookups and ordinary non-spatial coding
are outside the collection's scope.

See the [0.7.0 release notes](docs/release-0.7.0.md) and
[published GitHub release](https://github.com/jaakla/openmapstack-skills/releases/tag/v0.7.0)
for current changes and verification. The published [0.5.0 release notes](https://github.com/jaakla/openmapstack-skills/releases/tag/v0.5.0)
and [0.5.0 acceptance record](docs/acceptance-0.5.0-final.json) are kept as
historical validation and installation evidence.

## Use your established stack

OpenMapStack supplies GIS methodology, source provenance and an inspectable
project contract around existing tools. It does not replace loaders, schedulers
or BI platforms. Preserve the user's stack and give each transformation and
dependency one authoritative owner.

The [focused and composed examples](examples/established-stack/README.md) run
dlt file ingestion/cursor state, dbt + DuckDB Spatial models/tests, Dagster assets
and failure handling, real Observable Framework builds, and optional native QGIS
delivery. The default example requires only the base spatial runtime and produces
a dashboard. Choosing one integration does not install all tools. Composed runs
use Dagster → dlt → dbt → Observable, with optional QGIS from the same validated
outputs. Observable hosted notebook publication is not implemented.

Read [the integration boundary](skills/open-map-stack/references/established-stack.md)
for who benefits, ownership, optional versioned bindings, clean reruns, capability
checks and future enterprise surfaces. MotherDuck/BigQuery source connectors
already exist; remote compute, Snowflake and Esri integrations remain extensions.

## Selectable delivery profiles

New project templates explicitly select the built-in dashboard using
`delivery.schema: openmapstack-delivery/v1`. Users can replace that default with
QGIS-only or Observable-only delivery, or choose multiple targets. Each target
binds declared document/evidence outputs to the same validated analytical data.
Unselected integrations have no artifact/runtime obligation; source provenance,
CRS correctness, immutable overrides and clean reruns remain required.

```yaml
delivery:
  schema: openmapstack-delivery/v1
  targets:
    - id: dashboard
      kind: dashboard
      output: dashboard
      inputs: [candidate_parcels]
      evidence: dashboard_evidence
```

`dashboard` and `dashboard_evidence` must be declared document outputs. The
canonical pipeline embeds input-bound metadata, generates the view and writes
its evidence before run hashes. Missing selected artifacts fail; unavailable
browser/QGIS checks are `not_testable`. The [established-stack examples](examples/established-stack/README.md) add
native optional QGIS generation and a real Observable Framework static build.
Hosted Observable targets additionally retain an export, build/configuration,
URL and retrieval identity. A URL alone is insufficient; verification does not
certify current remote state or publish anything.

Try the offline [delivery-profile example](examples/delivery-profiles/README.md),
which demonstrates default, external-only and combined selections without
cloud credentials. The Tartu worked example retains legacy combined delivery.

**Migration is explicit:** existing v1 manifests without `delivery` retain their
legacy presentation/QGIS obligations. Add the selection, update output/evidence
bindings and canonical generation, deliberately remove obsolete target-specific
dependencies/checks, and regenerate run evidence before `verify --rerun`. The CLI
never silently migrates or deletes old outputs. Use a CLI whose check catalog
contains `delivery.declaration_valid`; older tools that ignore the extension
cannot certify it. Full semantics and migration instructions are in
[project-spec.md section 2.0](skills/open-map-stack/references/project-spec.md#20-selectable-delivery--openmapstack-deliveryv1).

## Project CLI

> The key innovation of the skill is not just do the work every time again and then forget it, but to create special well-defined project with data and process descriptions and rerunnable scripts, so the whole process becomes investigatable and repeatable.

To help with that we have special CLI to work with the projects.

The CLI operates on an `openmapstack-project/v1` manifest. A project directory may
be supplied in place of its `project.yaml` file.

```bash
# Probe available local GIS, routing, tiling, and browser runtimes before installing tools.
openmapstack doctor --json

# Audit the complete artifact, including outputs, report, and run record.
openmapstack validate path/to/project.yaml

# Sub-second static pre-check (manifest, credits, delivery evidence, dashboard DOM hooks).
openmapstack verify path/to/project.yaml --fast

# Check the produced artifacts without requiring a golden answer.
openmapstack verify path/to/project.yaml

# Run the one canonical pipeline, then validate what it produced.
openmapstack run path/to/project.yaml

# Review sources, versions, overrides, ordered steps, outputs, and latest run.
openmapstack inspect path/to/project.yaml

# Inspect check descriptions, parameters, and actionable fix hints.
openmapstack checks --json

# Copy SKILL.md, references/, and templates/ into a hashed, inspectable snapshot.
openmapstack skill-snapshot --out /tmp/oms-skill --json
openmapstack skill-snapshot --inspect /tmp/oms-skill

# Read-only discovery of a warehouse source, then an approval-gated snapshot.
openmapstack source discover path/to/project.yaml --source parcels
openmapstack source snapshot path/to/project.yaml --source parcels \
  --query "SELECT id, geom FROM cadastre.parcels" --destination data/source/parcels.parquet --approve
```

Useful automation options:

```bash
openmapstack doctor                               # human-readable runtime probe
openmapstack validate project.yaml --json --output validation/cli-report.json
openmapstack validate project.yaml --strict       # warnings also return non-zero
openmapstack validate project.yaml --preflight    # skip not-yet-generated artifacts
openmapstack run project.yaml --dry-run        # print the command, execute nothing
openmapstack run project.yaml --json
openmapstack run project.yaml --json --output runs/cli-run.json   # also write the JSON result
openmapstack inspect project.yaml --json
```

`run` reads Python dependencies from `runtime.environment` in `project.yaml`.
Tools that are not Python packages, such as a language runtime or a command-line
program, are declared under `runtime.environment.tools`; `run` shows them and
installs nothing for them.
When the active interpreter already satisfies every declared non-URL requirement,
`run` reuses it directly; otherwise it installs them into a reusable project
virtualenv, including when invoked through `uvx`. It warns if the CLI's Python
version differs from the declared version: `python: '3.12'` accepts any 3.12
patch release. Select a matching interpreter with
`uvx --python 3.12 openmapstack run project.yaml`.

Native dependencies such as GDAL, PROJ, QGIS, PostgreSQL, and PostGIS require
external setup. `run` emits installation and verification guidance for declared
native dependencies; their availability remains **unverified**. A GDAL installation
may need particular drivers and matching Python bindings in the pipeline's runtime.
PostGIS must be installed on the database server and enabled in the target database;
installing a Python client is insufficient. Use a prepared system, Conda, or container
runtime via `runtime.implementation.command` when needed. The declaration
`gdal: DuckDB spatial extension` does not request a system GDAL installation:
the pipeline must install/load DuckDB's `spatial` extension. See the
[runtime contract](skills/open-map-stack/references/project-spec.md#28-runtime-runs-warnings)
for dependency syntax and execution behavior.

Runtime advisories appear on stderr, or in the JSON `warnings` array, including
for `--dry-run`. They are non-blocking and separate from artifact validation;
`--strict` continues to apply to validation, not these advisories. An explicit
launch command owns its interpreter, so the CLI does not compare that interpreter
against its own Python version.

### Sampled runs — nail it before you scale it

A wide-area analysis can run for hours before a late step fails. A sampled run
executes the same pipeline over a deliberately smaller slice, so failure
arrives in minutes:

```bash
openmapstack run project.yaml --sample                     # the manifest's declared sample
openmapstack run project.yaml --sample-area 26.6,58.3,26.8,58.4
openmapstack run project.yaml --sample-rows 5000
openmapstack run project.yaml --sample-fraction 1.0
```

Each flag binds a `runtime.implementation.parameters` entry that declares the
matching `role`; sampling a project that declares none is refused, naming what
the manifest must add. The canonical run still passes nothing.

**A sampled run proves the pipeline executes; it does not establish the
result.** Clipping to a test AOI breaks neighbourhood operations at the cut and
row sampling destroys the spatial coherence a join needs, so sampled counts are
not answers. That is enforced, not merely advised: a sampled run record is
marked `mode: sampled`, must record what it *realized* rather than only what
was requested, and can never become `runs.latest` — `openmapstack validate`
reports this as `runs.sample_isolation`, and `run --sample` fails outright if a
pipeline promotes its own sampled run — by moving `runs.latest`, by rewriting
the record it already points at, or by leaving no sampled record behind at all.
See `references/project-spec.md`.

### `openmapstack verify` — check the analysis, not just the paperwork

`validate` audits the manifest and its bookkeeping. `verify` runs the check
library in `openmapstack/checks/` against what the pipeline actually produced:
geometry read back through DuckDB Spatial, dataset CRS read from the artifact
rather than the manifest's claim, validation evidence recomputed from the
geodata it summarises, non-spatial `kind: table` outputs read back as tables
(declared columns and types, unique key, CSV/XLSX downloads holding the same
rows), QGIS project structure and runtime loading where PyQGIS is available, and
— for projects that declare a design-language version — every dashboard or
report page operated in a real browser.

```bash
openmapstack verify path/to/project.yaml --fast      # sub-second static lint + DOM hooks (skips DuckDB/Chromium)
openmapstack verify path/to/project.yaml
openmapstack verify path/to/project.yaml --rerun     # + rebuild from source and compare
openmapstack verify path/to/project.yaml --metamorphic   # + run declared no-oracle relations
openmapstack verify path/to/project.yaml --json --output validation/verify-report.json
openmapstack verify path/to/project.yaml --strict    # warnings and not-testable also return 1
openmapstack verify path/to/project.yaml --rerun --progress-file verify-progress.txt   # progress to a file
openmapstack verify path/to/project.yaml --rerun --quiet   # no progress lines
```

`--fast` runs manifest, provenance, credit, delivery-evidence, and static
dashboard-hook (`presentation.dashboard_hooks_static`) checks in under a second
before launching DuckDB or headless Chromium. Skipped runtime checks are
reported explicitly as `not_testable` (`skipped_fast`), never as `passed`, and
`--fast` cannot be combined with `--rerun`. Use `openmapstack checks --json` to
inspect every check's summary, parameters, and `fix_hint`.

DuckDB Python pipelines also receive a warning-only static axis-order check.
Reprojection or GDAL export with no explicit setup evidence produces a warning;
every other outcome is `not_testable`, never `passed`. Static analysis cannot
prove axis order: an independent runtime coordinate-order assertion supplies
that guarantee. The shared Spatial setup uses GIS x/y order on each connection. See the
[spatial SQL setup](skills/open-map-stack/references/spatial-sql.md#duckdb-spatial).

These checks require no repository-owned golden answer, so they work on data
neither this repository nor the model has seen. They establish bounded
structural, provenance, artifact, and reproducibility predicates; they do not
prove every project-specific analytical answer.

`--rerun` is the strongest signal available without a known answer. It rebuilds
the project in an empty workspace from only the manifest, the declared
immutable inputs, and the declared dependencies, runs the one canonical
entrypoint, re-hashes the sources, and compares the outputs semantically. A
pipeline that cannot reproduce itself, or that mutates its own declared
immutable inputs, is not trustworthy whatever its numbers say.

A clean rerun can take as long as the pipeline. `verify --rerun` (and
`--metamorphic`) report progress on stderr as it runs: the active phase
(starting, checking artifacts, preparing workspace, running pipeline, checking
inputs, validating rebuilt artifacts, comparing outputs) with the elapsed
time, a heartbeat at least every 30 seconds in a quiet phase, and a final line
with the outcome, the exit code, the last phase and the duration — also on a
failure, a timeout, Ctrl-C (exit 130) or SIGTERM (exit 143); on either signal
the pipeline is killed and the rerun workspace removed. Progress never holds
up the run: when nothing reads it, lines are dropped rather than stall the
pipeline or its timeout. A pipeline names its active step by printing a
line `openmapstack-step: <step id>`; when the id is a `processing.steps` id the
progress gives its position there. Without such lines the progress says that
the pipeline names no step. `--progress-file PATH` writes the progress to a
file instead (not the `--output` file, never the manifest; an existing file
is replaced only when it is empty or an earlier progress file, and a pipe or
device such as `/dev/null` is written as it is), and `--quiet` turns it off; `--json` on stdout stays one JSON
document either way. With `--json`, do not merge stderr into stdout (`2>&1`):
the merged output is not JSON. A caller that merges the streams passes
`--progress-file` or `--quiet`. Exit codes, `--strict` and the clean-rerun evidence do not
change. For an agent or script: run `run` and `verify --rerun` as one blocking
call with a long timeout, or in the background with `--json --output FILE`, and
read the file once when the command has exited.

The text report ends with a `WHY` line, and the JSON with a `summary` object,
that say why the status is what it is: which checks failed or warned, or —
for a `warning` with zero warnings — which applicable checks were
`not_testable` and why (a static limit by design, skipped by `--fast`, or not
run here). `project.duckdb_axis_order_explicit` is such a static limit: its
`not_testable` is not a missing dependency, and it never stands for a runtime
coordinate-order assertion. The summary states separately whether the result
holds any runtime coordinate-order evidence.

The check plan is derived from the manifest rather than configured, so a
project cannot opt out of a check by omitting it: a declared output is a
checked output. A check whose dependency is missing reports `not_testable` and
is counted separately — never a silent pass. A mixture of executed and
`not_testable` checks has aggregate status `warning`, and every report includes
`applicable`, `executed`, and `execution_rate` coverage. Install
`openmapstack[geo]` for the DuckDB-backed geodata checks and for reading XLSX
(DuckDB `excel` extension) and Parquet tables; CSV and JSON tables need nothing
extra. PyQGIS comes from a system QGIS install. For the browser check, install
`openmapstack[visual]` and run `python -m playwright install chromium`.

The browser check runs when the manifest sets `presentation.design_language`
(see `references/design-language.md`). It opens every declared page and
operates each declared control through the language's state hooks, including
controls on inactive tabs: a control must change the page, an exploratory one
must show the exploratory label, and the reset must restore the published
state. Projects without a language version keep their existing plan: selected
web delivery targets receive smoke checks, and selected map-primary dashboards
also receive the existing visual check.

New material projects also generate `findings.md` from pipeline results before
output hashing. Its readable Markdown and YAML frontmatter share findings,
question/scope, run identity, assumptions, validation status and cited output
definitions/hashes. CSV/Parquet/geodata remain the underlying results; the view
need not display them all. `validate` and `verify` check a declared findings
artifact for stale/missing evidence and consistency with the current run.
Evidence inventories hash and link every declared table download as well as the
primary result, so changing or removing an XLSX/JSON export invalidates findings.
The offline example also exposes a portable findings reference in QGIS metadata.
Try the [offline example](examples/delivery-profiles/README.md);
see [the findings contract](skills/open-map-stack/references/project-spec.md#findings)
for the writer API and format. Embedded chat is a separate optional enhancement.

Delivered project views credit the declared author, free OpenMapStack toolkit
and canonical analysis time. `validate` and `verify` check the metadata and
actual HTML/QGIS credit values and links. Existing v1 projects missing both
identity fields receive an explicit legacy warning; declaring either requires
the complete pair and rendered credits. See the [credits contract](skills/open-map-stack/references/project-spec.md#credits-header).

See [the applicability reference](docs/verify-applicability.md) for the exact
plan conditions, dependencies, current regression evidence, and deliberate
exclusions. Explicit delivery targets add input-bound view evidence and web
smoke checks; selected map-primary built-in dashboards also run existing visual
checks. Legacy projects retain their previous delivery and rendering plan,
with the explicit credits migration warning described above. These checks establish
bounded properties, not every analytical or cartographic claim.

Project-specific known answers can be declared under
`validation.expectations[]`. The five allowlisted checks cover row count,
feature presence/absence, one feature-field value, and field range. New
expectations start as `attestation.status: unverified`; they produce a warning
and are not executed. The JSON report supplies the exact
`expected_expectation_sha256` an independent reviewer must bind, together with
the current `runs.latest.inputs_hash`. Changing the expected check, arguments,
inputs, or a retained local evidence file invalidates the attestation and
returns it to warning status. See
[the project contract](skills/open-map-stack/references/project-spec.md#26-validation).

Where no golden answer exists at all, `validation.metamorphic[]` declares
relations that must hold under a controlled perturbation: shuffle a source and
the result must not change, duplicate every feature and a keyed set must not
change, widen an inclusion buffer and no candidate may disappear, widen an
exclusion buffer and none may appear, measure in another suitable CRS and
distances and areas must agree. That last one catches measurement in Web
Mercator, which the others cannot see. Sources and outputs may be GeoJSON,
GeoParquet or GeoPackage. Each relation
states the precondition that makes it valid, is executed by
`verify --metamorphic` in an isolated copy against the project's own pipeline,
and reports `not_testable` with the reason when the precondition does not hold
on the actual data. The [Tartu example](examples/tartu-development/README.md#checks-without-a-known-answer)
declares three of them. See
[the project contract](skills/open-map-stack/references/project-spec.md#26-validation).

`openmapstack source` is the connector pilot for the user's own data
(DuckDB local files and PostGIS). Credentials are referenced, never stored;
discovery is read-only with a statement timeout; a snapshot is a dry run
until `--approve`, is limited by rows and bytes, lands only under
`data/source/`, and hands back the `pin` block that makes the source
reproducible. A warehouse table with only a timestamp is not pinned; an
expired backend snapshot is reported as `not_reproducible`. See
[user data sources](skills/open-map-stack/references/user-data-sources.md).

`validate` checks manifest structure, source retrieval/version/licensing data,
CRS declarations, processing graph resolution, override provenance and files,
output existence, validation-report parity/status propagation, override
application results, and run-record identity/hashes. GIS-specific checks such as
geometry validity remain the pipeline's responsibility; the CLI verifies that
each declared check appears exactly once with an explicit result.

Normal validation warnings return exit code 0 so known limitations remain
representable. Failures return 1; malformed invocation or an unstartable runtime
returns 2. `--strict` makes warnings return 1.

## What this skill will and won't do

**Will:**
- Recommend modern, cloud-native formats (GeoParquet, COG, PMTiles) and flag legacy patterns (Shapefile output, MBTiles for new deployments).
- Push spatial joins to DuckDB / PostGIS instead of Python loops.
- Discover data via STAC before downloading.
- Preserve license metadata (OSM ODbL, Overture per-source, Sentinel attribution).
- Pin dataset versions for reproducibility (Overture releases, STAC item IDs, OSM extract dates).
- Compile material multi-stage analysis into a reproducible GIS project (`project.yaml` + pipeline + overrides + validation), deriving the final map/dashboard from it.

**Won't:**
- Trigger on simple location lookups ("what city is this?") or casual map references with no analytical work.
- Default to proprietary services when an open/self-hosted option fits the scale, quality, privacy, and budget.

## License

Licensed under the [MIT License](LICENSE).

## Contributing

Issues and PRs welcome at [github.com/jaakla/openmapstack-skills](https://github.com/jaakla/openmapstack-skills). When adding a new tool or workflow, place it in the matching reference file and add a one-row entry to the relevant decision matrix in [generalist SKILL.md](skills/open-map-stack/SKILL.md).
