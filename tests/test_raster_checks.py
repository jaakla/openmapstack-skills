"""Declared raster outputs (`kind: raster`) and the `raster.*` checks."""

from __future__ import annotations

import copy
import io
import json
import math
import os
import shutil
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from openmapstack import api
from openmapstack.checks import raster as raster_checks
from openmapstack.cli import main
from openmapstack.schema import load_packaged_schema, validation_errors
from openmapstack.validation import validate_project
from openmapstack.verify import verify_project
from tests.evals.helpers import make_workspace, minimal_project, write_project

REPO_ROOT = Path(__file__).resolve().parents[1]

ALWAYS = (
    "crs_matches_declared",
    "grid_matches_declared",
    "nodata_matches_declared",
    "dtype_matches_declared",
)
ALL_CHECKS = (*ALWAYS, "values_within_declared_range", "extent_within_aoi", "cog_valid")
CLASS_CHECK = "values_are_declared_classes"
VALUE_CHECK = "value_at"
CATALOGUE = (*ALL_CHECKS, CLASS_CHECK)

RASTER_PATH = "data/derived/slope.tif"
# A 40 x 30 grid of 10 m pixels in Estonia (EPSG:3301), inside the AOI below.
ORIGIN = [659000.0, 6474300.0]
AOI = {"bbox": [658900.0, 6473900.0, 659500.0, 6474400.0], "crs": "EPSG:3301"}


def raster_declaration(**overrides: Any) -> dict[str, Any]:
    block: dict[str, Any] = {
        "crs": "EPSG:3301",
        "grid": {"origin": list(ORIGIN), "resolution": [10, 10]},
        "nodata": -9999,
        "dtype": "float32",
        "units": "degree",
        "value_range": [0, 90],
        "cog": True,
    }
    block.update(overrides)
    return block


def class_declaration(**overrides: Any) -> dict[str, Any]:
    block = raster_declaration(dtype="uint8", nodata=0, units="class", value_range=[10, 50], classes=[10, 20, 50])
    block.update(overrides)
    return block


def raster_project(block: dict[str, Any] | None = None, **output_overrides: Any) -> dict[str, Any]:
    project = minimal_project()
    project["project"]["aoi"] = copy.deepcopy(AOI)
    project["processing"]["steps"] = [
        {"id": "load", "operation": "read", "source": "test_source", "output": "dem"},
        {"id": "slope", "operation": "slope", "input": "dem", "output": "slope", "crs": "EPSG:3301"},
    ]
    output = {
        "path": RASTER_PATH,
        "format": "GeoTIFF (EPSG:3301)",
        "kind": "raster",
        "generated_by": "slope",
        "raster": raster_declaration() if block is None else block,
    }
    output.update(output_overrides)
    project["outputs"] = {"slope": output}
    return project


def write_raster_project(project: dict[str, Any], payload: bytes | None = b"not a tiff") -> Path:
    workspace = make_workspace()
    write_project(workspace, project)
    if payload is not None:
        target = workspace / RASTER_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    return workspace


def schema_errors(project: dict[str, Any]) -> list[str]:
    """Schema errors under `outputs`; the minimal test project omits unrelated blocks."""
    errors = validation_errors(project, load_packaged_schema("project-v1.schema.json"))
    return [error for error in errors if "outputs" in error]


def outcome(result: Any) -> tuple[str, str | None]:
    return result.status, result.data.get("code")


