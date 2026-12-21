"""Conditional metamorphic relations for projects with no golden answer.

A metamorphic relation asks: if I perturb an input or a parameter in a
controlled way, does the output change the way the analysis semantics say it
must? It needs no frozen answer, which is what makes it usable on a user's
own data -- and it is *conditional*: each relation holds only under declared
preconditions, and a relation that cannot be addressed safely reports
``not_testable`` with the reason, never a pass.

Relations are declared in ``validation.metamorphic[]``:

.. code-block:: yaml

    validation:
      metamorphic:
        - id: parcel-order
          relation: input_permutation_invariance
          source: {path: data/source/parcels.geojson}
          outputs: [candidate_parcels]
          key: cadastral_id
          preconditions:
            tie_break: "candidates are keyed by cadastral_id; no order-dependent selection"
        - id: parcel-duplicates
          relation: duplicate_resistance
          source: {path: data/source/parcels.geojson}
          outputs: [candidate_parcels]
          key: cadastral_id
          preconditions: {dedup_key: cadastral_id, measure: set}
        - id: road-distance-monotonic
          relation: positive_buffer_monotonicity
          parameter: road_distance_m
          variant: {multiply: 1.5}
          outputs: [candidate_parcels]
          key: cadastral_id
          preconditions: {predicate: within_distance, expected: superset}

Every relation runs the canonical entrypoint in an isolated copy prepared
exactly like a clean rerun (``openmapstack.rerun.prepare_clean_workspace``),
perturbs only that copy, compares the copy's outputs with the project's
produced outputs, and removes the copy. The project's own ``data/source`` and
``data/overrides`` are hashed before and after; a variant that reaches back
and mutates them fails outright.

Implemented relations and their machine-checked preconditions:

``input_permutation_invariance``
    Source features are shuffled (deterministically, from ``seed``). Every
    listed output must be semantically equal. Precondition: a declared
    ``tie_break`` rule and a ``key`` that is unique in the baseline output.
``duplicate_resistance``
    Every source feature is appended once more. Outputs must be equal.
    Precondition: ``dedup_key`` is unique in the source, and ``measure`` is
    ``set``. This relation is invalid for counts and sums, which legitimately
    change when rows are duplicated; declaring another measure is rejected.
``positive_buffer_monotonicity``
    A declared numeric parameter is increased through its binding. Every
    baseline output key must survive in the variant (``superset``).
    Precondition: the parameter is declared, positive, and the variant is a
    strict increase; the ``predicate`` names an inclusion predicate.
``exclusion_buffer_monotonicity``
    The mirror image, for "at least N metres from ...": the parameter is
    increased and no key may appear that the baseline lacked (``subset``).
    Same preconditions; the ``predicate`` names an exclusion predicate.
``metric_crs_invariance``
    The CRS used for measuring is swapped, through a declared string
    parameter, for another CRS that also suits the area. The listed
    ``measures`` must agree within ``tolerance`` and the selected keys must
    not change (or by at most ``tolerance.changed_key_share``). This is the
    relation that sees a scale error: measuring in Web Mercator is consistent
    under the four relations above. Precondition: ``preconditions.suitability``
    states why both CRSs suit the area; geographic CRSs and Web Mercator are
    refused as the variant.

Two guards keep a pass from being vacuous. A pipeline that replaces the
perturbed source (for example by downloading it again) and a CRS swap that
leaves every measure bit-for-bit identical are both ``not_testable``: the
variant never exercised the analysis.

Sources and outputs may be GeoJSON, (Geo)Parquet or GeoPackage. Other formats
are ``not_testable`` because this module cannot rewrite or key them.

Candidate relations that are *not* implemented here (CRS round trip, subset
additivity, area-scale consistency) must not be declared; the verifier
rejects unknown relation names rather than silently skipping them.
"""

from __future__ import annotations

import hashlib
import json
import random
import math
import re
import shutil
import sqlite3
import statistics
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .checks import AssertionResult, failed, not_testable, passed
from .checks.rerun import _semantic_snapshot
from .checks.spatial import connect_spatial
from .parameters import ParameterError, declared_parameters
from .project import get_in, project_path
from .rerun import execute_canonical, prepare_clean_workspace

