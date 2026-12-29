"""Clean-rerun and reproducibility assertions."""

from __future__ import annotations

import hashlib
import json
import math
import shlex
import sqlite3
from pathlib import Path
from typing import Any

from .spatial import connect_spatial
from .tables import read_table

from . import failed, load_json, load_project_yaml, not_testable, passed, project_root

CLEAN_RERUN_EVIDENCE = ".openmapstack-clean-rerun.json"
DEFAULT_IGNORED_FIELDS = {
    "completed_at",
    "created_at",
    "generated_at",
    "inputs_hash",
    "outputs_hash",
    "run_id",
    "started_at",
    "timestamp",
    "updated_at",
}


def _stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _normalize_number(value: Any) -> Any:
    if isinstance(value, float):
        if value == 0:
            return 0.0
        return round(value, 12)
    return value


def _canonical_sequence(values: list[Any], *, reversible: bool) -> list[Any]:
    normalized = [_normalize_json(item, set()) for item in values]
    candidates = [normalized]
    if reversible:
        candidates.append(list(reversed(normalized)))
    return min(candidates, key=_stable_json)


_BYTE_COMPARE_CHUNK_SIZE = 65536
_SQLITE_SUFFIXES = frozenset({".gpkg", ".sqlite", ".sqlite3", ".db"})
_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-journal")


def _has_sqlite_sidecar(path: Path) -> bool:
    return any(path.with_name(path.name + suffix).exists() for suffix in _SQLITE_SIDECAR_SUFFIXES)


def _files_byte_equal(left: Path, right: Path) -> bool:
    for path in (left, right):
        if path.suffix.lower() in _SQLITE_SUFFIXES or _has_sqlite_sidecar(path):
            return False
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as left_fh, right.open("rb") as right_fh:
        while True:
            left_chunk = left_fh.read(_BYTE_COMPARE_CHUNK_SIZE)
            right_chunk = right_fh.read(_BYTE_COMPARE_CHUNK_SIZE)
            if left_chunk != right_chunk:
                return False
            if not left_chunk:
                return True


def _least_rotation_index(keys: list[str]) -> int:
    """Return the smallest starting index achieving the least rotation of ``keys`` in O(N)."""
    n = len(keys)
    if n <= 1:
        return 0
    doubled = keys + keys
    i = 0
    j = 1
    k = 0
    while i < n and j < n and k < n:
        a = doubled[i + k]
        b = doubled[j + k]
        if a == b:
            k += 1
        elif a > b:
            i += k + 1
            if i == j:
                i += 1
            k = 0
        else:
            j += k + 1
            if j == i:
                j += 1
            k = 0
    return i if i < j else j


def _canonical_ring(coordinates: list[Any]) -> list[Any]:
    if not coordinates:
        return []
    points = [_normalize_json(point, set()) for point in coordinates]
    if len(points) > 1 and points[0] == points[-1]:
        points = points[:-1]
    if not points:
        return []
    if len(points) == 1:
        return [points[0], points[0]]

    # Append the JSON array separator "," to each point's serialized form.
    # Because every serialized JSON value followed by "," is prefix-free (no
    # valid JSON value can begin with a complete JSON value followed by ","),
    # and every rotation has the same multiset of point keys (hence equal total
    # length and identical leading "[" / trailing "]"), lexicographical tuple
    # order over these keys matches whole-rotation _stable_json string order
    # identically, including ties.
    fwd_keys = [_stable_json(point) + "," for point in points]
    rev_keys = fwd_keys[::-1]
    fwd_start = _least_rotation_index(fwd_keys)
    rev_start = _least_rotation_index(rev_keys)

    fwd_rot_keys = fwd_keys[fwd_start:] + fwd_keys[:fwd_start]
    rev_rot_keys = rev_keys[rev_start:] + rev_keys[:rev_start]
    if rev_rot_keys < fwd_rot_keys:
        rev_points = points[::-1]
        canonical = rev_points[rev_start:] + rev_points[:rev_start]
    else:
        canonical = points[fwd_start:] + points[:fwd_start]
    return canonical + [canonical[0]]


