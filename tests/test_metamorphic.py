"""Metamorphic relations: positive, deliberate-defect, and invalid-precondition paths.

Each relation is exercised three ways, on the same discipline as the mutation
cases: it must hold on a healthy pipeline, fail on a pipeline with exactly the
defect it exists to catch, and refuse (``not_testable`` or a declaration
failure) when its preconditions do not hold -- because a relation asserted
where it is not valid is a false failure, and a relation skipped silently is
a false pass.
"""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

import yaml

from openmapstack.checks import metamorphic as metamorphic_checks
from openmapstack.checks.project import parameters_match_steps
from openmapstack.cli import main
from openmapstack.metamorphic import (
    DeclarationError,
    _compare_measures,
    _duplicate_source,
    _permute_source,
    _records,
    parse_declaration,
    run_relation,
)
from openmapstack.parameters import ParameterError, declared_parameters
from openmapstack.schema import project_schema_errors
from openmapstack.verify import verify_project
from tests.evals.helpers import make_workspace, minimal_project, write_project

# A deliberately boring pipeline: select points with x <= max_x, keyed by
# pid, deduplicated, written in pid order. ``MODE`` injects one defect.
PIPELINE = textwrap.dedent(
    '''
    import json, os, sys, time
    from pathlib import Path

    ROOT = Path(__file__).resolve().parent
    MODE = {mode!r}
    max_x = float(os.environ.get("OMS_MAX_X", "10"))
    argv = sys.argv[1:]
    if "--max-x" in argv:
        max_x = float(argv[argv.index("--max-x") + 1])
    metric_crs = argv[argv.index("--metric-crs") + 1] if "--metric-crs" in argv else "EPSG:3301"
    if MODE == "crash":
        raise SystemExit(3)
    if MODE == "refetch":
        # Restores the original source, as a pipeline does that finds its
        # cached download inconsistent and fetches it again.
        original = {{"type": "FeatureCollection", "features": [
            {{"type": "Feature", "properties": {{"pid": f"p{{i}}"}}, "geometry": {{"type": "Point", "coordinates": [float(i), 0.0]}}}}
            for i in range(1, 16)]}}
        (ROOT / "data/source/points.geojson").write_text(json.dumps(original))
    # A stand-in for real projections: metres per unit in each CRS.
    scale = {{"EPSG:3301": 1.0, "EPSG:32635": 0.9997, "EPSG:3857": 1.9}}[metric_crs]
    if MODE == "web_mercator" and metric_crs == "EPSG:3301":
        scale = 1.9
    if MODE == "ignores_crs":
        scale = 1.9
    if MODE == "slow":
        time.sleep(5)
    if MODE == "reach_back":
        target = Path((ROOT / "data/source/origin.txt").read_text().strip())
        with target.open("a") as fh:
            fh.write("touched\\n")
    doc = json.loads((ROOT / "data/source/points.geojson").read_text())
    selected = {{}}
    for index, feature in enumerate(doc["features"]):
        x = feature["geometry"]["coordinates"][0]
        keep = x >= max_x if MODE in ("inverted", "exclusion") else x <= max_x
        if not keep:
            continue
        pid = feature["properties"]["pid"]
        props = dict(feature["properties"])
        if MODE == "order_dependent":
            props["rank"] = index
        props["dist_m"] = x * 100 * scale
        # Measured in Web Mercator whatever --metric-crs says.
        props["dist_fixed_m"] = x * 100 * 1.9
        props["label"] = "text"
        out = {{"type": "Feature", "properties": props, "geometry": feature["geometry"]}}
        if MODE == "duplicate_sensitive":
            selected[(pid, index)] = out
        else:
            selected.setdefault(pid, out)
    features = [selected[key] for key in sorted(selected, key=lambda k: str(k))]
    (ROOT / "data/derived").mkdir(parents=True, exist_ok=True)
    (ROOT / "data/derived/selected.geojson").write_text(
        json.dumps({{"type": "FeatureCollection", "features": features}})
    )
    '''
)

POINTS = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "properties": {"pid": f"p{i}"}, "geometry": {"type": "Point", "coordinates": [float(i), 0.0]}}
        for i in range(1, 16)
    ],
}


def _permutation(**extra):
    declaration = {
        "id": "point-order",
        "relation": "input_permutation_invariance",
        "source": {"path": "data/source/points.geojson"},
        "outputs": ["selected"],
        "key": "pid",
        "preconditions": {"tie_break": "selection is keyed by pid; output sorted by pid"},
    }
    declaration.update(extra)
    return declaration


def _duplicates(**extra):
    declaration = {
        "id": "point-duplicates",
        "relation": "duplicate_resistance",
        "source": {"path": "data/source/points.geojson"},
        "outputs": ["selected"],
        "key": "pid",
        "preconditions": {"dedup_key": "pid", "measure": "set"},
    }
    declaration.update(extra)
    return declaration