METAMORPHIC_SCHEMA = "openmapstack-metamorphic/v1"
RELATIONS = (
    "input_permutation_invariance",
    "duplicate_resistance",
    "positive_buffer_monotonicity",
    "exclusion_buffer_monotonicity",
    "metric_crs_invariance",
)
SOURCE_RELATIONS = ("input_permutation_invariance", "duplicate_resistance")
INCLUSION_PREDICATES = ("within_distance", "intersects_buffer", "within_buffer")
EXCLUSION_PREDICATES = ("beyond_distance", "disjoint_from_buffer", "outside_buffer")
#: relation -> (allowed predicates, the set relation a growing buffer implies)
_MONOTONIC = {
    "positive_buffer_monotonicity": (INCLUSION_PREDICATES, "superset"),
    "exclusion_buffer_monotonicity": (EXCLUSION_PREDICATES, "subset"),
}
_VIOLATION_CODES = {
    "input_permutation_invariance": "permutation_changed_output",
    "duplicate_resistance": "duplicates_changed_output",
    "positive_buffer_monotonicity": "monotonicity_violated",
    "exclusion_buffer_monotonicity": "exclusion_monotonicity_violated",
    "metric_crs_invariance": "measures_depend_on_crs",
}
#: Never a valid CRS to measure in, so never a valid *variant*: the comparison
#: would report the variant's distortion as a defect of the project. Common
#: codes only (geographic, geocentric, Web Mercator and world-wide Mercator or
#: plate carree aliases); no list is complete, which is why a declaration must
#: also state in `suitability` why the variant suits the area.
UNSUITABLE_METRIC_CRS = frozenset({
    # geographic 2D and 3D
    "EPSG:4326", "EPSG:4258", "EPSG:4269", "EPSG:4267", "EPSG:4230", "EPSG:4283", "EPSG:7844",
    "EPSG:4167", "EPSG:4490", "EPSG:4674", "EPSG:4612", "EPSG:6668", "EPSG:4617", "EPSG:4322",
    "EPSG:4979", "EPSG:4937",
    # geocentric
    "EPSG:4978", "EPSG:4936",
    # Web Mercator and its aliases
    "EPSG:3857", "EPSG:3785", "EPSG:900913", "EPSG:102100", "EPSG:102113", "ESRI:102100", "ESRI:102113",
    # world-wide Mercator and plate carree
    "EPSG:3395", "EPSG:54004", "ESRI:54004", "EPSG:4087", "EPSG:32662", "ESRI:54001",
})
DEFAULT_RELATIVE_TOLERANCE = 0.01
#: A looser tolerance could no longer tell a projection swap from a scale error.
MAX_RELATIVE_TOLERANCE = 0.05
MAX_CHANGED_KEY_SHARE = 0.05
DEFAULT_TIMEOUT_S = 600.0
DEFAULT_MAX_SOURCE_BYTES = 64 * 1024 * 1024
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DECLARATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CRS_CODE = re.compile(r"^[A-Z]+:[0-9]+$")
_JSON_SUFFIXES = {".geojson", ".json"}
_PARQUET_SUFFIXES = {".parquet", ".geoparquet"}
_GEOPACKAGE_SUFFIXES = {".gpkg"}
_SUPPORTED_SUFFIXES = _JSON_SUFFIXES | _PARQUET_SUFFIXES | _GEOPACKAGE_SUFFIXES


class DeclarationError(ValueError):
    """A metamorphic declaration is structurally invalid."""


@dataclass
class Declaration:
    id: str
    relation: str
    outputs: list[str]
    key: str
    source_path: str | None = None
    source_layer: str | None = None
    parameter: str | None = None
    variant: dict[str, Any] = field(default_factory=dict)
    measures: list[str] = field(default_factory=list)
    preconditions: dict[str, Any] = field(default_factory=dict)
    tolerance: dict[str, Any] = field(default_factory=dict)
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES
    seed: int = 7