class RasterDeclarationTests(unittest.TestCase):
    """Schema and validator rules; no raster library needed."""

    def declaration(self, project: dict[str, Any]) -> tuple[str, str]:
        workspace = write_raster_project(project, payload=None)
        result = validate_project(workspace / "project.yaml", artifacts=False)
        check = next(c for c in result.checks if c.id == "outputs.declaration")
        return check.status, check.message

    def test_complete_declaration_passes_schema_and_validator(self) -> None:
        project = raster_project()
        self.assertEqual(schema_errors(project), [])
        status, message = self.declaration(project)
        self.assertEqual(status, "passed", message)

    def test_nan_nodata_is_accepted_as_yaml_float_or_word(self) -> None:
        for value in (math.nan, "nan"):
            with self.subTest(value=value):
                project = raster_project(raster_declaration(nodata=value))
                self.assertEqual(raster_checks.declaration_errors("slope", project["outputs"]["slope"]), [])
        self.assertEqual(schema_errors(raster_project(raster_declaration(nodata="nan"))), [])

    def test_validator_and_schema_agree_on_the_spelling_of_nan(self) -> None:
        for value in ("NaN", ".nan", "NAN", " nan"):
            with self.subTest(value=value):
                project = raster_project(raster_declaration(nodata=value))
                errors = raster_checks.declaration_errors("slope", project["outputs"]["slope"])
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("slope.raster.nodata", errors[0])
                self.assertTrue(schema_errors(project))

    def test_unknown_field_is_rejected_instead_of_dropping_its_check(self) -> None:
        for label, change, named in (
            ("misspelt range", {"value_rnage": [0, 90]}, "value_rnage"),
            ("misspelt cog", {"cogg": True}, "cogg"),
        ):
            with self.subTest(label=label):
                project = raster_project(raster_declaration(**change))
                status, message = self.declaration(project)
                self.assertEqual(status, "failed")
                self.assertIn("unknown field(s)", message)
                self.assertIn(named, message)
                self.assertTrue(schema_errors(project))
                workspace = write_raster_project(project)
                record = api.run_check("raster.dtype_matches_declared", workspace, {"output": "slope"})
                self.assertEqual((record["status"], record["code"]), ("failed", "raster_declaration_invalid"))
        project = raster_project()
        project["outputs"]["slope"]["raster"]["grid"]["orign"] = [0, 0]
        status, message = self.declaration(project)
        self.assertEqual(status, "failed")
        self.assertIn("slope.raster.grid has unknown field(s) ['orign']", message)
        self.assertTrue(schema_errors(project))

    def test_declarations_that_contradict_themselves_fail_at_validation(self) -> None:
        cases = [
            ("negative nodata in uint8", {"dtype": "uint8", "nodata": -9999, "value_range": [0, 90]},
             "nodata -9999 lies outside uint8"),
            ("nan nodata in int16", {"dtype": "int16", "nodata": "nan"}, "is not a number an integer type can store"),
            ("fractional nodata in int16", {"dtype": "int16", "nodata": 0.5}, "is not a whole number"),
            ("range beyond uint8", {"dtype": "uint8", "nodata": 255, "value_range": [0, 300]},
             "value_range [0, 300] reaches beyond what uint8 can store"),
            ("nodata beyond float32", {"nodata": 1e39}, "lies outside float32"),
        ]
        for label, change, expected in cases:
            with self.subTest(label=label):
                status, message = self.declaration(raster_project(raster_declaration(**change)))
                self.assertEqual(status, "failed")
                self.assertIn(expected, message)
        status, message = self.declaration(raster_project(format="GeoTIFF (EPSG:4326)"))
        self.assertEqual(status, "failed")
        self.assertIn("slope.format names EPSG:4326 but slope.raster.crs is EPSG:3301", message)

    def test_consistent_extreme_declarations_pass(self) -> None:
        for change in (
            {"nodata": -3.4028235e38},  # float32 lowest, as authors write it
            {"dtype": "uint8", "nodata": 255, "value_range": [0, 254]},
            {"dtype": "int16", "nodata": -32768, "value_range": [-100, 9000]},
            {"dtype": "float64", "nodata": -1.7976931348623157e308},
        ):
            with self.subTest(change=change):
                status, message = self.declaration(raster_project(raster_declaration(**change)))
                self.assertEqual(status, "passed", message)

    def test_each_missing_or_malformed_field_fails_for_its_own_reason(self) -> None:
        cases: list[tuple[str, dict[str, Any] | None, str]] = [
            ("no block", None, "slope.raster must declare"),
            ("crs", {"crs": ""}, "slope.raster.crs"),
            ("origin", {"grid": {"origin": [1], "resolution": [10, 10]}}, "slope.raster.grid.origin"),
            ("resolution", {"grid": {"origin": [0, 0], "resolution": [10, 0]}}, "resolution must be positive"),
            ("nodata", {"nodata": "none"}, "slope.raster.nodata"),
            ("nodata bool", {"nodata": True}, "slope.raster.nodata"),
            ("dtype", {"dtype": "float"}, "slope.raster.dtype"),
            ("units", {"units": " "}, "slope.raster.units"),
            ("range", {"value_range": [90, 0]}, "slope.raster.value_range"),
            ("cog", {"cog": "yes"}, "slope.raster.cog"),
        ]
        for label, change, expected in cases:
            with self.subTest(label=label):
                project = raster_project()
                if change is None:
                    del project["outputs"]["slope"]["raster"]
                else:
                    project["outputs"]["slope"]["raster"].update(change)
                status, message = self.declaration(project)
                self.assertEqual(status, "failed")
                self.assertIn(expected, message)

    def test_required_field_absent_fails(self) -> None:
        for field in ("crs", "grid", "nodata", "dtype", "units"):
            with self.subTest(field=field):
                project = raster_project()
                del project["outputs"]["slope"]["raster"][field]
                status, message = self.declaration(project)
                self.assertEqual(status, "failed")
                self.assertIn(f"slope.raster.{field}", message)
                self.assertTrue(schema_errors(project))

    def test_raster_block_on_another_kind_and_non_geotiff_path_fail(self) -> None:
        project = raster_project()
        del project["outputs"]["slope"]["kind"]
        status, message = self.declaration(project)
        self.assertEqual(status, "failed")
        self.assertIn("only defined for kind: raster", message)

        project = raster_project(path="data/derived/slope.nc")
        status, message = self.declaration(project)
        self.assertEqual(status, "failed")
        self.assertIn("must be a GeoTIFF", message)

    def test_project_without_raster_outputs_is_unaffected(self) -> None:
        project = minimal_project()
        project["outputs"]["dem"] = {
            "path": "data/derived/dem.tif", "format": "GeoTIFF (EPSG:3301)", "generated_by": "export",
        }
        workspace = make_workspace()
        write_project(workspace, project)
        check = next(c for c in validate_project(workspace / "project.yaml", artifacts=False).checks
                     if c.id == "outputs.declaration")
        self.assertEqual(check.status, "passed", check.message)
        result = verify_project(workspace / "project.yaml")
        self.assertFalse([run.name for run in result.checks if run.name.startswith("raster.")])
        self.assertTrue(any(
            run.name == "geodata.geometry_all_valid" and run.result.data.get("code") == "unsupported_format"
            for run in result.checks
        ))

    def test_shipped_example_has_no_raster_checks_in_its_plan(self) -> None:
        result = verify_project(REPO_ROOT / "examples/tartu-development/project.yaml", fast=True)
        self.assertFalse([run.name for run in result.checks if run.name.startswith("raster.")])