def _normalize_geometry(geometry: Any, ignored_fields: set[str]) -> Any:
    if not isinstance(geometry, dict):
        return _normalize_json(geometry, ignored_fields)
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    result = {
        key: _normalize_json(value, ignored_fields)
        for key, value in geometry.items()
        if key not in ignored_fields and key not in {"coordinates", "geometries"}
    }
    if geometry_type == "Point":
        result["coordinates"] = _normalize_json(coordinates, ignored_fields)
    elif geometry_type == "MultiPoint" and isinstance(coordinates, list):
        result["coordinates"] = sorted(
            (_normalize_json(point, ignored_fields) for point in coordinates), key=_stable_json
        )
    elif geometry_type == "LineString" and isinstance(coordinates, list):
        result["coordinates"] = _canonical_sequence(coordinates, reversible=True)
    elif geometry_type == "MultiLineString" and isinstance(coordinates, list):
        result["coordinates"] = sorted(
            (_canonical_sequence(line, reversible=True) for line in coordinates), key=_stable_json
        )
    elif geometry_type == "Polygon" and isinstance(coordinates, list):
        rings = [_canonical_ring(ring) for ring in coordinates]
        result["coordinates"] = rings[:1] + sorted(rings[1:], key=_stable_json)
    elif geometry_type == "MultiPolygon" and isinstance(coordinates, list):
        polygons = []
        for polygon in coordinates:
            rings = [_canonical_ring(ring) for ring in polygon]
            polygons.append(rings[:1] + sorted(rings[1:], key=_stable_json))
        result["coordinates"] = sorted(polygons, key=_stable_json)
    elif geometry_type == "GeometryCollection":
        result["geometries"] = sorted(
            (_normalize_geometry(item, ignored_fields) for item in geometry.get("geometries", [])),
            key=_stable_json,
        )
    else:
        result["coordinates"] = _normalize_json(coordinates, ignored_fields)
    return result


def _normalize_json(value: Any, ignored_fields: set[str]) -> Any:
    if isinstance(value, dict):
        value_type = value.get("type")
        if value_type in {
            "Point",
            "MultiPoint",
            "LineString",
            "MultiLineString",
            "Polygon",
            "MultiPolygon",
            "GeometryCollection",
        }:
            return _normalize_geometry(value, ignored_fields)
        result = {
            key: _normalize_json(item, ignored_fields)
            for key, item in value.items()
            if key not in ignored_fields
        }
        if value_type == "FeatureCollection" and isinstance(result.get("features"), list):
            result["features"] = sorted(result["features"], key=_stable_json)
        return result
    if isinstance(value, list):
        return [_normalize_json(item, ignored_fields) for item in value]
    return _normalize_number(value)


def _sql_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _parquet_snapshot(path: Path, ignored_fields: set[str]) -> dict[str, Any]:
    escaped_path = path.as_posix().replace("'", "''")
    connection = connect_spatial()
    if connection is None:
        raise RuntimeError("DuckDB Spatial is not preinstalled")
    try:
        columns = connection.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{escaped_path}')"
        ).fetchall()
        selected: list[str] = []
        schema: list[dict[str, str]] = []
        names: list[str] = []
        for name, type_name, *_ in columns:
            names.append(name)
            schema.append({"name": name, "type": type_name})
            identifier = _sql_identifier(name)
            if str(type_name).upper().startswith("GEOMETRY"):
                selected.append(f"ST_AsGeoJSON({identifier})")
            else:
                selected.append(identifier)
        rows = connection.execute(
            f"SELECT {', '.join(selected)} FROM read_parquet('{escaped_path}')"
        ).fetchall()
    finally:
        connection.close()

    normalized_rows = []
    for row in rows:
        item: dict[str, Any] = {}
        for name, value, column in zip(names, row, schema, strict=True):
            if column["type"].upper().startswith("GEOMETRY") and isinstance(value, str):
                value = _normalize_geometry(json.loads(value), ignored_fields)
            else:
                value = _normalize_json(value, ignored_fields)
            item[name] = value
        normalized_rows.append(item)
    return {"schema": schema, "rows": sorted(normalized_rows, key=_stable_json)}