def _monotonic(**extra):
    declaration = {
        "id": "max-x-monotonic",
        "relation": "positive_buffer_monotonicity",
        "parameter": "max_x",
        "variant": {"multiply": 1.5},
        "outputs": ["selected"],
        "key": "pid",
        "preconditions": {"predicate": "within_distance", "expected": "superset"},
    }
    declaration.update(extra)
    return declaration


def _exclusion(**extra):
    declaration = {
        "id": "min-x-exclusion",
        "relation": "exclusion_buffer_monotonicity",
        "parameter": "max_x",
        "variant": {"multiply": 1.5},
        "outputs": ["selected"],
        "key": "pid",
        "preconditions": {"predicate": "beyond_distance", "expected": "subset"},
    }
    declaration.update(extra)
    return declaration


def _crs_swap(**extra):
    declaration = {
        "id": "metric-crs",
        "relation": "metric_crs_invariance",
        "parameter": "metric_crs",
        "variant": {"crs": "EPSG:32635"},
        "outputs": ["selected"],
        "key": "pid",
        "measures": ["dist_m"],
        "preconditions": {"suitability": "both are conformal grids for the test area"},
    }
    declaration.update(extra)
    return declaration


def _crs_parameter(**extra):
    parameter = {
        "id": "metric_crs", "type": "string", "canonical": "EPSG:3301",
        "binding": {"argument": "--metric-crs"}, "step": "select", "field": "crs",
    }
    parameter.update(extra)
    return parameter


def _parameter(**extra):
    parameter = {
        "id": "max_x",
        "type": "number",
        "canonical": 10,
        "binding": {"argument": "--max-x"},
        "step": "select",
        "field": "max_x",
    }
    parameter.update(extra)
    return parameter


class _ProjectMixin:
    def build(self, *, mode: str = "healthy", relations=None, parameters=None, run: bool = True):
        workspace = make_workspace()
        project = minimal_project()
        project["processing"]["steps"] = [
            {"id": "load", "operation": "read", "source": "test_source", "output": "points"},
            {"id": "select", "operation": "distance_filter", "input": "points", "max_x": 10, "crs": "EPSG:3301", "output": "selected"},
        ]
        project["outputs"] = {"selected": {"path": "data/derived/selected.geojson", "format": "GeoJSON", "generated_by": "select"}}
        project["runtime"]["implementation"]["parameters"] = (
            parameters if parameters is not None else [_parameter(), _crs_parameter()]
        )
        project["validation"]["metamorphic"] = relations if relations is not None else []
        write_project(workspace, project)
        (workspace / "pipeline.py").write_text(PIPELINE.format(mode=mode), encoding="utf-8")
        (workspace / "data/source").mkdir(parents=True)
        (workspace / "data/source/points.geojson").write_text(json.dumps(POINTS), encoding="utf-8")
        if run:
            import subprocess, sys

            subprocess.run([sys.executable, "pipeline.py"], cwd=workspace, check=True)
        return workspace, project

    def relation(self, workspace, project, declaration):
        return run_relation(workspace, project, declaration)


class PermutationInvarianceTests(_ProjectMixin, unittest.TestCase):
    def test_holds_on_a_keyed_pipeline(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["variant"]["transformation"], "permute_features")

    def test_detects_an_order_dependent_pipeline(self) -> None:
        workspace, project = self.build(mode="order_dependent")
        result, _ = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "permutation_changed_output")

    def test_requires_a_declared_tie_break_rule(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _permutation(preconditions={}))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "metamorphic_declaration_invalid")
        self.assertEqual(evidence["class"], "invalid")
        self.assertIn("tie_break", result.detail)

    def test_non_unique_output_key_is_not_testable(self) -> None:
        # Set semantics cannot be asserted over a key that repeats.
        workspace, project = self.build(mode="duplicate_sensitive")
        doc = json.loads((workspace / "data/source/points.geojson").read_text())
        doc["features"].append(deepcopy(doc["features"][0]))
        (workspace / "data/source/points.geojson").write_text(json.dumps(doc))
        import subprocess, sys

        subprocess.run([sys.executable, "pipeline.py"], cwd=workspace, check=True)
        result, _ = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "precondition_unmet")


