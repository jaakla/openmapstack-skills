"""The versioned check API that external harnesses consume.

OpenMapBench (and any other benchmark or CI system) grades produced projects
with this package's checks. It must be able to do so without vendoring the
check implementations and without depending on module layout: the surface
it may rely on is exactly

- ``CHECK_API_VERSION`` and ``api_info()`` for negotiation;
- ``list_checks()`` for the catalogue of check names and their parameters;
- ``run_check()`` for one check, returning a record that validates against
  ``openmapstack-check-result/v1``;
- ``openmapstack verify --json``, returning ``openmapstack-verify-result/v1``;
- the JSON schemas packaged under ``openmapstack/schemas/``.

Everything else in ``openmapstack.checks`` is implementation.

Versioning: ``CHECK_API_VERSION`` follows ``<name>/v<major>``. A new check,
a new optional parameter, or a new result field is additive and does not
change the major. Renaming or removing a check, changing a parameter's
meaning, or changing the four-state status vocabulary does. A consumer
pins the major and the minimum package version it was tested against, and
``negotiate()`` answers whether the installed package satisfies both.

Result semantics that a consumer may rely on:

- ``status`` is one of ``passed | failed | warning | not_testable`` and a
  check that could not establish its predicate is never ``passed``;
- ``code`` is a stable machine-readable identifier when the status is not
  ``passed``; consumers grade on ``status`` and, for mutation-style
  expectations, ``code`` -- never on ``detail`` text;
- ``dimension`` is the reporting bucket the check belongs to; buckets are
  reported separately and must not be collapsed into one score;
- ``oracle_free`` is ``false`` for the checks that need a known answer.
  Those transfer to arbitrary data only through attested expectations.

Setup failures (a check that raises) are reported as ``not_testable`` with
``code: check_error`` by ``run_check`` so a broken environment cannot
produce either a pass or a graded failure; benchmark harnesses keep them
out of scored denominators.
"""

from __future__ import annotations

import importlib
import inspect
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .checks import STATUSES, AssertionResult, not_testable
from .schema import validation_errors

CHECK_API_VERSION = "openmapstack-check-api/v1"
CHECK_RESULT_SCHEMA = "openmapstack-check-result/v1"
API_INFO_SCHEMA = "openmapstack-api-info/v1"
VERIFY_RESULT_SCHEMA = "openmapstack-verify-result/v1"
PROJECT_SCHEMA = "openmapstack-project/v1"

CHECK_MODULES = (
    "project",
    "provenance",
    "overrides",
    "validation",
    "geodata",
    "methodology",
    "tiling",
    "raster",
    "tables",
    "findings",
    "credits",
    "presentation",
    "delivery",
    "integration",
    "qgis",
    "visual",
    "rerun",
    "metamorphic",
)

# Reporting buckets. Shared with evals/run.py, which asserts equality in
# tests so the two cannot drift apart.
DIMENSIONS = {
    "project": "reproducibility_compliance",
    "overrides": "override_handling",
    "provenance": "provenance",
    "geodata": "gis_correctness",
    "methodology": "gis_correctness",
    "tiling": "gis_correctness",
    "raster": "gis_correctness",
    "tables": "table_correctness",
    "findings": "reproducibility_compliance",
    "credits": "presentation_contract",
    "validation": "validation_integrity",
    "qgis": "presentation_contract",
    "presentation": "presentation_contract",
    "delivery": "presentation_contract",
    "integration": "reproducibility_compliance",
    "visual": "visual_judgement",
    "rerun": "rerun_success",
    "metamorphic": "metamorphic_evidence",
}

# Checks that need an independent known answer. Automatic user-project plans
# admit only the allowlisted validation.expectations[] attestations; external
# harnesses may supply their own oracles to the other known-answer checks.
KNOWN_ANSWER_CHECKS = frozenset(
    {
        "geodata.row_count",
        "geodata.feature_present",
        "geodata.feature_absent",
        "geodata.feature_field_equals",
        "geodata.field_range",
        "geodata.coordinate_pair_equals",
        "tiling.command_matches",
        "delivery.selection_is",
        "raster.value_at",
    }
)

_SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


class CheckAPIError(ValueError):
    """The consumer asked for something the API does not provide."""


@dataclass(frozen=True)
class CheckParameter:
    name: str
    required: bool
    default: Any = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": self.name, "required": self.required}
        if not self.required:
            payload["default"] = self.default
        return payload