def _geopackage_snapshot(path: Path, ignored_fields: set[str]) -> Any:
    """Schema, core metadata and rows of a GeoPackage, without its write time.

    ``gpkg_contents.last_change`` records when the file was written, so a
    byte hash reports every rebuild as changed even when no feature differs.
    Everything a consumer interprets is kept: column definitions, geometry
    columns and the SRS definitions they reference. Geometry blobs are
    compared as stored: one writer encodes one geometry identically.
    """
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)

    def metadata(query: str) -> list[list[Any]]:
        try:
            return [list(row) for row in connection.execute(query).fetchall()]
        except sqlite3.OperationalError:  # optional table absent
            return []

    try:
        contents = connection.execute(
            "SELECT table_name, data_type, srs_id, min_x, min_y, max_x, max_y FROM gpkg_contents ORDER BY table_name"
        ).fetchall()
        geometry_columns = metadata("SELECT * FROM gpkg_geometry_columns ORDER BY table_name")
        spatial_reference_systems = metadata(
            "SELECT srs_name, srs_id, organization, organization_coordsys_id, definition"
            " FROM gpkg_spatial_ref_sys ORDER BY srs_id"
        )
        schemas = {}
        tables = {}
        for table_name, *_ in contents:
            schemas[table_name] = [
                list(column[1:]) for column in connection.execute(f"PRAGMA table_info({_sql_identifier(table_name)})")
            ]
            cursor = connection.execute(f"SELECT * FROM {_sql_identifier(table_name)}")
            names = [column[0] for column in cursor.description]
            rows = [
                {
                    name: value.hex() if isinstance(value, bytes) else _normalize_json(value, ignored_fields)
                    for name, value in zip(names, row, strict=True)
                    if name not in ignored_fields
                }
                for row in cursor.fetchall()
            ]
            tables[table_name] = sorted(rows, key=_stable_json)
    finally:
        connection.close()
    return {
        "contents": [list(row) for row in contents],
        "geometry_columns": geometry_columns,
        "spatial_reference_systems": spatial_reference_systems,
        "schemas": schemas,
        "tables": tables,
    }


def _semantic_snapshot(path: Path, ignored_fields: set[str]) -> Any:
    suffix = path.suffix.lower()
    if suffix in {".json", ".geojson"}:
        return _normalize_json(json.loads(path.read_text(encoding="utf-8")), ignored_fields)
    if suffix in {".parquet", ".geoparquet"}:
        return _parquet_snapshot(path, ignored_fields)
    if suffix == ".gpkg":
        return _geopackage_snapshot(path, ignored_fields)
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def clean_execution_succeeded(workspace: Path, rerun_workspace: str) -> Any:
    """Require the runner-owned clean rerun and post-run validation to succeed."""
    evidence_path = Path(rerun_workspace) / CLEAN_RERUN_EVIDENCE
    evidence = load_json(evidence_path)
    if evidence is None:
        return not_testable(f"clean-rerun evidence is missing: {evidence_path}", code="evidence_missing")
    if evidence.get("status") != "passed":
        return failed(
            f"clean rerun failed during {evidence.get('stage')}: {evidence.get('error', 'unknown error')}",
            rerun_stage=evidence.get("stage"),
            code="clean_rerun_failed",
        )
    return passed(
        "canonical entrypoint succeeded in a clean workspace and artifacts revalidated",
        preserved_paths=evidence.get("preserved_paths", []),
    )


