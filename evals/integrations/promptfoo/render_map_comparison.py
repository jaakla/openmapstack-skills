#!/usr/bin/env python3
"""Render an interactive visual map comparison dashboard from Promptfoo results.

Promptfoo's built-in web UI (`promptfoo view`) renders text, JSON, Markdown, and
static images, but does not embed interactive HTML/MapLibre/Leaflet dashboards.
This script joins Promptfoo's ``results.json`` (model, arm, pass/fail, cost,
latency, tokens, assertions) with the captured interactive dashboards and
GeoJSON outputs from ``assert_openmapstack.py`` (plus optional independent
reference dashboards from ``prepare_workspaces.py``) and produces a standalone
visual comparison page:

  - Side-by-side grid of live interactive maps (`<iframe>` per model/arm/reference)
  - Full-screen 2-up comparison dialog (pick any two runs or Actual vs Reference)
  - Automatic GeoJSON preview map & attribute table fallback when a model fails
    to produce a working HTML dashboard
  - Per-card OpenMapStack check breakdown (`passed / failed / warning / not_testable`),
    skill-routing status, cost, latency, and token metrics
  - Optional ``--serve`` local HTTP server so relative ``fetch()`` requests inside
    agent-generated dashboards work cleanly without ``file://`` CORS issues
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.integrations.langsmith import inline_assets  # noqa: E402

CAPTURE_MARKER_RE = re.compile(r"\[oms-capture:([a-zA-Z0-9._-]+)\]")


def _extract_capture_id(row: dict[str, Any]) -> str | None:
    grading = row.get("gradingResult") or {}
    components = grading.get("componentResults") or []
    for comp in components:
        reason = str(comp.get("reason") or "")
        match = CAPTURE_MARKER_RE.search(reason)
        if match:
            return match.group(1)
    reason = str(grading.get("reason") or "")
    match = CAPTURE_MARKER_RE.search(reason)
    return match.group(1) if match else None


def _load_promptfoo_rows(results_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw = json.loads(results_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("results"), dict):
        inner = raw["results"]
        rows = inner.get("results") or []
        meta = {
            "eval_id": raw.get("evalId"),
            "timestamp": inner.get("timestamp") or raw.get("timestamp"),
            "stats": inner.get("stats") or {},
            "config_description": ((raw.get("config") or {}).get("description")) or "",
        }
        return meta, rows
    if isinstance(raw, dict) and isinstance(raw.get("results"), list):
        return {"stats": raw.get("stats") or {}}, raw["results"]
    raise ValueError(f"Unrecognized Promptfoo results.json structure in {results_path}")


def _copy_site_tree(src_site: Path, dst_site: Path) -> None:
    if dst_site.exists():
        shutil.rmtree(dst_site)
    shutil.copytree(src_site, dst_site)


def _reference_entry(case_id: str, workspaces_dir: Path, out_dir: Path) -> dict[str, Any] | None:
    ref_dir = workspaces_dir / case_id / "reference"
    dashboard = ref_dir / "dashboard.html"
    if not dashboard.is_file():
        return None
    slug = f"ref__{case_id}"
    dst_site = out_dir / "artifacts" / slug
    _copy_site_tree(ref_dir, dst_site)
    inlined: str | None = None
    try:
        inlined = inline_assets(dashboard.read_text(encoding="utf-8", errors="replace"), ref_dir)
    except Exception:  # noqa: BLE001
        inlined = None

    tables: list[dict[str, Any]] = []
    derived = ref_dir / "data" / "derived"
    if derived.is_dir():
        for gj in sorted(derived.glob("*.geojson"))[:12]:
            try:
                fc = json.loads(gj.read_text(encoding="utf-8"))
                feats = fc.get("features") or []
                tables.append(
                    {
                        "path": gj.relative_to(ref_dir).as_posix(),
                        "count": len(feats),
                        "truncated": len(feats) > 40,
                        "rows": [
                            {"feature_id": f.get("id"), **(f.get("properties") or {})}
                            for f in feats[:40]
                            if isinstance(f, dict)
                        ],
                    }
                )
            except (OSError, json.JSONDecodeError):
                continue

    return {
        "id": slug,
        "kind": "reference",
        "case_id": case_id,
        "label": "Reference · Deterministic Fixture",
        "provider_id": "openmapstack:reference",
        "arm": "reference",
        "passed": True,
        "score": 1.0,
        "cost": 0.0,
        "latency_ms": 0,
        "tokens": 0,
        "skills_used": ["open-map-stack"],
        "dashboard_url": f"artifacts/{slug}/dashboard.html",
        "dashboard_inlined": inlined,
        "dashboard_signals": {"has_basemap_tiles": True, "has_maplibre": True},
        "checks": [],
        "counts": {"passed": 0, "failed": 0, "warning": 0, "not_testable": 0},
        "assertions": [],
        "geojson_tables": tables,
        "output_preview": "Independent deterministic fixture reference generated from evals/fixtures/reference_pipeline.",
        "error": None,
    }


def build_comparison(
    results_path: Path,
    *,
    captures_dir: Path,
    out_dir: Path,
    workspaces_dir: Path | None = None,
) -> Path:
    meta, rows = _load_promptfoo_rows(results_path)
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = out_dir / "artifacts"
    if artifacts_dir.exists():
        shutil.rmtree(artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    # Index all capture.json files as fallback lookup if a row lacks the marker.
    captures_by_id: dict[str, tuple[Path, dict[str, Any]]] = {}
    if captures_dir.is_dir():
        for cap_json in sorted(captures_dir.glob("*/capture.json")):
            try:
                data = json.loads(cap_json.read_text(encoding="utf-8"))
                cid = str(data.get("capture_id") or cap_json.parent.name)
                captures_by_id[cid] = (cap_json.parent, data)
            except (OSError, json.JSONDecodeError):
                continue

    entries: list[dict[str, Any]] = []
    seen_cases: set[str] = set()

    for idx, row in enumerate(rows):
        provider_obj = row.get("provider") or {}
        if isinstance(provider_obj, dict):
            label = str(provider_obj.get("label") or provider_obj.get("id") or f"provider-{idx}")
            provider_id = str(provider_obj.get("id") or "")
        else:
            label = str(provider_obj)
            provider_id = label

        vars_map = row.get("vars") or {}
        case_id = str(vars_map.get("case_id") or "unknown-case")
        seen_cases.add(case_id)

        capture_id = _extract_capture_id(row)
        cap_dir: Path | None = None
        cap_data: dict[str, Any] = {}
        if capture_id and capture_id in captures_by_id:
            cap_dir, cap_data = captures_by_id[capture_id]
        else:
            # Fallback: match by (case_id, provider_label).
            for cid, (cdir, cdata) in captures_by_id.items():
                if cdata.get("case_id") == case_id and cdata.get("provider_label") == label:
                    capture_id = cid
                    cap_dir, cap_data = cdir, cdata
                    break

        slug = f"run_{idx:03d}_{re.sub(r'[^a-zA-Z0-9._-]+', '-', label).strip('-').lower()[:48]}"
        dashboard_url: str | None = None
        dashboard_inlined: str | None = None

        if cap_dir is not None:
            src_site = cap_dir / "site"
            if src_site.is_dir():
                dst_site = artifacts_dir / slug
                _copy_site_tree(src_site, dst_site)
                dash_rel = cap_data.get("dashboard_relpath")
                if isinstance(dash_rel, str) and (dst_site / dash_rel).is_file():
                    dashboard_url = f"artifacts/{slug}/{dash_rel}"
            inlined_name = cap_data.get("dashboard_inlined")
            if isinstance(inlined_name, str) and (cap_dir / inlined_name).is_file():
                dashboard_inlined = (cap_dir / inlined_name).read_text(encoding="utf-8", errors="replace")

        grading = row.get("gradingResult") or {}
        components = [
            {
                "metric": ((c.get("assertion") or {}).get("metric") or (c.get("assertion") or {}).get("type") or "assert"),
                "pass": bool(c.get("pass")),
                "score": c.get("score"),
                "reason": str(c.get("reason") or ""),
            }
            for c in (grading.get("componentResults") or [])
            if isinstance(c, dict)
        ]

        response = row.get("response") or {}
        token_usage = response.get("tokenUsage") or {}
        evaluation = cap_data.get("evaluation") or {}
        full_output = str(response.get("output") or cap_data.get("output_preview") or "")
        prompt_obj = row.get("prompt") or {}
        prompt_text = str(prompt_obj.get("raw") or "") if isinstance(prompt_obj, dict) else ""

        entries.append(
            {
                "id": slug,
                "kind": "trial",
                "case_id": case_id,
                "label": label,
                "provider_id": provider_id,
                "arm": cap_data.get("arm") or ("plain" if "plain" in label.lower() else "with-skill"),
                "passed": bool(row.get("success")),
                "score": float(row.get("score") or 0.0),
                "cost": float(row.get("cost") or response.get("cost") or 0.0),
                "latency_ms": int(row.get("latencyMs") or 0),
                "tokens": int(token_usage.get("total") or 0),
                "skills_used": cap_data.get("skills_used") or [],
                "dashboard_url": dashboard_url,
                "dashboard_inlined": dashboard_inlined,
                "dashboard_signals": evaluation.get("dashboard_signals") or {},
                "checks": evaluation.get("checks") or [],
                "counts": evaluation.get("counts") or {},
                "hard_passed": evaluation.get("hard_passed"),
                "hard_failed": evaluation.get("hard_failed"),
                "hard_not_testable": evaluation.get("hard_not_testable"),
                "assertions": components,
                "geojson_tables": cap_data.get("geojson_tables") or [],
                "prompt_text": prompt_text,
                "output_full": full_output,
                "output_preview": full_output[:4000],
                "error": row.get("error") or response.get("error"),
            }
        )

    # Prepend independent reference dashboards when available.
    if workspaces_dir and workspaces_dir.is_dir():
        ref_entries: list[dict[str, Any]] = []
        for case_id in sorted(seen_cases):
            ref = _reference_entry(case_id, workspaces_dir, out_dir)
            if ref is not None:
                ref_entries.append(ref)
        entries = ref_entries + entries

    payload = {
        "schema": "openmapstack-promptfoo-visual-compare/v1",
        "meta": meta,
        "cases": sorted(seen_cases),
        "entries": entries,
    }
    (out_dir / "compare-data.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    # Embed JSON safely (escape `</` to avoid closing the script tag).
    safe_json = json.dumps(payload).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__COMPARE_DATA_JSON__", safe_json)
    index_path = out_dir / "index.html"
    index_path.write_text(html, encoding="utf-8")

    # Also build a lightweight, zero-iframe full-text matrix page (`matrix.html`)
    # that excludes embedded dashboard HTML so large runs open instantaneously.
    matrix_payload = {
        "schema": payload["schema"],
        "meta": payload["meta"],
        "cases": payload["cases"],
        "entries": [
            {k: v for k, v in entry.items() if k != "dashboard_inlined"}
            for entry in entries
            if entry.get("kind") == "trial"
        ],
    }
    safe_matrix_json = json.dumps(matrix_payload).replace("</", "<\\/")
    matrix_html = _MATRIX_HTML_TEMPLATE.replace("__MATRIX_DATA_JSON__", safe_matrix_json)
    (out_dir / "matrix.html").write_text(matrix_html, encoding="utf-8")
    return index_path


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OpenMapStack · Promptfoo Visual Map Comparison</title>
<style>
  :root {
    --bg: #f4f7f8;
    --surface: #ffffff;
    --ink: #1e2d34;
    --muted: #5d727b;
    --border: #d5e0e4;
    --accent: #1c6e75;
    --pass-bg: #dff4e7;
    --pass-fg: #1d643d;
    --fail-bg: #fce5e2;
    --fail-fg: #9c2f26;
    --warn-bg: #fff2d6;
    --warn-fg: #825a12;
    --ref-bg: #e4eef7;
    --ref-fg: #1d4e78;
    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    font-size: 14px;
    color: var(--ink);
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); }
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 20px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px 18px;
    position: sticky;
    top: 0;
    z-index: 20;
  }
  header h1 { margin: 0; font-size: 18px; font-weight: 700; }
  .subtitle { color: var(--muted); font-size: 12px; }
  .controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-left: auto; }
  select, button {
    font: inherit;
    padding: 6px 10px;
    border-radius: 6px;
    border: 1px solid #b9cbd1;
    background: #fff;
    color: var(--ink);
  }
  button { cursor: pointer; font-weight: 500; }
  button:hover { background: #edf5f6; }
  button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  button.primary:hover { background: #15565c; }
  .summary-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    padding: 12px 20px;
    background: #ebf2f4;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: #e4edf0;
    color: var(--ink);
  }
  .pill.pass { background: var(--pass-bg); color: var(--pass-fg); }
  .pill.fail { background: var(--fail-bg); color: var(--fail-fg); }
  .pill.warn { background: var(--warn-bg); color: var(--warn-fg); }
  .pill.ref  { background: var(--ref-bg);  color: var(--ref-fg); }
  main { padding: 18px 20px 40px; }
  .grid {
    display: grid;
    grid-template-columns: repeat(var(--cols, 2), minmax(340px, 1fr));
    gap: 16px;
    align-items: start;
  }
  @media (max-width: 900px) { .grid { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    box-shadow: 0 1px 3px rgba(17, 36, 44, 0.05);
  }
  .card-head {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .card-title { font-weight: 700; font-size: 15px; margin-right: auto; }
  .metrics {
    padding: 8px 14px;
    background: #f8fbfb;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    gap: 8px 14px;
    font-size: 12px;
    color: var(--muted);
  }
  .metrics strong { color: var(--ink); }
  .tabs {
    display: flex;
    gap: 6px;
    padding: 8px 14px 0;
    border-bottom: 1px solid var(--border);
    background: #fcfdfd;
  }
  .tabs button {
    border: 1px solid transparent;
    border-bottom: none;
    border-radius: 6px 6px 0 0;
    background: transparent;
    padding: 6px 10px;
    font-size: 12px;
    color: var(--muted);
  }
  .tabs button.active {
    background: #fff;
    border-color: var(--border);
    color: var(--ink);
    font-weight: 600;
    margin-bottom: -1px;
  }
  .panel-body { padding: 10px 14px 14px; }
  .map-frame {
    width: 100%;
    height: 460px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: #eef3f5;
  }
  .empty-map {
    height: 460px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    border: 1px dashed #b9cbd1;
    border-radius: 6px;
    color: var(--muted);
    background: #f7fafb;
    text-align: center;
    padding: 20px;
  }
  .table-wrap { max-height: 360px; overflow: auto; border: 1px solid var(--border); border-radius: 6px; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 7px 9px; border-bottom: 1px solid #e6eef0; vertical-align: top; }
  th { background: #f3f7f8; position: sticky; top: 0; }
  td { overflow-wrap: anywhere; }
  .code-block {
    background: #f5f8f9;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px;
    max-height: 360px;
    overflow: auto;
    white-space: pre-wrap;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
  }
  .card-foot {
    padding: 8px 14px;
    border-top: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 12px;
    color: var(--muted);
  }
  .card-foot a { color: var(--accent); text-decoration: none; font-weight: 600; }
  dialog {
    width: 97vw;
    max-width: none;
    height: 92vh;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
  }
  dialog::backdrop { background: rgba(15, 32, 40, 0.65); }
  .modal-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px; }
  .modal-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; height: calc(92vh - 96px); }
  .modal-pane { display: flex; flex-direction: column; min-height: 0; }
  .modal-pane iframe { flex: 1; width: 100%; border: 1px solid var(--border); border-radius: 6px; background: #fff; }
</style>
</head>
<body>
<header>
  <div>
    <h1>OpenMapStack · Visual Map Comparison</h1>
    <div id="subtitle" class="subtitle">Promptfoo evaluation results + interactive dashboards</div>
  </div>
  <div class="controls">
    <label>Case <select id="case-filter"></select></label>
    <label>Arm <select id="arm-filter"><option value="all">All arms</option><option value="reference">Reference</option><option value="with-skill">OpenMapStack</option><option value="plain">Plain (no skill)</option></select></label>
    <label>Columns <select id="col-select"><option value="1">1</option><option value="2" selected>2</option><option value="3">3</option></select></label>
    <button id="open-compare" class="primary" type="button">Full-screen 2-up compare</button>
    <a href="matrix.html" style="padding:6px 10px;border-radius:6px;border:1px solid #b9cbd1;background:#fff;color:var(--accent);text-decoration:none;font-weight:600">Text Matrix (no maps)</a>
  </div>
</header>
<div id="summary-bar" class="summary-bar"></div>
<main>
  <div id="grid" class="grid"></div>
</main>

<dialog id="compare-modal">
  <div class="modal-bar">
    <strong>2-Up Interactive Map Compare</strong>
    <label>Left <select id="left-pick"></select></label>
    <label>Right <select id="right-pick"></select></label>
    <button id="close-compare" type="button" style="margin-left:auto">Close</button>
  </div>
  <div class="modal-grid">
    <div class="modal-pane"><div id="left-meta" class="subtitle" style="margin-bottom:6px"></div><div id="left-slot" style="flex:1;display:flex"></div></div>
    <div class="modal-pane"><div id="right-meta" class="subtitle" style="margin-bottom:6px"></div><div id="right-slot" style="flex:1;display:flex"></div></div>
  </div>
</dialog>

<script>
'use strict';
const DATA = __COMPARE_DATA_JSON__;
const $ = id => document.getElementById(id);
const isHttp = location.protocol === 'http:' || location.protocol === 'https:';

function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
}

function makeMapFrame(entry, title) {
  if (!entry.dashboard_url && !entry.dashboard_inlined) {
    const empty = el('div', '', 'empty-map');
    empty.append(
      el('strong', 'No interactive HTML dashboard produced'),
      el('p', entry.error ? String(entry.error) : 'Switch to the Checks or GeoJSON Tables tab to inspect what this model produced.')
    );
    return empty;
  }
  const frame = document.createElement('iframe');
  frame.className = 'map-frame';
  frame.title = title || entry.label;
  frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
  frame.referrerPolicy = 'no-referrer';
  if (isHttp && entry.dashboard_url) {
    frame.src = entry.dashboard_url;
  } else if (entry.dashboard_inlined) {
    frame.setAttribute('sandbox', 'allow-scripts');
    frame.srcdoc = entry.dashboard_inlined;
  } else {
    frame.src = entry.dashboard_url;
  }
  return frame;
}

function renderChecks(container, entry) {
  const checks = entry.checks || [];
  const assertions = entry.assertions || [];
  if (!checks.length && !assertions.length) {
    container.append(el('p', entry.kind === 'reference' ? 'Independent reference control dashboard.' : 'No check breakdown recorded.', 'subtitle'));
    return;
  }
  if (assertions.length) {
    container.append(el('h4', 'Promptfoo Assertions', 'subtitle'));
    const wrap = el('div', '', 'table-wrap');
    const tbl = el('table');
    tbl.innerHTML = '<thead><tr><th>Metric</th><th>Result</th><th>Detail</th></tr></thead>';
    const tb = el('tbody');
    assertions.forEach(a => {
      const tr = el('tr');
      tr.append(el('td', a.metric), el('td', a.pass ? 'PASS' : 'FAIL'), el('td', a.reason));
      tb.append(tr);
    });
    tbl.append(tb);
    wrap.append(tbl);
    container.append(wrap);
  }
  if (checks.length) {
    container.append(el('h4', 'OpenMapStack Deterministic Checks', 'subtitle'));
    const wrap = el('div', '', 'table-wrap');
    const tbl = el('table');
    tbl.innerHTML = '<thead><tr><th>Check</th><th>Status</th><th>Code / Detail</th></tr></thead>';
    const tb = el('tbody');
    checks.forEach(c => {
      const tr = el('tr');
      const statusCell = el('td');
      const cls = c.status === 'passed' ? 'pass' : c.status === 'failed' ? 'fail' : 'warn';
      statusCell.append(el('span', c.status, 'pill ' + cls));
      tr.append(el('td', c.check), statusCell, el('td', (c.code ? '[' + c.code + '] ' : '') + (c.detail || '')));
      tb.append(tr);
    });
    tbl.append(tb);
    wrap.append(tbl);
    container.append(wrap);
  }
}

function renderTables(container, entry) {
  const tables = entry.geojson_tables || [];
  if (!tables.length) {
    container.append(el('p', 'No derived GeoJSON feature collections captured.', 'subtitle'));
    return;
  }
  tables.forEach(t => {
    container.append(el('h4', `${t.path} (${t.count} features${t.truncated ? ', showing first 40' : ''})`));
    const keys = [...new Set((t.rows || []).flatMap(r => Object.keys(r)))];
    const wrap = el('div', '', 'table-wrap');
    const tbl = el('table');
    const thead = el('thead');
    const htr = el('tr');
    keys.forEach(k => htr.append(el('th', k)));
    thead.append(htr);
    tbl.append(thead);
    const tbody = el('tbody');
    (t.rows || []).forEach(r => {
      const tr = el('tr');
      keys.forEach(k => tr.append(el('td', r[k] == null ? '' : typeof r[k] === 'object' ? JSON.stringify(r[k]) : r[k])));
      tbody.append(tr);
    });
    tbl.append(tbody);
    wrap.append(tbl);
    container.append(wrap);
  });
}

function buildCard(entry) {
  const card = el('article', '', 'card');
  const head = el('div', '', 'card-head');
  head.append(el('div', entry.label, 'card-title'));

  if (entry.kind === 'reference') {
    head.append(el('span', 'REFERENCE', 'pill ref'));
  } else {
    head.append(el('span', entry.passed ? 'PASSED' : 'FAILED', 'pill ' + (entry.passed ? 'pass' : 'fail')));
  }
  head.append(el('span', entry.arm, 'pill'));
  if ((entry.skills_used || []).length) {
    head.append(el('span', 'skill: ' + entry.skills_used.join(', '), 'pill pass'));
  }
  card.append(head);

  const metrics = el('div', '', 'metrics');
  const hp = entry.hard_passed;
  const hf = entry.hard_failed;
  const nt = entry.hard_not_testable;
  const checkStr = (hp != null && hf != null)
    ? `${hp}/${hp + hf} hard` + (nt ? ` (${nt} n/a)` : '')
    : (entry.kind === 'reference' ? 'deterministic baseline' : '—');
  const sig = entry.dashboard_signals || {};
  const mapBadge = !entry.dashboard_url && !entry.dashboard_inlined
    ? 'missing'
    : sig.has_basemap_tiles ? 'basemap ok' : 'NO basemap';
  metrics.innerHTML = [
    `<span>Case: <strong>${entry.case_id}</strong></span>`,
    `<span>Checks: <strong>${checkStr}</strong></span>`,
    `<span>Map: <strong>${mapBadge}</strong></span>`,
    `<span>Score: <strong>${(entry.score * 100).toFixed(0)}%</strong></span>`,
    `<span>Cost: <strong>$${(entry.cost || 0).toFixed(4)}</strong></span>`,
    `<span>Latency: <strong>${((entry.latency_ms || 0) / 1000).toFixed(1)}s</strong></span>`,
    entry.tokens ? `<span>Tokens: <strong>${entry.tokens.toLocaleString()}</strong></span>` : ''
  ].filter(Boolean).join('');
  card.append(metrics);

  const tabs = el('div', '', 'tabs');
  const body = el('div', '', 'panel-body');

  const tabDefs = [
    ['Interactive Map', () => body.append(makeMapFrame(entry))],
    ['Checks (' + ((entry.checks || []).length || (entry.assertions || []).length) + ')', () => renderChecks(body, entry)],
    ['GeoJSON (' + (entry.geojson_tables || []).length + ')', () => renderTables(body, entry)],
    ['Agent Output', () => body.append(el('div', entry.output_full || entry.output_preview || '(empty)', 'code-block'))],
  ];

  let firstBtn = null;
  tabDefs.forEach(([label, fn]) => {
    const btn = el('button', label);
    btn.type = 'button';
    btn.onclick = () => {
      tabs.querySelectorAll('button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      body.replaceChildren();
      fn();
    };
    tabs.append(btn);
    if (!firstBtn) firstBtn = btn;
  });
  card.append(tabs, body);

  const foot = el('div', '', 'card-foot');
  foot.append(el('span', entry.provider_id || ''));
  if (entry.dashboard_url) {
    const link = document.createElement('a');
    link.href = entry.dashboard_url;
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = 'Open map in new tab ↗';
    foot.append(link);
  }
  card.append(foot);

  if (firstBtn) firstBtn.click();
  return card;
}

function filteredEntries() {
  const c = $('case-filter').value;
  const a = $('arm-filter').value;
  return (DATA.entries || []).filter(e =>
    (c === 'all' || e.case_id === c) &&
    (a === 'all' || e.arm === a)
  );
}

function renderAll() {
  const list = filteredEntries();
  const trials = list.filter(e => e.kind === 'trial');
  const passed = trials.filter(e => e.passed).length;
  const totalCost = trials.reduce((acc, e) => acc + (e.cost || 0), 0);
  $('summary-bar').innerHTML = '';
  $('summary-bar').append(
    el('span', `${list.length} map cards shown (${trials.length} eval trials)`, 'pill'),
    el('span', `${passed}/${trials.length} trials passed`, 'pill ' + (passed === trials.length && trials.length ? 'pass' : 'warn')),
    el('span', `Total cost: $${totalCost.toFixed(4)}`, 'pill'),
    el('span', isHttp ? 'HTTP mode (relative fetches enabled)' : 'file:// mode (using inlined srcdoc fallback)', 'pill ' + (isHttp ? 'pass' : 'warn'))
  );

  const grid = $('grid');
  grid.style.setProperty('--cols', $('col-select').value);
  grid.replaceChildren();
  list.forEach(entry => grid.append(buildCard(entry)));
}

function init() {
  if (DATA.meta && DATA.meta.config_description) {
    $('subtitle').textContent = DATA.meta.config_description;
  }
  const caseSel = $('case-filter');
  caseSel.append(new Option('All cases', 'all'));
  (DATA.cases || []).forEach(c => caseSel.append(new Option(c, c)));
  caseSel.onchange = renderAll;
  $('arm-filter').onchange = renderAll;
  $('col-select').onchange = renderAll;

  // Populate 2-up compare modal pickers.
  const entries = DATA.entries || [];
  const leftPick = $('left-pick');
  const rightPick = $('right-pick');
  entries.forEach((e, i) => {
    const label = `[${e.case_id}] ${e.label}`;
    leftPick.append(new Option(label, String(i)));
    rightPick.append(new Option(label, String(i)));
  });
  if (entries.length > 1) rightPick.value = '1';

  function refreshModal() {
    const l = entries[Number(leftPick.value)];
    const r = entries[Number(rightPick.value)];
    $('left-slot').replaceChildren();
    $('right-slot').replaceChildren();
    if (l) {
      $('left-meta').textContent = `${l.label} · ${l.case_id} · ${l.passed ? 'PASSED' : 'FAILED'}`;
      $('left-slot').append(makeMapFrame(l, l.label));
    }
    if (r) {
      $('right-meta').textContent = `${r.label} · ${r.case_id} · ${r.passed ? 'PASSED' : 'FAILED'}`;
      $('right-slot').append(makeMapFrame(r, r.label));
    }
  }
  leftPick.onchange = refreshModal;
  rightPick.onchange = refreshModal;
  $('open-compare').onclick = () => { refreshModal(); $('compare-modal').showModal(); };
  $('close-compare').onclick = () => {
    $('compare-modal').close();
    $('left-slot').replaceChildren();
    $('right-slot').replaceChildren();
  };

  renderAll();
}
init();
</script>
</body>
</html>
"""