@dataclass(frozen=True)
class CheckDescriptor:
    name: str
    module: str
    dimension: str
    oracle_free: bool
    summary: str
    parameters: tuple[CheckParameter, ...] = field(default_factory=tuple)
    fix_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "module": self.module,
            "dimension": self.dimension,
            "oracle_free": self.oracle_free,
            "summary": self.summary,
            "fix_hint": self.fix_hint,
            "parameters": [parameter.to_dict() for parameter in self.parameters],
        }


# Fallback summaries (for functions without docstrings) and concrete fix hints
# naming the exact manifest field, selector, helper, or file to change so agents
# do not need to read openmapstack/checks/*.py source code.
_CHECK_GUIDANCE: dict[str, tuple[str, str]] = {
    "project.parses": (
        "Check that project.yaml exists and parses as a YAML mapping.",
        "Ensure project.yaml is valid UTF-8 YAML with a top-level mapping.",
    ),
    "project.conforms_to_schema": (
        "Validate project.yaml against the packaged openmapstack-project/v1 JSON Schema.",
        "Fix the reported JSON Schema path in project.yaml; see templates/project.yaml or references/quickstart.md.",
    ),
    "project.schema_is": (
        "Check that project.yaml declares the expected schema identifier.",
        "Set `schema: openmapstack-project/v1` at the top of project.yaml.",
    ),
    "project.graph_resolves": (
        "Verify every processing step input and output generated_by resolves to a declared source or prior step.",
        "Ensure each processing.steps[].inputs entry matches a sources.<key> or an earlier step's output, and every outputs.<k>.generated_by names a real step id.",
    ),
    "project.one_canonical_pipeline": (
        "Ensure one canonical entrypoint generates all declared outputs without duplicating logic.",
        "Declare runtime.implementation.pipeline (or command) in project.yaml and route all builds through that entrypoint.",
    ),
    "project.assumptions_have_rationale": (
        "Check that every declared interpretation.assumptions entry includes statement and rationale.",
        "Add non-empty `statement` and `rationale` fields to each item under interpretation.assumptions in project.yaml.",
    ),
    "project.declared_files_exist": (
        "Check that every declared output file exists on disk.",
        "Run the canonical pipeline so every path declared under outputs.<key>.path is generated.",
    ),
    "project.status_in": (
        "Check that project.status is one of the expected status values.",
        "Have pipeline.py update project.status from the validation report before writing the final manifest.",
    ),
    "project.status_is": (
        "Check that project.status matches the expected value.",
        "Have pipeline.py write the matching project.status from the validation report.",
    ),
    "project.status_agrees_with_validation_report": (
        "Ensure project.status agrees with validation/latest-report.json.",
        "Propagate the worst check status from validation/latest-report.json into project.status and runs.latest.status inside pipeline.py.",
    ),
    "project.no_tool_declared_as_package": (
        "Check that no flat entry of runtime.environment names a known tool of another ecosystem; names that are not on the short known list cannot be told apart offline.",
        "Move the entry under runtime.environment.tools, where it is recorded and never installed. To install a Python distribution of the same name, declare it under runtime.environment.packages.",
    ),
    "provenance.every_source_has_provider_and_access": (
        "Check that every source declares provider, access.method, and a retrieval timestamp.",
        "Populate sources.<key>.provider, access.method, and access.retrieved_at (ISO 8601) in project.yaml.",
    ),
    "provenance.every_source_pinned": (
        "Check that every source is pinned to an immutable version or checksummed local snapshot, never 'latest'.",
        "Set sources.<key>.version.identifier (never 'latest') and pin.class + pin.path + pin.sha256 for local snapshots.",
    ),
    "provenance.license_present_where_required": (
        "Check that sources declare license metadata (name and url).",
        "Add sources.<key>.license.name and sources.<key>.license.url in project.yaml (or record an explicit unresolved-license warning).",
    ),
    "provenance.rationale_present": (
        "Check that every source explains why it was chosen.",
        "Add a non-empty sources.<key>.rationale string in project.yaml.",
    ),
    "overrides.declared_count": (
        "Check the number of declared overrides in project.yaml.",
        "Ensure the overrides[] list in project.yaml matches the expected declared overrides.",
    ),
    "overrides.every_override_has_provenance": (
        "Check that every override declares id, action, rationale, author, and timestamp.",
        "Add id, action, rationale, author, and timestamp to every entry in overrides[] in project.yaml.",
    ),
    "overrides.evidence_not_placeholder": (
        "Check that override evidence fields are real references, not placeholders or TODOs.",
        "Replace placeholder/TODO text in overrides[].evidence with real source evidence.",
    ),
    "validation.required_all_present": (
        "Check that every declared required validation check appears exactly once in validation/latest-report.json.",
        "Emit one entry per validation.required_checks id into validation/latest-report.json inside pipeline.py.",
    ),
    "validation.warning_or_failed_propagates_to_status": (
        "Check that warning or failed checks propagate to the overall report and project status.",
        "Set overall status to 'failed' if any check failed, else 'warning' if any check is warning/not_testable, else 'passed'.",
    ),
    "validation.run_record_matches": (
        "Check that validation/latest-report.json, runs/<id>.json, and project.yaml hashes match the files on disk.",
        "Write derived outputs, views, findings, and delivery evidence first, then hash inputs/outputs and update runs/<id>.json, validation/latest-report.json, and project.yaml inside pipeline.py (see templates/pipeline.py).",
    ),
    "validation.run_environment_matches_declared": (
        "Compare the package versions stored in the run record of runs.latest with the pins in runtime.environment; pinned packages that the record does not store are named, not compared.",
        "Rerun the pipeline with the pinned versions (for a Python pipeline without runtime.implementation.command, openmapstack run installs them; an explicit command owns its environment), or change runtime.environment to the versions the run used; in the run record's environment, store every pinned package under its declared name with the version that ran, as a key of environment or of a packages mapping inside it: only recorded packages are compared.",
    ),
    "geodata.geometry_all_valid": (
        "Read the produced geodata file with DuckDB Spatial and verify ST_IsValid for every geometry.",
        "Repair invalid geometries (e.g., ST_MakeValid) in pipeline.py before exporting the output file.",
    ),
    "geodata.dataset_crs_is": (
        "Verify actual feature coordinates agree with the EPSG code declared in outputs.<key>.format.",
        "Include `(EPSG:XXXX)` in outputs.<key>.format and ensure geometries are stored in that CRS with explicit axis order (always_xy := true).",
    ),
    "geodata.layer_extent_within_aoi": (
        "Verify a local layer's coordinate extent lies inside project.aoi.",
        "Declare project.aoi (bbox in WGS84 lon/lat) and check for swapped lon/lat axes or wrong CRS transforms.",
    ),
    "geodata.row_count": (
        "Check that a geodata output's feature count falls within expected bounds.",
        "Inspect pipeline filters and joins for the declared geodata output.",
    ),
    "geodata.feature_present": (
        "Check that an expected feature exists in a geodata output.",
        "Verify source filtering and join predicates retain the expected feature.",
    ),
    "geodata.feature_absent": (
        "Check that an excluded feature is absent from a geodata output.",
        "Verify filter or exclusion predicates remove the unwanted feature.",
    ),
    "geodata.feature_field_equals": (
        "Check that a specific feature's attribute matches the expected value.",
        "Check attribute computation and overrides for the target feature.",
    ),
    "geodata.field_range": (
        "Check that a numeric attribute stays within expected minimum/maximum bounds.",
        "Verify units, CRS projection (metric EPSG for area/distance), and calculation formulas.",
    ),
    "geodata.no_duplicate_ids": (
        "Check that a geodata output has no duplicate identifier values.",
        "Deduplicate by primary key in pipeline.py before export.",
    ),
    "geodata.no_null_ids": (
        "Check that a geodata output has no null identifier values.",
        "Filter or assign stable non-null identifiers before export.",
    ),
    "credits.declaration_valid": (
        "Check that project.author (name, email) and project.generated_with (OpenMapStack + URL) are declared.",
        "Set project.author.{name,email} and project.generated_with.{tool: OpenMapStack, url} in project.yaml (no TODO placeholders).",
    ),
    "credits.rendered_matches": (
        "Check that delivered HTML/QGIS views render the declared toolkit, author, and canonical completion timestamp.",
        "Render credits via openmapstack.credits.html_credits(credit_payload(project, completed_at=...)) inside a visible [data-openmapstack-credits] block (or qgis_credits for QGIS).",
    ),
    "delivery.declaration_valid": (
        "Check that project.yaml delivery.targets[] resolve to distinct document outputs and analytical inputs.",
        "Use openmapstack.delivery.default_delivery(inputs) and declare dashboard + dashboard_evidence as kind: document outputs in project.yaml.",
    ),
    "delivery.evidence_matches": (
        "Check that each delivery target's embedded metadata and JSON evidence receipt match current analytical outputs.",
        "Embed <script id=\"openmapstack-view\" type=\"application/json\"> via openmapstack.delivery.metadata_json() and write receipts with openmapstack.delivery.write_evidence() before final output hashing.",
    ),
    "delivery.web_view_loads": (
        "Open the delivered HTML view in headless Chromium and verify no errors plus visible provenance and warnings.",
        "Expose exactly one visible [data-openmapstack-provenance] element on initial load containing every source provider name, and render every declared warning statement in visible text.",
    ),
    "qgis.runtime_load": (
        "Open the project in PyQGIS and check that QGIS created every declared layer, that every layer is valid and that the project CRS is valid.",
        "For layers_not_created: give the named <maplayer> a layer type QGIS knows (vector, raster, ...), a unique id, layer dependencies that name layers of the project only, and, when it is embedded, a project file that holds a layer with that id. For invalid_layers: make each datasource resolve from the project file's folder.",
    ),
    "qgis.layer_ids_survive_load": (
        "Check from the .qgs document that QGIS keeps every layer id on load and that every layer tree entry names one.",
        "Give every layer an id of 11 characters or more (for example `candidate_parcels_layer`), written as plain characters, and use exactly the same text in <maplayer><id> and in <layer-tree-layer id=...>; QGIS replaces shorter ids on load. Give every layer a tree entry.",
    ),
    "qgis.layer_tree_resolves": (
        "Open the project in PyQGIS and check that every layer tree entry holds a loaded layer.",
        "Fix what qgis.layer_ids_survive_load names. Ids that QGIS generates are long enough; a script that sets ids with setId() must use 11 characters or more. If that check passes, either the entry belongs to a group embedded from another project (run qgis.layer_ids_survive_load on that project), or QGIS did not create the layer: qgis.runtime_load names it.",
    ),
    "presentation.layers_reference_outputs": (
        "Check from the manifest alone that every map layer's source names an output, a format variant of one, or an override layer.",
        "Point the layer's `source` at an `outputs` key, that key with one of the suffixes `_geojson`, `_parquet`, `_gpkg`, `_geoparquet`, `_fgb`, `_csv`, `_pmtiles` or `_json` added or removed, or the `layer` of an override that has a `geometry_file`; any other name must match an output key exactly, and a `sources` key does not resolve. For context data such as roads or POIs, have the pipeline write a copy and declare it under `outputs`. Declare a remote tile or WMS background as `presentation.map.basemap`, not as a layer. A browser-local draft layer (`persistence: local_storage`, `session_storage` or `browser_local`) names no file.",
    ),
    "presentation.layers_use_semantic_roles": (
        "Check that every layer in presentation.map.layers declares a semantic_role.",
        "Add `semantic_role` (e.g., primary_result, source, context, constraint, hypothetical) to each entry under presentation.map.layers.",
    ),
    "presentation.required_layer_groups_exist": (
        "Check that presentation.map.layer_groups contains the required group ids.",
        "Declare the expected group ids under presentation.map.layer_groups in project.yaml.",
    ),
    "presentation.edit_targets_reference_real_sources": (
        "Check that presentation.editing.targets[].source names a declared source key.",
        "Ensure every presentation.editing.targets entry references a key defined under sources in project.yaml.",
    ),
    "presentation.dashboard_hooks_static": (
        "Sub-second static HTML pre-check of required dashboard DOM hooks before launching Chromium.",
        "Use templates/dashboard.html or add the missing selector/attribute named in the error (e.g. data-openmapstack-provenance, script#openmapstack-view, data-oms-layer-group, data-oms-control, data-oms-reset, data-testid=legend/provenance/warnings).",
    ),
    "presentation.map_series_shared_breaks": (
        "Check that every multi-panel map series in presentation.map.series shares identical fixed class breaks and color ramps.",
        "Compute one shared manual or pooled break set across all panels in presentation.map.series[].panels instead of per-date natural breaks.",
    ),
    "geodata.metric_column_units_explicit": (
        "Warn when numeric analytical columns use bare unitless metric names (area, distance, length, elevation).",
        "Rename numeric metric columns to include unit suffixes (e.g. area_m2, dist_m, elev_m) or declare explicit `unit` metadata in outputs.<key>.table.columns.",
    ),
    "methodology.eo_scenes_comparable": (
        "Verify multi-date EO sources share sensor, processing level, season, and harmonized Sentinel-2 processing baseline.",
        "Align sensor, surface-reflectance processing level, season, and Sentinel-2 Baseline 04.00 offset handling across sources.*.observation, or withhold the bi-temporal change claim.",
    ),
    "methodology.vertical_datum_recorded": (
        "Verify elevation or point-cloud outputs write vertical/compound CRS and geoid metadata into the file header or a machine-readable sidecar.",
        "Declare outputs.<key>.vertical_datum.{crs,geoid_model,sidecar_path} and write the compound/vertical CRS and geoid model into the output header or PROJJSON/JSON sidecar.",
    ),
    "methodology.local_stats_multiplicity_corrected": (
        "Verify local spatial-statistics outputs include valid multiple-testing adjusted p-values and classify significant clusters on them.",
        "Compute FDR-adjusted p-values (e.g. lisa_p_fdr) and mask cluster/hotspot significance indicators on the adjusted p-value rather than raw p_sim.",
    ),
    "methodology.interpolation_uncertainty_paired": (
        "Verify interpolated prediction outputs ship with a grid-aligned, non-degenerate companion uncertainty/SD surface.",
        "Declare outputs.<key>.uncertainty_output pointing to the kriging standard-deviation or variance companion output generated on the same grid, with the same cell id column (e.g. cell_id) or geometry as the prediction.",
    ),
    "methodology.privacy_k_anonymity": (
        "Verify aggregated trajectory or person-level outputs satisfy min_k >= 5 and do not expose individual identifier columns.",
        "Drop individual ID columns (object_id/user_id/device_id/trip_id) and suppress or coarsen cells with fewer than min_k distinct objects before export.",
    ),
    "visual.dashboard_loads_in_browser": (
        "Open the dashboard in headless Chromium (desktop + 390px mobile) and verify map rendering, basemap tiles/attribution, panels, controls, and reset.",
        "Start from templates/dashboard.html (openmapstack-views/0.1); ensure #map has non-zero height and >=50% width at 390px, basemap attribution parties are visible, and every declared layer group/control uses data-oms-layer-group / data-oms-control / data-oms-reset.",
    ),
    "raster.crs_matches_declared": (
        "Check that a raster output carries the CRS declared in outputs.<key>.raster.crs and in its generating step.",
        "Write the raster in the CRS named by outputs.<key>.raster.crs; where the generating step declares `crs`, compute and write the raster in that CRS.",
    ),
    "raster.grid_matches_declared": (
        "Check that a raster output's upper-left corner and pixel size match outputs.<key>.raster.grid.",
        "Resample or reproject onto the declared grid (set the target transform explicitly), or correct outputs.<key>.raster.grid.{origin,resolution}.",
    ),
    "raster.nodata_matches_declared": (
        "Check that every band of a raster output stores the nodata value declared in outputs.<key>.raster.nodata.",
        "Set the nodata value when writing the raster so it equals outputs.<key>.raster.nodata.",
    ),
    "raster.dtype_matches_declared": (
        "Check that every band of a raster output has the data type declared in outputs.<key>.raster.dtype.",
        "Cast the array to outputs.<key>.raster.dtype before writing, or correct the declaration.",
    ),
    "raster.values_within_declared_range": (
        "Check that every valid pixel of a raster output lies in outputs.<key>.raster.value_range.",
        "Check units, the CRS used for the computation and nodata masking; pixels outside the range usually mean nodata entered the calculation or the units are wrong.",
    ),
    "raster.values_are_declared_classes": (
        "Check that every valid pixel of a categorical raster output holds a code listed in outputs.<key>.raster.classes.",
        "Resample and reproject class rasters with nearest neighbour or mode, never an averaging method; or correct outputs.<key>.raster.classes.",
    ),
    "raster.value_at": (
        "Check that the pixel holding a map position stores a known value, or is nodata.",
        "Check that the raster was reprojected or resampled onto the declared grid, not relabelled, shifted or flipped; x and y are in the raster's own CRS.",
    ),
    "raster.extent_within_aoi": (
        "Check that a raster output's bounds lie inside project.aoi.",
        "Clip the raster to the area of interest, check its CRS and axis order, or mark an intentionally wider raster `extent: global`.",
    ),
    "raster.cog_valid": (
        "Check that a raster output declared raster.cog: true is laid out as a cloud-optimized GeoTIFF.",
        "Write the file with GDAL's COG driver (tiled, internal overviews, directories before data) as the last write; do not edit it in place afterwards.",
    ),
    "rerun.clean_execution_succeeded": (
        "Rebuild the project in a clean temporary workspace containing only manifest, immutable inputs, and declared dependencies.",
        "Ensure pipeline.py reads only project.yaml, data/source/, data/overrides/, and runtime.implementation.dependencies[] without relying on chat state, absolute paths, or pre-existing caches.",
    ),
    "rerun.rasters_semantically_equal": (
        "Compare GeoTIFF outputs across a clean rerun by georeferencing, metadata (dtypes, nodata, scales, offsets), validity masks, and pixels.",
        "Ensure GeoTIFF outputs are generated deterministically (same CRS, affine transform, dimensions, band count, dtypes, nodata, scales, offsets, validity masks, and pixels); install openmapstack[raster] (needs Python 3.12 or newer) if rasterio is missing.",
    ),
}


