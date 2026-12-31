"""Promptfoo Python assertions for OpenMapStack projects + interactive map capture.

Called by Promptfoo (`type: python`, `value: file://assert_openmapstack.py:...`)
before `copy_working_dir` cleans up each trial's temporary workspace:

1. ``grade_openmapstack`` grades the produced workspace with OpenMapStack's
   authoritative check API (`openmapstack.api.run_check` + case assertions from
   `evals/cases/<case_id>/expected.yaml`), preserving the four-state status
   vocabulary (`passed | failed | warning | not_testable` — `not_testable` is
   never counted as `passed`).
2. Captures the trial's interactive dashboard HTML (and companion static web
   assets, GeoJSON outputs, `project.yaml`, and validation report) into
   ``evals/results/promptfoo/<run_id>/captures/<capture_id>/`` so
   ``render_map_comparison.py`` can render every model/arm side by side.
3. ``assert_dashboard_present`` checks that an interactive HTML dashboard/map
   was generated and captured.
4. ``assert_skill_routing`` verifies skill usage discipline across `with-skill`
   and `plain` arms using Promptfoo / provider metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.integrations.langsmith import inline_assets  # noqa: E402
from openmapstack.api import run_check  # noqa: E402
from openmapstack.collection import collection_skill_names  # noqa: E402
from openmapstack.checks.project import load_project_yaml  # noqa: E402

SKIP_DIRS = {".agents", ".claude", ".git", ".venv", "venv", "node_modules", "__pycache__"}
WEB_EXTENSIONS = {".html", ".htm", ".js", ".mjs", ".css", ".geojson", ".json", ".csv", ".tsv", ".png", ".jpg", ".jpeg", ".svg", ".webp"}
MAX_COPY_BYTES = 15_000_000
MAX_PREVIEW_FEATURES = 40
MAX_PREVIEW_GEOJSON = 12


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-").lower()
    return cleaned[:64] or "trial"


def _provider_label(context: dict[str, Any]) -> str:
    provider = context.get("provider")
    if isinstance(provider, dict):
        return str(provider.get("label") or provider.get("id") or "unknown")
    if hasattr(provider, "label") and getattr(provider, "label"):
        return str(getattr(provider, "label"))
    if hasattr(provider, "id"):
        pid = getattr(provider, "id")
        return str(pid() if callable(pid) else pid)
    return "unknown"


def _provider_id(context: dict[str, Any]) -> str:
    provider = context.get("provider")
    if isinstance(provider, dict):
        return str(provider.get("id") or "")
    if hasattr(provider, "id"):
        pid = getattr(provider, "id")
        return str(pid() if callable(pid) else pid)
    return ""


def _extract_metadata(context: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    pr = context.get("providerResponse")
    if isinstance(pr, dict) and isinstance(pr.get("metadata"), dict):
        meta.update(pr["metadata"])
    if isinstance(context.get("metadata"), dict):
        meta.update(context["metadata"])
    return meta


def _resolve_working_dir(context: dict[str, Any]) -> Path | None:
    meta = _extract_metadata(context)
    for key in ("workingDir", "working_dir", "workspace"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            path = Path(val)
            if path.exists():
                return path.resolve()
    vars_map = context.get("vars") or {}
    for key in ("working_dir", "workspace"):
        val = vars_map.get(key)
        if isinstance(val, str) and val.strip():
            path = Path(val)
            if path.exists():
                return path.resolve()
    return None


def _infer_arm(context: dict[str, Any], working_dir: Path | None) -> str:
    meta = _extract_metadata(context)
    if isinstance(meta.get("arm"), str) and meta["arm"]:
        return str(meta["arm"])
    label = _provider_label(context).lower()
    if "plain" in label or "no skill" in label or "no-skill" in label:
        return "plain"
    if working_dir is not None and (working_dir / ".agents" / "skills").is_dir():
        return "with-skill"
    if working_dir is not None and (working_dir / ".claude" / "skills").is_dir():
        return "with-skill"
    return "plain"


def _run_id(context: dict[str, Any]) -> str:
    meta = _extract_metadata(context)
    raw = os.environ.get("OPENMAPSTACK_PF_RUN_ID") or meta.get("envRunId") or "latest"
    return _slugify(str(raw))


def _captures_root(context: dict[str, Any]) -> Path:
    custom = os.environ.get("OPENMAPSTACK_PF_CAPTURES_DIR")
    if custom:
        return Path(custom).resolve()
    return (ROOT / "evals/results/promptfoo" / _run_id(context) / "captures").resolve()


def _capture_id(case_id: str, label: str, working_dir: Path | None) -> str:
    digest_input = f"{case_id}|{label}|{working_dir or ''}"
    short_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:10]
    return f"{_slugify(case_id)}__{_slugify(label)}__{short_hash}"


def _find_dashboard(workspace: Path) -> Path | None:
    preferred = workspace / "dashboard.html"
    if preferred.is_file():
        return preferred
    candidates: list[Path] = []
    for path in sorted(workspace.rglob("*.html")):
        rel = path.relative_to(workspace)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        candidates.append(path)
    if not candidates:
        return None
    # Prefer root-level or map/dashboard-named HTML files.
    def _rank(p: Path) -> tuple[int, int, str]:
        name = p.name.lower()
        depth = len(p.relative_to(workspace).parts)
        score = 0
        if "dashboard" in name:
            score -= 4
        if "map" in name:
            score -= 3
        if name == "index.html":
            score -= 2
        return (score, depth, str(p))

    candidates.sort(key=_rank)
    return candidates[0]


def _resolve_output_references(value: Any, project_path: Path) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_output_references(v, project_path) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_output_references(v, project_path) for v in value]
    if isinstance(value, str) and value.startswith(("$OUTPUT:", "$DELIVERY:")):
        project = load_project_yaml(project_path) or {}
        if value.startswith("$DELIVERY:"):
            from openmapstack.delivery import targets

            target_id = value.removeprefix("$DELIVERY:")
            selected = [t for t in targets(project) if t.get("id") == target_id]
            if len(selected) != 1 or not isinstance(selected[0].get("output"), str):
                raise ValueError(f"delivery target {target_id!r} must have one declared output binding")
            output_id = selected[0]["output"]
        else:
            output_id = value.removeprefix("$OUTPUT:")
        outputs = project.get("outputs") or {}
        output = outputs.get(output_id) if isinstance(outputs, dict) else None
        path = output.get("path") if isinstance(output, dict) else None
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"output {output_id!r} has no declared path in project.yaml")
        rel = Path(path)
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"output {output_id!r} path must stay inside project: {path}")
        return path
    return value


def _load_source_hashes(case_id: str, context: dict[str, Any]) -> dict[str, str]:
    vars_map = context.get("vars") or {}
    for key in ("with_skill_dir", "plain_dir"):
        raw = vars_map.get(key)
        if isinstance(raw, str) and raw:
            pf_dir = Path(__file__).resolve().parent
            candidate = (pf_dir / raw).resolve().parent / "source-hashes.json"
            if candidate.is_file():
                return json.loads(candidate.read_text(encoding="utf-8"))
    fallback = ROOT / "evals/results/promptfoo/workspaces" / case_id / "source-hashes.json"
    if fallback.is_file():
        return json.loads(fallback.read_text(encoding="utf-8"))
    return {}


def _evaluate_case(case_id: str, workspace: Path, source_hashes: dict[str, str]) -> dict[str, Any]:
    case_path = ROOT / "evals/cases" / case_id / "expected.yaml"
    if not case_path.is_file():
        return {
            "case_id": case_id,
            "error": f"case expected.yaml not found: {case_path}",
            "checks": [],
            "counts": {"passed": 0, "failed": 0, "warning": 0, "not_testable": 0, "skipped_rerun": 0},
        }
    case_def = yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}
    entries = list(case_def.get("assertions") or [])

    results: list[dict[str, Any]] = []
    counts = {"passed": 0, "failed": 0, "warning": 0, "not_testable": 0, "skipped_rerun": 0}
    hard_failed = 0
    hard_passed = 0
    hard_not_testable = 0

    for entry in entries:
        modes = entry.get("modes")
        # Include unscoped assertions plus assertions scoped to live/fixture
        # (skip visual-only checks that require Playwright/PyQGIS unless present).
        if modes and "live" not in modes and "fixture" not in modes:
            continue

        name = str(entry["assert"])
        raw_args = dict(entry.get("args") or {})
        hard_gate = bool(entry.get("hard_gate", True))

        # Promptfoo does not execute OpenMapStack's separate clean-rerun sandbox.
        if raw_args.get("rerun_workspace") == "$RERUN":
            counts["skipped_rerun"] += 1
            results.append(
                {
                    "check": name,
                    "status": "not_testable",
                    "code": "clean_rerun_not_executed",
                    "detail": "Clean rerun is not executed inside Promptfoo; run `evals/run.py` for full clean-rerun certification.",
                    "hard_gate": False,
                    "dimension": "rerun_success",
                }
            )
            continue

        if raw_args.get("hashes_before") == "$SOURCE_HASHES":
            if source_hashes:
                raw_args["hashes_before"] = source_hashes
                raw_args["require_complete_tree"] = True
            else:
                counts["not_testable"] += 1
                results.append(
                    {
                        "check": name,
                        "status": "not_testable",
                        "code": "missing_source_hashes",
                        "detail": "source-hashes.json not found; run prepare_workspaces.py first.",
                        "hard_gate": hard_gate,
                        "dimension": "override_handling",
                    }
                )
                if hard_gate:
                    hard_not_testable += 1
                continue

        # Avoid writing renders outside the workspace temp dir.
        if "render_png" in raw_args and str(raw_args["render_png"]).startswith(".."):
            raw_args["render_png"] = str((workspace / ".promptfoo-qgis-render.png").resolve())

        try:
            resolved_args = _resolve_output_references(raw_args, workspace)
        except ValueError as exc:
            record = {
                "check": name,
                "status": "failed",
                "code": "output_reference_invalid",
                "detail": str(exc),
                "hard_gate": hard_gate,
                "dimension": name.split(".")[0],
            }
        else:
            api_rec = run_check(name, workspace, resolved_args)
            record = {
                "check": name,
                "status": api_rec["status"],
                "code": api_rec.get("code"),
                "detail": api_rec.get("detail", ""),
                "hard_gate": hard_gate,
                "dimension": api_rec.get("dimension", "other"),
                "data": api_rec.get("data") or {},
            }

        status = record["status"]
        counts[status] = counts.get(status, 0) + 1
        if hard_gate:
            if status == "passed":
                hard_passed += 1
            elif status == "failed":
                hard_failed += 1
            elif status == "not_testable":
                hard_not_testable += 1
        results.append(record)

    # Also run static dashboard HTML hooks pre-check when a dashboard exists so
    # broken basemap/DOM wiring is surfaced even without Chromium.
    if (workspace / "dashboard.html").is_file() and not any(
        r["check"] == "presentation.dashboard_hooks_static" for r in results
    ):
        hook_rec = run_check("presentation.dashboard_hooks_static", workspace, {})
        results.append(
            {
                "check": "presentation.dashboard_hooks_static",
                "status": hook_rec["status"],
                "code": hook_rec.get("code"),
                "detail": hook_rec.get("detail", ""),
                "hard_gate": False,
                "dimension": hook_rec.get("dimension", "presentation_contract"),
                "data": hook_rec.get("data") or {},
            }
        )
        counts[hook_rec["status"]] = counts.get(hook_rec["status"], 0) + 1

    # Inspect basemap presence heuristically for visual comparison metadata.
    dashboard = _find_dashboard(workspace)
    basemap_signal = _inspect_dashboard_signals(dashboard) if dashboard else {}

    evaluated = hard_passed + hard_failed
    # Never count not_testable as passed.
    score = round(hard_passed / evaluated, 4) if evaluated > 0 else 0.0
    passed_all = hard_failed == 0 and hard_passed > 0

    return {
        "case_id": case_id,
        "passed": passed_all,
        "score": score,
        "hard_passed": hard_passed,
        "hard_failed": hard_failed,
        "hard_not_testable": hard_not_testable,
        "counts": counts,
        "checks": results,
        "dashboard_signals": basemap_signal,
    }


def _inspect_dashboard_signals(dashboard: Path) -> dict[str, Any]:
    try:
        html = dashboard.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lower = html.lower()
    has_maplibre = "maplibre" in lower
    has_leaflet = "leaflet" in lower
    has_basemap_tiles = any(
        token in lower
        for token in (
            "tile.openstreetmap.org",
            "basemaps.cartocdn.com",
            "tiles.openfreemap.org",
            "tiles.goplex.ee",
            "maaamet.ee",
            "protomaps",
            "pmtiles",
            "tms",
            "wms",
            '"type": "raster"',
            "'type': 'raster'",
            "type:'raster'",
            'type:"raster"',
            '"type": "vector"',
            "'type': 'vector'",
            "l.tilelayer",
        )
    ) or bool(re.search(r"style\s*:\s*['\"]https?://", lower)) or bool(
        re.search(r"https?://[^\s\"'<>]*(?:tiles\.|/styles/|\{z\}/\{x\}/\{y\})", lower)
    )
    return {
        "bytes": dashboard.stat().st_size,
        "has_maplibre": has_maplibre,
        "has_leaflet": has_leaflet,
        "has_basemap_tiles": has_basemap_tiles,
        "has_oms_view_metadata": 'id="openmapstack-view"' in html or "id='openmapstack-view'" in html,
        "has_provenance_hook": "data-openmapstack-provenance" in html,
    }


def _extract_geojson_summaries(workspace: Path) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    # Prefer derived outputs first, then any other non-source geojson.
    geojson_paths: list[Path] = []
    for path in sorted(workspace.rglob("*.geojson")):
        rel = path.relative_to(workspace)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel.parts[:2] == ("data", "source"):
            continue
        geojson_paths.append(path)

    for path in geojson_paths[:MAX_PREVIEW_GEOJSON]:
        if path.stat().st_size > MAX_COPY_BYTES:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
            continue
        features = payload.get("features") or []
        if not isinstance(features, list):
            continue
        rows = [
            {"feature_id": feat.get("id"), **(feat.get("properties") or {})}
            for feat in features[:MAX_PREVIEW_FEATURES]
            if isinstance(feat, dict)
        ]
        summaries.append(
            {
                "path": path.relative_to(workspace).as_posix(),
                "count": len(features),
                "truncated": len(features) > MAX_PREVIEW_FEATURES,
                "rows": rows,
            }
        )
    return summaries


def _capture_workspace(
    workspace: Path,
    capture_dir: Path,
    *,
    capture_id: str,
    case_id: str,
    label: str,
    provider_id: str,
    arm: str,
    output: str,
    evaluation: dict[str, Any],
    metadata: dict[str, Any],
) -> dict[str, Any]:
    if capture_dir.exists():
        shutil.rmtree(capture_dir)
    site_dir = capture_dir / "site"
    site_dir.mkdir(parents=True, exist_ok=True)

    copied_files: list[str] = []
    for path in sorted(workspace.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(workspace)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.suffix.lower() not in WEB_EXTENSIONS and path.name not in {"project.yaml", "pipeline.py"}:
            continue
        if path.stat().st_size > MAX_COPY_BYTES:
            continue
        dest = site_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        copied_files.append(rel.as_posix())

    dashboard = _find_dashboard(workspace)
    dashboard_rel = dashboard.relative_to(workspace).as_posix() if dashboard else None
    dashboard_inlined_rel: str | None = None
    if dashboard is not None:
        try:
            inlined = inline_assets(dashboard.read_text(encoding="utf-8", errors="replace"), workspace)
            inlined_path = capture_dir / "dashboard_inlined.html"
            inlined_path.write_text(inlined, encoding="utf-8")
            dashboard_inlined_rel = "dashboard_inlined.html"
        except Exception:  # noqa: BLE001 - best-effort srcdoc fallback
            dashboard_inlined_rel = None

    geojson_tables = _extract_geojson_summaries(workspace)

    record = {
        "schema": "openmapstack-promptfoo-capture/v1",
        "capture_id": capture_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "case_id": case_id,
        "provider_label": label,
        "provider_id": provider_id,
        "arm": arm,
        "working_dir": str(workspace),
        "dashboard_relpath": dashboard_rel,
        "dashboard_inlined": dashboard_inlined_rel,
        "copied_files": copied_files,
        "geojson_tables": geojson_tables,
        "skills_used": _detect_skills_used(metadata),
        "output_preview": str(output or "")[:4000],
        "evaluation": evaluation,
    }
    (capture_dir / "capture.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def _detect_skills_used(metadata: dict[str, Any], root: Path = ROOT) -> list[str]:
    found: list[str] = []
    known_skills = collection_skill_names(root)
    for key in ("skillsUsed", "skills_used"):
        val = metadata.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item not in found:
                    found.append(item)
    # Promptfoo's openai:codex-sdk / claude-agent-sdk / opencode:sdk populate
    # `metadata.skillCalls` as [{name, path, source}, ...].
    skill_calls = metadata.get("skillCalls") or metadata.get("skill_calls") or []
    if isinstance(skill_calls, list):
        for entry in skill_calls:
            if isinstance(entry, dict):
                name = entry.get("name")
                if isinstance(name, str) and name and name not in found:
                    found.append(name)
            elif isinstance(entry, str) and entry and entry not in found:
                found.append(entry)
    tool_calls = metadata.get("toolCalls") or metadata.get("tool_calls") or []
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            name = str(call.get("name") or "")
            args = call.get("arguments") or call.get("input") or {}
            if name.lower() == "skill" and isinstance(args, dict):
                skill = args.get("skill") or args.get("name")
                if isinstance(skill, str) and skill not in found:
                    found.append(skill)
            blob = json.dumps(call, default=str)
            for known in known_skills:
                if f"{known}/SKILL.md" in blob and known not in found:
                    found.append(known)
    return found


def grade_openmapstack(output: str, context: dict[str, Any]) -> dict[str, Any]:
    """Primary Promptfoo assertion: grade workspace via OpenMapStack checks & capture map."""
    vars_map = context.get("vars") or {}
    case_id = str(vars_map.get("case_id") or "001-basic-spatial-analysis")
    label = _provider_label(context)
    provider_id = _provider_id(context)
    meta = _extract_metadata(context)
    working_dir = _resolve_working_dir(context)
    arm = _infer_arm(context, working_dir)

    if working_dir is None or not working_dir.is_dir():
        return {
            "pass": False,
            "score": 0.0,
            "reason": (
                "No workspace directory found in provider response metadata.workingDir. "
                "Use `openai:codex-sdk` with `copy_working_dir: true` or one of the OpenMapStack providers."
            ),
        }

    source_hashes = _load_source_hashes(case_id, context)
    evaluation = _evaluate_case(case_id, working_dir, source_hashes)

    capture_id = _capture_id(case_id, label, working_dir)
    capture_dir = _captures_root(context) / capture_id
    capture = _capture_workspace(
        working_dir,
        capture_dir,
        capture_id=capture_id,
        case_id=case_id,
        label=label,
        provider_id=provider_id,
        arm=arm,
        output=output,
        evaluation=evaluation,
        metadata=meta,
    )

    hard_passed = evaluation["hard_passed"]
    hard_failed = evaluation["hard_failed"]
    hard_nt = evaluation["hard_not_testable"]
    failing = [c["check"] for c in evaluation["checks"] if c["status"] == "failed"][:6]
    fail_note = f" Failed: {', '.join(failing)}" if failing else ""
    nt_note = f", {hard_nt} not_testable" if hard_nt else ""
    dash_note = f"dashboard={capture['dashboard_relpath']}" if capture["dashboard_relpath"] else "dashboard=MISSING"

    return {
        "pass": bool(evaluation["passed"]),
        "score": float(evaluation["score"]),
        "reason": (
            f"OpenMapStack {case_id}: {hard_passed}/{hard_passed + hard_failed} hard checks passed"
            f"{nt_note}; {dash_note}.{fail_note} [oms-capture:{capture_id}]"
        ),
        "namedScores": {
            "oms_hard_passed": hard_passed,
            "oms_hard_failed": hard_failed,
            "oms_not_testable": hard_nt,
            "oms_pass_rate": float(evaluation["score"]),
        },
    }


def assert_dashboard_present(output: str, context: dict[str, Any]) -> dict[str, Any]:
    """Verify an interactive HTML dashboard/map was produced for visual comparison."""
    working_dir = _resolve_working_dir(context)
    if working_dir is None or not working_dir.is_dir():
        return {"pass": False, "score": 0.0, "reason": "No workspace directory available."}
    dashboard = _find_dashboard(working_dir)
    if dashboard is None:
        return {
            "pass": False,
            "score": 0.0,
            "reason": "No interactive HTML dashboard or map file found in workspace.",
        }
    signals = _inspect_dashboard_signals(dashboard)
    has_map_engine = bool(signals.get("has_maplibre") or signals.get("has_leaflet"))
    has_basemap = bool(signals.get("has_basemap_tiles"))
    rel = dashboard.relative_to(working_dir).as_posix()
    if not has_map_engine:
        return {
            "pass": False,
            "score": 0.25,
            "reason": f"Found {rel} ({signals.get('bytes', 0)} B), but no MapLibre or Leaflet interactive map detected.",
        }
    if not has_basemap:
        return {
            "pass": False,
            "score": 0.5,
            "reason": f"Found {rel} with map library, but no tiled basemap source detected (missing regional/OSM basemap).",
        }
    return {
        "pass": True,
        "score": 1.0,
        "reason": f"Interactive map dashboard ready: {rel} ({signals.get('bytes', 0)} B, basemap detected).",
    }


def assert_skill_routing(output: str, context: dict[str, Any]) -> dict[str, Any]:
    """Verify skill usage discipline across with-skill and plain arms."""
    working_dir = _resolve_working_dir(context)
    arm = _infer_arm(context, working_dir)
    meta = _extract_metadata(context)
    skills = _detect_skills_used(meta)

    if arm == "plain":
        if skills:
            return {
                "pass": False,
                "score": 0.0,
                "reason": f"Plain baseline unexpectedly used skills: {', '.join(skills)}",
            }
        return {
            "pass": True,
            "score": 1.0,
            "reason": "Plain control arm ran without OpenMapStack skills as expected.",
        }

    if skills:
        return {
            "pass": True,
            "score": 1.0,
            "reason": f"Used OpenMapStack skill(s): {', '.join(skills)}.",
        }
    # Codex SDK sometimes does not expose raw command items unless streaming is
    # enabled; distinguish missing telemetry from a verified routing miss.
    return {
        "pass": False,
        "score": 0.0,
        "reason": (
            "No OpenMapStack SKILL.md read or Skill tool call observed in provider metadata "
            "(ensure `enable_streaming: true` for openai:codex-sdk)."
        ),
    }