class DuplicateResistanceTests(_ProjectMixin, unittest.TestCase):
    def test_holds_on_a_deduplicating_pipeline(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _duplicates())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["variant"]["duplicated"], len(POINTS["features"]))

    def test_detects_a_duplicate_sensitive_pipeline(self) -> None:
        workspace, project = self.build(mode="duplicate_sensitive")
        result, _ = self.relation(workspace, project, _duplicates())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "duplicates_changed_output")

    def test_rejects_count_and_sum_semantics(self) -> None:
        # Counts legitimately double when rows are duplicated; declaring the
        # relation for them is invalid use, not a relation that happens to fail.
        workspace, project = self.build()
        result, _ = self.relation(
            workspace, project, _duplicates(preconditions={"dedup_key": "pid", "measure": "count"})
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "metamorphic_declaration_invalid")
        self.assertIn("set semantics", result.detail)

    def test_source_that_already_has_duplicates_is_not_testable(self) -> None:
        workspace, project = self.build(run=False)
        doc = json.loads((workspace / "data/source/points.geojson").read_text())
        doc["features"].append(deepcopy(doc["features"][0]))
        (workspace / "data/source/points.geojson").write_text(json.dumps(doc))
        import subprocess, sys

        subprocess.run([sys.executable, "pipeline.py"], cwd=workspace, check=True)
        result, _ = self.relation(workspace, project, _duplicates())
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "precondition_unmet")
        self.assertIn("already has duplicate", result.detail)


class BufferMonotonicityTests(_ProjectMixin, unittest.TestCase):
    def test_holds_when_a_larger_threshold_keeps_every_baseline_feature(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _monotonic())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["parameter"], {"id": "max_x", "canonical": 10, "variant": 15.0})
        self.assertEqual(evidence["command"][-2:], ["--max-x", "15"])
        self.assertEqual(evidence["counts"]["selected"], {"baseline": 10, "variant": 15})

    def test_detects_an_inverted_predicate(self) -> None:
        workspace, project = self.build(mode="inverted")
        result, _ = self.relation(workspace, project, _monotonic())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "monotonicity_violated")
        self.assertIn("lost", result.detail)

    def test_environment_binding_is_honoured(self) -> None:
        workspace, project = self.build(parameters=[_parameter(binding={"environment": "OMS_MAX_X"})])
        result, evidence = self.relation(workspace, project, _monotonic())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["variant"]["environment"], ["OMS_MAX_X"])

    def test_undeclared_parameter_is_a_declaration_failure(self) -> None:
        workspace, project = self.build(parameters=[])
        result, _ = self.relation(workspace, project, _monotonic())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "metamorphic_declaration_invalid")

    def test_non_numeric_parameter_is_not_testable(self) -> None:
        workspace, project = self.build(
            parameters=[{"id": "max_x", "type": "string", "canonical": "ten", "binding": {"argument": "--max-x"}}]
        )
        result, _ = self.relation(workspace, project, _monotonic())
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "precondition_unmet")

    def test_variant_must_strictly_grow(self) -> None:
        with self.assertRaises(DeclarationError):
            parse_declaration(_monotonic(variant={"multiply": 1}))
        with self.assertRaises(DeclarationError):
            parse_declaration(_monotonic(variant={"add": -5}))
        with self.assertRaises(DeclarationError):
            parse_declaration(_monotonic(preconditions={"predicate": "outside_distance"}))


    def test_a_variant_that_changes_nothing_is_not_a_pass(self) -> None:
        # +0.5 reaches no further point, so the selection cannot show anything.
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _monotonic(variant={"add": 0.5}))
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data["code"], "variant_had_no_effect")
        self.assertTrue(evidence["selection_unchanged"])
        self.assertIn("declare a larger variant", result.detail)

    def test_an_empty_baseline_is_not_a_pass(self) -> None:
        # No point lies within 0.25 or 0.75, so both runs select nothing.
        import os, subprocess, sys

        workspace, project = self.build(parameters=[_parameter(canonical=0.25), _crs_parameter()], run=False)
        project["processing"]["steps"][1]["max_x"] = 0.25
        write_project(workspace, project)
        subprocess.run([sys.executable, "pipeline.py"], cwd=workspace, check=True, env={**os.environ, "OMS_MAX_X": "0.25"})
        result, evidence = self.relation(workspace, project, _monotonic(variant={"add": 0.5}))
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data["code"], "variant_had_no_effect")
        self.assertEqual(evidence["counts"]["selected"], {"baseline": 0, "variant": 0})