def _load_schema(name: str) -> dict[str, Any]:
    return json.loads((_SCHEMA_DIR / name).read_text(encoding="utf-8"))


def _describe(module_name: str, function_name: str, function: Any) -> CheckDescriptor:
    signature = inspect.signature(function)
    parameters: list[CheckParameter] = []
    for index, parameter in enumerate(signature.parameters.values()):
        if index == 0:  # workspace
            continue
        if parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        required = parameter.default is inspect.Parameter.empty
        default = None if required else parameter.default
        if isinstance(default, tuple):
            default = list(default)
        parameters.append(CheckParameter(parameter.name, required, default))
    doc = inspect.getdoc(function) or ""
    name = f"{module_name}.{function_name}"
    guidance_summary, fix_hint = _CHECK_GUIDANCE.get(name, ("", ""))
    summary = (doc.strip().splitlines()[0].strip() if doc.strip() else "") or guidance_summary
    return CheckDescriptor(
        name=name,
        module=module_name,
        dimension=DIMENSIONS.get(module_name, "other"),
        oracle_free=name not in KNOWN_ANSWER_CHECKS,
        summary=summary,
        parameters=tuple(parameters),
        fix_hint=fix_hint,
    )


def _is_check(function: Any) -> bool:
    if not inspect.isfunction(function) or function.__name__.startswith("_"):
        return False
    try:
        parameters = list(inspect.signature(function).parameters.values())
    except (TypeError, ValueError):
        return False
    return bool(parameters) and parameters[0].name == "workspace"