def parse_declaration(raw: object) -> Declaration:
    """Validate one ``validation.metamorphic[]`` entry structurally."""
    if not isinstance(raw, dict):
        raise DeclarationError("declaration must be a mapping")
    errors: list[str] = []
    declaration_id = raw.get("id")
    if not isinstance(declaration_id, str) or _DECLARATION_ID.fullmatch(declaration_id) is None:
        raise DeclarationError("declaration id is required")
    relation = raw.get("relation")
    if relation not in RELATIONS:
        raise DeclarationError(f"{declaration_id}: relation must be one of {list(RELATIONS)}, got {relation!r}")
    allowed = {
        "id", "relation", "outputs", "key", "source", "parameter", "variant", "measures",
        "preconditions", "tolerance", "limits", "seed", "description",
    }
    unknown = set(raw) - allowed
    if unknown:
        errors.append(f"unknown keys {sorted(unknown)}")
    outputs = raw.get("outputs")
    if not isinstance(outputs, list) or not outputs or any(not isinstance(item, str) or not item for item in outputs):
        errors.append("outputs must be a non-empty list of output keys")
        outputs = []
    key = raw.get("key")
    if not isinstance(key, str) or _IDENTIFIER.fullmatch(key) is None:
        errors.append("key must be a simple field identifier")
        key = ""
    preconditions = raw.get("preconditions") or {}
    if not isinstance(preconditions, dict):
        errors.append("preconditions must be a mapping")
        preconditions = {}
    tolerance = raw.get("tolerance") or {}
    if not isinstance(tolerance, dict):
        errors.append("tolerance must be a mapping")
        tolerance = {}
    limits = raw.get("limits") or {}
    if not isinstance(limits, dict):
        errors.append("limits must be a mapping")
        limits = {}
    timeout_s = limits.get("timeout_s", DEFAULT_TIMEOUT_S)
    max_source_bytes = limits.get("max_source_bytes", DEFAULT_MAX_SOURCE_BYTES)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
        errors.append("limits.timeout_s must be a positive number")
        timeout_s = DEFAULT_TIMEOUT_S
    if isinstance(max_source_bytes, bool) or not isinstance(max_source_bytes, int) or max_source_bytes <= 0:
        errors.append("limits.max_source_bytes must be a positive integer")
        max_source_bytes = DEFAULT_MAX_SOURCE_BYTES
    seed = raw.get("seed", 7)
    if isinstance(seed, bool) or not isinstance(seed, int):
        errors.append("seed must be an integer")
        seed = 7

    source_path: str | None = None
    source_layer: str | None = None
    parameter: str | None = None
    variant: dict[str, Any] = {}
    measures: list[str] = []
    if relation != "metric_crs_invariance":
        if "measures" in raw:
            errors.append("measures apply only to metric_crs_invariance")
        misplaced = {"relative", "absolute", "changed_key_share"} & set(tolerance)
        if misplaced:
            errors.append(f"tolerance {sorted(misplaced)} apply only to metric_crs_invariance")
    if relation in SOURCE_RELATIONS:
        source = raw.get("source")
        source_path = source.get("path") if isinstance(source, dict) else None
        source_layer = source.get("layer") if isinstance(source, dict) else None
        if source_layer is not None and (not isinstance(source_layer, str) or not source_layer.strip()):
            errors.append("source.layer must name a GeoPackage layer")
            source_layer = None
        if not isinstance(source_path, str) or not source_path.strip():
            errors.append("source.path is required for this relation")
            source_path = None
        elif not (source_path.startswith("data/source/") or source_path.startswith("data/overrides/")):
            errors.append("source.path must name a file under data/source/ or data/overrides/")
        if "parameter" in raw or "variant" in raw:
            errors.append("parameter/variant do not apply to this relation")
    if relation == "input_permutation_invariance":
        tie_break = preconditions.get("tie_break")
        if not isinstance(tie_break, str) or not tie_break.strip():
            errors.append("preconditions.tie_break must state the deterministic ordering rule")
    if relation == "duplicate_resistance":
        dedup_key = preconditions.get("dedup_key")
        if not isinstance(dedup_key, str) or _IDENTIFIER.fullmatch(dedup_key) is None:
            errors.append("preconditions.dedup_key must be a simple field identifier")
        measure = preconditions.get("measure", "set")
        if measure != "set":
            errors.append(
                f"duplicate_resistance is valid only for set semantics; measure {measure!r} "
                "(counts and sums change legitimately when rows are duplicated)"
            )
    if relation not in SOURCE_RELATIONS:
        parameter = raw.get("parameter")
        if not isinstance(parameter, str) or _IDENTIFIER.fullmatch(parameter) is None:
            errors.append("parameter must name a declared runtime parameter")
            parameter = None
        if "source" in raw:
            errors.append("source does not apply to a parameter relation")
    if relation in _MONOTONIC:
        predicates, expected = _MONOTONIC[relation]
        variant = raw.get("variant") or {}
        if not isinstance(variant, dict) or len(variant) != 1 or not ({"multiply", "add"} & set(variant)):
            errors.append("variant must declare exactly one of multiply/add")
            variant = {}
        else:
            operation, amount = next(iter(variant.items()))
            if isinstance(amount, bool) or not isinstance(amount, (int, float)):
                errors.append(f"variant.{operation} must be a number")
                variant = {}
            elif operation == "multiply" and amount <= 1:
                errors.append("variant.multiply must be > 1 so the buffer strictly grows")
                variant = {}
            elif operation == "add" and amount <= 0:
                errors.append("variant.add must be > 0 so the buffer strictly grows")
                variant = {}
        if preconditions.get("predicate") not in predicates:
            errors.append(f"preconditions.predicate must be one of {list(predicates)}")
        if preconditions.get("expected", expected) != expected:
            errors.append(f"{relation} establishes only expected: {expected}")
    if relation == "metric_crs_invariance":
        variant = raw.get("variant") or {}
        crs = variant.get("crs") if isinstance(variant, dict) and len(variant) == 1 else None
        if not isinstance(crs, str) or _CRS_CODE.fullmatch(crs) is None:
            errors.append("variant must declare exactly crs, as an authority code such as EPSG:32635")
            variant = {}
        elif crs in UNSUITABLE_METRIC_CRS:
            errors.append(f"variant.crs {crs} is not suitable for measuring; name a projected CRS that suits the area")
        raw_measures = raw.get("measures")
        if (
            not isinstance(raw_measures, list)
            or not raw_measures
            or any(not isinstance(item, str) or _IDENTIFIER.fullmatch(item) is None for item in raw_measures)
        ):
            errors.append("measures must be a non-empty list of numeric distance/area/length fields")
        else:
            measures = list(raw_measures)
        suitability = preconditions.get("suitability")
        if not isinstance(suitability, str) or not suitability.strip():
            errors.append("preconditions.suitability must state why both CRSs suit the area")
        if {"ignored_fields", "round_numbers"} & set(tolerance):
            errors.append("metric_crs_invariance uses tolerance relative/absolute/changed_key_share")
        for name, limit in (
            ("relative", MAX_RELATIVE_TOLERANCE),
            ("absolute", None),
            ("changed_key_share", MAX_CHANGED_KEY_SHARE),
        ):
            value = tolerance.get(name, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < math.inf:
                errors.append(f"tolerance.{name} must be a non-negative number")
            elif limit is not None and value > limit:
                errors.append(f"tolerance.{name} must not exceed {limit}")
    if errors:
        raise DeclarationError(f"{declaration_id}: " + "; ".join(errors))
    return Declaration(
        id=declaration_id,
        relation=relation,
        outputs=list(outputs),
        key=key,
        source_path=source_path,
        source_layer=source_layer,
        parameter=parameter,
        variant=dict(variant),
        measures=measures,
        preconditions=dict(preconditions),
        tolerance=dict(tolerance),
        timeout_s=float(timeout_s),
        max_source_bytes=int(max_source_bytes),
        seed=int(seed),
    )


def declared_relations(manifest: dict[str, Any]) -> list[object]:
    raw = get_in(manifest, "validation", "metamorphic")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeclarationError("validation.metamorphic must be a list")
    return list(raw)


# --- data access ------------------------------------------------------------


def _read_features(path: Path) -> tuple[dict[str, Any], list[Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise ValueError(f"{path.name} is not a GeoJSON FeatureCollection")
    features = document.get("features")
    if not isinstance(features, list):
        raise ValueError(f"{path.name} has no features list")
    return document, features


def _write_features(path: Path, document: dict[str, Any], features: list[Any]) -> None:
    replaced = dict(document)
    replaced["features"] = features
    path.write_text(json.dumps(replaced, ensure_ascii=False), encoding="utf-8")


def _duckdb_or_none():
    return connect_spatial()


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _geopackage_layer(connection: sqlite3.Connection, path: Path, layer: str | None) -> str:
    """The feature table to work on; ambiguity is refused rather than guessed."""
    try:
        layers = [
            row[0]
            for row in connection.execute(
                "SELECT table_name FROM gpkg_contents WHERE data_type = 'features' ORDER BY table_name"
            )
        ]
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"{path.name} is not a readable GeoPackage: {exc}") from exc
    if layer is not None:
        if layer not in layers:
            raise ValueError(f"{path.name} has no feature layer {layer!r}; it has {layers}")
        return layer
    if len(layers) != 1:
        raise ValueError(f"{path.name} has {len(layers)} feature layers {layers}; name one in source.layer")
    return layers[0]


def _records(path: Path, fields: Sequence[str], layer: str | None = None) -> list[tuple[Any, ...]]:
    """The named attribute fields of every feature in an artifact, in file order."""
    suffix = path.suffix.lower()
    if suffix in _JSON_SUFFIXES:
        _, features = _read_features(path)
        records = []
        for feature in features:
            properties = feature.get("properties") if isinstance(feature, dict) else None
            for name in fields:
                if not isinstance(properties, dict) or name not in properties:
                    raise KeyError(name)
            records.append(tuple(properties[name] for name in fields))
        return records
    selected = ", ".join(_quoted(name) for name in fields)
    if suffix in _PARQUET_SUFFIXES:
        connection = _duckdb_or_none()
        if connection is None:
            raise RuntimeError("duckdb_unavailable")
        try:
            escaped = path.as_posix().replace("'", "''")
            columns = {row[0] for row in connection.execute(f"DESCRIBE SELECT * FROM read_parquet('{escaped}')").fetchall()}
            for name in fields:
                if name not in columns:
                    raise KeyError(name)
            return connection.execute(f"SELECT {selected} FROM read_parquet('{escaped}')").fetchall()
        finally:
            connection.close()
    if suffix in _GEOPACKAGE_SUFFIXES:
        database = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            table = _geopackage_layer(database, path, layer)
            columns = {row[1] for row in database.execute(f"PRAGMA table_info({_quoted(table)})")}
            for name in fields:
                if name not in columns:
                    raise KeyError(name)
            return database.execute(f"SELECT {selected} FROM {_quoted(table)}").fetchall()
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"cannot read {path.name}: {exc}") from exc
        finally:
            database.close()
    raise ValueError("unsupported_format")


def _key_values(path: Path, key: str, layer: str | None = None) -> list[Any]:
    """Every value of ``key`` in an artifact, in file order."""
    return [row[0] for row in _records(path, [key], layer)]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _hash_tree(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for directory in ("data/source", "data/overrides"):
        base = root / directory
        if not base.is_dir():
            continue
        for item in sorted(base.rglob("*")):
            if item.is_file():
                hashes[item.relative_to(root).as_posix()] = _digest(item)
    return hashes


# --- transformations ----------------------------------------------------------


def _shuffled(count: int, seed: int) -> list[int]:
    """A deterministic order that differs from the original whenever it can."""
    order = list(range(count))
    random.Random(seed).shuffle(order)
    if count > 1 and order == list(range(count)):
        order.reverse()
    return order


def _rewrite_geopackage(path: Path, layer: str | None, *, seed: int | None) -> dict[str, Any]:
    """Shuffle a layer's rows (``seed``) or append every row once more (``None``).

    A GeoPackage is a SQLite database, so its feature order is its integer
    primary key. Shuffling hands the same keys out in another order and leaves
    every attribute and geometry alone. The spatial index refers to those keys,
    and the triggers that would maintain it call SQL functions only a GIS
    driver registers, so the triggers are set aside and the index is updated
    here instead.
    """
    connection = sqlite3.connect(path)
    try:
        table = _geopackage_layer(connection, path, layer)
        columns = list(connection.execute(f"PRAGMA table_info({_quoted(table)})"))
        primary = [column[1] for column in columns if column[5]]
        if len(primary) != 1 or next(c[2] for c in columns if c[5]).upper() != "INTEGER":
            raise ValueError(f"layer {table!r} has no integer primary key")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "gpkgext_relations" in tables:
            raise ValueError("related tables refer to feature ids, so rows cannot be renumbered safely")
        geometry = connection.execute(
            "SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?", [table]
        ).fetchone()
        index = f"rtree_{table}_{geometry[0]}" if geometry else None
        if index not in tables:
            index = None

        name, key = _quoted(table), _quoted(primary[0])
        others = [_quoted(column[1]) for column in columns if not column[5]]
        ids = [row[0] for row in connection.execute(f"SELECT {key} FROM {name} ORDER BY {key}")]
        with connection:
            triggers = connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? AND name LIKE 'rtree%'",
                [table],
            ).fetchall()
            for trigger, _ in triggers:
                connection.execute(f"DROP TRIGGER {_quoted(trigger)}")
            connection.execute("CREATE TEMP TABLE oms_ids (old INTEGER PRIMARY KEY, new INTEGER)")
            if seed is None:
                offset = (ids[-1] if ids else 0) - (ids[0] if ids else 0) + 1
                mapping = [(old, old + offset) for old in ids]
            else:
                mapping = [(ids[position], ids[target]) for target, position in enumerate(_shuffled(len(ids), seed))]
            connection.executemany("INSERT INTO oms_ids VALUES (?, ?)", mapping)
            connection.execute(f"CREATE TEMP TABLE oms_rows AS SELECT * FROM {name}")
            if index is not None:
                connection.execute(f"CREATE TEMP TABLE oms_index AS SELECT * FROM {_quoted(index)}")
            if seed is not None:
                connection.execute(f"DELETE FROM {name}")
                if index is not None:
                    connection.execute(f"DELETE FROM {_quoted(index)}")
            connection.execute(
                f"INSERT INTO {name} ({', '.join([key, *others])}) "
                f"SELECT {', '.join(['i.new', *(f'r.{other}' for other in others)])} "
                f"FROM oms_rows r JOIN oms_ids i ON i.old = r.{key} ORDER BY i.new"
            )
            if index is not None:
                connection.execute(
                    f"INSERT INTO {_quoted(index)} SELECT i.new, x.minx, x.maxx, x.miny, x.maxy "
                    "FROM oms_index x JOIN oms_ids i ON i.old = x.id"
                )
            for _, sql in triggers:
                connection.execute(sql)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"cannot rewrite {path.name}: {exc}") from exc
    finally:
        connection.close()
    if seed is None:
        return {"transformation": "duplicate_rows", "layer": table, "rows": len(ids), "duplicated": len(ids)}
    return {"transformation": "permute_rows", "layer": table, "rows": len(ids), "seed": seed}


