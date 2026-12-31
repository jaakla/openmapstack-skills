# 0012 — Sentinel-2 and raster analysis as bounded specialist skills

- Status: Accepted
- Date: 2026-12-31
- Related: [#324](https://github.com/jaakla/openmapstack-skills/issues/324),
  [#221](https://github.com/jaakla/openmapstack-skills/pull/221),
  [0005](0005-standalone-skill-distribution.md), [0009](0009-source-text-is-untrusted-data.md),
  [0010](0010-auditable-variation-not-templates.md)

## Context

Issue #324 asks for `sentinel-2-analysis` and `raster-analysis` as separate installable skills.
Their method text is only in the generalist `open-map-stack`, in `processing.md` and
`remote-sensing-and-change.md`; #221 split `analytics.md` and kept four skills. 0005 sets the
bounded-specialist pattern: only the references its tasks need, no templates, schema or worked
project, shared references copied from one source with a drift check. Both files also hold text a
specialist cannot ship: project wiring, links to files it does not install, dated catalogue
observations, and untested Landsat, SAR and change-accuracy guidance. Some promised rules have no text.

## Decision

**Scope.** `sentinel-2-analysis` owns Sentinel-2 L2A work once the user has named Sentinel-2: the
collection and scenes, per-item scale and offset, SCL and band NoData masking, the clear-pixel share
per scene, comparable dates (same level and baseline or a harmonized collection, matched season,
co-registration, a mutual valid mask), normalized-difference indices, and composites and per-pixel
reductions with a stated minimum of clear observations. It resamples bands onto its own output grid.
`raster-analysis` owns alignment to an explicit grid, NoData handling, resampling, zonal statistics
in Python, and units (scale and offset, density versus count, cell area, equal-area class area).

**Refusals.** Each skill refuses the task, names the missing method and routes it:

- To `raster-analysis`: regridding or aggregating the Sentinel-2 product (counts, class area, zonal).
- To `sentinel-2-analysis`: Sentinel-2 L2A calibration and masking asked of `raster-analysis`.
- To `geospatial-data-discovery`: which imagery or source exists or suits, when none is chosen.
- To `spatial-sql`: zonal statistics written as SQL in a database such as PostGIS.
- To `open-map-stack`: other sensors (Landsat, SAR), change thresholds, post-classification
  comparison, trend significance, error-adjusted area, terrain, hydrology, interpolation,
  classification and ML, production-scale execution, and any project, delivery or multi-method task.

`sentinel-2-analysis` withholds or qualifies a changed-area claim from raw pixel counts or
incomparable dates. `open-map-stack` is named only in each description and in `## When the task
expands`, the only places the standalone guard allows it.

**Handoff.** `sentinel-2-analysis` ends at a raster on an explicit grid (CRS, transform,
resolution), with NaN NoData, unitless reflectance or index values, a per-pixel clear-observation
count, and the scene ids and acquisition dates. `raster-analysis` starts from that raster and does
not calibrate it again. With only the two installed, each finishes its part, names the next step
and does not claim the whole analysis. Sources go as in the refusals; the rest to `open-map-stack`.

**One source of method text.** Canonical text stays in `skills/open-map-stack/references/`.
[sync_skill_assets.py](../../../scripts/sync_skill_assets.py) copies it per `shared_references` in
[collection.json](../../../collection.json); `--check` reports drift. The first skill PR adds a test
that each skill without `project_assets` has exactly its `shared_references` in `references/`. Each
`SKILL.md` is thin: workflow, the 0009 untrusted-text sentence, refusals, `## When the task expands`.
The skill PR, not this record's PR, splits files. Text moves with headings intact; cross-file links
are rewritten so that each new file links only to files installed with every skill that ships it.

- New canonical `sentinel-2-imagery.md`: the Sentinel-2 reflectance, cloud masking, indices and
  time-series reduction sections; the comparability and phenology bullets of "Multi-date change
  detection", under a one-line intro; the checklist bullet on 20 m bands.
- New canonical `raster-grids-and-zonal.md`: "Resampling method selection", "Regridding counts",
  "Class area" from `processing.md`; "Zonal statistics" (its `exactextract` part) and the raster
  checklist, which drops its link to `processing.md` and, in its first bullet, its Sentinel-2 link.
- The generalist keeps the PostGIS zonal SQL and the sentences naming tools with no registry entry
  (`s2cloudless`, `rasterstats`, `xrspatial` and its terrain operations). `remote-sensing-and-change.md`
  keeps Landsat, SAR, the change-detection intro and other bullets, project wiring, and links to both
  new files. `processing.md` keeps gdalwarp, Dask, async COG, its STAC → xarray section (repointed to
  `sentinel-2-imagery.md`) and a "Regridding counts" stub linking on, so `#regridding-counts` holds.
- `analytics.md` is not split or edited by #324, and neither skill ships it. Its population-raster
  link reaches the method through the stub until the shared routing PR repoints it to
  `raster-grids-and-zonal.md` and updates the test that asserts it. Executed tests read the new files.

Both skills ship `formats-and-crs.md` and `companion-skills.md` whole; `sentinel-2-analysis` adds
`sentinel-2-imagery.md` and `data-sources.md`, `raster-analysis` adds `raster-grids-and-zonal.md`.

**Provider details.** Catalogue observations (asset keys, vendor properties such as an offset-applied
flag, clipping, collection ids, sampling dates) go to a dated note in `registry/reviews/`, evidence
for the `pystac-client` and `odc-stac` entries; catalogue roots stay in `registry/watch.yaml`. Facts
that do not vary by catalogue (L2A SCL classes, ESA's baseline encoding, STAC raster fields) stay.
Shipped text keeps each rule and says how to read the rest from a live item. That rewrite, in
`remote-sensing-and-change.md` and `data-sources.md` with the tests that pin those facts, has its
own issue and its own commit in the `sentinel-2-analysis` skill PR; it keeps the double-offset rule.
`raster-analysis` does not depend on it.
As AGENTS.md says, guidance that recommends or warns against a tool rests on a registry entry.

**Missing method text.** Rules the tests below need are new canonical text: zones reprojected to the
raster CRS and joined by key (two `exactextract` traps the zonal snippet ignores), a shifted grid
aligned or refused, a minimum of clear observations for the median composite (it applies none), and
the handoff outputs. Each has its own issue and its own commit, with its test, in the skill PR that
ships it. A skill that ships without one of these fixes does not make that claim and routes it on.

**Sequencing.** Shared edits wait until 0012 and 0013 merge. Each skill PR then makes only the shared
edits its tests force: its `collection.json` entry, its zip link in `site/index.html`, and one row per
new canonical file in the generalist's reference table. Whichever skill PR merges first widens the
standalone guard, the AGENTS.md standalone rule and the tests' skill count to every bounded
specialist in `collection.json`; the other rebases onto it. The second skill PR to merge is the
shared routing PR: generalist triage, README install list, `companion-skills.md`, routing cases,
release docs and the `analytics.md` link. `refuse-seasonal-forest-loss` stays primary `open-map-stack`
(its answer needs error-adjusted area); that PR adds `sentinel-2-analysis` as support only.

## Consequences

Invariants that future changes must preserve:

- Each skill installs alone, every link resolves inside it, and the standalone guard covers it.
- Executed offline tests read the canonical sections and show: a masked or NoData pixel becomes NaN,
  not 0; scale and offset apply per item; a shifted grid is aligned or refused, never combined
  silently; a regridded count keeps its total; class area uses cell or equal-area area; zones in
  another CRS are reprojected and joined by key; too few clear observations give no value. They need
  no OpenMapStack CLI or check; project eval cases do not count for them.
- These tests are opt-in. The raster examples workflow's path filter covers every canonical file a
  raster or imagery specialist ships; the zonal test runs where `exactextract` is installed (the
  raster stack review environment), whose path filter covers `raster-grids-and-zonal.md`.
- Routing cases make each skill primary for its own tasks, test refusals and the handoff, send a
  combined task to `open-map-stack`, hold one non-annexation probe per skill; fixtures are not live.
- A skill promises only what its tests make auditable ([0010](0010-auditable-variation-not-templates.md)).

A user who needs only a masked composite or zonal means installs a small skill without the project
contract. In exchange, each release builds, scans and versions two more bundles, routing cases grow,
and a change to a shared canonical file reaches more installs.

Known duplicates, which sync cannot check: `data-sources.md` and the STAC → xarray section of
`processing.md` restate the Sentinel-2 mask rule; the latter also carries catalogue band keys.

## Alternatives considered

- **One combined imagery and raster skill.** Rejected: raster tasks occur without imagery, and one
  skill would ship Sentinel-2 text to every raster user with no tested calibration/zonal boundary.
- **Keep everything in the generalist, as #221 did.** Rejected: a user who needs only a masked
  composite or zonal means must install project templates, schema and CLI setup.
- **Fork the text into each specialist, or ship whole files.** Rejected: a fork breaks 0005's one
  maintained source, and whole files bring guard failures, broken links and untested Landsat, SAR
  and change-accuracy guidance that the specialist would appear to promise.