class ExclusionMonotonicityTests(_ProjectMixin, unittest.TestCase):
    def test_holds_when_a_wider_exclusion_only_removes_features(self) -> None:
        workspace, project = self.build(mode="exclusion")
        result, evidence = self.relation(workspace, project, _exclusion())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["counts"]["selected"], {"baseline": 6, "variant": 1})
        self.assertNotIn("selection_unchanged", evidence)

    def test_an_inverted_exclusion_the_variant_never_reaches_is_not_a_pass(self) -> None:
        # The healthy inclusion pipeline is the inverted exclusion; +0.5 moves no feature.
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _exclusion(variant={"add": 0.5}))
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data["code"], "variant_had_no_effect")
        self.assertEqual(evidence["counts"]["selected"], {"baseline": 10, "variant": 10})

    def test_detects_an_inverted_exclusion(self) -> None:
        # The healthy inclusion pipeline *is* the inverted exclusion.
        workspace, project = self.build()
        result, _ = self.relation(workspace, project, _exclusion())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "exclusion_monotonicity_violated")
        self.assertIn("gained 5 feature(s)", result.detail)

    def test_the_two_directions_do_not_accept_each_others_predicates(self) -> None:
        for declaration in (
            _exclusion(preconditions={"predicate": "within_distance"}),
            _exclusion(preconditions={"predicate": "beyond_distance", "expected": "superset"}),
            _exclusion(variant={"multiply": 0.5}),
            _exclusion(source={"path": "data/source/points.geojson"}),
            _monotonic(preconditions={"predicate": "beyond_distance"}),
        ):
            with self.assertRaises(DeclarationError, msg=declaration):
                parse_declaration(declaration)


class MetricCrsInvarianceTests(_ProjectMixin, unittest.TestCase):
    def test_holds_between_two_suitable_crss(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _crs_swap())
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(evidence["command"][-2:], ["--metric-crs", "EPSG:32635"])
        measured = evidence["measures"]["selected"]
        self.assertEqual(measured["features_compared"], 10)
        self.assertAlmostEqual(measured["fields"]["dist_m"]["largest_relative_difference"], 0.0003)

    def test_detects_measurement_in_web_mercator(self) -> None:
        workspace, project = self.build(mode="web_mercator")
        result, evidence = self.relation(workspace, project, _crs_swap())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "measures_depend_on_crs")
        self.assertEqual(evidence["measures"]["selected"]["fields"]["dist_m"]["outside_tolerance"], 10)

    def test_a_parameter_that_never_reaches_the_measurement_is_not_a_pass(self) -> None:
        # Measures in Web Mercator whatever it is told: both runs agree exactly.
        workspace, project = self.build(mode="ignores_crs")
        result, _ = self.relation(workspace, project, _crs_swap())
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "variant_had_no_effect")

    def test_absolute_tolerance_absorbs_rounding_of_small_measures(self) -> None:
        # 3.0 -> 3.1 is a rounding step, 3.3 % of the value; the large values agree to 0.03 %.
        baseline = {"p0": (3.0,), **{f"p{i}": (600.0,) for i in range(1, 10)}}
        variant = {"p0": (3.1,), **{f"p{i}": (600.2,) for i in range(1, 10)}}
        for absolute, problems in ((0, 1), (0.1, 0)):
            declaration = parse_declaration(_crs_swap(tolerance={"absolute": absolute}))
            found, comparison = _compare_measures(baseline, variant, declaration)
            self.assertEqual(len(found), problems, found)
            self.assertAlmostEqual(comparison["fields"]["dist_m"]["absolute_applied"], absolute)

    def test_absolute_tolerance_cannot_hide_a_scale_error(self) -> None:
        workspace, project = self.build(mode="web_mercator")
        for absolute in (200, 1e9):
            result, evidence = self.relation(
                workspace, project, _crs_swap(tolerance={"relative": 0, "absolute": absolute})
            )
            self.assertEqual(result.status, "failed", absolute)
            self.assertEqual(result.data["code"], "measures_depend_on_crs")
            field = evidence["measures"]["selected"]["fields"]["dist_m"]
            # Capped at 5 % of the median baseline value (1045 m): every feature is outside.
            self.assertAlmostEqual(field["absolute_applied"], 52.25)
            self.assertEqual(field["outside_tolerance"], 10)
            self.assertIn("capped at 52.25", result.detail)

    def test_a_measure_the_swap_never_moves_is_not_a_pass(self) -> None:
        workspace, project = self.build()
        result, evidence = self.relation(workspace, project, _crs_swap(measures=["dist_m", "dist_fixed_m"]))
        self.assertEqual(result.status, "not_testable", result.detail)
        self.assertEqual(result.data["code"], "variant_had_no_effect")
        self.assertIn("dist_fixed_m identical in both CRSs", result.detail)
        fields = evidence["measures"]["selected"]["fields"]
        self.assertEqual((fields["dist_m"]["reacted"], fields["dist_fixed_m"]["reacted"]), (True, False))

    def test_changed_selection_fails_unless_a_share_is_declared(self) -> None:
        workspace, project = self.build()
        baseline = workspace / "data/derived/selected.geojson"
        doc = json.loads(baseline.read_text())
        # One extra baseline feature, as at a threshold two projections straddle.
        extra = deepcopy(doc["features"][0])
        extra["properties"]["pid"] = "borderline"
        doc["features"].append(extra)
        baseline.write_text(json.dumps(doc))
        result, evidence = self.relation(workspace, project, _crs_swap())
        self.assertEqual(result.status, "failed")
        self.assertIn("borderline", result.detail)
        self.assertEqual(evidence["measures"]["selected"]["changed_keys"], 1)
        # 1 of 11 is above the largest share a declaration may allow.
        with self.assertRaises(DeclarationError):
            parse_declaration(_crs_swap(tolerance={"changed_key_share": 0.1}))

    def test_a_declared_share_tolerates_borderline_features(self) -> None:
        baseline = {f"p{i}": (100.0,) for i in range(100)}
        variant = {key: (100.1,) for key in list(baseline)[:-1]}
        for share, problems in ((0.0, 1), (0.01, 0)):
            declaration = parse_declaration(_crs_swap(tolerance={"changed_key_share": share}))
            found, comparison = _compare_measures(baseline, variant, declaration)
            self.assertEqual(len(found), problems, found)
            self.assertFalse(comparison["identical"])

    def test_missing_or_textual_measures_are_not_testable(self) -> None:
        workspace, project = self.build()
        for measure in ("no_such_field", "label"):
            result, _ = self.relation(workspace, project, _crs_swap(measures=[measure]))
            self.assertEqual(result.status, "not_testable", measure)
            self.assertEqual(result.data["code"], "precondition_unmet")

    def test_parameter_must_hold_a_crs_and_differ_from_the_variant(self) -> None:
        workspace, project = self.build()
        result, _ = self.relation(workspace, project, _crs_swap(parameter="max_x"))
        self.assertEqual(result.data["code"], "precondition_unmet")
        result, _ = self.relation(workspace, project, _crs_swap(variant={"crs": "EPSG:3301"}))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "metamorphic_declaration_invalid")

    def test_invalid_declarations_are_rejected(self) -> None:
        for bad in (
            _crs_swap(variant={"crs": "EPSG:3857"}),
            _crs_swap(variant={"crs": "EPSG:4326"}),
            _crs_swap(variant={"crs": "EPSG:3785"}),
            _crs_swap(variant={"crs": "ESRI:102100"}),
            _crs_swap(variant={"crs": "EPSG:54004"}),
            _crs_swap(variant={"crs": "EPSG:4269"}),
            _crs_swap(variant={"crs": "EPSG:4979"}),
            _crs_swap(variant={"crs": "utm35"}),
            _crs_swap(variant={"multiply": 2}),
            _crs_swap(measures=[]),
            _crs_swap(preconditions={}),
            _crs_swap(tolerance={"relative": 0.5}),
            _crs_swap(tolerance={"relative": True}),
            _crs_swap(tolerance={"absolute": -1}),
            _crs_swap(tolerance={"round_numbers": 1}),
            _monotonic(measures=["dist_m"]),
            _monotonic(tolerance={"relative": 0.01}),
        ):
            with self.assertRaises(DeclarationError, msg=bad):
                parse_declaration(bad)


