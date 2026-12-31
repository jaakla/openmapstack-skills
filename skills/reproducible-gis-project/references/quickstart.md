# Reproducible Project Quickstart

Use this sheet as the default working checklist for standard OpenMapStack projects. Consult `references/project-spec.md` only for sections you actually need (e.g., overrides, QGIS, Observable, established stacks, metamorphic checks).

## 1. Probe the runtime first (<3 s)

Run `openmapstack doctor --json` before choosing heavy tools or installing packages:

- **OSM POI / bounding-box graph reads:** prefer **DuckDB Spatial `ST_ReadOSM()`** directly on a pinned local `.osm.pbf` (~0.6 s for POI scan, ~3 s / ~400 MB RAM for a city walkable graph, no extra binary).
- **OSM PBF → PBF clipping (for Valhalla):** use `osmium extract --strategy smart` when `osmium_tool` is available and host RAM ≥ 6 GB (~5 s, ~3.8 GB peak RAM on a country PBF); otherwise keep the `pyosmium` fallback (~300 MB RAM). Avoid multi-`IdTracker` bitsets in constrained containers (~4–5 GB RAM). Always cache extracts by `(source_sha256, bounds)` outside settings-dependent caches.
- **Pedestrian routing / isochrones:** use `valhalla` when `doctor` confirms `valhalla` is `available` and turn restrictions / detailed mode profiles matter; for bounded city-scale walking catchments when Valhalla is unavailable or unnecessary, **DuckDB `ST_ReadOSM()` + plain-graph Dijkstra + concave hull** is an explicit, fast (~1–3 s) documented alternative (state speed and optimistic-bound assumptions). When polygonizing reached streets in DuckDB Spatial, buffer individual segments *before* `ST_Union_Agg` (or use `ST_ConcaveHull` on reached points) — never call `ST_Buffer` on a single large dissolved `MultiLineString`, which can stall GEOS for minutes.
- **Overture Maps GeoParquet:** discover and verify the selected release's STAC index/catalog layout from the Overture STAC catalog or docs (or use the `overturemaps` CLI) to prune to overlapping shards before calling `read_parquet(matched_files)` — wildcard `read_parquet('.../*')` scans all global shard footers (~260 MB for a city bbox). Materialize and checksum the extracted subset under `data/source/` because public Overture releases expire.

## 2. Minimal canonical project layout

Copy and adapt `templates/project.yaml`, `templates/pipeline.py`, and `templates/dashboard.html`:

- `project.yaml` (`schema: openmapstack-project/v1`):
  - `project`: `id`, `title`, `status`, `aoi` (WGS84 bbox), `author: {name, email}`, `generated_with: {tool: OpenMapStack, url}`.
  - `sources.<key>`: `provider`, `dataset`, `access: {method, retrieved_at}`, `version.identifier` (never `"latest"`), `license`, `rationale`, and `pin: {class: local_snapshot, path: data/source/..., sha256}` for local snapshots.
  - `interpretation.assumptions[]`: each with `id`, `statement`, `rationale`.
  - `processing.steps[]`: ordered steps whose inputs resolve to `sources.*` or prior step outputs.
  - `outputs.<key>`: geodata (`format` includes `(EPSG:XXXX)`), tables (`kind: table`, `downloads`), and `kind: document` entries for `dashboard`, `dashboard_evidence`, and `findings`.
  - `delivery`: `schema: openmapstack-delivery/v1` with `targets` (use `openmapstack.delivery.default_delivery(analytical_input_keys)`).
  - `presentation`: `design_language: openmapstack-views/0.1`, `map.basemap` (from `templates/presentation.yaml` unless user/regional basemap applies), `map.layers[]` with `semantic_role`, `map.layer_groups[]`, `legend.visible: true`, `provenance_ui`.
  - `validation.required_checks[]` and `runtime.implementation.pipeline: pipeline.py`.
- `pipeline.py`:
  1. Never mutate `data/source/` or `data/overrides/`.
  2. Set explicit DuckDB axis order (`geometry_always_xy = true` and `always_xy := true` on `ST_Transform`).
  3. Capture one UTC-offset `completed_at` timestamp; write `findings.md` via `openmapstack.findings.write_findings(...)` and read it with `openmapstack.findings.read_findings(root, project)` so `templates/dashboard.html` renders both structured frontmatter and formatted Markdown in its **Findings** tab (`app_data["findings"]`).
  4. Render `dashboard.html` using `openmapstack.credits.html_credits(credit_payload(project, completed_at=completed_at))` and `openmapstack.delivery.metadata_json(root, project, target)`, then write `openmapstack.delivery.write_evidence(root, project)`.
  5. Compute canonical hashes and update `runs/<run_id>.json`, `validation/latest-report.json`, and `project.yaml` (`runs.latest`, `project.status`) — never hand-patch `runs.latest`.

## 3. Unified Dashboard DOM Contract (`openmapstack-views/0.1`)

`templates/dashboard.html` already includes every hook below. Do not inspect `openmapstack/checks/*.py` to guess selectors:

| Requirement | Hook / Markup | Checked by |
|---|---|---|
| Delivery metadata | Exactly one `<script id="openmapstack-view" type="application/json">` via `openmapstack.delivery.metadata_json()` | `delivery.evidence_matches` |
| Visible provenance | Exactly one visible `[data-openmapstack-provenance]` on initial load containing every `sources.*.provider` | `delivery.web_view_loads` |
| Delivery credits | `[data-openmapstack-credits]` rendered via `openmapstack.credits.html_credits()` | `credits.rendered_matches` |
| Map container | `[data-testid="map"]` or `#map` with non-zero height and ≥50% width at `390×844` | `visual.dashboard_loads_in_browser` |
| Panels | `data-testid="legend"`, `data-testid="provenance"`, `data-testid="warnings"` (every warning `id` and `statement` visible) | `visual.dashboard_loads_in_browser` |
| Findings tab | `data-testid="findings"` tab rendering structured frontmatter metadata, formatted Markdown narrative, bound evidence hashes, and raw `findings.md` link via `openmapstack.findings.read_findings()` | `findings.artifact_matches` (artifact) / `templates/dashboard.html` |
| Layer groups | `[data-oms-layer-group="<group_id>"]` (checkbox or `aria-pressed` button) toggling map pixels | `visual.dashboard_loads_in_browser` |
| Controls | `[data-oms-control="<control_id>"]` starting at manifest `canonical` value | `visual.dashboard_loads_in_browser` |
| Exploratory state | `<html data-oms-state="canonical">` → `"exploratory"`, visible `[data-oms-exploratory]`, reachable `[data-oms-reset]` | `visual.dashboard_loads_in_browser` |
| Tabs | `role="tab"` with `aria-selected` & `aria-controls="<panel_id>"` pointing to `role="tabpanel"` | `visual.dashboard_loads_in_browser` |

## 4. Fast Verification Loop

1. `openmapstack validate project.yaml --preflight` (<1 s) — manifest schema & graph before running.
2. `openmapstack run project.yaml` — executes canonical pipeline and validates outputs/hashes.
3. `openmapstack verify project.yaml --fast` (~1 s) — sub-second static lint of manifest, provenance, credits, delivery evidence, and dashboard DOM hooks before launching Chromium.
4. `openmapstack verify project.yaml` — DuckDB geodata + headless Chromium desktop/mobile QA.
5. `openmapstack verify project.yaml --rerun` — final delivery gate: cold clean rebuild in an empty workspace.
6. `openmapstack verify project.yaml --metamorphic` — when the result selects or measures features and has no known answer. Declare the relations that hold for this analysis in `validation.metamorphic[]` (project-spec.md section 2.6) and expose the thresholds and metric CRS they vary as `runtime.implementation.parameters`. Each relation is one more cold pipeline run. `examples/tartu-development/project.yaml` is a working declaration.

Steps 2 and 5 take as long as one pipeline run, and step 6 one run per relation: run each as one blocking call with a long tool timeout, or in the background with `--json --output <file>` and read that file once after the command exits. `verify --rerun` and `verify --metamorphic` report progress on stderr; `--rerun` also names the active step when the pipeline prints `openmapstack-step: <step id>` lines. With `--json`, do not merge stderr into stdout (`2>&1`): the merged output is not JSON; a caller that merges the streams passes `--progress-file <file>` or `--quiet`.

Use `openmapstack checks --json` to inspect any check's requirement, parameters, and `fix_hint`.