def _permute_source(path: Path, seed: int, layer: str | None = None) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in _GEOPACKAGE_SUFFIXES:
        return _rewrite_geopackage(path, layer, seed=seed)
    if suffix in _JSON_SUFFIXES:
        document, features = _read_features(path)
        order = _shuffled(len(features), seed)
        _write_features(path, document, [features[index] for index in order])
        return {"transformation": "permute_features", "features": len(features), "seed": seed}
    if suffix in _PARQUET_SUFFIXES:
        connection = _duckdb_or_none()
        if connection is None:
            raise RuntimeError("duckdb_unavailable")
        try:
            escaped = path.as_posix().replace("'", "''")
            count = connection.execute(f"SELECT COUNT(*) FROM read_parquet('{escaped}')").fetchone()[0]
            connection.execute(f"SELECT setseed({(seed % 1000) / 1000.0})")
            temp = path.with_suffix(".permuted.tmp.parquet")
            connection.execute(
                f"COPY (SELECT * FROM read_parquet('{escaped}') ORDER BY random()) "
                f"TO '{temp.as_posix().replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET)"
            )
        finally:
            connection.close()
        temp.replace(path)
        return {"transformation": "permute_rows", "rows": count, "seed": seed}
    raise ValueError("unsupported_format")


def _duplicate_source(path: Path, layer: str | None = None) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in _GEOPACKAGE_SUFFIXES:
        return _rewrite_geopackage(path, layer, seed=None)
    if suffix in _JSON_SUFFIXES:
        document, features = _read_features(path)
        _write_features(path, document, features + [json.loads(json.dumps(item)) for item in features])
        return {"transformation": "duplicate_features", "features": len(features), "duplicated": len(features)}
    if suffix in _PARQUET_SUFFIXES:
        connection = _duckdb_or_none()
        if connection is None:
            raise RuntimeError("duckdb_unavailable")
        try:
            escaped = path.as_posix().replace("'", "''")
            count = connection.execute(f"SELECT COUNT(*) FROM read_parquet('{escaped}')").fetchone()[0]
            temp = path.with_suffix(".duplicated.tmp.parquet")
            connection.execute(
                f"COPY (SELECT * FROM read_parquet('{escaped}') UNION ALL SELECT * FROM read_parquet('{escaped}')) "
                f"TO '{temp.as_posix().replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET)"
            )
        finally:
            connection.close()
        temp.replace(path)
        return {"transformation": "duplicate_rows", "rows": count, "duplicated": count}
    raise ValueError("unsupported_format")