_MATRIX_HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OpenMapStack · Promptfoo Full-Text Result Matrix</title>
<style>
  :root {
    --bg: #f4f7f8;
    --surface: #ffffff;
    --ink: #1e2d34;
    --muted: #5d727b;
    --border: #d5e0e4;
    --accent: #1c6e75;
    --pass-bg: #dff4e7;
    --pass-fg: #1d643d;
    --fail-bg: #fce5e2;
    --fail-fg: #9c2f26;
    --warn-bg: #fff2d6;
    --warn-fg: #825a12;
    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    font-size: 14px;
    color: var(--ink);
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); }
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 20px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px 18px;
    position: sticky;
    top: 0;
    z-index: 20;
  }
  header h1 { margin: 0; font-size: 18px; font-weight: 700; }
  .subtitle { color: var(--muted); font-size: 12px; }
  .controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-left: auto; }
  select, button, a.btn {
    font: inherit;
    padding: 6px 10px;
    border-radius: 6px;
    border: 1px solid #b9cbd1;
    background: #fff;
    color: var(--ink);
    text-decoration: none;
  }
  a.btn { color: var(--accent); font-weight: 600; }
  label.toggle { display: inline-flex; align-items: center; gap: 5px; font-size: 13px; cursor: pointer; }
  .summary-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    padding: 10px 20px;
    background: #ebf2f4;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: #e4edf0;
    color: var(--ink);
  }
  .pill.pass { background: var(--pass-bg); color: var(--pass-fg); }
  .pill.fail { background: var(--fail-bg); color: var(--fail-fg); }
  .pill.warn { background: var(--warn-bg); color: var(--warn-fg); }
  main { padding: 16px 20px 40px; }
  .matrix-wrap {
    overflow-x: auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    box-shadow: 0 1px 3px rgba(17, 36, 44, 0.05);
  }
  table.matrix {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    min-width: 960px;
  }
  table.matrix th, table.matrix td {
    border: 1px solid var(--border);
    padding: 12px 14px;
    vertical-align: top;
    text-align: left;
  }
  table.matrix thead th {
    background: #f0f5f7;
    font-size: 13px;
    position: sticky;
    top: 0;
    z-index: 5;
  }
  table.matrix th.case-col, table.matrix td.case-col {
    width: 240px;
    background: #f8fbfc;
  }
  .cell-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin-bottom: 8px;
  }
  .cell-meta {
    font-size: 12px;
    color: var(--muted);
    display: flex;
    flex-wrap: wrap;
    gap: 6px 12px;
    margin-bottom: 10px;
  }
  .cell-meta strong { color: var(--ink); }
  .fail-list {
    background: #fff5f4;
    border: 1px solid #f4cbc6;
    border-radius: 6px;
    padding: 8px 10px;
    margin-bottom: 10px;
    font-size: 12px;
  }
  .fail-list ul { margin: 4px 0 0 16px; padding: 0; }
  .fail-list li { margin: 2px 0; overflow-wrap: anywhere; }
  .response-body {
    line-height: 1.55;
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  .response-body.raw {
    white-space: pre-wrap;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    background: #f6f9fa;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px;
  }
  .response-body h1, .response-body h2, .response-body h3, .response-body h4 {
    margin: 12px 0 6px;
    font-size: 14px;
  }
  .response-body p { margin: 6px 0; }
  .response-body ul { margin: 6px 0 6px 18px; padding: 0; }
  .response-body pre {
    background: #f4f7f8;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px;
    overflow-x: auto;
    font-size: 12px;
  }
  .response-body code {
    background: #eef4f6;
    padding: 1px 4px;
    border-radius: 4px;
    font-size: 12px;
  }
  .response-body table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    margin: 8px 0;
  }
  .response-body table th, .response-body table td {
    border: 1px solid #d5e0e4;
    padding: 5px 7px;
  }
  .response-body table th { background: #f3f7f8; }
  details {
    margin-top: 10px;
    border-top: 1px solid #e6eef0;
    padding-top: 8px;
  }
  summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
    color: var(--accent);
  }
  .subtable { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 6px; }
  .subtable th, .subtable td { border: 1px solid #e2eaed; padding: 5px 7px; overflow-wrap: anywhere; }
  .subtable th { background: #f3f7f8; }
  .prompt-box {
    white-space: pre-wrap;
    font-size: 12px;
    color: #31444c;
    background: #fff;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px;
    margin-top: 8px;
    line-height: 1.45;
  }
  .map-link { display: inline-block; margin-top: 8px; font-size: 12px; color: var(--accent); font-weight: 600; text-decoration: none; }
</style>
</head>
<body>
<header>
  <div>
    <h1>OpenMapStack · Full-Text Result Matrix (No Maps)</h1>
    <div id="subtitle" class="subtitle">Promptfoo evaluation matrix with full responses and deterministic check diffs</div>
  </div>
  <div class="controls">
    <label>Case <select id="case-filter"></select></label>
    <label class="toggle"><input type="checkbox" id="raw-toggle"> Raw text</label>
    <label class="toggle"><input type="checkbox" id="failed-only-toggle" checked> Show failed assertions summary</label>
    <a class="btn" href="index.html">← Interactive Maps View</a>
  </div>
</header>
<div id="summary-bar" class="summary-bar"></div>
<main>
  <div class="matrix-wrap">
    <table class="matrix" id="matrix-table"></table>
  </div>
</main>
<script>
'use strict';
const DATA = __MATRIX_DATA_JSON__;
const $ = id => document.getElementById(id);

function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
}

function appendInline(parent, text) {
  const pattern = /(\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\))/g;
  let last = 0, m;
  while ((m = pattern.exec(text)) !== null) {
    if (m.index > last) parent.append(document.createTextNode(text.slice(last, m.index)));
    if (m[2]) parent.append(el('strong', m[2]));
    else if (m[3]) parent.append(el('code', m[3]));
    else if (m[4]) parent.append(el('span', m[4]));
    last = pattern.lastIndex;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}

function renderMarkdown(container, text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  const parseCells = line => line.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.trim().startsWith('```')) {
      const code = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) { code.push(lines[i]); i++; }
      i++;
      container.append(el('pre', code.join('\n')));
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-+:?\s*\|[\s:|\-]*$/.test(lines[i + 1])) {
      const headers = parseCells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) { rows.push(parseCells(lines[i])); i++; }
      const tbl = el('table');
      const thead = el('thead');
      const htr = el('tr');
      headers.forEach(h => { const th = el('th'); appendInline(th, h); htr.append(th); });
      thead.append(htr);
      tbl.append(thead);
      const tbody = el('tbody');
      rows.forEach(r => {
        const tr = el('tr');
        headers.forEach((_, idx) => { const td = el('td'); appendInline(td, r[idx] || ''); tr.append(td); });
        tbody.append(tr);
      });
      tbl.append(tbody);
      container.append(tbl);
      continue;
    }
    const heading = /^#{1,6}\s+(.+)$/.exec(line);
    if (heading) {
      const h = el('h3');
      appendInline(h, heading[1]);
      container.append(h);
      i++;
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = el('ul');
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = el('li');
        appendInline(li, lines[i].replace(/^\s*[-*]\s+/, ''));
        ul.append(li);
        i++;
      }
      container.append(ul);
      continue;
    }
    const p = el('p');
    appendInline(p, line);
    container.append(p);
    i++;
  }
}