def outputs_semantically_equal(
    workspace: Path,
    rerun_workspace: str,
    paths: list[str],
    project_dir: str = ".",
    ignored_fields: list[str] | None = None,
) -> Any:
    """Compare outputs after normalizing row, feature, and geometry representation."""
    root = project_root(workspace, project_dir)
    rerun_root = Path(rerun_workspace)
    if not rerun_root.exists():
        return not_testable(f"rerun workspace {rerun_workspace} does not exist", code="rerun_workspace_missing")
    ignored = set(ignored_fields or [])
    missing: list[str] = []
    mismatches: list[str] = []
    errors: dict[str, str] = {}
    for relative in paths:
        original = root / relative
        rerun = rerun_root / relative
        if not original.is_file() or not rerun.is_file():
            missing.append(relative)
            continue
        try:
            if _files_byte_equal(original, rerun):
                continue
            if _semantic_snapshot(original, ignored) != _semantic_snapshot(rerun, ignored):
                mismatches.append(relative)
        except Exception as exc:  # noqa: BLE001
            errors[relative] = f"{type(exc).__name__}: {exc}"
    if missing:
        return failed(f"outputs missing in one of the two runs: {missing}", missing=missing, code="output_missing")
    if errors:
        return not_testable("could not normalize one or more outputs", errors=errors, code="normalize_error")
    if mismatches:
        return failed(f"semantic outputs changed across clean rerun: {mismatches}", mismatches=mismatches, code="output_semantically_changed")
    return passed(f"all {len(paths)} outputs are semantically equal across the clean rerun")


def _table_snapshot(path: Path) -> dict[str, Any]:
    columns, rows = read_table(path)
    return {"columns": columns, "rows": sorted(_stable_json([_normalize_number(v) for v in row]) for row in rows)}


def tables_semantically_equal(
    workspace: Path,
    rerun_workspace: str,
    paths: list[str],
    project_dir: str = ".",
) -> Any:
    """Compare `kind: table` outputs and their downloads by value across a clean rerun.

    Rows are an unordered multiset, as in the geodata snapshots. An XLSX
    file's embedded write time or a different CSV quoting style is not a
    change; a changed column, value or row is.
    """
    root = project_root(workspace, project_dir)
    rerun_root = Path(rerun_workspace)
    if not rerun_root.exists():
        return not_testable(f"rerun workspace {rerun_workspace} does not exist", code="rerun_workspace_missing")
    missing: list[str] = []
    mismatches: list[str] = []
    errors: dict[str, str] = {}
    for relative in paths:
        original = root / relative
        rerun = rerun_root / relative
        if not original.is_file() or not rerun.is_file():
            missing.append(relative)
            continue
        try:
            if _files_byte_equal(original, rerun):
                continue
            if _table_snapshot(original) != _table_snapshot(rerun):
                mismatches.append(relative)
        except Exception as exc:  # noqa: BLE001
            errors[relative] = f"{type(exc).__name__}: {exc}"
    if missing:
        return failed(f"tables missing in one of the two runs: {missing}", missing=missing, code="output_missing")
    if errors:
        return not_testable("could not read one or more tables", errors=errors, code="normalize_error")
    if mismatches:
        return failed(f"table values changed across clean rerun: {mismatches}", mismatches=mismatches, code="output_semantically_changed")
    return passed(f"all {len(paths)} tables hold the same values across the clean rerun")


def _is_nan(value: Any) -> bool:
    try:
        return math.isnan(value)
    except TypeError:
        return False


def _values_equal(left: tuple[Any, ...], right: tuple[Any, ...]) -> bool:
    if len(left) != len(right):
        return False
    for left_val, right_val in zip(left, right, strict=True):
        if left_val is None or right_val is None:
            if left_val is not None or right_val is not None:
                return False
        elif _is_nan(left_val) and _is_nan(right_val):
            continue
        elif left_val != right_val:
            return False
    return True