def _write_geopackage(path: Path, layers=("points",), count: int = 6, relations: bool = False) -> None:
    """A minimal GeoPackage with the spatial-index triggers GDAL writes."""
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE gpkg_contents (table_name TEXT PRIMARY KEY, data_type TEXT)")
    connection.execute("CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT)")
    if relations:
        connection.execute("CREATE TABLE gpkgext_relations (id INTEGER PRIMARY KEY)")
    for layer in layers:
        connection.execute("INSERT INTO gpkg_contents VALUES (?, 'features')", [layer])
        connection.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom')", [layer])
        connection.execute(f'CREATE TABLE "{layer}" (fid INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, geom BLOB, pid TEXT)')
        connection.execute(f'CREATE VIRTUAL TABLE "rtree_{layer}_geom" USING rtree(id, minx, maxx, miny, maxy)')
        for i in range(1, count + 1):
            connection.execute(f'INSERT INTO "{layer}" VALUES (?, ?, ?)', [i * 10, bytes([i]), f"p{i}"])
            connection.execute(f'INSERT INTO "rtree_{layer}_geom" VALUES (?, ?, ?, 0, 0)', [i * 10, i, i])
        # ST_IsEmpty exists only in GIS drivers: an unguarded insert would fail.
        connection.execute(
            f'CREATE TRIGGER "rtree_{layer}_geom_insert" AFTER INSERT ON "{layer}" '
            f'WHEN (NOT ST_IsEmpty(NEW.geom)) BEGIN DELETE FROM "rtree_{layer}_geom" WHERE id = NEW.fid; END'
        )
    connection.commit()
    connection.close()


class GeoPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = make_workspace() / "source.gpkg"

    def rows(self, layer="points"):
        connection = sqlite3.connect(self.path)
        try:
            features = connection.execute(f'SELECT fid, geom, pid FROM "{layer}" ORDER BY fid').fetchall()
            index = dict(connection.execute(f'SELECT id, minx FROM "rtree_{layer}_geom"').fetchall())
            triggers = connection.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'").fetchone()[0]
        finally:
            connection.close()
        return features, index, triggers

    def assert_index_follows_rows(self, features, index) -> None:
        self.assertEqual({fid: float(geom[0]) for fid, geom, _ in features}, index)

    def test_permutation_reorders_rows_and_keeps_geometry_index_and_triggers(self) -> None:
        _write_geopackage(self.path)
        before, _, triggers = self.rows()
        evidence = _permute_source(self.path, seed=7)
        after, index, triggers_after = self.rows()
        self.assertEqual(evidence["layer"], "points")
        self.assertNotEqual([row[2] for row in after], [row[2] for row in before])
        self.assertEqual({row[1:] for row in after}, {row[1:] for row in before})
        self.assertEqual([row[0] for row in after], [row[0] for row in before])
        self.assert_index_follows_rows(after, index)
        self.assertEqual(triggers_after, triggers)

    def test_duplication_appends_every_row_once(self) -> None:
        _write_geopackage(self.path)
        evidence = _duplicate_source(self.path)
        after, index, _ = self.rows()
        self.assertEqual(evidence["duplicated"], 6)
        self.assertEqual([row[2] for row in after], [f"p{i}" for i in range(1, 7)] * 2)
        self.assert_index_follows_rows(after, index)

    def test_layer_must_be_named_when_there_are_several(self) -> None:
        _write_geopackage(self.path, layers=("points", "two words"))
        with self.assertRaisesRegex(ValueError, "2 feature layers"):
            _permute_source(self.path, seed=7)
        with self.assertRaisesRegex(ValueError, "no feature layer"):
            _records(self.path, ["pid"], "missing")
        untouched, _, _ = self.rows("points")
        _permute_source(self.path, seed=7, layer="two words")
        self.assertEqual(self.rows("points")[0], untouched)
        self.assertEqual(len(_records(self.path, ["pid"], "two words")), 6)

    def test_related_tables_are_refused(self) -> None:
        _write_geopackage(self.path, relations=True)
        with self.assertRaisesRegex(ValueError, "related tables"):
            _permute_source(self.path, seed=7)


class GeoParquetTests(unittest.TestCase):
    def test_rewriting_keeps_rows_geometry_and_crs(self) -> None:
        from openmapstack.checks.spatial import connect_spatial

        connection = connect_spatial()
        if connection is None:
            self.skipTest("DuckDB Spatial is not installed")
        path = make_workspace() / "source.geoparquet"
        target = path.with_suffix(".parquet")
        connection.execute(
            "COPY (SELECT 'p' || i AS pid, ST_SetCRS(ST_Point(i, 0), 'EPSG:3301') AS geom FROM range(20) t(i)) "
            f"TO '{target.as_posix()}' (FORMAT PARQUET)"
        )
        target.rename(path)
        query = f"SELECT pid, ST_X(geom), ST_CRS(geom) FROM read_parquet('{path.as_posix()}')"
        before = connection.execute(query).fetchall()
        _permute_source(path, seed=7)
        shuffled = connection.execute(query).fetchall()
        self.assertNotEqual(shuffled, before)
        self.assertEqual(sorted(shuffled), sorted(before))
        self.assertIn("3301", str(before[0][2]))
        _duplicate_source(path)
        self.assertEqual(sorted(connection.execute(query).fetchall()), sorted(before * 2))


class WorkedExampleTests(unittest.TestCase):
    """The shipped example is where a reader sees relations in use."""

    def test_tartu_declares_relations_bound_to_its_real_steps_and_outputs(self) -> None:
        example = Path(__file__).resolve().parents[1] / "examples/tartu-development"
        manifest = yaml.safe_load((example / "project.yaml").read_text(encoding="utf-8"))
        self.assertEqual(metamorphic_checks.declarations_valid(example).status, "passed")
        self.assertEqual(parameters_match_steps(example).status, "passed")
        relations = {entry["relation"] for entry in manifest["validation"]["metamorphic"]}
        self.assertEqual(
            relations, {"input_permutation_invariance", "positive_buffer_monotonicity", "metric_crs_invariance"}
        )
        pipeline = (example / "pipeline.py").read_text(encoding="utf-8")
        for parameter in declared_parameters(manifest):
            self.assertIn(f'"{parameter.argument}"', pipeline)