# --- execution ----------------------------------------------------------------


def _declared_output_files(manifest: dict[str, Any], keys: Sequence[str]) -> dict[str, str]:
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    resolved: dict[str, str] = {}
    for key in keys:
        spec = outputs.get(key)
        path = spec.get("path") if isinstance(spec, dict) else None
        if not isinstance(path, str) or not path.strip():
            raise DeclarationError(f"outputs[{key!r}] is not a declared output with a path")
        resolved[key] = path
    return resolved


def run_relation(
    project_root: Path,
    manifest: dict[str, Any],
    raw_declaration: object,
    *,
    forbidden_fragments: Sequence[str] = (),
) -> tuple[AssertionResult, dict[str, Any]]:
    """Execute one declared relation and return (result, evidence).

    The result vocabulary:

    - ``failed``: the relation was executed and does not hold, or the
      declaration is invalid, or the variant reached back into the project's
      immutable inputs;
    - ``not_testable``: a precondition does not hold on this data or the
      environment cannot run the relation (unsupported format, DuckDB absent,
      timeout, oversize source);
    - ``passed``: the variant ran and the declared relation holds.
    """
    evidence: dict[str, Any] = {"schema": METAMORPHIC_SCHEMA}
    try:
        declaration = parse_declaration(raw_declaration)
    except DeclarationError as exc:
        evidence["class"] = "invalid"
        return failed(str(exc), code="metamorphic_declaration_invalid"), evidence
    evidence.update({"id": declaration.id, "relation": declaration.relation})
    root = project_root.resolve()

    try:
        output_files = _declared_output_files(manifest, declaration.outputs)
    except DeclarationError as exc:
        evidence["class"] = "invalid"
        return failed(f"{declaration.id}: {exc}", code="metamorphic_declaration_invalid"), evidence
    for output_key, relative in output_files.items():
        target = project_path(root, relative)
        if target is None:
            evidence["class"] = "invalid"
            return failed(f"{declaration.id}: output {output_key!r} path is unsafe", code="metamorphic_declaration_invalid"), evidence
        if not target.is_file():
            return not_testable(
                f"{declaration.id}: baseline output {relative} does not exist; run the pipeline first",
                code="baseline_missing",
            ), evidence
        if target.suffix.lower() not in _SUPPORTED_SUFFIXES:
            return not_testable(
                f"{declaration.id}: output {relative} is {target.suffix or 'extensionless'}, which the relation cannot compare",
                code="unsupported_format",
            ), evidence

    # Baseline keys: every listed output must expose a unique key.
    fields = [declaration.key, *declaration.measures]
    baseline_keys: dict[str, list[Any]] = {}
    baseline_measures: dict[str, dict[Any, tuple[Any, ...]]] = {}
    for output_key, relative in output_files.items():
        try:
            records = _records(root / relative, fields)
        except KeyError as exc:
            return not_testable(
                f"{declaration.id}: output {relative} has no field {exc.args[0]!r}",
                code="precondition_unmet",
            ), evidence
        except RuntimeError as exc:
            return not_testable(f"{declaration.id}: {exc}", code="duckdb_unavailable"), evidence
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            return not_testable(f"{declaration.id}: cannot read {relative}: {exc}", code="unsupported_format"), evidence
        values = [record[0] for record in records]
        if len(set(map(_hashable, values))) != len(values):
            return not_testable(
                f"{declaration.id}: key {declaration.key!r} is not unique in {relative}, so set semantics cannot be asserted",
                code="precondition_unmet",
            ), evidence
        baseline_keys[output_key] = values
        if declaration.measures:
            baseline_measures[output_key] = {_hashable(record[0]): record[1:] for record in records}
            measured = [value for record in records for value in record[1:] if value is not None]
            if not measured or not all(map(_is_number, measured)):
                return not_testable(
                    f"{declaration.id}: output {relative} has no numeric values to compare in {declaration.measures}",
                    code="precondition_unmet",
                ), evidence

    # Relation-specific preconditions and the variant plan.
    extra_argv: list[str] = []
    extra_env: dict[str, str] = {}
    source_relative: str | None = None
    if declaration.relation in SOURCE_RELATIONS:
        assert declaration.source_path is not None
        source_relative = declaration.source_path
        source_target = project_path(root, source_relative)
        if source_target is None or not source_target.is_file():
            return not_testable(f"{declaration.id}: source {source_relative} does not exist", code="precondition_unmet"), evidence
        if source_target.suffix.lower() not in _SUPPORTED_SUFFIXES:
            return not_testable(
                f"{declaration.id}: source {source_relative} is {source_target.suffix or 'extensionless'}, which cannot be transformed",
                code="unsupported_format",
            ), evidence
        size = source_target.stat().st_size
        if size > declaration.max_source_bytes:
            return not_testable(
                f"{declaration.id}: source {source_relative} is {size} bytes, above limits.max_source_bytes={declaration.max_source_bytes}",
                code="resource_limit",
            ), evidence
        if declaration.relation == "duplicate_resistance":
            dedup_key = declaration.preconditions["dedup_key"]
            try:
                source_values = _key_values(source_target, dedup_key, declaration.source_layer)
            except KeyError:
                return not_testable(
                    f"{declaration.id}: source {source_relative} has no field {dedup_key!r}",
                    code="precondition_unmet",
                ), evidence
            except RuntimeError as exc:
                return not_testable(f"{declaration.id}: {exc}", code="duckdb_unavailable"), evidence
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                return not_testable(f"{declaration.id}: cannot read {source_relative}: {exc}", code="unsupported_format"), evidence
            if len(set(map(_hashable, source_values))) != len(source_values):
                return not_testable(
                    f"{declaration.id}: source {source_relative} already has duplicate {dedup_key!r} values; "
                    "the analysis cannot be deduplicating on that key",
                    code="precondition_unmet",
                ), evidence
            evidence["dedup_key"] = dedup_key
    else:
        assert declaration.parameter is not None
        try:
            parameters = {parameter.id: parameter for parameter in declared_parameters(manifest)}
        except ParameterError as exc:
            return failed(f"{declaration.id}: {exc}", code="parameters_invalid"), evidence
        parameter = parameters.get(declaration.parameter)
        if parameter is None:
            return failed(
                f"{declaration.id}: parameter {declaration.parameter!r} is not declared under runtime.implementation.parameters",
                code="metamorphic_declaration_invalid",
            ), evidence
        if declaration.relation == "metric_crs_invariance":
            if parameter.type != "string" or _CRS_CODE.fullmatch(parameter.canonical) is None:
                return not_testable(
                    f"{declaration.id}: parameter {parameter.id!r} is not a string holding an authority code such as EPSG:3301",
                    code="precondition_unmet",
                ), evidence
            variant_value: Any = declaration.variant["crs"]
            if variant_value == parameter.canonical:
                return failed(
                    f"{declaration.id}: variant.crs is the canonical {parameter.canonical}, so nothing would be compared",
                    code="metamorphic_declaration_invalid",
                ), evidence
        elif parameter.type not in {"integer", "number"}:
            return not_testable(
                f"{declaration.id}: parameter {parameter.id!r} is {parameter.type}, not numeric",
                code="precondition_unmet",
            ), evidence
        elif parameter.canonical <= 0:
            return not_testable(
                f"{declaration.id}: parameter {parameter.id!r} canonical value {parameter.canonical!r} is not positive",
                code="precondition_unmet",
            ), evidence
        else:
            operation, amount = next(iter(declaration.variant.items()))
            variant_value = parameter.canonical * amount if operation == "multiply" else parameter.canonical + amount
            if parameter.type == "integer":
                variant_value = int(round(variant_value))
                if variant_value <= parameter.canonical:
                    return not_testable(
                        f"{declaration.id}: variant does not strictly increase the integer parameter",
                        code="precondition_unmet",
                    ), evidence
        extra_argv, extra_env = parameter.bind(variant_value)
        evidence["parameter"] = {"id": parameter.id, "canonical": parameter.canonical, "variant": variant_value}

    # Run the variant in an isolated copy; the project itself is read-only.
    original_hashes = _hash_tree(root)
    variant_root = Path(tempfile.mkdtemp(prefix=f"openmapstack-metamorphic-{declaration.id}-"))
    started = time.monotonic()
    try:
        try:
            command, preserved, _ = prepare_clean_workspace(root, variant_root, forbidden_fragments=forbidden_fragments)
        except ValueError as exc:
            return failed(f"{declaration.id}: cannot prepare variant workspace: {exc}", code="variant_preparation_failed"), evidence
        evidence["preserved_paths"] = sorted(preserved)
        perturbed_digest: str | None = None
        if source_relative is not None:
            variant_source = variant_root / source_relative
            try:
                if declaration.relation == "input_permutation_invariance":
                    evidence["variant"] = _permute_source(variant_source, declaration.seed, declaration.source_layer)
                else:
                    evidence["variant"] = _duplicate_source(variant_source, declaration.source_layer)
            except RuntimeError as exc:
                return not_testable(f"{declaration.id}: {exc}", code="duckdb_unavailable"), evidence
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                return not_testable(f"{declaration.id}: cannot transform {source_relative}: {exc}", code="unsupported_format"), evidence
            perturbed_digest = _digest(variant_source)
        else:
            evidence["variant"] = {"transformation": "parameter", "argv": extra_argv, "environment": sorted(extra_env)}

        execution, removed = execute_canonical(
            command, variant_root, declaration.timeout_s, extra_argv=extra_argv, extra_env=extra_env
        )
        evidence["command"] = [*command, *extra_argv]
        evidence["removed_environment_keys"] = removed
        evidence["duration_s"] = time.monotonic() - started
        if execution.get("timed_out"):
            return not_testable(
                f"{declaration.id}: variant run exceeded limits.timeout_s={declaration.timeout_s}",
                code="variant_timeout",
            ), evidence
        if execution.get("returncode") != 0:
            evidence["stderr_tail"] = (execution.get("stderr") or "")[-2000:]
            return failed(
                f"{declaration.id}: variant run exited with status {execution.get('returncode')}",
                code="variant_execution_failed",
            ), evidence

        if _hash_tree(root) != original_hashes:
            return failed(
                f"{declaration.id}: the variant run mutated the project's declared-immutable inputs",
                code="original_source_mutated",
            ), evidence
        if source_relative is not None and (
            not variant_source.is_file() or _digest(variant_source) != perturbed_digest
        ):
            return not_testable(
                f"{declaration.id}: the pipeline replaced the perturbed {source_relative} during the run, "
                "so the variant never analysed it",
                code="variant_source_replaced",
            ), evidence

        # Compare.
        differences: list[str] = []
        unchanged = True
        for output_key, relative in output_files.items():
            baseline_file = root / relative
            variant_file = variant_root / relative
            if not variant_file.is_file():
                return failed(
                    f"{declaration.id}: variant run did not produce output {relative}",
                    code="variant_output_missing",
                ), evidence
            if declaration.relation not in SOURCE_RELATIONS:
                try:
                    variant_records = {_hashable(record[0]): record[1:] for record in _records(variant_file, fields)}
                except RuntimeError as exc:
                    return not_testable(f"{declaration.id}: {exc}", code="duckdb_unavailable"), evidence
                except (KeyError, ValueError, OSError, json.JSONDecodeError) as exc:
                    return failed(
                        f"{declaration.id}: variant output {relative} lost a compared field: {exc}",
                        code=_VIOLATION_CODES[declaration.relation],
                    ), evidence
                before, after = set(map(_hashable, baseline_keys[output_key])), set(variant_records)
                evidence.setdefault("counts", {})[output_key] = {"baseline": len(before), "variant": len(after)}
                if declaration.relation == "metric_crs_invariance":
                    problems, comparison = _compare_measures(
                        baseline_measures[output_key], variant_records, declaration
                    )
                    evidence.setdefault("measures", {})[output_key] = comparison
                    unchanged = unchanged and comparison["identical"]
                    differences.extend(f"{relative} {problem}" for problem in problems)
                    continue
                unchanged = unchanged and before == after
                if declaration.relation == "positive_buffer_monotonicity":
                    offending, verb = before - after, "lost {} baseline feature(s)"
                else:
                    offending, verb = after - before, "gained {} feature(s)"
                if offending:
                    sample = sorted(map(str, offending))[:10]
                    differences.append(f"{relative} {verb.format(len(offending))} when the buffer grew: {sample}")
            else:
                ignored = set(declaration.tolerance.get("ignored_fields") or [])
                try:
                    equal = _snapshot(baseline_file, ignored, declaration.tolerance) == _snapshot(
                        variant_file, ignored, declaration.tolerance
                    )
                except RuntimeError as exc:
                    return not_testable(f"{declaration.id}: {exc}", code="duckdb_unavailable"), evidence
                except Exception as exc:  # noqa: BLE001 - normalization is best effort
                    return not_testable(f"{declaration.id}: cannot normalize {relative}: {exc}", code="normalize_error"), evidence
                if not equal:
                    differences.append(f"{relative} changed")
        if differences:
            return failed(
                f"{declaration.id}: {'; '.join(differences)}", code=_VIOLATION_CODES[declaration.relation]
            ), evidence
        if declaration.relation == "metric_crs_invariance":
            if unchanged:
                return not_testable(
                    f"{declaration.id}: every measure is identical in both CRSs, so parameter "
                    f"{declaration.parameter!r} does not reach the measurement",
                    code="variant_had_no_effect",
                ), evidence
            # A measure the swap never moved agrees only because it was not
            # measured in the swapped CRS; it may still be in Web Mercator.
            reacted = {
                name
                for comparison in evidence.get("measures", {}).values()
                for name, field_evidence in comparison["fields"].items()
                if field_evidence["reacted"]
            }
            unreached = [name for name in declaration.measures if name not in reacted]
            if unreached:
                return not_testable(
                    f"{declaration.id}: {', '.join(unreached)} identical in both CRSs, so parameter "
                    f"{declaration.parameter!r} does not reach that measurement; the other measures agree",
                    code="variant_had_no_effect",
                ), evidence
        if declaration.relation in _MONOTONIC and unchanged:
            # An inverted predicate, an unread parameter or an empty baseline
            # all keep the selection; none of them shows the relation holds.
            evidence["selection_unchanged"] = True
            return not_testable(
                f"{declaration.id}: the variant selected exactly the baseline features, so parameter "
                f"{declaration.parameter!r} reached no feature it could test; check that the pipeline "
                "reads it, or declare a larger variant",
                code="variant_had_no_effect",
            ), evidence
        return passed(f"{declaration.id}: {declaration.relation} holds across {len(output_files)} output(s)"), evidence
    finally:
        shutil.rmtree(variant_root, ignore_errors=True)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and math.isfinite(value)