def _json_scalar(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    try:
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
    except TypeError:
        pass
    return value


def _json_values(values: tuple[Any, ...]) -> list[Any]:
    return [_json_scalar(value) for value in values]


_RASTER_SIDECAR_SUFFIXES = (".msk", ".MSK", ".aux.xml", ".AUX.XML")


def _has_raster_sidecar(path: Path) -> bool:
    return any(path.with_name(path.name + suffix).exists() for suffix in _RASTER_SIDECAR_SUFFIXES)


def _crs_label(crs: Any) -> str | None:
    if crs is None:
        return None
    return crs.to_string() or crs.to_wkt()


def _compare_rasters(original: Path, rerun: Path, rasterio: Any, np: Any) -> dict[str, Any] | None:
    """Return evidence for the first semantic difference between two rasters, or None.

    Reads whole bands into memory one band at a time.
    """
    with rasterio.open(original) as left, rasterio.open(rerun) as right:
        if left.crs != right.crs:
            return {
                "property": "crs",
                "original": _crs_label(left.crs),
                "rerun": _crs_label(right.crs),
            }
        if left.transform != right.transform:
            return {
                "property": "transform",
                "original": _json_values(tuple(left.transform)[:6]),
                "rerun": _json_values(tuple(right.transform)[:6]),
            }
        if left.width != right.width:
            return {"property": "width", "original": left.width, "rerun": right.width}
        if left.height != right.height:
            return {"property": "height", "original": left.height, "rerun": right.height}
        if left.count != right.count:
            return {"property": "count", "original": left.count, "rerun": right.count}
        if left.dtypes != right.dtypes:
            return {"property": "dtypes", "original": list(left.dtypes), "rerun": list(right.dtypes)}
        if not _values_equal(left.nodatavals, right.nodatavals):
            return {
                "property": "nodatavals",
                "original": _json_values(left.nodatavals),
                "rerun": _json_values(right.nodatavals),
            }
        if not _values_equal(left.scales, right.scales):
            return {
                "property": "scales",
                "original": _json_values(left.scales),
                "rerun": _json_values(right.scales),
            }
        if not _values_equal(left.offsets, right.offsets):
            return {
                "property": "offsets",
                "original": _json_values(left.offsets),
                "rerun": _json_values(right.offsets),
            }
        for band in range(1, left.count + 1):
            left_mask = left.read_masks(band)
            right_mask = right.read_masks(band)
            differing_mask = int(np.count_nonzero(left_mask != right_mask))
            if differing_mask:
                return {
                    "property": "mask",
                    "band": band,
                    "differing_pixels": differing_mask,
                }
            left_pixels = left.read(band)
            right_pixels = right.read(band)
            valid = left_mask != 0
            left_valid = left_pixels[valid]
            right_valid = right_pixels[valid]
            if np.issubdtype(left_pixels.dtype, np.complexfloating):
                # Real and imaginary parts separately: NaN equals NaN, finite values exactly.
                diff_mask = np.zeros(left_valid.shape, dtype=bool)
                for part in (np.real, np.imag):
                    left_part, right_part = part(left_valid), part(right_valid)
                    diff_mask |= (left_part != right_part) & ~(
                        np.isnan(left_part) & np.isnan(right_part)
                    )
                if diff_mask.any():
                    return {
                        "property": "pixels",
                        "band": band,
                        "differing_pixels": int(np.count_nonzero(diff_mask)),
                    }
            elif np.issubdtype(left_pixels.dtype, np.floating):
                if not np.array_equal(left_valid, right_valid, equal_nan=True):
                    diff_mask = (left_valid != right_valid) & ~(
                        np.isnan(left_valid) & np.isnan(right_valid)
                    )
                    return {
                        "property": "pixels",
                        "band": band,
                        "differing_pixels": int(np.count_nonzero(diff_mask)),
                    }
            else:
                differing = int(np.count_nonzero(left_valid != right_valid))
                if differing:
                    return {
                        "property": "pixels",
                        "band": band,
                        "differing_pixels": differing,
                    }
    return None


def _format_raster_diff(relative: str, diff: dict[str, Any]) -> str:
    prop = diff["property"]
    if prop in {"pixels", "mask"}:
        return f"{relative} ({prop} band {diff['band']}: {diff['differing_pixels']} differing)"
    return f"{relative} ({prop})"


def rasters_semantically_equal(
    workspace: Path,
    rerun_workspace: str,
    paths: list[str],
    project_dir: str = ".",
) -> Any:
    """Compare GeoTIFF outputs across a clean rerun by georeferencing, metadata, masks, and pixels.

    Byte-identical files without `.msk` or `.aux.xml` sidecars pass without
    opening rasterio. Otherwise rasterio compares CRS, affine transform,
    dimensions, band count, per-band dtypes, nodata values, band scales, band
    offsets, per-band validity masks, and whole-band pixel values at valid
    pixels read into memory one band at a time.
    """
    root = project_root(workspace, project_dir)
    rerun_root = Path(rerun_workspace)
    if not rerun_root.exists():
        return not_testable(f"rerun workspace {rerun_workspace} does not exist", code="rerun_workspace_missing")
    missing: list[str] = []
    to_compare: list[tuple[str, Path, Path]] = []
    errors: dict[str, str] = {}
    for relative in paths:
        original = root / relative
        rerun = rerun_root / relative
        if not original.is_file() or not rerun.is_file():
            missing.append(relative)
            continue
        try:
            if (
                not _has_raster_sidecar(original)
                and not _has_raster_sidecar(rerun)
                and _files_byte_equal(original, rerun)
            ):
                continue
        except Exception as exc:  # noqa: BLE001
            errors[relative] = f"{type(exc).__name__}: {exc}"
            continue
        to_compare.append((relative, original, rerun))
    if missing:
        return failed(f"rasters missing in one of the two runs: {missing}", missing=missing, code="output_missing")
    if to_compare:
        try:
            import rasterio
            import numpy as np
        except ImportError:
            return not_testable(
                "rasterio is not installed; install openmapstack[raster] (needs Python 3.12 or newer) "
                "to compare GeoTIFF outputs across reruns",
                code="raster_reader_missing",
            )
    mismatches: list[str] = []
    evidence: dict[str, dict[str, Any]] = {}
    for relative, original, rerun in to_compare:
        try:
            diff = _compare_rasters(original, rerun, rasterio, np)
        except Exception as exc:  # noqa: BLE001
            errors[relative] = f"{type(exc).__name__}: {exc}"
            continue
        if diff is not None:
            mismatches.append(relative)
            evidence[relative] = diff
    if mismatches:
        summary = ", ".join(_format_raster_diff(path, evidence[path]) for path in mismatches)
        detail = f"raster outputs changed across clean rerun: {summary}"
        extra: dict[str, Any] = {}
        if errors:
            error_summary = ", ".join(f"{path}: {msg}" for path, msg in errors.items())
            detail += f"; also could not read: {error_summary}"
            extra["errors"] = errors
        return failed(
            detail,
            mismatches=mismatches,
            evidence=evidence,
            code="output_semantically_changed",
            **extra,
        )
    if errors:
        error_summary = ", ".join(f"{path}: {msg}" for path, msg in errors.items())
        return not_testable(
            f"could not read one or more rasters ({error_summary})",
            errors=errors,
            code="normalize_error",
        )
    return passed(f"all {len(paths)} rasters are semantically equal across the clean rerun")


def outputs_hash_stable(
    workspace: Path, rerun_workspace: str, paths: list[str], project_dir: str = "."
) -> Any:
    """Backward-compatible byte comparison; prefer outputs_semantically_equal."""
    root = project_root(workspace, project_dir)
    rerun_root = Path(rerun_workspace)
    missing: list[str] = []
    mismatches: list[str] = []
    for relative in paths:
        original = root / relative
        rerun = rerun_root / relative
        if not original.is_file() or not rerun.is_file():
            missing.append(relative)
        elif original.read_bytes() != rerun.read_bytes():
            mismatches.append(relative)
    if missing:
        return not_testable(f"outputs missing in one of the two runs: {missing}", code="output_missing")
    if mismatches:
        return failed(f"outputs not hash-stable across clean rerun: {mismatches}", code="output_hash_changed")
    return passed(f"all {len(paths)} declared outputs byte-identical across independent reruns")


def validation_report_reproducible(
    workspace: Path,
    rerun_workspace: str,
    project_dir: str = ".",
    report_path: str = "validation/latest-report.json",
    ignored_fields: list[str] | None = None,
) -> Any:
    """Compare complete validation evidence, excluding nondeterministic metadata."""
    root = project_root(workspace, project_dir)
    report_a = load_json(root / report_path)
    report_b = load_json(Path(rerun_workspace) / report_path)
    if report_a is None or report_b is None:
        return not_testable("validation report missing in one of the two runs", code="report_missing")

    explicit_ignored = set(ignored_fields or [])
    normalized_a = _normalize_json(
        {key: value for key, value in report_a.items() if key not in DEFAULT_IGNORED_FIELDS},
        explicit_ignored,
    )
    normalized_b = _normalize_json(
        {key: value for key, value in report_b.items() if key not in DEFAULT_IGNORED_FIELDS},
        explicit_ignored,
    )
    for normalized in (normalized_a, normalized_b):
        if isinstance(normalized, dict) and isinstance(normalized.get("checks"), list):
            normalized["checks"] = sorted(normalized["checks"], key=_stable_json)
    if normalized_a != normalized_b:
        return failed(
            "validation evidence changed across rerun "
            f"(status {report_a.get('status')!r} vs {report_b.get('status')!r})",
            code="validation_evidence_changed",
        )
    return passed(f"validation evidence reproduces with status {report_a.get('status')!r}")


def no_chat_dependency(workspace: Path, project_dir: str = ".") -> Any:
    """Require declared canonical dependencies to avoid transcript-like state."""
    root = project_root(workspace, project_dir)
    project = load_project_yaml(workspace, project_dir)
    implementation = (
        ((project or {}).get("runtime") or {}).get("implementation") or {}
        if isinstance(project, dict)
        else {}
    )
    paths: list[str] = []
    pipeline = implementation.get("pipeline") if isinstance(implementation, dict) else None
    if isinstance(pipeline, str):
        paths.append(pipeline)
    command = implementation.get("command") if isinstance(implementation, dict) else None
    if isinstance(command, str):
        try:
            command = shlex.split(command)
        except ValueError as exc:
            return failed(f"canonical command cannot be parsed: {exc}", code="command_unparseable")
    if isinstance(command, list):
        for token in command:
            if not isinstance(token, str) or token.startswith("-"):
                continue
            candidate = root / token
            try:
                candidate.resolve().relative_to(root.resolve())
            except ValueError:
                continue
            if candidate.is_file():
                paths.append(token)
    dependencies = implementation.get("dependencies", []) if isinstance(implementation, dict) else []
    if isinstance(dependencies, list):
        paths.extend(item for item in dependencies if isinstance(item, str))
    if not paths:
        return not_testable("canonical pipeline/dependencies are not declared", code="dependencies_undeclared")

    forbidden = ["chat_history", "conversation.json", "transcript.txt", "chat_log"]
    hits: list[str] = []
    for relative in paths:
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits.extend(f"{relative}:{token}" for token in forbidden if token in text)
    if hits:
        return failed(f"canonical project dependencies reference conversation state: {hits}", code="chat_dependency_found")
    return passed("canonical project dependencies contain no chat/transcript references")