class RelationSafetyTests(_ProjectMixin, unittest.TestCase):
    def test_a_pipeline_that_replaces_the_perturbed_source_is_not_a_pass(self) -> None:
        workspace, project = self.build(mode="refetch")
        for declaration in (_permutation(), _duplicates()):
            result, _ = self.relation(workspace, project, declaration)
            self.assertEqual(result.status, "not_testable", result.detail)
            self.assertEqual(result.data["code"], "variant_source_replaced")

    def test_unknown_relation_is_rejected_not_skipped(self) -> None:
        with self.assertRaises(DeclarationError):
            parse_declaration(_permutation(relation="crs_round_trip_stability"))

    def test_unsupported_source_format_is_not_testable(self) -> None:
        workspace, project = self.build()
        # A format this module cannot rewrite, and a corrupt file of one it can.
        for name in ("points.shp", "points.gpkg"):
            (workspace / "data/source" / name).write_bytes(b"not really")
            result, _ = self.relation(workspace, project, _permutation(source={"path": f"data/source/{name}"}))
            self.assertEqual(result.status, "not_testable", name)
            self.assertEqual(result.data["code"], "unsupported_format")

    def test_source_outside_immutable_trees_is_rejected(self) -> None:
        with self.assertRaises(DeclarationError):
            parse_declaration(_permutation(source={"path": "data/derived/selected.geojson"}))

    def test_oversize_source_is_a_resource_limit(self) -> None:
        workspace, project = self.build()
        result, _ = self.relation(workspace, project, _permutation(limits={"max_source_bytes": 10}))
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "resource_limit")

    def test_missing_baseline_output_is_not_testable(self) -> None:
        workspace, project = self.build(run=False)
        result, _ = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "baseline_missing")

    def test_crashing_variant_is_a_failure(self) -> None:
        workspace, project = self.build()
        (workspace / "pipeline.py").write_text(PIPELINE.format(mode="crash"), encoding="utf-8")
        result, evidence = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "variant_execution_failed")
        self.assertIn("stderr_tail", evidence)

    def test_timeout_is_not_testable_and_the_variant_is_removed(self) -> None:
        workspace, project = self.build()
        (workspace / "pipeline.py").write_text(PIPELINE.format(mode="slow"), encoding="utf-8")
        before = {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith("openmapstack-metamorphic-")}
        result, _ = self.relation(workspace, project, _permutation(limits={"timeout_s": 0.5}))
        after = {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith("openmapstack-metamorphic-")}
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data["code"], "variant_timeout")
        self.assertEqual(after - before, set())

    def test_variant_that_mutates_the_original_source_fails(self) -> None:
        workspace, project = self.build()
        origin = workspace / "data/source/origin.txt"
        origin.write_text(str(workspace / "data/source/points.geojson"))
        (workspace / "pipeline.py").write_text(PIPELINE.format(mode="reach_back"), encoding="utf-8")
        result, _ = self.relation(workspace, project, _permutation())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "original_source_mutated")

    def test_variant_workspace_is_removed_after_success(self) -> None:
        workspace, project = self.build()
        before = {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith("openmapstack-metamorphic-")}
        self.relation(workspace, project, _permutation())
        after = {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith("openmapstack-metamorphic-")}
        self.assertEqual(after - before, set())
        # And the original workspace still has exactly what it started with.
        self.assertEqual(json.loads((workspace / "data/source/points.geojson").read_text()), POINTS)


