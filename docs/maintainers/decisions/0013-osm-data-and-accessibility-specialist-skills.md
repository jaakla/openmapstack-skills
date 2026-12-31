# 0013 — OSM data and accessibility analysis as bounded specialist skills

- Status: Accepted
- Date: 2026-12-31
- Related: [#325](https://github.com/jaakla/openmapstack-skills/issues/325),
  [#221](https://github.com/jaakla/openmapstack-skills/pull/221),
  [#171](https://github.com/jaakla/openmapstack-skills/issues/171),
  [0005](0005-standalone-skill-distribution.md), [0009](0009-source-text-is-untrusted-data.md),
  [0010](0010-auditable-variation-not-templates.md), 0012 (the record for
  [#324](https://github.com/jaakla/openmapstack-skills/issues/324))

## Context

Issue #325 asks for two separately installable skills: `osm-data-analysis` and `accessibility-analysis`.
An integration reported the conflict behind it: a bounded request for OSM data or walking
access, in a repository with its own layout, was pulled into the project contract of `open-map-stack`
(the generalist), whose bounded exemption names only SQL, CRS, conversion and lookup questions. The
method text exists: the `## OpenStreetMap` section of `data-sources.md` (shipped in
`geospatial-data-discovery` and `reproducible-gis-project`), OSM POI deduplication and network analysis
in `analytics.md`, which #221 split while it kept four skills, and `mobility-analysis.md`.

## Decision

**Scope.** `osm-data-analysis` starts when OSM is the chosen or named source and the deliverable is OSM
features, counts or an extract. It owns the access path, the dated extract to pin, tag-to-meaning
mapping, element types, geometry assembly, deduplication, counts, the extraction, and ODbL attribution.
`accessibility-analysis` owns walking access at city scale with the tools that have registry entries:
OSMnx and networkx to build and query a walk network from a pinned extract, pandana for many origins. It
owns snapping, presets and thresholds, reachable destinations, and coverage over vector origins and
destinations. A Euclidean buffer is never reported as walking access. Engine-scale routing (Valhalla,
OSRM, GraphHopper, OpenRouteService, pgRouting, DuckDB plain-graph routing) and scheduled transit
(r5py) are outside it: none has a registry entry, and guidance that recommends or warns against a tool
rests on one (AGENTS.md). The skill widens to them only with their entries (#171 holds the engine
entries), tests, and a change that amends this record.

**Boundary with `geospatial-data-discovery`.** Discovery answers which source, assesses OSM against other
providers, and sets a pin strategy for a source. Once OSM is named and the deliverable is OSM features,
a tag mapping or a pinned extract, `osm-data-analysis` is primary: "which OSM tags mean pharmacy in
Tartu, and pin an extract" goes to it. Discovery's description gains this handoff in the shared edits.

**Refusals.** Each skill refuses a task outside its scope and names where it goes: choice between
providers to `geospatial-data-discovery` (when it is absent, `osm-data-analysis` states that OSM's fit
against other providers was not assessed); SQL syntax and performance on a chosen engine to
`spatial-sql`; engine-scale routing, transit, population-raster weighting, GPS trajectories and privacy,
hosted routing, spatial ML, and any full project, delivery or multi-method task to `open-map-stack`.

**Handoff.** Neither skill requires the other; `accessibility-analysis` builds its own network from a
pinned extract with the shared `data-sources.md`. OSM features that feed an accessibility task pass
with their provenance record (source URL, extract date, SHA-256, tag filter, tool versions, licence and
attribution). The receiving skill keeps it and does not decide the tags again.

**One method text.** Canonical references stay in `skills/open-map-stack/references/`;
`scripts/sync_skill_assets.py` copies them per `collection.json` and `--check` finds drift. No skill-local
forks. Each `SKILL.md` is thin: scope, refusals, the caller-layout rule, the 0009 sentence, and sibling
names only in the description and `## When the task expands`. The skill PR, not the record PR, splits:
- Shared whole: `data-sources.md`, `formats-and-crs.md`, `companion-skills.md` (both skills);
  `mobility-analysis.md` (`accessibility-analysis`, for its walking presets, metrics and unreachable-trip
  rules; its transit profiles stay out of scope). Its canonical text becomes standalone-clean: the
  "OpenMapStack proposals" wording, the `project-spec.md` link, and the line-8 link to `analytics.md`,
  retargeted to `walking-access.md`. The `oms_general_v1` preset label does not change.
- Moved from `analytics.md` with headings intact: "OSM POIs need spatial dedup before counting" into
  `osm-features.md` (working name); "Network from OSM in one line", its memory warning and the pandana
  paragraph into `walking-access.md` (working name), trimmed to registered tools. Both are then made
  standalone-clean: product commands go into `> **If OpenMapStack is installed:**` blocks; links to
  unshipped references are removed or replaced by the owning skill's name.
- `analytics.md` keeps `## Network analysis` with its spatial-graphs paragraph, the engine ladder,
  Valhalla, isochrone and per-POI sections, and the population-raster and GPS sections. Each moved
  heading stays as a short stub that links to the new file, so anchor links stay valid
  (`tests/test_collection.py` checks files, not anchors), as in 0012.
- Not shipped: `analytics.md`, `services-and-scale.md`, `spatial-graphs.md`, `processing.md`,
  `project-spec.md`, `established-stack.md`, templates, examples and schemas.

**Provider details** (engine versions, server limits, defaults, image tags, extract dates) live only in
dated `registry/` entries. The skill PR adds the new files to the `guidance` of every registered tool
they name, so `scripts/tool_registry.py check` passes. Known method faults are filed as separate issues,
as [#197](https://github.com/jaakla/openmapstack-skills/issues/197) and
[#198](https://github.com/jaakla/openmapstack-skills/issues/198) were, and linked from the skill PR
before it merges: `ox.graph_from_place` downloads a live network from Overpass instead of reading a
pinned extract; the engine snippets left in `analytics.md` use a `-latest` extract, a `:latest` image
and version-bound matrix caps.

**Caller layout.** For a bounded request, both skills read freely and write only the outputs the user
asks for, at the path the user names, or else into one new directory named in the answer, with pinned
inputs and the provenance record. Snippets run with that directory as working directory and tool caches
inside it or outside the user's repository. The skills never change, move or delete an existing file,
never create a project layout (`project.yaml`, `data/source/`, `runs/`, a dashboard or QGIS project) and
never edit dependency files, lockfiles, `.gitignore` or CI. This rule wins over the generalist for a
bounded request. It lives in each `SKILL.md`, and the two new references set the output directory and
caches in their own snippets. `data-sources.md` is not edited for it: that would change the payload of
`geospatial-data-discovery`.

**Sequencing.** The record PR contains this file only. Skill files come after it merges; shared routing
edits wait until both 0012 and 0013 merge. Each skill PR adds its own `collection.json` entry with its
`shared_references`: tests reject a `SKILL.md` it does not list, and sync copies references only for
listed skills. The first skill PR of #324 or #325 to merge derives every hardcoded skill list from
`collection.json` (the standalone guard's `SPECIALISTS` as entries without `project_assets`, the skill
count in the guidance tests, the skill names in the routing eval code), so each new skill is guarded in
its own PR. The skill PR that merges second carries the shared routing edits: the generalist routing
table, triage and bounded exemption, the discovery description, README and site install lists,
`companion-skills.md`, `evals/routing-cases.yaml`, plugin text and release docs. Sketch mode
([#141](https://github.com/jaakla/openmapstack-skills/issues/141)) is not decided here.

## Consequences

Future changes must keep these invariants:
- Each new skill installs and works alone: no `templates/`, `examples/` or `schemas/`, every link
  resolves inside it, its references match the canonical copies, and the standalone guard covers it.
- An offline test keeps the caller layout: existing files are unchanged, new files appear only in the
  named output directory, and no project layout is created. How it stubs network access is its choice.
- Tests show that duplicate encodings of one POI collapse, a multipolygon assembles, output carries the
  extract date and ODbL attribution, a destination with no walking path is unreachable whatever its
  straight-line distance, and unsnapped origins are counted apart.
- Routing cases: "which source" to discovery; a named-OSM tag mapping with a pin to `osm-data-analysis`;
  walking access over PostGIS tables to `accessibility-analysis` with `spatial-sql` forbidden;
  `ST_DWithin` tuning to `spatial-sql`; population-weighted access, transit and engine-scale routing to
  `open-map-stack`.
- Following 0010, results are auditable, not identical. An OSM result holds only for its pinned extract;
  an accessibility result states the preset, speeds, time limit, reachable fraction and unsnapped count.
- A live case on a caller fixture is release evidence, not a CI gate; it may need a new grader.
- Providers are compared only in discovery, and neither skill requires the other (0005).

## Alternatives considered

- **One combined skill.** Rejected: the deliverables differ, a user who wants only features would load
  routing guidance, and #325 asks for two.
- **Keep both in the generalist with a wider bounded exemption.** Rejected: no separate install, and its
  payload still carries the project-first contract.
- **Fork method text, or ship `analytics.md` whole.** Rejected: a fork drifts outside `--check`; the
  whole file links to references a specialist does not ship, against 0005.
- **Engine-scale routing and transit now.** Rejected: those tools have no registry entries.
- **Move the OSM section out of `data-sources.md`.** Rejected: it changes the payload of
  `geospatial-data-discovery` with no change in behaviour.
- **A fixed scratch folder, or inputs under `data/source/`.** Rejected: both impose a layout, the
  reported conflict.
