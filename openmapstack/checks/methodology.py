"""Executable scientific-methodology checks over real GIS project artifacts.

These checks turn critical analytical guardrails (EO scene comparability,
vertical-datum metadata, local spatial-statistics multiplicity control,
interpolation uncertainty pairing, and trajectory disclosure control) into
machine-checked verification gates under the standard four-state vocabulary
(``passed | failed | warning | not_testable``).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from . import AssertionResult, failed, get_in, load_project_yaml, not_testable, passed, project_root
from .geodata import _geometry_column
from .geodata import _read as _geodata_read
from .spatial import connect_spatial

_PROCESSING_FAMILIES = {
    "l1": "toa",
    "l1c": "toa",
    "l1t": "toa",
    "l1tp": "toa",
    "toa": "toa",
    "top-of-atmosphere": "toa",
    "l2": "surface",
    "l2a": "surface",
    "l2sp": "surface",
    "sr": "surface",
    "boa": "surface",
    "surface": "surface",
    "surface_reflectance": "surface",
    "grd": "sar",
    "rtc": "sar",
    "slc": "sar",
    "sar": "sar",
}

_SEASON_BY_MONTH = {
    12: "djf", 1: "djf", 2: "djf",
    3: "mam", 4: "mam", 5: "mam",
    6: "jja", 7: "jja", 8: "jja",
    9: "son", 10: "son", 11: "son",
}

_S2_BASELINE_04_DATE = dt.date(2022, 1, 25)
_BASELINE_RE = re.compile(r"^\s*(\d+)(?:\.(\d+))?\s*$")
# WKT1 and WKT2 keywords of the CRS nodes that identify a vertical datum.
_WKT_CRS_NODE_RE = re.compile(r"\b(VERT_CS|VERTCRS|VERTICALCRS|COMPD_CS|COMPOUNDCRS)\s*[\[(]", re.IGNORECASE)
_WKT_ID_RE = re.compile(r'^(?:AUTHORITY|ID)\s*[\[(]\s*"([^"]+)"\s*,\s*"?([A-Za-z0-9_.-]+)"?', re.IGNORECASE)
_WKT_GEOID_RE = re.compile(r'^GEOIDMODEL\s*[\[(]\s*"((?:[^"]|"")*)"', re.IGNORECASE)
# EPSG:5705, EPSG:3301+5705 (horizontal + vertical), urn:ogc:def:crs:EPSG::5705.
_CRS_CODE_RE = re.compile(r"\b([A-Za-z]+):{1,2}(\d+)((?:\+\d+)?)")
_ADJ_P_CANDIDATES = ("p_fdr", "lisa_p_fdr", "p_adj", "p_adjusted", "p_bonferroni", "p_holm", "q_value", "q_val", "fdr_p")
_RAW_P_CANDIDATES = ("p_sim", "lisa_p", "p_val", "p_value", "pval")
_CLUSTER_CANDIDATES = ("lisa_q", "cluster", "cluster_id", "hotspot", "sig", "is_significant", "significant")
_UNCERTAINTY_COL_CANDIDATES = ("kriging_sd", "kriging_std", "kriging_var", "sd", "std", "se", "stderr", "uncertainty", "variance")
# Columns that identify a prediction cell, most specific first.
_CELL_KEY_CANDIDATES = ("cell_id", "grid_id", "pixel_id", "node_id", "point_id", "location_id", "h3", "h3_index", "id", "fid")
_IDENTIFIER_COLUMNS = frozenset({
    "object_id", "user_id", "device_id", "person_id", "imei",
    "trip_id", "driver_id", "vehicle_id", "subscriber_id", "track_id",
})
_NON_SIGNIFICANT_STRINGS = frozenset({"", "0", "ns", "none", "not_significant", "not significant", "false", "no"})


def _parse_date(raw: Any) -> dt.date | None:
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if len(text) < 10:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_baseline(raw: Any) -> tuple[int, int] | None:
    if raw is None:
        return None
    match = _BASELINE_RE.match(str(raw))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2) or 0)


def _processing_family(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return _PROCESSING_FAMILIES.get(raw.strip().lower())


def _is_sentinel2(sensor: Any) -> bool:
    if not isinstance(sensor, str):
        return False
    norm = sensor.strip().lower().replace("_", "-")
    return norm.startswith("sentinel-2") or norm in {"s2", "s2a", "s2b", "s2c"}


def _relation_for_path(con, path: Path) -> str:
    suffix = path.suffix.lower()
    escaped = path.as_posix().replace("'", "''")
    if suffix == ".csv":
        return f"read_csv_auto('{escaped}')"
    if suffix == ".parquet":
        return f"read_parquet('{escaped}')"
    return _geodata_read(con, path)


def _columns_map(con, rel: str) -> dict[str, str]:
    desc = con.execute(f"SELECT * FROM {rel} LIMIT 0").description or []
    return {str(name): str(kind).upper() for name, kind, *_ in desc}


def _quote(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def _find_column(columns: dict[str, str], preferred: str | None, candidates: tuple[str, ...]) -> str | None:
    if preferred is not None:
        return preferred if preferred in columns else None
    lower_map = {name.lower(): name for name in columns}
    for cand in candidates:
        if cand in lower_map:
            return lower_map[cand]
    for low, orig in lower_map.items():
        if any(low.endswith(suffix) for suffix in ("_fdr", "_adj", "_bonferroni", "_holm")):
            if candidates is _ADJ_P_CANDIDATES:
                return orig
    return None


def eo_scenes_comparable(
    workspace: Path,
    sources: list[str] | None = None,
    project_dir: str = ".",
) -> AssertionResult:
    """Verify multi-date EO sources are comparable across sensor, level, season, and S2 baseline."""
    proj = load_project_yaml(workspace, project_dir)
    if proj is None:
        return failed("project.yaml missing", code="manifest_missing")
    all_sources = proj.get("sources")
    if not isinstance(all_sources, dict) or not all_sources:
        return not_testable("no sources declared", code="eo_insufficient_scenes")

    if sources is not None:
        selected = [(key, all_sources.get(key)) for key in sources]
        missing_keys = [key for key, val in selected if not isinstance(val, dict)]
        if missing_keys:
            return failed(f"EO sources not declared in project.yaml: {missing_keys}", code="source_not_declared")
    else:
        selected = [
            (key, src)
            for key, src in all_sources.items()
            if isinstance(src, dict) and isinstance(src.get("observation"), dict)
        ]

    if len(selected) < 2:
        return not_testable(
            "fewer than two EO observation sources declared for comparability check",
            code="eo_insufficient_scenes",
        )

    parsed: list[tuple[str, dict[str, Any]]] = []
    for key, src in selected:
        obs = src.get("observation")
        parsed.append((key, obs if isinstance(obs, dict) else {}))

    ref_key, ref = parsed[0]
    ref_sensor = str(ref.get("sensor") or "").strip().lower() or None
    ref_level = _processing_family(ref.get("processing_level"))
    ref_date = _parse_date(ref.get("acquired_at"))
    ref_season = _SEASON_BY_MONTH.get(ref_date.month) if ref_date else None
    ref_baseline = _parse_baseline(ref.get("processing_baseline"))

    breaks: list[tuple[str, str]] = []
    incomplete: list[str] = []

    for key, obs in parsed[1:]:
        pair = f"{ref_key} vs {key}"
        sensor = str(obs.get("sensor") or "").strip().lower() or None
        level = _processing_family(obs.get("processing_level"))
        date = _parse_date(obs.get("acquired_at"))
        season = _SEASON_BY_MONTH.get(date.month) if date else None
        baseline = _parse_baseline(obs.get("processing_baseline"))

        both_harmonized = bool(ref.get("harmonized")) and bool(obs.get("harmonized"))
        allow_cross_sensor = both_harmonized or (
            bool(ref.get("allow_cross_sensor")) and bool(obs.get("allow_cross_sensor"))
        )
        allow_cross_season = bool(ref.get("allow_cross_season")) and bool(obs.get("allow_cross_season"))
        offset_handled = both_harmonized or (
            bool(ref.get("offset_handled")) and bool(obs.get("offset_handled"))
        )

        if ref_sensor and sensor:
            if ref_sensor != sensor and not allow_cross_sensor:
                breaks.append((
                    "eo_sensor_mismatch",
                    f"{pair}: different sensors ({ref_sensor} vs {sensor}) without declared harmonization",
                ))
        else:
            incomplete.append(f"{pair}: sensor missing")

        if ref_level and level:
            if ref_level != level:
                breaks.append((
                    "eo_level_mismatch",
                    f"{pair}: incompatible processing levels ({ref.get('processing_level')} [{ref_level}] "
                    f"vs {obs.get('processing_level')} [{level}])",
                ))
        else:
            incomplete.append(f"{pair}: processing_level missing or unrecognised")

        if ref_season and season:
            if ref_season != season and not allow_cross_season:
                breaks.append((
                    "eo_season_mismatch",
                    f"{pair}: different seasons ({ref_date.isoformat()} [{ref_season}] vs "
                    f"{date.isoformat()} [{season}]); phenology confounds bi-temporal change",
                ))
        else:
            incomplete.append(f"{pair}: acquired_at date missing or invalid")

        if ref_sensor and sensor and _is_sentinel2(ref_sensor) and _is_sentinel2(sensor) and ref_level == "surface" and level == "surface":
            straddles_baseline = (
                ref_baseline is not None
                and baseline is not None
                and (ref_baseline < (4, 0)) != (baseline < (4, 0))
            )
            straddles_date = (
                ref_date is not None
                and date is not None
                and (ref_date < _S2_BASELINE_04_DATE) != (date < _S2_BASELINE_04_DATE)
            )
            if (straddles_baseline or straddles_date) and not offset_handled:
                breaks.append((
                    "eo_baseline_mismatch",
                    f"{pair}: Sentinel-2 L2A scenes cross Processing Baseline 04.00 (2022-01-25) "
                    "without declared harmonization or metadata offset handling",
                ))

    if breaks:
        priority = ("eo_level_mismatch", "eo_baseline_mismatch", "eo_sensor_mismatch", "eo_season_mismatch")
        primary_code = next((c for c in priority if any(code == c for code, _ in breaks)), breaks[0][0])
        return failed(
            f"{len(breaks)} EO comparability break(s): " + "; ".join(msg for _, msg in breaks),
            code=primary_code,
            breaks=[{"code": code, "detail": msg} for code, msg in breaks],
            incomplete=incomplete,
        )

    if incomplete:
        return not_testable(
            f"EO comparability cannot be certified; missing observation metadata: {'; '.join(incomplete)}",
            code="eo_observation_incomplete",
            incomplete=incomplete,
        )

    return passed(
        f"all {len(parsed)} EO observation sources are comparable",
        scenes=[key for key, _ in parsed],
    )


def _inspect_vertical_sidecar(sidecar: Path) -> tuple[str | None, str | None, str | None]:
    """Return (vertical_crs, geoid_model, error) from a JSON/PROJJSON vertical datum sidecar."""
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        return None, None, f"unreadable sidecar {sidecar.name}: {exc}"
    if not isinstance(payload, dict):
        return None, None, f"sidecar {sidecar.name} must be a JSON object"

    crs_val: str | None = None
    geoid_val: str | None = None

    # Support either explicit metadata keys or PROJJSON CompoundCRS/VerticalCRS structure.
    if payload.get("type") in {"CompoundCRS", "VerticalCRS"}:
        name = payload.get("name")
        crs_id = payload.get("id")
        if isinstance(crs_id, dict) and crs_id.get("authority") and crs_id.get("code") is not None:
            crs_val = f"{crs_id['authority']}:{crs_id['code']}"
        elif isinstance(name, str) and name.strip():
            crs_val = name.strip()
        if payload.get("type") == "CompoundCRS":
            components = payload.get("components")
            if not isinstance(components, list) or not any(
                isinstance(c, dict) and c.get("type") == "VerticalCRS" for c in components
            ):
                return None, None, f"CompoundCRS in {sidecar.name} lacks a VerticalCRS component"
    else:
        for key in ("vertical_crs", "compound_crs", "crs"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                crs_val = val.strip()
                break

    for key in ("geoid_model", "geoid", "transformation_geoid"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            geoid_val = val.strip()
            break

    return crs_val, geoid_val, None


def _wkt_node_body(text: str, open_index: int) -> str | None:
    """Return the text inside the WKT bracket at ``open_index``, honouring quoted strings."""
    depth, in_quote, i = 0, False, open_index
    while i < len(text):
        ch = text[i]
        if in_quote:
            if ch == '"':
                if text[i + 1:i + 2] == '"':
                    i += 1
                else:
                    in_quote = False
        elif ch == '"':
            in_quote = True
        elif ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
            if depth == 0:
                return text[open_index + 1:i]
        i += 1
    return None


def _wkt_elements(body: str) -> list[str]:
    """Split the inside of a WKT node into its top-level elements."""
    parts, depth, in_quote, start, i = [], 0, False, 0, 0
    while i < len(body):
        ch = body[i]
        if in_quote:
            if ch == '"':
                if body[i + 1:i + 2] == '"':
                    i += 1
                else:
                    in_quote = False
        elif ch == '"':
            in_quote = True
        elif ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[start:i].strip())
            start = i + 1
        i += 1
    parts.append(body[start:].strip())
    return parts


def _crs_codes(text: str) -> tuple[set[str], set[str]]:
    """Return (every code, the explicit vertical codes) named in a CRS string such as EPSG:3301+5705."""
    codes: set[str] = set()
    vertical: set[str] = set()
    for authority, code, plus in _CRS_CODE_RE.findall(text):
        codes.add(f"{authority.upper()}:{code}")
        if plus:
            vertical_code = f"{authority.upper()}:{plus[1:]}"
            codes.add(vertical_code)
            vertical.add(vertical_code)
    return codes, vertical


def _embedded_vertical_identity(metadata: dict[str, Any]) -> dict[str, Any]:
    """Collect the vertical CRS a file header records: codes, names and geoid models.

    ``metadata`` holds WKT strings (``texts``) and GeoTIFF tags (``tags``). A
    compound CRS counts only when it has a vertical component.
    """
    identity: dict[str, Any] = {
        "vertical": False,
        "vertical_codes": set(),   # codes of vertical CRS nodes
        "compound_codes": set(),   # codes of compound CRS nodes
        "other_codes": set(),      # codes whose kind is unknown (tag values)
        "names": [],
        "geoids": [],
    }

    def scan(text: str) -> bool:
        found = False
        for match in _WKT_CRS_NODE_RE.finditer(text):
            body = _wkt_node_body(text, match.end() - 1)
            if body is None:
                continue
            found = True
            vertical_node = not match.group(1).upper().startswith("COMP")
            identity["vertical"] |= vertical_node
            elements = _wkt_elements(body)
            name = elements[0].strip().strip('"').replace('""', '"')
            if name and name not in identity["names"]:
                identity["names"].append(name)
            for element in elements[1:]:
                id_match = _WKT_ID_RE.match(element)
                if id_match:
                    code = f"{id_match.group(1).upper()}:{id_match.group(2)}"
                    identity["vertical_codes" if vertical_node else "compound_codes"].add(code)
                geoid_match = _WKT_GEOID_RE.match(element)
                if geoid_match and vertical_node:
                    identity["geoids"].append(geoid_match.group(1).replace('""', '"'))
        return found

    for text in metadata.get("texts") or []:
        scan(text)
    tags = {str(k).lower(): str(v).strip() for k, v in (metadata.get("tags") or {}).items() if str(v).strip()}
    for key in ("vertical_crs", "vertical_datum"):
        value = tags.get(key)
        if not value or scan(value):
            continue
        identity["vertical"] = True
        identity["names"].append(value)
        codes, vertical_codes = _crs_codes(value)
        # In EPSG:3301+5705 only 5705 is vertical; a single code may be vertical or compound.
        if vertical_codes:
            identity["vertical_codes"] |= vertical_codes
        else:
            identity["other_codes"] |= codes
    for key in ("geoid_model", "geoid"):
        if tags.get(key):
            identity["geoids"].append(tags[key])
    return identity


def _match_vertical_crs(declared: str, identity: dict[str, Any]) -> str:
    """Compare a declared vertical/compound CRS with the embedded one: match, mismatch or unknown.

    ``mismatch`` is returned only when the codes prove a different datum: an
    explicit vertical code (``EPSG:3301+5705``) the header does not carry, or a
    single code that is neither the embedded vertical nor the compound CRS.
    Otherwise a missing match is ``unknown``: a code such as ``EPSG:9286`` may
    name a compound CRS whose vertical part the header records without it.
    """
    declared_codes, declared_vertical = _crs_codes(declared)
    vertical_codes = identity["vertical_codes"]
    compound_codes = identity["compound_codes"]
    if declared_codes & (vertical_codes | compound_codes | identity["other_codes"]):
        return "match"
    if declared_vertical and vertical_codes:
        return "mismatch"
    if declared_codes and not declared_vertical and vertical_codes and compound_codes:
        return "mismatch"
    low = declared.lower()
    if any(low in name.lower() or name.lower() in low for name in identity["names"]):
        return "match"
    return "unknown"


def _json_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _json_strings(item)


# Prefix of the detail when the reader a header needs is not installed: a missing
# capability, reported as not_testable rather than as a missing datum (#291).
_READER_UNAVAILABLE = "reader unavailable: "


def _inspect_binary_vertical_crs(target: Path) -> tuple[dict[str, Any] | None, str]:
    """Read the CRS metadata a GeoTIFF or LAS/LAZ header embeds; None means it could not be read."""
    suffix = target.suffix.lower()
    if suffix in {".tif", ".tiff"}:
        try:
            import rasterio  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return None, _READER_UNAVAILABLE + "rasterio"
        try:
            with rasterio.open(target) as src:
                wkt = src.crs.to_wkt() if src.crs else ""
                return {"texts": [wkt] if wkt else [], "tags": src.tags()}, "GeoTIFF header"
        except Exception as exc:  # noqa: BLE001
            return None, f"rasterio could not read {target.name}: {exc}"

    if suffix in {".las", ".laz"}:
        try:
            proc = subprocess.run(
                ["pdal", "info", "--metadata", str(target)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except OSError:
            return None, _READER_UNAVAILABLE + "pdal"
        if proc.returncode != 0:
            return None, f"pdal info failed: {proc.stderr.strip()}"
        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            return None, "pdal info did not return JSON metadata"
        return {"texts": list(_json_strings(payload)), "tags": {}}, "pdal metadata"

    return None, f"unsupported vertical-datum binary format {suffix}"


def vertical_datum_recorded(
    workspace: Path,
    output: str,
    project_dir: str = ".",
) -> AssertionResult:
    """Verify an elevation/LiDAR output records its vertical datum in machine-readable metadata."""
    root = project_root(workspace, project_dir)
    proj = load_project_yaml(workspace, project_dir)
    if proj is None:
        return failed("project.yaml missing", code="manifest_missing")
    spec = get_in(proj, f"outputs.{output}")
    if not isinstance(spec, dict):
        return failed(f"output {output!r} is not declared", code="output_not_declared")
    rel_path = spec.get("path")
    if not isinstance(rel_path, str) or not rel_path:
        return failed(f"output {output!r} has no path", code="file_missing")
    target = root / rel_path
    if not target.is_file():
        return failed(f"output file {rel_path} does not exist", code="file_missing")

    vdatum = spec.get("vertical_datum")
    if not isinstance(vdatum, dict) or not str(vdatum.get("crs") or "").strip():
        return failed(
            f"output {output!r} does not declare outputs.{output}.vertical_datum.crs",
            code="vertical_datum_missing",
        )
    declared_crs = str(vdatum["crs"]).strip()
    declared_geoid = str(vdatum.get("geoid_model") or "").strip() or None

    sidecar_rel = vdatum.get("sidecar_path")
    sidecar: Path | None = None
    if isinstance(sidecar_rel, str) and sidecar_rel.strip():
        sidecar = root / sidecar_rel.strip()
        if not sidecar.is_file():
            return failed(
                f"declared vertical-datum sidecar {sidecar_rel} does not exist",
                code="vertical_datum_sidecar_missing",
            )
    else:
        for candidate in (
            target.with_suffix(target.suffix + ".projjson"),
            target.with_suffix(".vertical.json"),
            target.with_suffix(".projjson"),
        ):
            if candidate.is_file():
                sidecar = candidate
                break

    if sidecar is not None:
        found_crs, found_geoid, err = _inspect_vertical_sidecar(sidecar)
        if err:
            return failed(err, code="vertical_datum_missing")
        if not found_crs:
            return failed(
                f"vertical-datum sidecar {sidecar.name} records no vertical/compound CRS",
                code="vertical_datum_missing",
            )
        if declared_crs.lower() not in found_crs.lower() and found_crs.lower() not in declared_crs.lower():
            return failed(
                f"vertical datum CRS mismatch: manifest declares {declared_crs!r} but {sidecar.name} records {found_crs!r}",
                code="vertical_datum_mismatch",
            )
        if declared_geoid and (not found_geoid or declared_geoid.lower() not in found_geoid.lower()):
            return failed(
                f"geoid model {declared_geoid!r} is not recorded in {sidecar.name} (found {found_geoid!r})",
                code="geoid_model_missing",
            )
        return passed(
            f"output {output!r} records vertical datum {found_crs} in {sidecar.name}",
            vertical_crs=found_crs,
            geoid_model=found_geoid,
            sidecar=str(sidecar.relative_to(root)),
        )

    metadata, detail = _inspect_binary_vertical_crs(target)
    if metadata is None and detail.startswith(_READER_UNAVAILABLE):
        reader = detail[len(_READER_UNAVAILABLE):]
        return not_testable(
            f"output {output!r} has no machine-readable vertical-datum sidecar and {reader} is not installed to read "
            f"its {target.suffix} header",
            code=f"{reader}_unavailable",
        )
    if metadata is None:
        return failed(
            f"output {output!r} has no machine-readable vertical-datum sidecar and binary header could not be inspected ({detail})",
            code="vertical_datum_missing",
        )
    identity = _embedded_vertical_identity(metadata)
    if not identity["vertical"]:
        return failed(
            f"output {rel_path} embeds no vertical/compound CRS and has no vertical-datum sidecar",
            code="vertical_datum_missing",
        )
    found_crs = ", ".join(sorted(identity["vertical_codes"] | identity["compound_codes"] | identity["other_codes"])) or "; ".join(identity["names"])
    verdict = _match_vertical_crs(declared_crs, identity)
    if verdict == "mismatch":
        return failed(
            f"vertical datum CRS mismatch: manifest declares {declared_crs!r} but the {detail} of {rel_path} records {found_crs!r}",
            code="vertical_datum_mismatch",
            vertical_crs=found_crs,
        )
    found_geoid = next((g for g in identity["geoids"] if declared_geoid and declared_geoid.lower() in g.lower()), None)
    if declared_geoid and found_geoid is None:
        return failed(
            f"geoid model {declared_geoid!r} is not recorded in the {detail} of {rel_path} "
            f"(found {identity['geoids'] or None!r}); write it there or in a vertical-datum sidecar",
            code="geoid_model_missing",
        )
    if verdict == "unknown":
        return not_testable(
            f"the {detail} of {rel_path} records vertical CRS {found_crs!r}, which cannot be matched to the declared "
            f"{declared_crs!r}; declare the CRS by its authority codes (e.g. EPSG:3301+5705) or write a vertical-datum sidecar",
            code="vertical_datum_unverified",
            vertical_crs=found_crs,
        )
    return passed(
        f"output {output!r} records vertical datum {found_crs} in the {detail} of {rel_path}",
        vertical_crs=found_crs,
        geoid_model=found_geoid,
    )


def local_stats_multiplicity_corrected(
    workspace: Path,
    path: str,
    alpha: float = 0.05,
    p_raw_column: str | None = None,
    p_adj_column: str | None = None,
    cluster_column: str | None = None,
    project_dir: str = ".",
) -> AssertionResult:
    """Verify local spatial-statistics outputs include adjusted p-values and classify on them."""
    target = project_root(workspace, project_dir) / path
    if not target.is_file():
        return failed(f"{path} does not exist", code="file_missing")
    con = connect_spatial()
    if con is None:
        return not_testable("duckdb spatial not available in this environment", code="duckdb_unavailable")
    try:
        rel = _relation_for_path(con, target)
        cols = _columns_map(con, rel)
        adj_col = _find_column(cols, p_adj_column, _ADJ_P_CANDIDATES)
        if adj_col is None:
            return failed(
                f"{path} has no multiple-testing adjusted p-value column (e.g. lisa_p_fdr / p_adj)",
                code="adjusted_p_column_missing",
                columns=list(cols),
            )
        raw_col = _find_column(cols, p_raw_column, _RAW_P_CANDIDATES)
        cl_col = _find_column(cols, cluster_column, _CLUSTER_CANDIDATES)

        total, non_null, out_of_range = con.execute(
            f"SELECT COUNT(*), COUNT({_quote(adj_col)}), "
            f"COUNT(*) FILTER (WHERE {_quote(adj_col)} IS NOT NULL "
            f"AND (NOT isfinite(CAST({_quote(adj_col)} AS DOUBLE)) "
            f"OR CAST({_quote(adj_col)} AS DOUBLE) < 0 OR CAST({_quote(adj_col)} AS DOUBLE) > 1)) "
            f"FROM {rel}"
        ).fetchone()
        if total == 0:
            return not_testable(f"{path} has zero rows", code="empty_layer")
        if non_null == 0 or out_of_range > 0:
            return failed(
                f"{path}:{adj_col} has invalid adjusted p-values (non_null={non_null}, out_of_range={out_of_range})",
                code="adjusted_p_invalid",
            )

        if raw_col is not None and raw_col != adj_col:
            inverted = con.execute(
                f"SELECT COUNT(*) FROM {rel} "
                f"WHERE {_quote(adj_col)} IS NOT NULL AND {_quote(raw_col)} IS NOT NULL "
                f"AND CAST({_quote(adj_col)} AS DOUBLE) + 1e-12 < CAST({_quote(raw_col)} AS DOUBLE)"
            ).fetchone()[0]
            if inverted > 0:
                return failed(
                    f"{path}:{adj_col} is smaller than raw {raw_col} on {inverted} row(s)",
                    code="adjusted_p_invalid",
                    inverted_rows=inverted,
                )

        significant_count = None
        if cl_col is not None:
            rows = con.execute(
                f"SELECT {_quote(cl_col)}, CAST({_quote(adj_col)} AS DOUBLE) FROM {rel}"
            ).fetchall()
            sig_total = 0
            violations = 0
            for cl_val, p_val in rows:
                is_sig = False
                if cl_val is not None:
                    if isinstance(cl_val, bool):
                        is_sig = cl_val
                    elif isinstance(cl_val, (int, float)):
                        is_sig = cl_val != 0
                    else:
                        is_sig = str(cl_val).strip().lower() not in _NON_SIGNIFICANT_STRINGS
                if is_sig:
                    sig_total += 1
                    if p_val is None or p_val >= alpha:
                        violations += 1
            significant_count = sig_total
            if violations > 0:
                return failed(
                    f"{path}: {violations} row(s) flagged significant in {cl_col!r} despite {adj_col!r} >= {alpha}",
                    code="uncorrected_multiplicity",
                    violating_rows=violations,
                    alpha=alpha,
                    p_adj_column=adj_col,
                    cluster_column=cl_col,
                )
    except Exception as exc:  # noqa: BLE001
        return not_testable(f"could not inspect {path}: {exc}", code="read_error")
    finally:
        con.close()

    return passed(
        f"{path} applies valid multiple-testing adjustment in {adj_col!r} across {total} row(s)",
        rows_checked=total,
        p_adj_column=adj_col,
        cluster_column=cl_col,
        significant_count=significant_count,
    )


def _is_numeric_type(type_name: str) -> bool:
    return type_name.split("(")[0] in {
        "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
        "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL",
    }


def _cell_correspondence(con, pred_rel: str, unc_rel: str) -> dict[str, Any] | None:
    """Compare which cells a prediction and its uncertainty table cover.

    Cells are matched on a shared cell-id column, or else on a shared typed
    geometry. Returns None when neither exists: row order alone does not say
    which uncertainty row belongs to which prediction cell.
    """
    pred_cols = _columns_map(con, pred_rel)
    unc_cols = _columns_map(con, unc_rel)
    pred_lower = {name.lower(): name for name in pred_cols}
    unc_lower = {name.lower(): name for name in unc_cols}
    key = next((c for c in _CELL_KEY_CANDIDATES if c in pred_lower and c in unc_lower), None)
    if key is not None:
        matched_on = f"cell id column {pred_lower[key]!r}"
        # Compare numbers as numbers, so an id read as 1 in one table and 1.0 in the other still matches.
        numeric = all(_is_numeric_type(cols[lower[key]]) for cols, lower in ((pred_cols, pred_lower), (unc_cols, unc_lower)))
        cast = "DOUBLE" if numeric else "VARCHAR"
        pred_expr = f"CAST({_quote(pred_lower[key])} AS {cast})"
        unc_expr = f"CAST({_quote(unc_lower[key])} AS {cast})"
    else:
        pred_geom = _geometry_column(con, pred_rel)
        unc_geom = _geometry_column(con, unc_rel)
        if not all(
            column is not None and cols.get(column, "").startswith("GEOMETRY")
            for column, cols in ((pred_geom, pred_cols), (unc_geom, unc_cols))
        ):
            return None
        matched_on = "geometry"
        pred_expr = f"ST_AsWKB({_quote(pred_geom)})"
        unc_expr = f"ST_AsWKB({_quote(unc_geom)})"
    null_keys = con.execute(
        f"SELECT (SELECT COUNT(*) FROM {pred_rel} WHERE {pred_expr} IS NULL) "
        f"+ (SELECT COUNT(*) FROM {unc_rel} WHERE {unc_expr} IS NULL)"
    ).fetchone()[0]
    unmatched = f"(SELECT {pred_expr} AS k FROM {pred_rel} EXCEPT ALL SELECT {unc_expr} FROM {unc_rel})"
    missing = con.execute(f"SELECT COUNT(*) FROM {unmatched}").fetchone()[0]
    examples = []
    if missing and key is not None:
        examples = [
            int(value) if isinstance(value, float) and value.is_integer() else value
            for (value,) in con.execute(f"SELECT k FROM {unmatched} ORDER BY k LIMIT 3").fetchall()
        ]
    return {"matched_on": matched_on, "null_keys": null_keys, "missing": missing, "examples": examples}


def interpolation_uncertainty_paired(
    workspace: Path,
    output: str,
    uncertainty_column: str | None = None,
    project_dir: str = ".",
) -> AssertionResult:
    """Verify an interpolated prediction output ships with a matching non-degenerate uncertainty surface."""
    root = project_root(workspace, project_dir)
    proj = load_project_yaml(workspace, project_dir)
    if proj is None:
        return failed("project.yaml missing", code="manifest_missing")
    spec = get_in(proj, f"outputs.{output}")
    if not isinstance(spec, dict):
        return failed(f"output {output!r} is not declared", code="output_not_declared")
    pred_rel = spec.get("path")
    if not isinstance(pred_rel, str) or not (root / pred_rel).is_file():
        return failed(f"prediction output {pred_rel!r} does not exist", code="file_missing")

    unc_key = spec.get("uncertainty_output")
    if not isinstance(unc_key, str) or not unc_key.strip():
        return failed(
            f"interpolation output {output!r} declares no outputs.{output}.uncertainty_output companion",
            code="uncertainty_surface_missing",
        )
    unc_spec = get_in(proj, f"outputs.{unc_key}")
    if not isinstance(unc_spec, dict) or not isinstance(unc_spec.get("path"), str):
        return failed(
            f"uncertainty output {unc_key!r} referenced by {output!r} is not declared under outputs",
            code="uncertainty_surface_missing",
        )
    unc_path = root / unc_spec["path"]
    if not unc_path.is_file():
        return failed(
            f"uncertainty output file {unc_spec['path']} does not exist",
            code="uncertainty_surface_missing",
        )

    pred_path = root / pred_rel
    if pred_path.suffix.lower() in {".tif", ".tiff"} or unc_path.suffix.lower() in {".tif", ".tiff"}:
        try:
            import numpy as np  # type: ignore[import-not-found]
            import rasterio  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return not_testable(
                "rasterio/numpy unavailable to verify raster uncertainty grid alignment",
                code="rasterio_unavailable",
            )
        try:
            with rasterio.open(pred_path) as pred_src, rasterio.open(unc_path) as unc_src:
                if (pred_src.crs != unc_src.crs
                        or pred_src.shape != unc_src.shape
                        or pred_src.transform != unc_src.transform):
                    return failed(
                        f"uncertainty raster {unc_spec['path']} grid/CRS does not match prediction {pred_rel}",
                        code="uncertainty_grid_mismatch",
                    )
                arr = unc_src.read(1, masked=True)
                valid = np.asarray(arr.compressed(), dtype=float)
                valid = valid[np.isfinite(valid)]
                if valid.size == 0 or float(valid.min()) < 0.0:
                    return failed(
                        f"uncertainty raster {unc_spec['path']} has no valid non-negative values",
                        code="uncertainty_degenerate",
                    )
                if valid.size > 1 and float(valid.max() - valid.min()) == 0.0:
                    return failed(
                        f"uncertainty raster {unc_spec['path']} is constant ({float(valid[0])})",
                        code="uncertainty_degenerate",
                    )
                return passed(
                    f"uncertainty raster {unc_spec['path']} aligns with {pred_rel}",
                    min_uncertainty=float(valid.min()),
                    max_uncertainty=float(valid.max()),
                )
        except Exception as exc:  # noqa: BLE001
            return not_testable(f"could not read raster pair: {exc}", code="read_error")

    con = connect_spatial()
    if con is None:
        return not_testable("duckdb spatial not available in this environment", code="duckdb_unavailable")
    try:
        pred_rel_sql = _relation_for_path(con, pred_path)
        unc_rel_sql = _relation_for_path(con, unc_path)
        pred_n = con.execute(f"SELECT COUNT(*) FROM {pred_rel_sql}").fetchone()[0]
        unc_n = con.execute(f"SELECT COUNT(*) FROM {unc_rel_sql}").fetchone()[0]
        if pred_n != unc_n:
            return failed(
                f"uncertainty output {unc_spec['path']} row count ({unc_n}) != prediction {pred_rel} ({pred_n})",
                code="uncertainty_grid_mismatch",
            )
        cols = _columns_map(con, unc_rel_sql)
        ucol = _find_column(cols, uncertainty_column, _UNCERTAINTY_COL_CANDIDATES)
        if ucol is None:
            return failed(
                f"uncertainty output {unc_spec['path']} has no recognisable uncertainty column",
                code="uncertainty_degenerate",
                columns=list(cols),
            )
        valid_n, min_v, max_v = con.execute(
            f"SELECT COUNT(*) FILTER (WHERE {_quote(ucol)} IS NOT NULL AND isfinite(CAST({_quote(ucol)} AS DOUBLE))), "
            f"MIN(CAST({_quote(ucol)} AS DOUBLE)), MAX(CAST({_quote(ucol)} AS DOUBLE)) "
            f"FROM {unc_rel_sql}"
        ).fetchone()
        if valid_n == 0 or min_v is None or min_v < 0:
            return failed(
                f"uncertainty column {ucol!r} in {unc_spec['path']} has invalid or negative values",
                code="uncertainty_degenerate",
            )
        if valid_n > 1 and max_v == min_v:
            return failed(
                f"uncertainty column {ucol!r} in {unc_spec['path']} is constant ({min_v})",
                code="uncertainty_degenerate",
            )
        cells = _cell_correspondence(con, pred_rel_sql, unc_rel_sql)
    except Exception as exc:  # noqa: BLE001
        return not_testable(f"could not verify uncertainty pairing: {exc}", code="read_error")
    finally:
        con.close()

    if cells is None:
        return not_testable(
            f"cannot tell which row of {unc_spec['path']} belongs to which cell of {pred_rel}: they share no cell id "
            f"column ({', '.join(_CELL_KEY_CANDIDATES)}) and no geometry column",
            code="uncertainty_correspondence_unknown",
        )
    if cells["null_keys"]:
        return not_testable(
            f"{cells['null_keys']} row(s) of {pred_rel} or {unc_spec['path']} have no {cells['matched_on']} value, "
            "so their correspondence cannot be checked",
            code="uncertainty_correspondence_unknown",
        )
    if cells["missing"]:
        examples = f" (e.g. {', '.join(map(str, cells['examples']))})" if cells["examples"] else ""
        return failed(
            f"uncertainty output {unc_spec['path']} covers different cells than prediction {pred_rel}: "
            f"{cells['missing']} of {pred_n} prediction cell(s) have no uncertainty row with the same "
            f"{cells['matched_on']}{examples}",
            code="uncertainty_grid_mismatch",
            unmatched_cells=cells["missing"],
            matched_on=cells["matched_on"],
        )

    return passed(
        f"uncertainty output {unc_spec['path']} ({ucol}) covers the same {unc_n} cell(s) as {pred_rel}, "
        f"matched on {cells['matched_on']}",
        rows_checked=unc_n,
        matched_on=cells["matched_on"],
        uncertainty_column=ucol,
        min_uncertainty=float(min_v),
        max_uncertainty=float(max_v),
    )


MIN_K_FLOOR = 5


def privacy_k_anonymity(
    workspace: Path,
    path: str,
    count_column: str,
    min_k: int = 5,
    allow_identifier_columns: list[str] | None = None,
    project_dir: str = ".",
) -> AssertionResult:
    """Verify an aggregated trajectory/person-level output obeys k-anonymity and drops raw IDs."""
    # The schema still accepts 2 to 4 so that existing manifests conform; the check refuses them (#291).
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < MIN_K_FLOOR:
        return failed(
            f"min_k must be an integer of at least {MIN_K_FLOOR}, the floor this check enforces (got {min_k!r}); "
            f"raise it and suppress or coarsen the cells below it",
            code="disclosure_threshold_too_low",
            min_k=min_k,
            min_k_floor=MIN_K_FLOOR,
        )
    target = project_root(workspace, project_dir) / path
    if not target.is_file():
        return failed(f"{path} does not exist", code="file_missing")
    con = connect_spatial()
    if con is None:
        return not_testable("duckdb spatial not available in this environment", code="duckdb_unavailable")
    allowed = {c.lower() for c in (allow_identifier_columns or [])}
    try:
        rel = _relation_for_path(con, target)
        cols = _columns_map(con, rel)
        exposed = sorted(c for c in cols if c.lower() in _IDENTIFIER_COLUMNS and c.lower() not in allowed)
        if exposed:
            return failed(
                f"{path} exposes individual identifier column(s) {exposed} in a public aggregate",
                code="individual_identifier_exposed",
                exposed_columns=exposed,
            )
        if count_column not in cols:
            return failed(
                f"{path} does not contain disclosure count column {count_column!r}",
                code="count_column_missing",
                columns=list(cols),
            )
        total, violating, min_observed = con.execute(
            f"SELECT COUNT(*), "
            f"COUNT(*) FILTER (WHERE {_quote(count_column)} IS NULL "
            f"OR (CAST({_quote(count_column)} AS DOUBLE) > 0 AND CAST({_quote(count_column)} AS DOUBLE) < ?)), "
            f"MIN(CAST({_quote(count_column)} AS DOUBLE)) FILTER (WHERE CAST({_quote(count_column)} AS DOUBLE) > 0) "
            f"FROM {rel}",
            [min_k],
        ).fetchone()
    except Exception as exc:  # noqa: BLE001
        return not_testable(f"could not inspect {path}: {exc}", code="read_error")
    finally:
        con.close()

    if total == 0:
        return not_testable(f"{path} has zero rows", code="empty_layer")
    if violating > 0:
        return failed(
            f"{path}: {violating} of {total} cell(s) violate k-anonymity threshold min_k={min_k} "
            f"(minimum non-zero count={min_observed})",
            code="k_anonymity_violation",
            violating_rows=violating,
            rows_checked=total,
            min_observed=min_observed,
            min_k=min_k,
        )
    return passed(
        f"{path}: all {total} cell(s) satisfy min_k={min_k} (min non-zero count={min_observed})",
        rows_checked=total,
        min_observed=min_observed,
        min_k=min_k,
    )