def list_checks() -> list[CheckDescriptor]:
    """Every public check, discovered from the shipped modules."""
    descriptors: list[CheckDescriptor] = []
    for module_name in CHECK_MODULES:
        module = importlib.import_module(f"openmapstack.checks.{module_name}")
        for function_name, function in sorted(vars(module).items()):
            if getattr(function, "__module__", None) != module.__name__:
                continue
            if _is_check(function):
                descriptors.append(_describe(module_name, function_name, function))
    return descriptors


def describe_check(name: str) -> CheckDescriptor:
    module_name, _, function_name = name.partition(".")
    function = _resolve(name)
    if getattr(function, "__module__", None) != f"openmapstack.checks.{module_name}":
        raise CheckAPIError(f"unknown check {name!r}; see list_checks()")
    return _describe(module_name, function_name, function)


def _resolve(name: str) -> Any:
    module_name, _, function_name = name.partition(".")
    if module_name not in CHECK_MODULES or not function_name:
        raise CheckAPIError(f"unknown check {name!r}; see list_checks()")
    module = importlib.import_module(f"openmapstack.checks.{module_name}")
    function = getattr(module, function_name, None)
    if function is None or not _is_check(function):
        raise CheckAPIError(f"unknown check {name!r}; see list_checks()")
    return function


