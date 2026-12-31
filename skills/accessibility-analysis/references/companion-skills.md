# Optional product companions

When the work uses one of these products, give each transformation or
dependency one owner: do not define the same step in two tools. A product's
runtime is needed only for work that integrates with it.

Use focused product expertise when it helps the requested work. Check the
installed skills first; do not assume this table means a companion is installed.
The entries below were checked on **2026-09-14**. Recheck the source and actual
skill before a new installation; names, maintenance and capabilities can change.

| Capability and when useful | Verified source and exact skill / optional discovery query | Authority and responsibility |
|---|---|---|
| Configure MapLibre sources, tiles and sprites after choosing the delivery architecture | [maplibre/maplibre-agent-skills](https://github.com/maplibre/maplibre-agent-skills), [`maplibre-tile-sources`](https://github.com/maplibre/maplibre-agent-skills/blob/main/skills/maplibre-tile-sources/SKILL.md) | Community-maintained collection in the MapLibre organization. Rendering integration expertise; not authority for analytical source fitness, metric CRS or architecture. |
| Read a Portolan catalog and its cloud-native assets | [portolan-sdi/portolan-skills](https://github.com/portolan-sdi/portolan-skills), `reading-portolan` | Portolan project-maintained guidance. Catalog access and conventions; the guidance in this skill still governs completeness, semantic filters, provenance and pins. |
| BigQuery-specific setup or geography function behavior in an already chosen engine | Optional discovery query: `BigQuery GIS spatial SQL`; use [Google's geospatial documentation](https://docs.cloud.google.com/bigquery/docs/geospatial-data) directly when needed | No dedicated vendor skill was verified in this review. Google documentation is the product authority; a discovered community skill must not be described as official. |

## Sibling skills in this collection

The skills of this collection are not product companions. Each one is optional
and installed separately, and none is installed automatically: check which are
installed before you hand work to one. The bounded specialists are:

| Skill | Owns |
|---|---|
| `geospatial-data-discovery` | Which source exists or suits known requirements, its fitness, and how to pin it |
| `spatial-sql` | Spatial SQL on an engine that is already chosen: syntax, correctness and performance |
| `sentinel-2-analysis` | Sentinel-2 L2A collection and scenes, reflectance, masking, indices and composites once Sentinel-2 is chosen |
| `raster-analysis` | One explicit grid, NoData, resampling, regridded totals, class area and zonal statistics in Python |
| `osm-data-analysis` | OSM features, tag mapping, counts and a pinned extract once OSM is the chosen or named source |
| `accessibility-analysis` | Walking access at city scale on a walk network from a pinned OSM extract: snapping, reachable destinations, coverage and unsnapped origins |

Each skill's own instructions say which task it hands to which sibling. Unlike a
product companion, a sibling owns the GIS method of its task. Hand it that part
with its inputs and their provenance, and keep the parts it does not own.

## Composition rules

1. Prefer a relevant installed companion and read its stated scope. Ask it for
   the bounded product task, retaining the user's constraints and chosen stack.
2. If absent, use authoritative product documentation. A specific capability
   recommendation or optional skill discovery can help if the user wants it;
   absence of a discovery tool does not block ordinary work with local guidance
   and documentation. State any remaining uncertainty.
3. Acquire a third-party skill only within the user's existing authorization
   and the host agent's policy. Never bulk-install this table, automatically
   download dependencies, or require a sibling to finish a bounded task.
4. Evaluate advice against the analysis requirements. A renderer's convenient
   projection, sampled catalog, mutable URL or simplified geometry does not
   override metric correctness, completeness, immutable source pins or a
   reproducible processing path. Explain and resolve material conflicts. Product-specific
   API details can change; verify them against the product's current docs.

These are optional companions, not portable package dependencies. A companion
does not take over source meaning, GIS methodology, provenance, reproducibility
or the verification of the final result, nor an architecture decision that
couples several tools. A successful product demo is not evidence that the
underlying analysis is correct.