function renderCell(entry, rawMode, showFailSummary) {
  const td = el('td');
  if (!entry) {
    td.append(el('span', 'Not run', 'subtitle'));
    return td;
  }
  const head = el('div', '', 'cell-head');
  head.append(el('span', entry.passed ? 'PASS' : 'FAIL', 'pill ' + (entry.passed ? 'pass' : 'fail')));
  if (entry.hard_passed != null && entry.hard_failed != null) {
    const nt = entry.hard_not_testable ? ` (${entry.hard_not_testable} n/a)` : '';
    head.append(el('span', `${entry.hard_passed}/${entry.hard_passed + entry.hard_failed} hard${nt}`, 'pill ' + (entry.hard_failed === 0 ? 'pass' : 'warn')));
  }
  if ((entry.skills_used || []).length) {
    head.append(el('span', 'skill: ' + entry.skills_used.join(', '), 'pill pass'));
  }
  td.append(head);

  const meta = el('div', '', 'cell-meta');
  meta.innerHTML = [
    `<span>Score: <strong>${(entry.score * 100).toFixed(0)}%</strong></span>`,
    `<span>Cost: <strong>$${(entry.cost || 0).toFixed(4)}</strong></span>`,
    `<span>Time: <strong>${((entry.latency_ms || 0) / 1000).toFixed(1)}s</strong></span>`,
    entry.tokens ? `<span>Tokens: <strong>${entry.tokens.toLocaleString()}</strong></span>` : ''
  ].filter(Boolean).join('');
  td.append(meta);

  if (showFailSummary) {
    const failedAsserts = (entry.assertions || []).filter(a => !a.pass);
    const failedChecks = (entry.checks || []).filter(c => c.status === 'failed');
    if (failedAsserts.length || failedChecks.length) {
      const box = el('div', '', 'fail-list');
      box.append(el('strong', `Failures (${failedAsserts.length} assertions, ${failedChecks.length} OMS checks)`));
      const ul = el('ul');
      failedAsserts.forEach(a => ul.append(el('li', `${a.metric}: ${a.reason}`)));
      failedChecks.forEach(c => ul.append(el('li', `${c.check} [${c.code || 'failed'}]: ${c.detail || ''}`)));
      box.append(ul);
      td.append(box);
    }
  }

  const body = el('div', '', 'response-body' + (rawMode ? ' raw' : ''));
  const text = entry.output_full || entry.output_preview || '(empty response)';
  if (rawMode) body.textContent = text;
  else renderMarkdown(body, text);
  td.append(body);

  if (entry.dashboard_url) {
    const link = el('a', 'Open interactive map in new tab ↗', 'map-link');
    link.href = entry.dashboard_url;
    link.target = '_blank';
    link.rel = 'noopener';
    td.append(link);
  }

  const checks = entry.checks || [];
  if (checks.length) {
    const det = el('details');
    det.append(el('summary', `All OpenMapStack checks (${checks.length})`));
    const tbl = el('table', '', 'subtable');
    tbl.innerHTML = '<thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>';
    const tb = el('tbody');
    checks.forEach(c => {
      const tr = el('tr');
      const st = el('td');
      const cls = c.status === 'passed' ? 'pass' : c.status === 'failed' ? 'fail' : 'warn';
      st.append(el('span', c.status, 'pill ' + cls));
      tr.append(el('td', c.check), st, el('td', (c.code ? '[' + c.code + '] ' : '') + (c.detail || '')));
      tb.append(tr);
    });
    tbl.append(tb);
    det.append(tbl);
    td.append(det);
  }

  return td;
}