class RasterChecksNoDependencyTests(unittest.TestCase):
    """What the checks report without the raster library."""

    def test_every_check_is_listed_with_summary_and_fix_hint(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["checks", "--json"])
        self.assertEqual(code, 0, err.getvalue())
        entries = {entry["name"]: entry for entry in json.loads(out.getvalue())["checks"]}
        for name in CATALOGUE:
            with self.subTest(check=name):
                entry = entries[f"raster.{name}"]
                self.assertEqual(entry["dimension"], "gis_correctness")
                self.assertTrue(entry["oracle_free"])
                self.assertTrue(entry["summary"])
                self.assertTrue(entry["fix_hint"])
                self.assertTrue(next(p for p in entry["parameters"] if p["name"] == "output")["required"])
        listed = {d.name for d in api.list_checks() if d.module == "raster"}
        self.assertEqual(listed, {f"raster.{name}" for name in (*CATALOGUE, VALUE_CHECK)})
        value = entries[f"raster.{VALUE_CHECK}"]
        self.assertFalse(value["oracle_free"])
        self.assertTrue(value["summary"] and value["fix_hint"])
        self.assertIn(f"raster.{VALUE_CHECK}", api.api_info()["known_answer_checks"])
        self.assertEqual(api.api_info()["checks"], len(api.list_checks()))
        self.assertTrue(api.negotiate(required_checks=[f"raster.{name}" for name in CATALOGUE])["compatible"])

    def test_a_broken_install_keeps_its_own_error_message(self) -> None:
        import builtins

        real_import = builtins.__import__

        def broken(name, *args, **kwargs):
            if name == "rasterio":
                raise ImportError("libexpat.so.1: cannot open shared object file")
            return real_import(name, *args, **kwargs)

        workspace = write_raster_project(raster_project())
        with patch.object(builtins, "__import__", side_effect=broken):
            record = api.run_check("raster.dtype_matches_declared", workspace, {"output": "slope"})
        self.assertEqual((record["status"], record["code"]), ("not_testable", "raster_reader_missing"))
        self.assertIn("libexpat.so.1", record["detail"])
        self.assertIn("could not be imported", record["detail"])

    def test_every_check_is_not_testable_without_rasterio(self) -> None:
        workspace = write_raster_project(raster_project())
        with patch.dict(sys.modules, {"rasterio": None}):
            for name in ALL_CHECKS:
                with self.subTest(check=name):
                    record = api.run_check(f"raster.{name}", workspace, {"output": "slope"})
                    self.assertEqual((record["status"], record["code"]), ("not_testable", "raster_reader_missing"))
                    self.assertIn("openmapstack[raster]", record["detail"])

    def test_class_check_is_planned_with_classes_and_not_testable_without_rasterio(self) -> None:
        workspace = write_raster_project(raster_project(class_declaration()))
        with patch.dict(sys.modules, {"rasterio": None}):
            record = api.run_check(f"raster.{CLASS_CHECK}", workspace, {"output": "slope"})
            result = verify_project(workspace / "project.yaml")
        self.assertEqual((record["status"], record["code"]), ("not_testable", "raster_reader_missing"))
        run = next(run for run in result.checks if run.name == f"raster.{CLASS_CHECK}")
        self.assertEqual(outcome(run.result), ("not_testable", "raster_reader_missing"))

    def test_value_check_is_not_testable_without_rasterio_and_never_planned_by_verify(self) -> None:
        workspace = write_raster_project(raster_project())
        args = {"output": "slope", "x": ORIGIN[0] + 5, "y": ORIGIN[1] - 5, "equals": 12}
        with patch.dict(sys.modules, {"rasterio": None}):
            record = api.run_check(f"raster.{VALUE_CHECK}", workspace, args)
            result = verify_project(workspace / "project.yaml")
        self.assertEqual((record["status"], record["code"]), ("not_testable", "raster_reader_missing"))
        self.assertNotIn(f"raster.{VALUE_CHECK}", {run.name for run in result.checks})

    def test_value_check_rejects_malformed_arguments(self) -> None:
        workspace = write_raster_project(raster_project())
        good = {"output": "slope", "x": 1.0, "y": 2.0, "equals": 3}
        for change in ({"x": math.nan}, {"y": "north"}, {"equals": "missing"}, {"equals": math.inf},
                       {"equals": True}, {"tolerance": -1}, {"band": 0}, {"band": 1.5}):
            with self.subTest(change=change):
                record = api.run_check(f"raster.{VALUE_CHECK}", workspace, {**good, **change})
                self.assertEqual((record["status"], record["code"]), ("not_testable", "check_error"))

    def test_classes_agree_with_dtype_range_and_nodata(self) -> None:
        for label, block, expected in (
            ("beyond dtype", {k: v for k, v in class_declaration(classes=[10, 300]).items() if k != "value_range"},
             "classes [300] cannot be stored as uint8"),
            ("outside range", class_declaration(classes=[10, 20, 60]), "classes [60] lie outside raster.value_range [10, 50]"),
            ("nodata listed", class_declaration(classes=[0, 10], value_range=[0, 50]), "must not list the nodata value 0"),
        ):
            with self.subTest(label=label):
                errors = raster_checks.declaration_errors("slope", raster_project(block)["outputs"]["slope"])
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(expected, errors[0])
        no_range = class_declaration()
        del no_range["value_range"]
        self.assertEqual(raster_checks.declaration_errors("slope", raster_project(no_range)["outputs"]["slope"]), [])

    def test_classes_must_be_distinct_integers_on_an_integer_dtype(self) -> None:
        for label, block, expected in (
            ("empty", class_declaration(classes=[]), "distinct integer class codes"),
            ("float", class_declaration(classes=[1.5]), "distinct integer class codes"),
            ("repeat", class_declaration(classes=[10, 10]), "distinct integer class codes"),
            ("float dtype", class_declaration(dtype="float32"), "needs an integer raster.dtype"),
        ):
            with self.subTest(label=label):
                errors = raster_checks.declaration_errors("slope", raster_project(block)["outputs"]["slope"])
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(expected, errors[0])
        self.assertEqual(schema_errors(raster_project(class_declaration())), [])
        self.assertTrue(schema_errors(raster_project(class_declaration(classes=[1.5]))))

    def test_verify_plans_every_raster_check_and_none_passes_without_rasterio(self) -> None:
        workspace = write_raster_project(raster_project())
        with patch.dict(sys.modules, {"rasterio": None}):
            result = verify_project(workspace / "project.yaml")
        planned = {run.name: run for run in result.checks if run.name.startswith("raster.")}
        self.assertEqual(set(planned), {f"raster.{name}" for name in ALL_CHECKS})
        for name, run in planned.items():
            with self.subTest(check=name):
                self.assertEqual(outcome(run.result), ("not_testable", "raster_reader_missing"))
                self.assertEqual(run.args, {"output": "slope"})
        self.assertNotEqual(result.status, "passed")
        self.assertFalse([run for run in result.checks if run.name == "geodata.geometry_all_valid"])
        self.assertEqual(api.validate_verify_result(result.to_dict()), [])

    def test_optional_checks_enter_the_plan_only_when_declared(self) -> None:
        block = raster_declaration()
        del block["value_range"], block["cog"]
        project = raster_project(block)
        del project["project"]["aoi"]
        workspace = write_raster_project(project)
        result = verify_project(workspace / "project.yaml")
        planned = {run.name for run in result.checks if run.name.startswith("raster.")}
        self.assertEqual(planned, {f"raster.{name}" for name in ALWAYS})

        workspace = write_raster_project(raster_project(extent="global"))
        result = verify_project(workspace / "project.yaml")
        self.assertNotIn("raster.extent_within_aoi", {run.name for run in result.checks})

    def test_fast_mode_skips_every_raster_check(self) -> None:
        workspace = write_raster_project(raster_project())
        result = verify_project(workspace / "project.yaml", fast=True)
        planned = [run for run in result.checks if run.name.startswith("raster.")]
        self.assertEqual(len(planned), len(ALL_CHECKS))
        for run in planned:
            self.assertEqual(outcome(run.result), ("not_testable", "skipped_fast"))

    def test_clean_rerun_compares_declared_rasters(self) -> None:
        workspace = write_raster_project(raster_project(), payload=b"original-tiff")

        def mock_rerun(project_root: Path, rerun_root: Path, timeout_s: float, **kwargs: Any) -> dict[str, str]:
            shutil.copytree(project_root, rerun_root, dirs_exist_ok=True)
            (rerun_root / RASTER_PATH).write_bytes(b"rerun-tiff-different-bytes")
            return {"status": "passed"}

        with (
            patch("openmapstack.verify.perform_clean_rerun", side_effect=mock_rerun),
            patch.dict(sys.modules, {"rasterio": None}),
        ):
            result = verify_project(workspace / "project.yaml", rerun=True)
        rerun = next(run for run in result.checks if run.name == "rerun.rasters_semantically_equal")
        self.assertEqual(rerun.args["paths"], [RASTER_PATH])
        self.assertEqual(outcome(rerun.result), ("not_testable", "raster_reader_missing"))

    def test_undeclared_or_malformed_output_fails_before_the_file_is_read(self) -> None:
        workspace = write_raster_project(raster_project())
        self.assertEqual(outcome(raster_checks.dtype_matches_declared(workspace, "missing")),
                         ("failed", "output_undeclared"))

        project = raster_project()
        del project["outputs"]["slope"]["kind"], project["outputs"]["slope"]["raster"]
        workspace = write_raster_project(project)
        self.assertEqual(outcome(raster_checks.dtype_matches_declared(workspace, "slope")),
                         ("failed", "raster_undeclared"))

        workspace = write_raster_project(raster_project(raster_declaration(dtype="float")))
        self.assertEqual(outcome(raster_checks.dtype_matches_declared(workspace, "slope")),
                         ("failed", "raster_declaration_invalid"))

        workspace = write_raster_project(raster_project(), payload=None)
        self.assertEqual(outcome(raster_checks.dtype_matches_declared(workspace, "slope")),
                         ("failed", "file_missing"))

        workspace = write_raster_project(raster_project(path="../outside.tif"), payload=None)
        self.assertEqual(outcome(raster_checks.dtype_matches_declared(workspace, "slope")),
                         ("failed", "path_unsafe"))

    def test_raster_output_may_be_a_delivery_input_and_finding_evidence(self) -> None:
        from openmapstack import delivery

        project = raster_project()
        project["outputs"]["dashboard"] = {
            "path": "dashboard.html", "format": "HTML", "kind": "document", "generated_by": "slope"}
        project["outputs"]["dashboard_evidence"] = {
            "path": "delivery/dashboard-evidence.json", "format": "JSON", "kind": "document", "generated_by": "slope"}
        project["delivery"] = delivery.default_delivery(["slope"])
        workspace = write_raster_project(project)
        self.assertEqual(delivery.declaration_errors(project, workspace), [])
        self.assertIn("slope", delivery.shared_semantics(project)["output_definitions"])

    def test_raster_ci_workflow_runs_these_tests(self) -> None:
        text = (REPO_ROOT / ".github/workflows/raster-examples.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        on_block = workflow.get("on") or workflow.get(True) or {}
        paths = set(on_block["pull_request"]["paths"])
        for required in ("openmapstack/checks/raster.py", "tests/test_raster_checks.py"):
            self.assertIn(required, paths)
        self.assertIn("tests.test_raster_checks", text)


@unittest.skipUnless(
    os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
    "optional raster runtime not selected (set OPENMAPSTACK_RASTER_TESTS=1)",
)
class RasterChecksTests(unittest.TestCase):
    """Each check on a real GeoTIFF: the passing file, then one mutation."""

    @classmethod
    def setUpClass(cls) -> None:
        # Missing packages are failures when this integration is selected.
        global np, rasterio, from_origin
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

    def write(
        self,
        project: dict[str, Any] | None = None,
        *,
        values: Any = None,
        width: int = 40,
        height: int = 30,
        origin: tuple[float, float] = (ORIGIN[0], ORIGIN[1]),
        resolution: float = 10.0,
        crs: Any = "EPSG:3301",
        nodata: Any = -9999.0,
        dtype: str = "float32",
        count: int = 1,
        driver: str = "COG",
        transform: Any = None,
        **profile: Any,
    ) -> Path:
        workspace = write_raster_project(project or raster_project(), payload=None)
        target = workspace / RASTER_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        if values is None:
            values = np.linspace(0, 60, width * height, dtype="float64").reshape(height, width)
            values[0, 0] = nodata if nodata is not None else 0
        data = np.asarray(values).astype(dtype)
        options: dict[str, Any] = {
            "driver": driver, "width": width, "height": height, "count": count, "dtype": dtype,
            "transform": transform or from_origin(origin[0], origin[1], resolution, resolution),
            **profile,
        }
        if crs is not None:
            options["crs"] = crs
        if nodata is not None:
            options["nodata"] = nodata
        with rasterio.open(target, "w", **options) as dst:
            for band in range(1, count + 1):
                dst.write(data, band)
        return workspace

    def run_check(self, name: str, workspace: Path) -> dict[str, Any]:
        return api.run_check(f"raster.{name}", workspace, {"output": "slope"})

    def assert_outcome(self, name: str, workspace: Path, status: str, code: str | None = None) -> dict[str, Any]:
        record = self.run_check(name, workspace)
        self.assertEqual((record["status"], record["code"]), (status, code), record["detail"])
        return record

    # -- the healthy file passes everything ---------------------------------

    def test_declared_raster_passes_every_check_and_verify(self) -> None:
        workspace = self.write()
        for name in ALL_CHECKS:
            with self.subTest(check=name):
                self.assert_outcome(name, workspace, "passed")
        result = verify_project(workspace / "project.yaml")
        planned = {run.name: run.result for run in result.checks if run.name.startswith("raster.")}
        self.assertEqual(set(planned), {f"raster.{name}" for name in ALL_CHECKS})
        for name, check in planned.items():
            self.assertEqual(check.status, "passed", f"{name}: {check.detail}")
        self.assertEqual(api.validate_verify_result(result.to_dict()), [])

    # -- CRS ----------------------------------------------------------------

    def test_crs_missing_fails(self) -> None:
        workspace = self.write(crs=None, driver="GTiff")
        self.assert_outcome("crs_matches_declared", workspace, "failed", "crs_missing")

    def test_geographic_file_under_metric_declaration_fails(self) -> None:
        workspace = self.write(crs="EPSG:4326", origin=(26.7, 58.4), resolution=0.0001)
        record = self.assert_outcome("crs_matches_declared", workspace, "failed", "crs_mismatch")
        self.assertEqual(record["data"]["actual"], "EPSG:4326")

    def test_file_matching_its_declaration_but_not_its_metric_step_fails(self) -> None:
        project = raster_project(raster_declaration(crs="EPSG:4326"), format="GeoTIFF (EPSG:4326)")
        workspace = self.write(project, crs="EPSG:4326", origin=(26.7, 58.4), resolution=0.0001)
        record = self.assert_outcome("crs_matches_declared", workspace, "failed", "crs_differs_from_step")
        self.assertEqual(record["data"]["step_crs"], "EPSG:3301")

    def geographic_project(self) -> dict[str, Any]:
        return raster_project(raster_declaration(crs="EPSG:4326", grid={"origin": [26.7, 58.4], "resolution": [0.0001, 0.0001]}),
                              format="GeoTIFF (EPSG:4326)")

    def test_geographic_raster_whose_step_declares_no_crs_is_a_warning(self) -> None:
        project = self.geographic_project()
        del project["processing"]["steps"][1]["crs"]
        workspace = self.write(project, crs="EPSG:4326", origin=(26.7, 58.4), resolution=0.0001)
        record = self.assert_outcome("crs_matches_declared", workspace, "warning", "crs_geographic_step_undeclared")
        self.assertIn("declare the step's crs", record["detail"])

    def test_geographic_raster_whose_step_declares_it_passes(self) -> None:
        project = self.geographic_project()
        project["processing"]["steps"][1]["crs"] = "EPSG:4326"
        workspace = self.write(project, crs="EPSG:4326", origin=(26.7, 58.4), resolution=0.0001)
        self.assert_outcome("crs_matches_declared", workspace, "passed")

    def test_projected_raster_whose_step_declares_no_crs_passes(self) -> None:
        project = raster_project()
        del project["processing"]["steps"][1]["crs"]
        self.assert_outcome("crs_matches_declared", self.write(project), "passed")

    def test_declared_wkt_without_authority_codes_matches_the_file(self) -> None:
        import re

        from rasterio.crs import CRS

        bare = re.sub(r',AUTHORITY\["[^"]*","[^"]*"\]', "", CRS.from_epsg(3301).to_wkt())
        self.assertNotIn("AUTHORITY", bare)
        workspace = self.write(raster_project(raster_declaration(crs=bare)))
        self.assert_outcome("crs_matches_declared", workspace, "passed")
        workspace = self.write(raster_project(raster_declaration(crs=bare)), crs="EPSG:3857")
        self.assert_outcome("crs_matches_declared", workspace, "failed", "crs_mismatch")

    def test_equivalent_crs_spelling_passes_and_unknown_declared_crs_fails(self) -> None:
        workspace = self.write(raster_project(raster_declaration(crs="epsg:3301")))
        self.assert_outcome("crs_matches_declared", workspace, "passed")
        workspace = self.write(raster_project(raster_declaration(crs="EPSG:999999")))
        self.assert_outcome("crs_matches_declared", workspace, "failed", "raster_declaration_invalid")

    # -- grid ---------------------------------------------------------------

    def test_shifted_origin_fails(self) -> None:
        workspace = self.write(origin=(ORIGIN[0] + 5, ORIGIN[1]))
        record = self.assert_outcome("grid_matches_declared", workspace, "failed", "grid_origin_mismatch")
        self.assertEqual(record["data"]["actual"]["origin"], [ORIGIN[0] + 5, ORIGIN[1]])

    def test_other_resolution_fails(self) -> None:
        workspace = self.write(resolution=20.0, width=20, height=15)
        self.assert_outcome("grid_matches_declared", workspace, "failed", "grid_resolution_mismatch")

    def test_rotated_grid_fails(self) -> None:
        from rasterio.transform import Affine

        rotated = Affine.translation(*ORIGIN) @ Affine.rotation(10) @ Affine.scale(10, -10)
        workspace = self.write(transform=rotated, driver="GTiff")
        self.assert_outcome("grid_matches_declared", workspace, "failed", "grid_rotated")

    def test_south_up_raster_fails_even_when_its_first_corner_is_declared(self) -> None:
        from rasterio.transform import Affine

        # Row 0 is the southern edge: (c, f) is the lower-left corner, not the upper-left.
        south_up = Affine(10, 0, ORIGIN[0], 0, 10, ORIGIN[1] - 300)
        project = raster_project(raster_declaration(grid={"origin": [ORIGIN[0], ORIGIN[1] - 300], "resolution": [10, 10]}))
        workspace = self.write(project, transform=south_up, driver="GTiff")
        record = self.assert_outcome("grid_matches_declared", workspace, "failed", "grid_not_north_up")
        self.assertEqual(record["data"]["transform"][4], 10.0)

    def test_mirrored_raster_fails_even_when_its_first_corner_is_declared(self) -> None:
        from rasterio.transform import Affine

        mirrored = Affine(-10, 0, ORIGIN[0] + 400, 0, -10, ORIGIN[1])
        project = raster_project(raster_declaration(grid={"origin": [ORIGIN[0] + 400, ORIGIN[1]], "resolution": [10, 10]}))
        workspace = self.write(project, transform=mirrored, driver="GTiff")
        self.assert_outcome("grid_matches_declared", workspace, "failed", "grid_not_north_up")

    def test_origin_within_a_millionth_of_a_pixel_passes(self) -> None:
        workspace = self.write(origin=(ORIGIN[0] + 1e-6, ORIGIN[1]))
        self.assert_outcome("grid_matches_declared", workspace, "passed")

    # -- nodata -------------------------------------------------------------

    def test_file_without_nodata_fails(self) -> None:
        workspace = self.write(nodata=None)
        record = self.assert_outcome("nodata_matches_declared", workspace, "failed", "nodata_missing")
        self.assertEqual(record["data"]["bands"], [1])

    def test_other_nodata_fails(self) -> None:
        workspace = self.write(nodata=-1.0)
        record = self.assert_outcome("nodata_matches_declared", workspace, "failed", "nodata_mismatch")
        self.assertEqual(record["data"]["actual"], [-1.0])

    def test_nan_nodata_matches_nan_and_differs_from_a_number(self) -> None:
        project = raster_project(raster_declaration(nodata="nan"))
        workspace = self.write(project, nodata=math.nan)
        self.assert_outcome("nodata_matches_declared", workspace, "passed")
        self.assert_outcome("values_within_declared_range", workspace, "passed")
        workspace = self.write(project)
        record = self.assert_outcome("nodata_matches_declared", workspace, "failed", "nodata_mismatch")
        self.assertEqual(record["data"]["declared"], "nan")

    def test_float32_lowest_value_matches_its_usual_written_form(self) -> None:
        lowest = float(np.finfo("float32").min)
        self.assertNotEqual(lowest, -3.4028235e38)  # the stored float32 is not the written decimal
        project = raster_project(raster_declaration(nodata=-3.4028235e38))
        workspace = self.write(project, nodata=lowest)
        self.assert_outcome("nodata_matches_declared", workspace, "passed")
        workspace = self.write(project, nodata=-3.0e38)
        self.assert_outcome("nodata_matches_declared", workspace, "failed", "nodata_mismatch")

    def test_float64_nodata_is_compared_exactly(self) -> None:
        project = raster_project(raster_declaration(dtype="float64", nodata=-9999))
        workspace = self.write(project, dtype="float64", nodata=-9999.000001)
        self.assert_outcome("nodata_matches_declared", workspace, "failed", "nodata_mismatch")

    # -- dtype --------------------------------------------------------------

    def test_other_dtype_fails(self) -> None:
        workspace = self.write(dtype="float64")
        record = self.assert_outcome("dtype_matches_declared", workspace, "failed", "dtype_mismatch")
        self.assertEqual(record["data"]["actual"], ["float64"])

    def test_integer_class_raster_passes_with_its_declaration(self) -> None:
        project = raster_project(raster_declaration(dtype="uint8", nodata=255, value_range=[1, 5], units="class"))
        classes = np.tile(np.array([1, 2, 3, 4, 5], dtype="uint8"), (30, 8))
        workspace = self.write(project, values=classes, dtype="uint8", nodata=255)
        for name in ("dtype_matches_declared", "nodata_matches_declared", "values_within_declared_range"):
            self.assert_outcome(name, workspace, "passed")

    # -- classes ------------------------------------------------------------

    def class_raster(self, values: Any, **overrides: Any) -> Path:
        return self.write(raster_project(class_declaration(**overrides)), values=values, dtype="uint8", nodata=0)

    def test_class_raster_with_declared_codes_passes_and_reports_counts(self) -> None:
        values = np.full((30, 40), 10)
        values[:, 20:] = 50
        values[0, :] = 0  # nodata
        workspace = self.class_raster(values)
        record = self.assert_outcome(CLASS_CHECK, workspace, "passed")
        self.assertEqual(record["data"]["pixel_counts"], {"10": 29 * 20, "50": 29 * 20})

    def test_interpolated_code_inside_the_value_range_fails(self) -> None:
        values = np.full((30, 40), 10)
        values[:, 20:] = 50
        values[:, 19] = 30  # what an averaging resampler writes on the class edge
        workspace = self.class_raster(values)
        self.assert_outcome("values_within_declared_range", workspace, "passed")
        record = self.assert_outcome(CLASS_CHECK, workspace, "failed", "undeclared_class_values")
        self.assertEqual(record["data"]["undeclared"], {"30": 30})

    def test_class_check_without_classes_is_not_testable_and_empty_raster_warns(self) -> None:
        workspace = self.write()
        self.assert_outcome(CLASS_CHECK, workspace, "not_testable", "classes_undeclared")
        workspace = self.class_raster(np.zeros((30, 40)))
        self.assert_outcome(CLASS_CHECK, workspace, "warning", "no_valid_pixels")

    # -- value at a map position ---------------------------------------------

    def value(self, workspace: Path, row: int, column: int, equals: Any, **extra: Any) -> dict[str, Any]:
        args = {"output": "slope", "x": ORIGIN[0] + 10 * column + 5, "y": ORIGIN[1] - 10 * row - 5,
                "equals": equals, **extra}
        return api.run_check(f"raster.{VALUE_CHECK}", workspace, args)

    def gradient(self) -> Any:
        rows, columns = np.indices((30, 40))
        values = (rows + columns / 100).astype("float64")  # row 7, column 12 holds 7.12
        values[0, 0] = -9999.0
        return values

    def test_value_at_a_map_position_matches_within_tolerance(self) -> None:
        workspace = self.write(values=self.gradient())
        record = self.value(workspace, 7, 12, 7.12, tolerance=1e-5)
        self.assertEqual((record["status"], record["code"]), ("passed", None), record["detail"])
        self.assertEqual((record["data"]["row"], record["data"]["column"]), (7, 12))
        record = self.value(workspace, 7, 12, 7.12)
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))  # float32 is not 7.12
        record = self.value(workspace, 7, 12, 7.2, tolerance=0.05)
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))
        self.assertIn("expected 7.2 within 0.05", record["detail"])

    def test_value_at_tells_nodata_from_a_measurement_both_ways(self) -> None:
        workspace = self.write(values=self.gradient())
        record = self.value(workspace, 0, 0, "nodata")
        self.assertEqual((record["status"], record["data"]["actual"]), ("passed", "nodata"))
        record = self.value(workspace, 0, 0, -9999)
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))
        record = self.value(workspace, 3, 3, "nodata")
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))
        self.assertIn("expected nodata", record["detail"])

    def test_value_at_fails_for_a_flipped_or_shifted_raster_with_the_same_header(self) -> None:
        values = self.gradient()
        healthy = self.value(self.write(values=values), 7, 12, 7.12, tolerance=1e-5)
        self.assertEqual(healthy["status"], "passed")
        flipped = self.value(self.write(values=np.flipud(values)), 7, 12, 7.12, tolerance=1e-5)
        self.assertEqual((flipped["status"], flipped["code"]), ("failed", "pixel_value_mismatch"))
        shifted = self.value(self.write(values=np.roll(values, 1, axis=1)), 7, 12, 7.12, tolerance=1e-5)
        self.assertEqual((shifted["status"], shifted["code"]), ("failed", "pixel_value_mismatch"))

    def test_value_at_outside_the_raster_or_on_a_missing_band_fails(self) -> None:
        workspace = self.write(values=self.gradient())
        record = self.value(workspace, 30, 0, 1)
        self.assertEqual((record["status"], record["code"]), ("failed", "point_outside_raster"))
        record = self.value(workspace, 0, -1, 1)
        self.assertEqual((record["status"], record["code"]), ("failed", "point_outside_raster"))
        record = self.value(workspace, 3, 3, 3.03, band=2, tolerance=1e-5)
        self.assertEqual((record["status"], record["code"]), ("failed", "band_missing"))

    def test_value_at_reads_the_pixel_that_holds_the_point_not_the_nearest_centre(self) -> None:
        workspace = self.write(values=self.gradient())
        # 0.1 m inside the upper-left corner of pixel (7, 12), far from its centre.
        args = {"output": "slope", "x": ORIGIN[0] + 120.1, "y": ORIGIN[1] - 70.1, "equals": 7.12, "tolerance": 1e-5}
        self.assertEqual(api.run_check(f"raster.{VALUE_CHECK}", workspace, args)["status"], "passed")
        args.update(x=ORIGIN[0] + 119.9, equals=7.11)
        self.assertEqual(api.run_check(f"raster.{VALUE_CHECK}", workspace, args)["status"], "passed")

    def test_value_at_far_outside_never_wraps_back_into_the_raster(self) -> None:
        # Metres asked of a grid in degrees give a pixel index beyond 32 bits.
        project = raster_project(raster_declaration(crs="EPSG:4326", grid={"origin": [26.7, 58.4], "resolution": [0.0001, 0.0001]}),
                                 format="GeoTIFF (EPSG:4326)")
        project["processing"]["steps"][1]["crs"] = "EPSG:4326"
        workspace = self.write(project, values=self.gradient(), crs="EPSG:4326", origin=(26.7, 58.4), resolution=0.0001)
        for x, y in ((659005.0, 6474115.0), (-1e12, 1e12), (26.7 + 2**32 * 0.0001 + 0.00005, 58.39995), (1e300, 0.0)):
            with self.subTest(point=(x, y)):
                record = api.run_check(f"raster.{VALUE_CHECK}", workspace, {"output": "slope", "x": x, "y": y, "equals": 0})
                self.assertEqual((record["status"], record["code"]), ("failed", "point_outside_raster"), record["detail"])

    def test_value_at_compares_64_bit_integers_exactly(self) -> None:
        big = 2**53 + 1
        project = raster_project(raster_declaration(dtype="int64", nodata=-1, value_range=[0, 2**62], units="count"))
        values = np.full((30, 40), big, dtype="int64")
        workspace = self.write(project, values=values, dtype="int64", nodata=-1, driver="GTiff")
        self.assertEqual(self.value(workspace, 3, 3, big)["status"], "passed")
        record = self.value(workspace, 3, 3, big - 1)
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))

    def test_outside_points_of_the_eval_cases_fail_on_a_raster_that_is_too_large(self) -> None:
        # Cases 034, 035 and 036 require a point just east and one just south of the declared extent
        # to lie outside the raster. A mutation case cannot hold this defect (its target must
        # pass on the healthy project), so the bite of those assertions is shown here.
        import subprocess

        cases = REPO_ROOT / "evals" / "cases"
        project = make_workspace() / "project"
        subprocess.run([sys.executable, str(REPO_ROOT / "evals/fixtures/raster/gen.py"), str(project)], check=True)
        for case_id, output in (("034-raster-categorical-resampling", "landcover_30m"),
                                ("035-raster-nodata-handling", "slope"),
                                ("036-raster-reprojection-grid", "elevation_grid")):
            entries = [e for e in yaml.safe_load((cases / case_id / "expected.yaml").read_text(encoding="utf-8"))["assertions"]
                       if e.get("expect_code") == "point_outside_raster"]
            self.assertEqual(len(entries), 2)
            path = project / yaml.safe_load((project / "project.yaml").read_text(encoding="utf-8"))["outputs"][output]["path"]
            for entry in entries:
                record = api.run_check(entry["assert"], project, entry["args"])
                self.assertEqual((record["status"], record["code"]), ("failed", "point_outside_raster"))
            with rasterio.open(path) as src:
                profile, data = src.profile, src.read(1)
            grown = np.pad(data, ((0, 1), (0, 1)), mode="edge")  # one row and one column too many
            profile.update(width=grown.shape[1], height=grown.shape[0])
            with rasterio.open(path, "w", **profile) as dst:
                dst.write(grown, 1)
            self.assertEqual(api.run_check("raster.grid_matches_declared", project, {"output": output})["status"], "passed")
            for entry in entries:
                record = api.run_check(entry["assert"], project, entry["args"])
                self.assertNotEqual(record["code"], "point_outside_raster", "the point now lies inside the raster")

    def test_value_at_a_valid_nan_pixel_never_matches_a_number(self) -> None:
        values = self.gradient()
        values[5, 5] = np.nan
        workspace = self.write(values=values)
        record = self.value(workspace, 5, 5, 5.05, tolerance=1000)
        self.assertEqual((record["status"], record["code"]), ("failed", "pixel_value_mismatch"))
        self.assertEqual(record["data"]["actual"], "nan")

    def test_value_at_an_integer_raster_is_exact(self) -> None:
        classes = np.tile(np.array([10, 20, 50, 10, 20], dtype="uint8"), (30, 8))
        workspace = self.class_raster(classes)
        self.assertEqual(self.value(workspace, 4, 2, 50)["status"], "passed")
        self.assertEqual(self.value(workspace, 4, 2, 20)["code"], "pixel_value_mismatch")

    # -- value range --------------------------------------------------------

    def test_one_pixel_outside_the_range_fails_with_its_count(self) -> None:
        values = np.full((30, 40), 12.0)
        values[4, 7] = 90.5
        workspace = self.write(values=values)
        record = self.assert_outcome("values_within_declared_range", workspace, "failed", "value_out_of_range")
        self.assertEqual(record["data"]["pixels_outside"], 1)
        self.assertEqual(record["data"]["max"], 90.5)

    def test_nodata_pixels_never_count_as_out_of_range(self) -> None:
        values = np.full((30, 40), 12.0)
        values[:5, :] = -9999.0
        workspace = self.write(values=values)
        record = self.assert_outcome("values_within_declared_range", workspace, "passed")
        self.assertEqual(record["data"]["valid_pixels"], 25 * 40)

    def test_undeclared_nodata_value_in_the_data_is_out_of_range(self) -> None:
        # The file says -1 is nodata, but the pipeline wrote -9999 into the cells.
        values = np.full((30, 40), 12.0)
        values[:5, :] = -9999.0
        workspace = self.write(values=values, nodata=-1.0)
        record = self.assert_outcome("values_within_declared_range", workspace, "failed", "value_out_of_range")
        self.assertEqual(record["data"]["pixels_outside"], 5 * 40)

    def test_valid_nan_pixel_fails_as_non_finite(self) -> None:
        values = np.full((30, 40), 12.0)
        values[2, 2] = np.nan
        workspace = self.write(values=values)
        record = self.assert_outcome("values_within_declared_range", workspace, "failed", "non_finite_values")
        self.assertEqual(record["data"]["non_finite_pixels"], 1)

    def test_raster_with_no_valid_pixel_is_a_warning(self) -> None:
        workspace = self.write(values=np.full((30, 40), -9999.0))
        self.assert_outcome("values_within_declared_range", workspace, "warning", "no_valid_pixels")

    def test_range_check_without_a_declared_range_is_not_testable(self) -> None:
        block = raster_declaration()
        del block["value_range"]
        workspace = self.write(raster_project(block))
        self.assert_outcome("values_within_declared_range", workspace, "not_testable", "value_range_undeclared")

    def test_second_band_out_of_range_fails(self) -> None:
        workspace = self.write()
        with rasterio.open(workspace / RASTER_PATH) as src:
            profile, first = src.profile, src.read(1)
        profile.update(count=2, driver="GTiff")
        second = first.copy()
        second[10, 10] = 200.0
        with rasterio.open(workspace / RASTER_PATH, "w", **profile) as dst:
            dst.write(first, 1)
            dst.write(second, 2)
        self.assert_outcome("values_within_declared_range", workspace, "failed", "value_out_of_range")

    # -- extent -------------------------------------------------------------

    def test_raster_far_from_the_aoi_fails(self) -> None:
        workspace = self.write(origin=(ORIGIN[0] + 50_000, ORIGIN[1]))
        self.assert_outcome("extent_within_aoi", workspace, "failed", "outside_aoi")

    def test_raster_reaching_beyond_the_grown_aoi_fails(self) -> None:
        workspace = self.write(width=400)
        record = self.assert_outcome("extent_within_aoi", workspace, "failed", "extent_exceeds_aoi")
        self.assertGreater(record["data"]["raster_bounds"][2], record["data"]["allowed_bounds"][2])

    def test_aoi_in_another_crs_is_transformed_to_the_raster(self) -> None:
        project = raster_project()
        project["project"]["aoi"] = {"bbox": [26.70, 58.36, 26.74, 58.39], "crs": "EPSG:4326"}
        workspace = self.write(project)
        self.assert_outcome("extent_within_aoi", workspace, "passed")
        project["project"]["aoi"] = {"bbox": [24.70, 59.40, 24.80, 59.45], "crs": "EPSG:4326"}
        workspace = self.write(project)
        self.assert_outcome("extent_within_aoi", workspace, "failed", "outside_aoi")

    def test_extent_without_aoi_or_crs_is_not_testable_and_bad_aoi_fails(self) -> None:
        project = raster_project()
        del project["project"]["aoi"]
        workspace = self.write(project)
        self.assert_outcome("extent_within_aoi", workspace, "not_testable", "aoi_undeclared")

        workspace = self.write(crs=None, driver="GTiff")
        self.assert_outcome("extent_within_aoi", workspace, "not_testable", "crs_missing")

        project = raster_project()
        project["project"]["aoi"]["bbox"] = [5, 5, 1, 1]
        workspace = self.write(project)
        self.assert_outcome("extent_within_aoi", workspace, "failed", "aoi_invalid")

    def test_zero_margin_makes_the_aoi_exact(self) -> None:
        workspace = self.write(origin=(ORIGIN[0] - 200, ORIGIN[1]))
        self.assert_outcome("extent_within_aoi", workspace, "passed")
        record = api.run_check("raster.extent_within_aoi", workspace, {"output": "slope", "margin": 0})
        self.assertEqual((record["status"], record["code"]), ("failed", "extent_exceeds_aoi"))

    # -- COG ----------------------------------------------------------------

    def large(self, **profile: Any) -> Path:
        project = raster_project()
        del project["project"]["aoi"]
        rng = np.random.default_rng(7)
        values = rng.uniform(0, 60, size=(1200, 1500))
        return self.write(project, values=values, width=1500, height=1200, **profile)

    def test_large_cog_passes_with_overviews_reported(self) -> None:
        workspace = self.large()
        record = self.assert_outcome("cog_valid", workspace, "passed")
        self.assertTrue(record["data"]["tiled"])
        self.assertTrue(record["data"]["overviews"])

    def test_large_striped_geotiff_fails_as_not_tiled(self) -> None:
        workspace = self.large(driver="GTiff")
        record = self.assert_outcome("cog_valid", workspace, "failed", "cog_invalid")
        self.assertIn("is not tiled", " ".join(record["data"]["problems"]))

    def test_overviews_added_after_writing_fail_as_directory_after_data(self) -> None:
        from rasterio.enums import Resampling

        workspace = self.large(driver="GTiff", tiled=True, blockxsize=512, blockysize=512)
        with rasterio.open(workspace / RASTER_PATH, "r+") as dst:
            dst.build_overviews([2, 4], Resampling.average)
        record = self.assert_outcome("cog_valid", workspace, "failed", "cog_invalid")
        problems = " ".join(record["data"]["problems"])
        self.assertIn("lies after the start of the image data", problems)
        self.assertIn("lies after the data of the", problems)

    def test_external_overviews_fail(self) -> None:
        workspace = self.large(driver="GTiff", tiled=True, blockxsize=512, blockysize=512)
        target = workspace / RASTER_PATH
        with rasterio.open(target) as src:
            profile = src.profile
            half = src.read(1)[::2, ::2]
        profile.update(width=half.shape[1], height=half.shape[0],
                       transform=from_origin(ORIGIN[0], ORIGIN[1], 20, 20))
        with rasterio.open(Path(str(target) + ".ovr"), "w", **profile) as dst:
            dst.write(half, 1)
        with rasterio.open(target) as src:
            self.assertEqual(src.overviews(1), [2])
        record = self.assert_outcome("cog_valid", workspace, "failed", "cog_invalid")
        self.assertIn("separate .ovr file", " ".join(record["data"]["problems"]))

    def test_large_tiled_geotiff_without_overviews_is_a_warning(self) -> None:
        workspace = self.large(driver="GTiff", tiled=True, blockxsize=512, blockysize=512)
        self.assert_outcome("cog_valid", workspace, "warning", "cog_no_overviews")

    def test_bigtiff_cog_passes_and_cog_check_needs_the_declaration(self) -> None:
        workspace = self.large(BIGTIFF="YES")
        with (workspace / RASTER_PATH).open("rb") as fh:
            self.assertEqual(fh.read(4), b"II\x2b\x00")
        self.assert_outcome("cog_valid", workspace, "passed")

        workspace = self.write(raster_project(raster_declaration(cog=False)))
        self.assert_outcome("cog_valid", workspace, "not_testable", "cog_undeclared")

    def test_another_format_named_tif_fails_every_check(self) -> None:
        workspace = self.write()
        target = workspace / RASTER_PATH
        target.unlink()
        with rasterio.open(target, "w", driver="PNG", width=40, height=30, count=1, dtype="uint8") as dst:
            dst.write(np.ones((30, 40), dtype="uint8"), 1)
        for name in ALL_CHECKS:
            with self.subTest(check=name):
                record = self.assert_outcome(name, workspace, "failed", "not_geotiff")
                self.assertEqual(record["data"]["driver"], "PNG")

    def test_truncated_or_foreign_file_is_not_testable_never_passed(self) -> None:
        workspace = write_raster_project(raster_project(), payload=b"II*\x00garbage")
        for name in ALL_CHECKS:
            with self.subTest(check=name):
                self.assert_outcome(name, workspace, "not_testable", "raster_unreadable")
        workspace = write_raster_project(raster_project(class_declaration()), payload=b"II*\x00garbage")
        self.assert_outcome(CLASS_CHECK, workspace, "not_testable", "raster_unreadable")


if __name__ == "__main__":
    unittest.main()
