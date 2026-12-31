"""Verify a produced project without requiring a golden answer.

`validate` audits the manifest and its bookkeeping. `verify` runs the check
library in `openmapstack.checks` against what the pipeline actually produced:
geometry read back through DuckDB Spatial, dataset CRS read from real
coordinates rather than the manifest's claim, validation evidence recomputed
from the geodata it summarises, the QGIS project loaded, and -- with
`--rerun` -- the whole project rebuilt from source in an empty workspace.

The checks planned here do not require a repository-owned golden answer, so
they transfer to data this package has never seen. They establish bounded
structural, provenance, artifact, and reproducibility predicates; they do not
claim to prove every project-specific analytical answer.

The plan is derived from the manifest rather than configured, so a project
cannot quietly opt out of a check by omitting it: an output declared in
`outputs` is an output that gets checked.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .checks import AssertionResult, failed, not_testable
from .checks import geodata as geodata_checks
from .checks import methodology as methodology_checks
from .checks import metamorphic as metamorphic_checks
from .checks import overrides as overrides_checks
from .checks import presentation as presentation_checks
from .checks import delivery as delivery_checks
from .checks import credits as credit_checks
from .checks import integration as integration_checks
from .checks import visual as visual_checks
from . import delivery
from .checks import project as project_checks
from .checks import provenance as provenance_checks
from .checks import qgis as qgis_checks
from .checks import raster as raster_checks
from .checks import rerun as rerun_checks
from .checks import tables as table_checks
from .checks import validation as validation_checks
from .environment import declared_package_pins
from .environment import flat_requirement_candidates as _flat_requirement_candidates
from .expectations import evaluate_expectation
from .progress import Progress, ensure
from .project import get_in, load_project
from .rerun import perform_clean_rerun

SCHEMA = "openmapstack-verify-result/v1"

# Formats DuckDB Spatial can read back. A declared output in some other
# format is reported as unchecked rather than silently skipped.
GEODATA_SUFFIXES = {".parquet", ".gpkg", ".geojson", ".json", ".fgb", ".shp"}

# Raster formats compared on clean rerun by pixels and georeferencing.
# Kept out of GEODATA_SUFFIXES so vector checks still report them unsupported.
RASTER_SUFFIXES = {".tif", ".tiff"}

_EPSG = re.compile(r"\bEPSG:\s*(\d{4,6})\b", re.IGNORECASE)


AXIS_ORDER_CHECK = "project.duckdb_axis_order_explicit"
AXIS_ORDER_LIMIT = (
    "static limit by design, not a missing dependency: reading the pipeline cannot prove "
    "DuckDB axis order, so this check never reports passed and is not a runtime assertion"
)
# A runtime coordinate-order assertion reads a known coordinate pair back from
# a produced artifact: exactly this check id, run directly or as the `check` of
# an expectation, and only when it actually executed.
RUNTIME_COORDINATE_CHECK = "geodata.coordinate_pair_equals"


def _label(run: "CheckRun") -> str:
    target = run.args.get("path") if isinstance(run.args, dict) else None
    return f"{run.name} [{target}]" if target else run.name


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _is_runtime_coordinate_check(run: "CheckRun") -> bool:
    """A coordinate-pair read-back that executed, matched by exact check id."""
    if run.result.status == "not_testable":
        return False
    if run.name.startswith("expectation."):
        # An expectation runs its check only when it is attested; a rejected or
        # unattested one never read the artifact and proves nothing.
        check = run.args.get("check") if isinstance(run.args, dict) else None
        executed = isinstance(run.evidence, dict) and run.evidence.get("class") == "attested"
        return check == RUNTIME_COORDINATE_CHECK and executed
    return run.name == RUNTIME_COORDINATE_CHECK


def _not_testable_cause(run: "CheckRun") -> str:
    code = (run.result.data or {}).get("code")
    if run.name == AXIS_ORDER_CHECK and code == "axis_order_ambiguous":
        return "static_limit"
    if code == "skipped_fast":
        return "skipped_fast"
    return "not_run_here"


# Each cause of a not_testable result, as the summary's reason names it.
NOT_TESTABLE_CAUSES = (
    ("static_limit", "static limit by design, not a missing dependency"),
    ("skipped_fast", "skipped by --fast"),
    ("not_run_here", "could not run here"),
)


def _not_testable_explanation(run: "CheckRun") -> str:
    cause = _not_testable_cause(run)
    if cause == "static_limit":
        return AXIS_ORDER_LIMIT
    if cause == "skipped_fast":
        return "skipped by --fast; full `openmapstack verify` runs it"
    return f"could not run here: {run.result.detail}"


@dataclass
class CheckRun:
    """One executed check, named the way an eval case would name it."""

    name: str
    result: AssertionResult
    args: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "check": self.name,
            "status": self.result.status,
            "message": self.result.detail,
        }
        if self.args:
            payload["args"] = self.args
        evidence = self.evidence or (self.result.data or {}).get("evidence")
        if evidence:
            payload["evidence"] = evidence
        code = (self.result.data or {}).get("code")
        if code:
            payload["code"] = code
        return payload


@dataclass
class VerifyResult:
    project_file: Path
    checks: list[CheckRun] = field(default_factory=list)
    rerun_evidence: dict[str, Any] | None = None

    @property
    def counts(self) -> dict[str, int]:
        totals = {"passed": 0, "warning": 0, "not_testable": 0, "failed": 0}
        for run in self.checks:
            totals[run.result.status] = totals.get(run.result.status, 0) + 1
        return totals

    @property
    def coverage(self) -> dict[str, int | float | None]:
        """Describe how much of the applicable plan actually executed.

        ``verify_project`` only adds checks that apply to the manifest: QGIS
        checks, for example, are absent when no QGIS project is declared.
        Every added check is therefore applicable. A ``not_testable`` result
        means that applicable check could not execute its predicate because
        an environmental dependency, supported artifact, required addressing
        information, or runtime evidence beyond static analysis was unavailable.
        """
        applicable = len(self.checks)
        not_testable_count = self.counts["not_testable"]
        executed = applicable - not_testable_count
        return {
            "applicable": applicable,
            "executed": executed,
            "not_testable": not_testable_count,
            "execution_rate": executed / applicable if applicable else None,
        }

    @property
    def status(self) -> str:
        counts = self.counts
        if counts["failed"]:
            return "failed"
        if counts["warning"]:
            return "warning"
        if counts["not_testable"]:
            # A completely unavailable plan is not testable. A partially
            # executed plan is a warning: the successful checks remain useful,
            # but the report must not present incomplete evidence as passed.
            return "not_testable" if self.coverage["executed"] == 0 else "warning"
        if not self.checks:
            return "not_testable"
        return "passed"

    def ok(self, *, strict: bool = False) -> bool:
        return self.status == "passed" if strict else self.status != "failed"

    def summary(self) -> dict[str, Any]:
        """Why the overall status is what it is, in words and by check id.

        A ``warning`` with zero warnings is the case that needs saying: some
        applicable check could not establish its predicate, and a partly
        executed plan is never ``passed``. Each such check is named with its
        cause: a static limit by design, skipped by ``--fast``, or not run
        here (dependency, artifact or declaration missing).
        """
        counts = self.counts
        status = self.status
        applicable = len(self.checks)

        def names(state: str) -> list[str]:
            return [_label(run) for run in self.checks if run.result.status == state]

        failed_names, warning_names, nt_names = names("failed"), names("warning"), names("not_testable")
        if status == "failed":
            reason = f"{_count(len(failed_names), 'check')} failed: {', '.join(failed_names)}"
        elif status == "warning" and warning_names:
            reason = f"no check failed; {_count(len(warning_names), 'check')} warned: {', '.join(warning_names)}"
            if nt_names:
                reason += f"; {_count(len(nt_names), 'more check')} not testable: {', '.join(nt_names)}"
        elif status == "warning":
            reason = (
                f"no check warned or failed, but {len(nt_names)} of {applicable} applicable checks "
                f"{'was' if len(nt_names) == 1 else 'were'} not testable: {', '.join(nt_names)}; "
                "a plan that did not execute every applicable check is reported as 'warning', never 'passed'"
            )
        elif status == "not_testable" and not applicable:
            reason = "no check is applicable to this manifest"
        elif status == "not_testable":
            # Grouped by cause: a static limit is not something that "could
            # not execute here", and must not read as one.
            reason = ("the only applicable check was not testable" if applicable == 1
                      else f"none of the {applicable} applicable checks was testable")
            for cause, label in NOT_TESTABLE_CAUSES:
                found = [_label(run) for run in self.checks
                         if run.result.status == "not_testable" and _not_testable_cause(run) == cause]
                if found:
                    reason += f"; {label}: {', '.join(found)}"
        else:
            reason = f"all {applicable} applicable checks executed and passed"

        not_testable_runs = [
            {
                "check": _label(run),
                "code": (run.result.data or {}).get("code"),
                "cause": _not_testable_cause(run),
                "explanation": _not_testable_explanation(run),
            }
            for run in self.checks
            if run.result.status == "not_testable"
        ]
        summary: dict[str, Any] = {
            "status": status,
            "reason": reason,
            "counts": counts,
            "not_testable": not_testable_runs,
        }
        coordinate_order = self._coordinate_order()
        if coordinate_order is not None:
            summary["coordinate_order"] = coordinate_order
        return summary

    def _coordinate_order(self) -> dict[str, Any] | None:
        """Keep the static axis-order check apart from runtime coordinate evidence.

        The static check never passes. Only a separate runtime assertion (a
        known coordinate pair read back from a produced artifact) can confirm
        coordinate order, and this summary reports one only when this result
        holds one, with that check's own status.
        """
        static = next((run for run in self.checks if run.name == AXIS_ORDER_CHECK), None)
        if static is None:
            return None
        runtime = [
            {"check": _label(run), "status": run.result.status}
            for run in self.checks
            if run is not static and _is_runtime_coordinate_check(run)
        ]
        if runtime:
            evidence = (
                "separate runtime coordinate-order evidence in this result, each with its own status: "
                + ", ".join(f"{item['check']} {item['status']}" for item in runtime)
                + f". It is not the result of {AXIS_ORDER_CHECK}, whose static limit stands"
            )
        else:
            evidence = (
                "this result holds no runtime coordinate-order assertion, so nothing here confirms "
                "coordinate order; check a known asymmetric coordinate pair in a produced artifact "
                "against its source"
            )
        return {
            "static_check": AXIS_ORDER_CHECK,
            "static_status": static.result.status,
            "static_limit": AXIS_ORDER_LIMIT,
            "runtime_evidence": runtime,
            "statement": evidence,
        }

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": SCHEMA,
            "project_file": str(self.project_file),
            "status": self.status,
            "counts": self.counts,
            "coverage": self.coverage,
            "checks": [run.to_dict() for run in self.checks],
            "summary": self.summary(),
        }
        if self.rerun_evidence is not None:
            payload["clean_rerun"] = self.rerun_evidence
        return payload


def _declared_output_paths(project: dict[str, Any], kind: str | None = "geodata") -> list[tuple[str, str, str | None]]:
    """Return (output id, project-relative path, declared EPSG or None) for outputs of one kind.

    The kind is the declared ``outputs.<name>.kind``; an undeclared kind is
    ``geodata`` (``presentation._output_kind``), so an unreadable format stays
    in the geodata plan as ``not_testable`` rather than being skipped.
    ``kind=None`` returns every declared output.
    """
    outputs = project.get("outputs")
    if not isinstance(outputs, dict):
        return []
    found: list[tuple[str, str, str | None]] = []
    for name, spec in outputs.items():
        if not isinstance(spec, dict):
            continue
        path = spec.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        if kind is not None and presentation_checks._output_kind(spec) != kind:
            continue
        match = _EPSG.search(str(spec.get("format", "")))
        found.append((str(name), path, f"EPSG:{match.group(1)}" if match else None))
    return found


def _immutable_input_paths(root: Path) -> list[str]:
    paths: list[str] = []
    for directory in ("data/source", "data/overrides"):
        base = root / directory
        if not base.is_dir():
            continue
        for item in sorted(base.rglob("*")):
            if item.is_file():
                paths.append(item.relative_to(root).as_posix())
    return paths


def _run(
    runs: list[CheckRun],
    name: str,
    fn: Callable[..., AssertionResult],
    root: Path,
    **kwargs: Any,
) -> None:
    try:
        result = fn(root, **kwargs)
    except Exception as exc:  # noqa: BLE001 - a check must never take the command down
        result = not_testable(f"{type(exc).__name__}: {exc}", code="check_error")
    runs.append(CheckRun(name, result, dict(kwargs)))


def _skip_fast(
    runs: list[CheckRun],
    name: str,
    reason: str,
    **kwargs: Any,
) -> None:
    runs.append(CheckRun(name, not_testable(reason, code="skipped_fast"), dict(kwargs)))


def verify_project(
    project: str | Path,
    *,
    rerun: bool = False,
    rerun_timeout_s: float = 1800,
    metamorphic: bool = False,
    fast: bool = False,
    forbidden_fragments: Sequence[str] = (),
    progress: Progress | None = None,
) -> VerifyResult:
    """Run every applicable no-golden-answer check the environment supports.

    ``rerun`` and ``metamorphic`` both execute the project's canonical
    entrypoint in isolated copies, so they are opt-in: the static plan must
    stay cheap enough to run on every save. ``fast=True`` runs only the
    sub-second static pre-checks (manifest, provenance, validation, credits,
    and static dashboard DOM hooks) and marks heavy runtime checks (DuckDB
    geodata scans, headless browser QA, PyQGIS) as ``not_testable`` with
    ``code='skipped_fast'`` so it can never be mistaken for a full pass.
    ``progress`` is told each phase; it changes nothing in the result.
    """
    if fast and (rerun or metamorphic):
        raise ValueError("fast=True cannot be combined with rerun=True or metamorphic=True")
    progress = ensure(progress)
    project_file, manifest = load_project(project)
    progress.phase("checking artifacts", "the static plan, on the produced files")
    root = project_file.parent
    result = VerifyResult(project_file=project_file)
    runs = result.checks

    # -- contract: the manifest describes a resolvable, single-entrypoint project
    _run(runs, "project.parses", project_checks.parses, root)
    _run(runs, "project.conforms_to_schema", project_checks.conforms_to_schema, root)
    _run(runs, "project.graph_resolves", project_checks.graph_resolves, root)
    _run(runs, "project.one_canonical_pipeline", project_checks.one_canonical_pipeline, root)
    implementation = get_in(manifest, "runtime", "implementation") or {}
    entrypoint = implementation.get("pipeline", "pipeline.py")
    if (implementation.get("preferred_engine") in ("duckdb", "duckdb-spatial")
            and isinstance(entrypoint, str) and entrypoint.endswith(".py")):
        _run(runs, "project.duckdb_axis_order_explicit", project_checks.duckdb_axis_order_explicit,
             root, pipeline_path=entrypoint)
    _run(runs, "project.assumptions_have_rationale", project_checks.assumptions_have_rationale, root)
    _run(
        runs,
        "project.status_agrees_with_validation_report",
        project_checks.status_agrees_with_validation_report,
        root,
    )
    # Existence applies to every kind; only the format-specific plans filter.
    declared = [path for _, path, _ in _declared_output_paths(manifest, kind=None)]
    if declared:
        _run(runs, "project.declared_files_exist", project_checks.declared_files_exist, root, files=declared)
    if get_in(manifest, "runtime", "implementation", "parameters") is not None:
        _run(runs, "project.parameters_match_steps", project_checks.parameters_match_steps, root)
    environment = get_in(manifest, "runtime", "environment")
    if isinstance(environment, dict) and _flat_requirement_candidates(environment):
        # Only a flat entry in the place of a package pin can be a tool in the wrong place.
        _run(runs, "project.no_tool_declared_as_package", project_checks.no_tool_declared_as_package, root)

    # -- provenance: sources are attributed, pinned, and licensed
    for name, fn in (
        ("every_source_has_provider_and_access", provenance_checks.every_source_has_provider_and_access),
        ("every_source_pinned", provenance_checks.every_source_pinned),
        ("no_inline_credentials", provenance_checks.no_inline_credentials),
        ("license_present_where_required", provenance_checks.license_present_where_required),
        ("rationale_present", provenance_checks.rationale_present),
    ):
        _run(runs, f"provenance.{name}", fn, root)

    # -- overrides: declared, evidenced, and verified against the real source
    _run(runs, "overrides.every_override_has_provenance", overrides_checks.every_override_has_provenance, root)
    _run(runs, "overrides.evidence_not_placeholder", overrides_checks.evidence_not_placeholder, root)

    # -- validation: the report is complete, explicit, and matches the run record
    for name, fn in (
        ("required_all_present", validation_checks.required_all_present),
        ("no_implicit_pass", validation_checks.no_implicit_pass),
        ("warning_or_failed_propagates_to_status", validation_checks.warning_or_failed_propagates_to_status),
        ("run_record_matches", validation_checks.run_record_matches),
        ("sample_run_not_promoted", validation_checks.sample_run_not_promoted),
    ):
        _run(runs, f"validation.{name}", fn, root)
    # Only a manifest that pins a package version has something to compare with the record.
    if declared_package_pins(manifest):
        _run(runs, "validation.run_environment_matches_declared",
             validation_checks.run_environment_matches_declared, root)

    # -- project-specific answers: execute only when independently attested
    expectations = (manifest.get("validation") or {}).get("expectations", [])
    if isinstance(expectations, list):
        seen_expectation_ids: set[str] = set()
        for index, expectation in enumerate(expectations):
            expectation_id = expectation.get("id") if isinstance(expectation, dict) else index
            if isinstance(expectation_id, str) and expectation_id in seen_expectation_ids:
                result_value = AssertionResult(
                    "failed",
                    f"expectation id {expectation_id!r} is duplicated",
                    {"code": "expectation_id_duplicate"},
                )
                evidence = {"class": "invalid"}
            else:
                result_value, evidence = evaluate_expectation(root, manifest, expectation, execute=not fast)
            if isinstance(expectation_id, str):
                seen_expectation_ids.add(expectation_id)
            check = expectation.get("check") if isinstance(expectation, dict) else None
            args = expectation.get("args") if isinstance(expectation, dict) else None
            report_args = {"check": check, **args} if isinstance(args, dict) else {"check": check}
            runs.append(
                CheckRun(
                    f"expectation.{expectation_id}",
                    result_value,
                    report_args,
                    evidence,
                )
            )

    # -- geodata: read the produced files, do not trust what the manifest says
    outputs_spec = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    _run(runs, "geodata.crs_not_used_for_metrics", geodata_checks.crs_not_used_for_metrics, root)
    for name, path, epsg in _declared_output_paths(manifest):
        if Path(path).suffix.lower() not in GEODATA_SUFFIXES:
            runs.append(
                CheckRun(
                    "geodata.geometry_all_valid",
                    not_testable(
                        f"output {name!r} is {Path(path).suffix or 'extensionless'}, "
                        "which DuckDB Spatial does not read back",
                        code="unsupported_format",
                    ),
                    {"path": path},
                )
            )
            continue
        if fast:
            _skip_fast(runs, "geodata.geometry_all_valid", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=path)
            if epsg:
                _skip_fast(runs, "geodata.dataset_crs_is", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=path, expected=epsg)
            else:
                runs.append(
                    CheckRun(
                        "geodata.dataset_crs_is",
                        not_testable(
                            f"output {name!r} declares no EPSG code in its format string, "
                            "so its real CRS cannot be cross-checked",
                            code="crs_undeclared",
                        ),
                        {"path": path},
                    )
                )
            spec = outputs_spec.get(name) if isinstance(outputs_spec.get(name), dict) else {}
            if isinstance(get_in(manifest, "project", "aoi"), dict) and spec.get("extent") != "global":
                _skip_fast(runs, "geodata.layer_extent_within_aoi", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=path)
            continue
        _run(runs, "geodata.geometry_all_valid", geodata_checks.geometry_all_valid, root, path=path)
        if epsg:
            _run(runs, "geodata.dataset_crs_is", geodata_checks.dataset_crs_is, root, path=path, expected=epsg)
        else:
            runs.append(
                CheckRun(
                    "geodata.dataset_crs_is",
                    not_testable(
                        f"output {name!r} declares no EPSG code in its format string, "
                        "so its real CRS cannot be cross-checked",
                        code="crs_undeclared",
                    ),
                    {"path": path},
                )
            )
        # A declared AOI places every local layer; global layers are exempt.
        spec = outputs_spec.get(name) if isinstance(outputs_spec.get(name), dict) else {}
        if isinstance(get_in(manifest, "project", "aoi"), dict) and spec.get("extent") != "global":
            _run(runs, "geodata.layer_extent_within_aoi", geodata_checks.layer_extent_within_aoi, root, path=path)

    # -- rasters: a declared raster is the grid, type and values it says it is
    has_aoi = isinstance(get_in(manifest, "project", "aoi"), dict)
    for name, _path, _ in _declared_output_paths(manifest, kind="raster"):
        spec = outputs_spec.get(name) or {}
        block = spec.get("raster") if isinstance(spec.get("raster"), dict) else {}
        plan: list[tuple[str, Callable[..., AssertionResult]]] = [
            ("crs_matches_declared", raster_checks.crs_matches_declared),
            ("grid_matches_declared", raster_checks.grid_matches_declared),
            ("nodata_matches_declared", raster_checks.nodata_matches_declared),
            ("dtype_matches_declared", raster_checks.dtype_matches_declared),
        ]
        if "value_range" in block:
            plan.append(("values_within_declared_range", raster_checks.values_within_declared_range))
        if "classes" in block:
            plan.append(("values_are_declared_classes", raster_checks.values_are_declared_classes))
        if has_aoi and spec.get("extent") != "global":
            plan.append(("extent_within_aoi", raster_checks.extent_within_aoi))
        if block.get("cog") is True:
            plan.append(("cog_valid", raster_checks.cog_valid))
        for check_name, fn in plan:
            if fast:
                _skip_fast(runs, f"raster.{check_name}", "skipped in --fast mode; run full `openmapstack verify` before delivery", output=name)
            else:
                _run(runs, f"raster.{check_name}", fn, root, output=name)

    # -- tables: non-spatial outputs are read back as tables, never as geodata
    for name, path, _ in _declared_output_paths(manifest, kind="table"):
        spec = outputs_spec.get(name) or {}
        table = spec.get("table") if isinstance(spec.get("table"), dict) else {}
        _run(runs, "tables.readable", table_checks.readable, root, path=path)
        _run(runs, "tables.not_empty", table_checks.not_empty, root, path=path)
        _run(runs, "tables.columns_declared", table_checks.columns_declared, root, path=path, columns=table.get("columns") or [])
        if table.get("key"):
            _run(runs, "tables.key_unique", table_checks.key_unique, root, path=path, key=table.get("key"))
        if spec.get("downloads"):
            _run(runs, "tables.downloads_consistent", table_checks.downloads_consistent, root, path=path, formats=spec.get("downloads"))

    # -- methodology: scientific guardrails planned whenever declared in manifest
    all_sources = manifest.get("sources") if isinstance(manifest.get("sources"), dict) else {}
    eo_sources = [k for k, s in all_sources.items() if isinstance(s, dict) and isinstance(s.get("observation"), dict)]
    if len(eo_sources) >= 2:
        _run(runs, "methodology.eo_scenes_comparable", methodology_checks.eo_scenes_comparable, root, sources=eo_sources)

    for name, spec in outputs_spec.items():
        if not isinstance(spec, dict):
            continue
        out_path = spec.get("path")
        if isinstance(spec.get("vertical_datum"), dict):
            _run(runs, f"methodology.{name}.vertical_datum_recorded", methodology_checks.vertical_datum_recorded, root, output=name)
        analysis_type = spec.get("analysis_type")
        if analysis_type == "local_spatial_stats" and isinstance(out_path, str):
            if fast:
                _skip_fast(runs, f"methodology.{name}.local_stats_multiplicity_corrected", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=out_path)
            else:
                _run(runs, f"methodology.{name}.local_stats_multiplicity_corrected", methodology_checks.local_stats_multiplicity_corrected, root, path=out_path)
        if analysis_type == "interpolation":
            if fast:
                _skip_fast(runs, f"methodology.{name}.interpolation_uncertainty_paired", "skipped in --fast mode; run full `openmapstack verify` before delivery", output=name)
            else:
                _run(runs, f"methodology.{name}.interpolation_uncertainty_paired", methodology_checks.interpolation_uncertainty_paired, root, output=name)
        disclosure = spec.get("disclosure_control")
        if (isinstance(disclosure, dict) or analysis_type == "trajectory_aggregate") and isinstance(out_path, str):
            disc = disclosure if isinstance(disclosure, dict) else {}
            count_col = disc.get("count_column") or "n_objects"
            min_k = disc.get("min_k", 5)
            if fast:
                _skip_fast(runs, f"methodology.{name}.privacy_k_anonymity", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=out_path, count_column=count_col, min_k=min_k)
            else:
                _run(runs, f"methodology.{name}.privacy_k_anonymity", methodology_checks.privacy_k_anonymity, root, path=out_path, count_column=count_col, min_k=min_k)
        if spec.get("check_metric_units") and isinstance(out_path, str):
            declared_cols = (spec.get("table") or {}).get("columns") if isinstance(spec.get("table"), dict) else None
            if fast:
                _skip_fast(runs, f"geodata.{name}.metric_column_units_explicit", "skipped in --fast mode; run full `openmapstack verify` before delivery", path=out_path)
            else:
                _run(runs, f"geodata.{name}.metric_column_units_explicit", geodata_checks.metric_column_units_explicit, root, path=out_path, declared_columns=declared_cols)

    if "integrations" in manifest:
        _run(runs, "integration.bindings_valid", integration_checks.bindings_valid, root)
        _run(runs, "integration.evidence_matches", integration_checks.evidence_matches, root)

    _run(runs, "credits.declaration_valid", credit_checks.declaration_valid, root)
    _run(runs, "credits.rendered_matches", credit_checks.rendered_matches, root)

    if "findings" in manifest:
        from .checks.findings import artifact_matches
        _run(runs, "findings.artifact_matches", artifact_matches, root)

    # -- presentation and QGIS: the product matches what the manifest claims
    selected_targets = []
    if "delivery" in manifest:
        _run(runs, "delivery.declaration_valid", delivery_checks.declaration_valid, root)
        if runs[-1].result.status == "passed":
            selected_targets = delivery.targets(manifest)
        _run(runs, "presentation.layers_reference_outputs", presentation_checks.layers_reference_outputs, root)
        for target in selected_targets:
            tid = target.get("id")
            if not isinstance(tid, str):
                continue
            _run(runs, f"delivery.{tid}.evidence_matches", delivery_checks.evidence_matches, root, target_id=tid)
            if target.get("kind") in {"dashboard", "observable"}:
                if fast:
                    _skip_fast(runs, f"delivery.{tid}.web_view_loads", "skipped in --fast mode; run full `openmapstack verify` for browser QA", target_id=tid)
                else:
                    _run(runs, f"delivery.{tid}.web_view_loads", delivery_checks.web_view_loads, root, target_id=tid)
    elif get_in(manifest, "presentation", "map", "layers"):
        # A project without `delivery` declares map layers too. Their sources
        # resolve from the manifest alone, so the rule does not wait for
        # PyQGIS and `qgis.layers_match_manifest` (#67).
        _run(runs, "presentation.layers_reference_outputs", presentation_checks.layers_reference_outputs, root)
    if get_in(manifest, "presentation", "tables"):
        _run(runs, "presentation.tables_reference_table_outputs", presentation_checks.tables_reference_table_outputs, root)
        if "delivery" not in manifest:
            _run(runs, "presentation.table_downloads_linked", presentation_checks.table_downloads_linked, root)
        else:
            for target in selected_targets:
                if target.get("kind") in {"dashboard", "observable"}:
                    page = get_in(manifest, "outputs", target.get("output"), "path")
                    if isinstance(page, str):
                        _run(runs, f"delivery.{target['id']}.table_downloads_linked",
                             presentation_checks.table_downloads_linked, root, dashboard=page,
                             allow_identical_copies=target.get("kind") == "observable")
    for name, fn in (
        ("layers_use_semantic_roles", presentation_checks.layers_use_semantic_roles),
        ("controls_match_pipeline", presentation_checks.controls_match_pipeline),
        ("edit_targets_reference_real_sources", presentation_checks.edit_targets_reference_real_sources),
    ):
        if "delivery" not in manifest or name != "layers_use_semantic_roles" or get_in(manifest, "presentation", "map"):
            _run(runs, f"presentation.{name}", fn, root)
    if get_in(manifest, "presentation", "map", "series"):
        _run(runs, "presentation.map_series_shared_breaks", presentation_checks.map_series_shared_breaks, root)
    # The browser check runs for projects that opt into a design-language
    # version (ADR 0007); without a browser it is not_testable, never passed.
    language = get_in(manifest, "presentation", "design_language")
    has_dashboard_target = any(t.get("kind") == "dashboard" for t in selected_targets)
    if language in presentation_checks.DESIGN_LANGUAGES or has_dashboard_target:
        _run(runs, "presentation.dashboard_hooks_static", presentation_checks.dashboard_hooks_static, root)
    if language in presentation_checks.DESIGN_LANGUAGES:
        if fast:
            _skip_fast(runs, "visual.dashboard_loads_in_browser", "skipped in --fast mode; run full `openmapstack verify` for browser QA")
        else:
            _run(runs, "visual.dashboard_loads_in_browser", visual_checks.dashboard_loads_in_browser, root)
    elif language is not None:
        runs.append(CheckRun("visual.dashboard_loads_in_browser", failed(
            f"presentation.design_language {language!r} is not a known version "
            f"{sorted(presentation_checks.DESIGN_LANGUAGES)}", code="design_language_unknown"), {}))
    qgis_targets = [("qgis", "project.qgz")] if "delivery" not in manifest and (root / "project.qgz").is_file() else []
    for target in selected_targets:
        if target.get("kind") == "qgis":
            path = get_in(manifest, "outputs", target.get("output"), "path")
            if isinstance(path, str):
                qgis_targets.append((f"delivery.{target['id']}.qgis", path))
    qgis_runtime_names = {"runtime_load", "layers_match_manifest", "every_declared_layer_renders",
                          "layer_tree_resolves"}
    for prefix, path in qgis_targets:
        for name, fn in (
            ("static_valid", qgis_checks.static_valid),
            ("datasources_portable", qgis_checks.datasources_portable),
            ("styles_declared", qgis_checks.styles_declared),
            ("groups_match_manifest", qgis_checks.groups_match_manifest),
            ("every_layer_declares_crs", qgis_checks.every_layer_declares_crs),
            ("layer_crs_matches_data", qgis_checks.layer_crs_matches_data),
            ("layer_ids_survive_load", qgis_checks.layer_ids_survive_load),
            ("runtime_load", qgis_checks.runtime_load),
            ("layer_tree_resolves", qgis_checks.layer_tree_resolves),
            ("layers_match_manifest", qgis_checks.layers_match_manifest),
            ("every_declared_layer_renders", qgis_checks.every_declared_layer_renders),
        ):
            extra = {"path": path} if prefix != "qgis" else {}
            if fast and name in qgis_runtime_names:
                _skip_fast(runs, f"{prefix}.{name}", "skipped in --fast mode; run full `openmapstack verify` for PyQGIS runtime checks", **extra)
            else:
                _run(runs, f"{prefix}.{name}", fn, root, **extra)
    if language not in presentation_checks.DESIGN_LANGUAGES and "delivery" in manifest and get_in(manifest, "presentation", "primary_view") == "map":
        for target in selected_targets:
            if target.get("kind") == "dashboard":
                path = get_in(manifest, "outputs", target.get("output"), "path")
                if isinstance(path, str):
                    if fast:
                        _skip_fast(runs, f"delivery.{target['id']}.dashboard_loads_in_browser", "skipped in --fast mode; run full `openmapstack verify` for browser QA", dashboard=path)
                    else:
                        _run(runs, f"delivery.{target['id']}.dashboard_loads_in_browser",
                             visual_checks.dashboard_loads_in_browser, root, dashboard=path)

    # -- metamorphic relations: declared invariants under controlled perturbation
    relations = get_in(manifest, "validation", "metamorphic")
    if relations is not None:
        _run(runs, "metamorphic.declarations_valid", metamorphic_checks.declarations_valid, root)
        if metamorphic and isinstance(relations, list):
            progress.phase("running metamorphic relations", "one isolated pipeline run per relation")
            for raw in relations:
                relation_id = raw.get("id") if isinstance(raw, dict) else None
                if not isinstance(relation_id, str) or not relation_id:
                    continue
                _run(
                    runs,
                    f"metamorphic.{relation_id}",
                    metamorphic_checks.relation_holds,
                    root,
                    id=relation_id,
                    forbidden_fragments=list(forbidden_fragments),
                )

    # -- reproducibility
    _run(runs, "rerun.no_chat_dependency", rerun_checks.no_chat_dependency, root)
    if rerun:
        _verify_clean_rerun(
            result,
            root,
            manifest,
            timeout_s=rerun_timeout_s,
            forbidden_fragments=forbidden_fragments,
            progress=progress,
        )

    return result


def _verify_clean_rerun(
    result: VerifyResult,
    root: Path,
    manifest: dict[str, Any],
    *,
    timeout_s: float,
    forbidden_fragments: Sequence[str],
    progress: Progress,
) -> None:
    """Rebuild the project from source and compare, then discard the copy."""
    rerun_root = Path(tempfile.mkdtemp(prefix="openmapstack-verify-rerun-"))
    try:
        result.rerun_evidence = perform_clean_rerun(
            root, rerun_root, timeout_s, forbidden_fragments=forbidden_fragments, progress=progress
        )
        if result.rerun_evidence.get("status") == "passed":
            progress.phase("comparing outputs", "the rebuilt workspace against the project")
        else:
            progress.phase("recording the failed rerun", f"it stopped at stage {result.rerun_evidence.get('stage')}")
        runs = result.checks
        _run(
            runs,
            "rerun.clean_execution_succeeded",
            rerun_checks.clean_execution_succeeded,
            root,
            rerun_workspace=str(rerun_root),
        )
        outputs = [
            path
            for _, path, _ in _declared_output_paths(manifest)
            if Path(path).suffix.lower() in GEODATA_SUFFIXES
        ]
        if outputs:
            _run(
                runs,
                "rerun.outputs_semantically_equal",
                rerun_checks.outputs_semantically_equal,
                root,
                rerun_workspace=str(rerun_root),
                paths=outputs,
            )
        # Undeclared-kind GeoTIFFs keep their comparison; declared rasters join it.
        rasters = [
            path
            for _, path, _ in _declared_output_paths(manifest)
            if Path(path).suffix.lower() in RASTER_SUFFIXES
        ] + [path for _, path, _ in _declared_output_paths(manifest, kind="raster")]
        if rasters:
            _run(
                runs,
                "rerun.rasters_semantically_equal",
                rerun_checks.rasters_semantically_equal,
                root,
                rerun_workspace=str(rerun_root),
                paths=rasters,
            )
        # Tables are not geodata: compare them, and their downloads, by value.
        outputs_spec = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
        tables: list[str] = []
        for name, path, _ in _declared_output_paths(manifest, kind="table"):
            formats = (outputs_spec.get(name) or {}).get("downloads")
            formats = [f for f in formats if isinstance(f, str)] if isinstance(formats, list) else []
            for relative in [path, *table_checks.download_paths(path, formats).values()]:
                if relative not in tables:
                    tables.append(relative)
        if tables:
            _run(
                runs,
                "rerun.tables_semantically_equal",
                rerun_checks.tables_semantically_equal,
                root,
                rerun_workspace=str(rerun_root),
                paths=tables,
            )
        _run(
            runs,
            "rerun.validation_report_reproducible",
            rerun_checks.validation_report_reproducible,
            root,
            rerun_workspace=str(rerun_root),
        )
        immutable = _immutable_input_paths(root)
        if immutable:
            _run(
                runs,
                "overrides.source_files_byte_identical",
                overrides_checks.source_files_byte_identical,
                root,
                rerun_workspace=str(rerun_root),
                paths=immutable,
            )
    finally:
        shutil.rmtree(rerun_root, ignore_errors=True)