function renderMatrix() {
  const selectedCase = $('case-filter').value;
  const rawMode = $('raw-toggle').checked;
  const showFailSummary = $('failed-only-toggle').checked;

  const entries = (DATA.entries || []).filter(e => selectedCase === 'all' || e.case_id === selectedCase);
  const cases = [...new Set(entries.map(e => e.case_id))];
  const providers = [...new Set(entries.map(e => e.label))];

  const passed = entries.filter(e => e.passed).length;
  const totalCost = entries.reduce((acc, e) => acc + (e.cost || 0), 0);
  const totalTokens = entries.reduce((acc, e) => acc + (e.tokens || 0), 0);
  $('summary-bar').replaceChildren(
    el('span', `${cases.length} cases × ${providers.length} providers (${entries.length} cells)`, 'pill'),
    el('span', `${passed}/${entries.length} passed`, 'pill ' + (passed === entries.length && entries.length ? 'pass' : 'warn')),
    el('span', `Total cost: $${totalCost.toFixed(4)}`, 'pill'),
    el('span', `Total tokens: ${totalTokens.toLocaleString()}`, 'pill')
  );

  const tbl = $('matrix-table');
  tbl.replaceChildren();
  const thead = el('thead');
  const htr = el('tr');
  htr.append(el('th', 'Case & Prompt', 'case-col'));
  providers.forEach(p => {
    const pEntries = entries.filter(e => e.label === p);
    const pPass = pEntries.filter(e => e.passed).length;
    const th = el('th');
    th.append(el('div', p), el('div', `${pPass}/${pEntries.length} passed`, 'subtitle'));
    htr.append(th);
  });
  thead.append(htr);
  tbl.append(thead);

  const tbody = el('tbody');
  cases.forEach(caseId => {
    const tr = el('tr');
    const caseCell = el('td', '', 'case-col');
    caseCell.append(el('strong', caseId));
    const sample = entries.find(e => e.case_id === caseId && e.prompt_text);
    if (sample && sample.prompt_text) {
      const det = el('details');
      det.open = true;
      det.append(el('summary', 'Prompt'));
      det.append(el('div', sample.prompt_text, 'prompt-box'));
      caseCell.append(det);
    }
    tr.append(caseCell);

    providers.forEach(p => {
      const entry = entries.find(e => e.case_id === caseId && e.label === p);
      tr.append(renderCell(entry, rawMode, showFailSummary));
    });
    tbody.append(tr);
  });
  tbl.append(tbody);
}