def run_check(name: str, workspace: str | Path, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute one check and return an ``openmapstack-check-result/v1`` record.

    Unknown check names and malformed arguments raise ``CheckAPIError``
    (a consumer configuration error). A check that raises while running is
    reported as ``not_testable`` with ``code: check_error`` -- never as a
    pass, and never as a graded failure.
    """
    descriptor = describe_check(name)
    function = _resolve(name)
    args = dict(args or {})
    declared = {parameter.name for parameter in descriptor.parameters}
    unknown = sorted(set(args) - declared)
    missing = sorted(parameter.name for parameter in descriptor.parameters if parameter.required and parameter.name not in args)
    if unknown or missing:
        raise CheckAPIError(f"{name}: unknown args {unknown}, missing required args {missing}")
    try:
        result = function(Path(workspace), **args)
    except Exception as exc:  # noqa: BLE001 - a check must never take a harness down
        result = not_testable(f"{type(exc).__name__}: {exc}", code="check_error")
    if not isinstance(result, AssertionResult) or result.status not in STATUSES:
        result = not_testable("check returned a malformed result", code="check_error")
    data = {key: value for key, value in result.data.items() if key != "code"}
    record: dict[str, Any] = {
        "schema": CHECK_RESULT_SCHEMA,
        "api_version": CHECK_API_VERSION,
        "package_version": __version__,
        "check": name,
        "dimension": descriptor.dimension,
        "oracle_free": descriptor.oracle_free,
        "args": args,
        "status": result.status,
        "code": result.data.get("code"),
        "detail": result.detail,
        "data": json.loads(json.dumps(data, default=str)),
    }
    errors = validation_errors(record, _load_schema("check-result-v1.schema.json"))
    if errors:  # pragma: no cover - the record is built here; a failure is a bug
        raise CheckAPIError(f"internal: check result does not validate: {errors}")
    return record


def api_info() -> dict[str, Any]:
    """What this installation offers, for a consumer to negotiate against."""
    checks = list_checks()
    return {
        "schema": API_INFO_SCHEMA,
        "package": "openmapstack",
        "package_version": __version__,
        "check_api_version": CHECK_API_VERSION,
        "project_schema": PROJECT_SCHEMA,
        "delivery_schemas": ["openmapstack-delivery/v1"],
        "integration_schemas": ["openmapstack-integrations/v1"],
        "delivery_kinds": ["dashboard", "qgis", "observable"],
        "skill_snapshot_schemas": ["openmapstack-skill-snapshot/v1", "openmapstack-skill-snapshot/v2"],
        "benchmark_arm_schemas": ["openmapstack-benchmark-arm/v1", "openmapstack-benchmark-arm/v2"],
        "result_schemas": {
            "check": CHECK_RESULT_SCHEMA,
            "verify": VERIFY_RESULT_SCHEMA,
        },
        "statuses": list(STATUSES),
        "dimensions": sorted(set(DIMENSIONS.values())),
        "checks": len(checks),
        "oracle_free_checks": sum(descriptor.oracle_free for descriptor in checks),
        "known_answer_checks": sorted(KNOWN_ANSWER_CHECKS),
    }


def _parse_version(text: str) -> tuple[int, int, int]:
    match = _VERSION.match(text or "")
    if match is None:
        raise CheckAPIError(f"not a semantic version: {text!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def negotiate(
    *,
    required_api: str = CHECK_API_VERSION,
    min_package_version: str | None = None,
    required_checks: list[str] | None = None,
) -> dict[str, Any]:
    """Answer whether this installation satisfies a consumer's requirements.

    A consumer states the API major it was built for, the oldest package
    version it was tested against, and the checks it needs. The answer
    lists every unmet requirement so a harness can report *why* it is
    refusing to grade rather than grading with a checker it does not
    understand.
    """
    problems: list[str] = []
    if required_api != CHECK_API_VERSION:
        problems.append(f"check API {required_api!r} is not provided; this package offers {CHECK_API_VERSION!r}")
    if min_package_version is not None and _parse_version(__version__) < _parse_version(min_package_version):
        problems.append(f"package version {__version__} is older than the required {min_package_version}")
    available = {descriptor.name for descriptor in list_checks()}
    missing = sorted(name for name in (required_checks or []) if name not in available)
    if missing:
        problems.append(f"checks not provided: {missing}")
    return {
        "schema": "openmapstack-api-negotiation/v1",
        "compatible": not problems,
        "package_version": __version__,
        "check_api_version": CHECK_API_VERSION,
        "problems": problems,
    }


def validate_verify_result(payload: dict[str, Any]) -> list[str]:
    """Schema-validate an ``openmapstack verify --json`` document."""
    return validation_errors(payload, _load_schema("verify-result-v1.schema.json"))