class ParameterContractTests(_ProjectMixin, unittest.TestCase):
    def test_parameters_parse_and_bind(self) -> None:
        manifest = {"runtime": {"implementation": {"parameters": [_parameter()]}},
                    "processing": {"steps": [{"id": "select", "max_x": 10}]}}
        [parameter] = declared_parameters(manifest)
        self.assertEqual(parameter.bind(15.0), (["--max-x", "15"], {}))
        self.assertEqual(parameter.bind(12.5), (["--max-x", "12.5"], {}))

    def test_drift_between_canonical_and_step_is_rejected(self) -> None:
        manifest = {"runtime": {"implementation": {"parameters": [_parameter(canonical=2000)]}},
                    "processing": {"steps": [{"id": "select", "max_x": 10}]}}
        with self.assertRaises(ParameterError) as caught:
            declared_parameters(manifest)
        self.assertIn("!= processing step", str(caught.exception))

    def test_malformed_bindings_and_types_are_rejected(self) -> None:
        for bad in (
            _parameter(binding={}),
            _parameter(binding={"argument": "max-x"}),
            _parameter(binding={"environment": "lower"}),
            _parameter(binding={"argument": "--max-x", "environment": "OMS_MAX_X"}),
            _parameter(type="number", canonical=True),
            _parameter(type="integer", canonical=1.5),
            {k: v for k, v in _parameter().items() if k != "field"},
            _parameter(step="missing", field="max_x"),
            _parameter(id="not an identifier"),
        ):
            manifest = {"runtime": {"implementation": {"parameters": [bad]}},
                        "processing": {"steps": [{"id": "select", "max_x": 10}]}}
            with self.assertRaises(ParameterError, msg=bad):
                declared_parameters(manifest)

    def test_project_check_reports_drift_and_absence(self) -> None:
        workspace, _ = self.build(run=False)
        self.assertEqual(parameters_match_steps(workspace).status, "passed")
        workspace, _ = self.build(parameters=[_parameter(canonical=99)], run=False)
        result = parameters_match_steps(workspace)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data["code"], "parameters_invalid")
        workspace, _ = self.build(parameters=[], run=False)
        self.assertEqual(parameters_match_steps(workspace).status, "not_testable")

    def test_schema_accepts_the_contract_and_rejects_unknown_relations(self) -> None:
        _, project = self.build(relations=[
            _permutation(source={"path": "data/source/points.gpkg", "layer": "points"}), _duplicates(),
            _monotonic(), _exclusion(), _crs_swap(tolerance={"relative": 0.01, "absolute": 1, "changed_key_share": 0.01}),
        ], run=False)
        project["runs"] = {"latest": {"id": "run-1", "started_at": "x", "completed_at": "x", "status": "passed",
                                      "inputs_hash": "sha256:" + "0" * 64, "outputs_hash": "sha256:" + "0" * 64,
                                      "validation_report": {"path": "validation/latest-report.json"}}}
        self.assertEqual(project_schema_errors(project), [])
        broken = deepcopy(project)
        broken["validation"]["metamorphic"][0]["relation"] = "subset_additivity"
        self.assertTrue(project_schema_errors(broken))
        for index, change in (
            (1, {"measures": ["dist_m"]}), (3, {"variant": {"crs": "EPSG:32635"}}), (3, {"source": {"path": "data/source/x"}}),
            (4, {"variant": {"multiply": 2}}), (4, {"tolerance": {"relative": 0.5}}), (4, {"measures": []}),
        ):
            broken = deepcopy(project)
            broken["validation"]["metamorphic"][index].update(change)
            self.assertTrue(project_schema_errors(broken), change)
        broken = deepcopy(project)
        del broken["validation"]["metamorphic"][4]["measures"]
        self.assertTrue(project_schema_errors(broken))
        broken = deepcopy(project)
        broken["runtime"]["implementation"]["parameters"][0]["binding"] = {"argument": "bad flag"}
        self.assertTrue(project_schema_errors(broken))


class VerifyIntegrationTests(_ProjectMixin, unittest.TestCase):
    def test_declarations_are_checked_statically_and_executed_only_on_request(self) -> None:
        workspace, _ = self.build(relations=[_permutation(), _monotonic()])
        static = verify_project(workspace / "project.yaml")
        names = [run.name for run in static.checks]
        self.assertIn("metamorphic.declarations_valid", names)
        self.assertIn("project.parameters_match_steps", names)
        self.assertNotIn("metamorphic.point-order", names)

        executed = verify_project(workspace / "project.yaml", metamorphic=True)
        by_name = {run.name: run for run in executed.checks}
        self.assertEqual(by_name["metamorphic.point-order"].result.status, "passed")
        self.assertEqual(by_name["metamorphic.max-x-monotonic"].result.status, "passed")
        payload = executed.to_dict()
        entry = next(item for item in payload["checks"] if item["check"] == "metamorphic.point-order")
        self.assertEqual(entry["evidence"]["relation"], "input_permutation_invariance")

    def test_invalid_declaration_fails_the_static_plan(self) -> None:
        workspace, _ = self.build(relations=[_duplicates(preconditions={"dedup_key": "pid", "measure": "count"})])
        result = verify_project(workspace / "project.yaml")
        run = next(r for r in result.checks if r.name == "metamorphic.declarations_valid")
        self.assertEqual(run.result.status, "failed")
        self.assertEqual(result.status, "failed")

    def test_cli_flag_runs_relations(self) -> None:
        workspace, _ = self.build(mode="inverted", relations=[_monotonic()])
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["verify", str(workspace / "project.yaml"), "--metamorphic"])
        self.assertEqual(code, 1)
        self.assertIn("FAIL metamorphic.max-x-monotonic", out.getvalue())
        self.assertIn("lost 5 baseline feature(s)", out.getvalue())

    def test_check_library_entry_matches_declared_id(self) -> None:
        workspace, _ = self.build(relations=[_permutation()])
        self.assertEqual(metamorphic_checks.relation_holds(workspace, id="point-order").status, "passed")
        missing = metamorphic_checks.relation_holds(workspace, id="nope")
        self.assertEqual(missing.status, "failed")
        self.assertEqual(missing.data["code"], "metamorphic_relation_undeclared")
        self.assertEqual(metamorphic_checks.declarations_valid(workspace).status, "passed")
        (workspace / "project.yaml").write_text(
            yaml.safe_dump(minimal_project(), sort_keys=False), encoding="utf-8"
        )
        self.assertEqual(metamorphic_checks.declarations_valid(workspace).status, "not_testable")


if __name__ == "__main__":
    unittest.main()