function init() {
  if (DATA.meta && DATA.meta.config_description) {
    $('subtitle').textContent = DATA.meta.config_description;
  }
  const sel = $('case-filter');
  sel.append(new Option('All cases', 'all'));
  (DATA.cases || []).forEach(c => sel.append(new Option(c, c)));
  sel.onchange = renderMatrix;
  $('raw-toggle').onchange = renderMatrix;
  $('failed-only-toggle').onchange = renderMatrix;
  renderMatrix();
}
init();
</script>
</body>
</html>
"""


def _serve(directory: Path, host: str, port: int) -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    with http.server.ThreadingHTTPServer((host, port), handler) as httpd:
        url = f"http://{host}:{port}/"
        print(f"Serving OpenMapStack visual map comparison at {url} (Ctrl+C to stop)")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results_json", type=Path, help="Promptfoo eval output JSON (`promptfoo eval -o results.json`)")
    parser.add_argument(
        "--captures",
        type=Path,
        required=True,
        help="Directory populated by assert_openmapstack.py (e.g. evals/results/promptfoo/<run-id>/captures)",
    )
    parser.add_argument(
        "--workspaces",
        type=Path,
        default=ROOT / "evals/results/promptfoo/workspaces",
        help="Prepared workspaces directory (used to include independent reference dashboards)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for the visual comparison site",
    )
    parser.add_argument("--serve", action="store_true", help="Serve the generated comparison site on localhost")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for --serve (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Bind port for --serve (default: 8787)")
    args = parser.parse_args(argv)

    index_path = build_comparison(
        args.results_json,
        captures_dir=args.captures,
        out_dir=args.out,
        workspaces_dir=args.workspaces,
    )
    print(f"Wrote interactive map comparison dashboard: {index_path}")
    print(f"Wrote full-text no-map result matrix:     {index_path.parent / 'matrix.html'}")
    if args.serve:
        _serve(args.out.resolve(), args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