def _compare_measures(
    baseline: dict[Any, tuple[Any, ...]], variant: dict[Any, tuple[Any, ...]], declaration: Declaration
) -> tuple[list[str], dict[str, Any]]:
    """Compare measured values and selected keys between two metric CRSs."""
    relative = float(declaration.tolerance.get("relative", DEFAULT_RELATIVE_TOLERANCE))
    absolute = float(declaration.tolerance.get("absolute", 0))
    share = float(declaration.tolerance.get("changed_key_share", 0))
    problems: list[str] = []
    fields: dict[str, Any] = {}
    changed = sorted(map(str, set(baseline) ^ set(variant)))
    identical = not changed
    if len(changed) > share * len(baseline):
        problems.append(f"selected different features in the two CRSs ({len(changed)} changed): {changed[:10]}")
    shared = [key for key in baseline if key in variant]
    for position, name in enumerate(declaration.measures):
        # `absolute` is for rounded small values. Capped like `relative`, at a
        # share of the typical value, it can never absorb a scale error.
        magnitudes = [
            abs(float(baseline[key][position]))
            for key in shared
            if _is_number(baseline[key][position]) and baseline[key][position]
        ]
        applied = min(absolute, MAX_RELATIVE_TOLERANCE * statistics.median(magnitudes)) if magnitudes else 0.0
        outside: list[tuple[Any, Any, Any]] = []
        largest = 0.0
        reacted = False
        for key in shared:
            before, after = baseline[key][position], variant[key][position]
            if before is None and after is None:
                continue
            if not (_is_number(before) and _is_number(after)):
                outside.append((key, before, after))
                reacted = True
                continue
            before, after = float(before), float(after)
            difference = abs(after - before)
            reacted = reacted or difference != 0
            if before:
                largest = max(largest, difference / abs(before))
            # A difference of exactly one rounding step is within tolerance,
            # though 3.1 - 3.0 exceeds 0.1 in binary floating point.
            threshold = max(applied, relative * abs(before))
            if difference > threshold and not math.isclose(difference, threshold, rel_tol=1e-9):
                outside.append((key, before, after))
        identical = identical and not reacted
        fields[name] = {
            "outside_tolerance": len(outside),
            "largest_relative_difference": largest,
            "absolute_applied": applied,
            "reacted": reacted,
        }
        if outside:
            key, before, after = outside[0]
            capped = (
                f" (absolute tolerance {absolute:g} capped at {applied:g}, "
                f"{MAX_RELATIVE_TOLERANCE:.0%} of the median value)"
                if applied < absolute
                else ""
            )
            problems.append(
                f"{name} differs beyond tolerance for {len(outside)} of {len(shared)} feature(s), "
                f"e.g. {key}: {before} became {after}{capped}"
            )
    return problems, {
        "identical": identical,
        "features_compared": len(shared),
        "changed_keys": len(changed),
        "tolerance": {"relative": relative, "absolute": absolute, "changed_key_share": share},
        "fields": fields,
    }


def _snapshot(path: Path, ignored: set[str], tolerance: dict[str, Any]) -> Any:
    snapshot = _semantic_snapshot(path, ignored)
    digits = tolerance.get("round_numbers")
    if isinstance(digits, int) and not isinstance(digits, bool):
        snapshot = _round(snapshot, digits)
    return snapshot


def _round(value: Any, digits: int) -> Any:
    if isinstance(value, float):
        return round(value, digits)
    if isinstance(value, list):
        return [_round(item, digits) for item in value]
    if isinstance(value, dict):
        return {key: _round(item, digits) for key, item in value.items()}
    return value


def _hashable(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, default=str)
    return value
