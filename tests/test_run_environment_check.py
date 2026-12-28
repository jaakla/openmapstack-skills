"""The run of record against the environment the manifest declares (issue 257).

`validation.run_environment_matches_declared` compares the package versions that
`runtime.environment` pins with the `environment` the run record of `runs.latest` stores. The New
York example declared DuckDB 1.5.5 for two months while its outputs and its record came from
2.0.0; nothing compared the two.
"""

from __future__ import annotations

import importlib.metadata
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from openmapstack.api import describe_check, list_checks, run_check
from openmapstack.environment import declared_package_pins, pin_allows, python_requirements
from openmapstack.verify import verify_project

REPOSITORY = Path(__file__).resolve().parents[1]
CHECK = "validation.run_environment_matches_declared"
RUN = "run-20260101-000000"


class RunEnvironmentCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="openmapstack-environment-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def project(self, declared: dict | None, recorded: dict | None, *, latest: str = RUN) -> dict:
        """A project with this declaration and this recorded environment; the result of the check."""
        manifest: dict = {"runs": {"latest": {"id": latest}}, "runtime": {"implementation": {"pipeline": "pipeline.py"}}}
        if declared is not None:
            manifest["runtime"]["environment"] = declared
        (self.root / "project.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        (self.root / "runs").mkdir(exist_ok=True)
        record: dict = {"run_id": RUN}
        if recorded is not None:
            record["environment"] = recorded
        (self.root / "runs" / f"{RUN}.json").write_text(json.dumps(record), encoding="utf-8")
        return run_check(CHECK, self.root)

    # -- agreement

    def test_matching_pins_pass(self) -> None:
        result = self.project({"python": "3.12", "duckdb": "1.5.5", "h3": "4.5.0", "gdal": "DuckDB spatial extension"},
                              {"python": "3.12.14", "duckdb": "1.5.5", "h3": "4.5.0", "analysis_crs": "EPSG:32618"})
        self.assertEqual(result["status"], "passed", result)
        self.assertIsNone(result["code"])
        self.assertEqual(result["data"]["agree"], ["duckdb 1.5.5", "h3 4.5.0"])

    def test_a_wildcard_a_constraint_and_a_requirement_are_read_as_run_installs_them(self) -> None:
        declared = {"duckdb": "1.5.x", "h3": ">=4.5,<5", "packages": ["Shapely>=2.0,<3", "pyproj==3.7.*"]}
        result = self.project(declared, {"duckdb": "1.5.3", "h3": "4.6.1", "shapely": "2.1.0", "PyProj": "3.7.2"})
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(len(result["data"]["agree"]), 4)
        # The same reading as the installer's, so that what `run` installs is what the check accepts.
        self.assertEqual([item for item in python_requirements({"runtime": {"environment": declared}}) if "PyYAML" not in item],
                         ["Shapely<3,>=2.0", "duckdb==1.5.*", "h3<5,>=4.5", "pyproj==3.7.*"])

    def test_keys_that_the_manifest_does_not_pin_are_ignored(self) -> None:
        result = self.project({"duckdb": "2.0.0"}, {"duckdb": "2.0.0", "numpy": "2.5.5", "rasterio": "1.5.2", "gdal": "3.12.2"})
        self.assertEqual(result["status"], "passed", result)

    # -- difference: a warning that names package, declared and recorded version

    def test_another_version_of_a_pinned_package_is_a_warning(self) -> None:
        # The New York example on main from October to December 2026.
        result = self.project({"python": "3.12", "duckdb": "1.5.5", "h3": "4.5.0"},
                              {"python": "3.12.14", "duckdb": "2.0.0", "h3": "4.5.0"})
        self.assertEqual(result["status"], "warning", result)
        self.assertEqual(result["code"], "environment_differs")
        self.assertEqual(result["data"]["differences"], [{"package": "duckdb", "declared": "1.5.5", "recorded": "2.0.0"}])
        self.assertIn("duckdb: declared 1.5.5, recorded 2.0.0", result["detail"])
        self.assertEqual(result["data"]["agree"], ["h3 4.5.0"])

    def test_a_version_outside_a_wildcard_or_a_constraint_is_a_warning(self) -> None:
        for declared, recorded in (("1.5.x", "2.0.0"), (">=1.5,<2", "2.0.1"), ("2.0.0", "2.0.0.post1")):
            with self.subTest(declared=declared, recorded=recorded):
                result = self.project({"duckdb": declared}, {"duckdb": recorded})
                self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)

    def test_a_difference_is_reported_before_a_package_that_is_not_recorded(self) -> None:
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0"}, {"duckdb": "2.0.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        self.assertEqual(result["data"]["not_recorded"], ["h3"])
        self.assertIn("duckdb: declared 1.5.5, recorded 2.0.0", result["detail"])
        self.assertIn("not compared, because the record stores no version for: h3", result["detail"])

    # -- partly recorded: what is recorded is compared, and what is not is named

    def test_a_partly_recorded_environment_that_agrees_passes_and_names_what_was_not_compared(self) -> None:
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0", "numpy": "2.5.5"},
                              {"python": "3.12.14", "duckdb": "1.5.5", "numpy": "unknown"})
        self.assertEqual((result["status"], result["code"]), ("passed", None), result)
        self.assertEqual(result["data"]["agree"], ["duckdb 1.5.5"])
        self.assertEqual(result["data"]["not_recorded"], ["h3", "numpy"])
        self.assertEqual(result["detail"], f"run {RUN} records versions inside their pins: duckdb 1.5.5; "
                                           "not compared, because the record stores no version for: h3, numpy")

    def test_a_fully_recorded_environment_names_nothing_as_not_compared(self) -> None:
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0"}, {"duckdb": "1.5.5", "h3": "4.5.0"})
        self.assertEqual((result["status"], result["data"]["not_recorded"]), ("passed", []), result)
        self.assertNotIn("not compared", result["detail"])

    def test_a_partly_recorded_environment_that_differs_is_a_warning(self) -> None:
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0", "numpy": "2.5.5"}, {"duckdb": "1.5.5", "h3": "4.4.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        self.assertEqual(result["data"]["differences"], [{"package": "h3", "declared": "4.5.0", "recorded": "4.4.0"}])
        self.assertEqual((result["data"]["agree"], result["data"]["not_recorded"]), (["duckdb 1.5.5"], ["numpy"]))

    # -- nothing to compare: not testable, never passed

    def test_no_declaration_is_not_testable(self) -> None:
        for declared in (None, {}, {"python": "3.12"}, {"python": "3.12", "gdal": "3.9.x", "proj": "pyproj 3.7.2"},
                         {"duckdb": "TODO"}, {"duckdb": "DuckDB spatial extension"}, {"packages": ["requests"]},
                         {"packages": ["tool @ https://example.org/tool.whl"]}):
            with self.subTest(declared=declared):
                result = self.project(declared, {"python": "3.12.14", "duckdb": "2.0.0"})
                self.assertEqual((result["status"], result["code"]), ("not_testable", "environment_not_declared"), result)

    def test_a_missing_record_is_not_testable(self) -> None:
        result = self.project({"duckdb": "1.5.5"}, {"duckdb": "1.5.5"}, latest="run-20260202-000000")
        self.assertEqual((result["status"], result["code"]), ("not_testable", "run_record_missing"), result)
        result = self.project({"duckdb": "1.5.5"}, {"duckdb": "1.5.5"}, latest="")
        self.assertEqual((result["status"], result["code"]), ("not_testable", "run_record_missing"), result)

    def test_a_record_without_an_environment_is_not_testable(self) -> None:
        for recorded in (None, {}, "duckdb 1.5.5"):
            with self.subTest(recorded=recorded):
                result = self.project({"duckdb": "1.5.5"}, recorded)
                self.assertEqual((result["status"], result["code"]), ("not_testable", "record_environment_missing"), result)

    def test_a_record_that_stores_none_of_the_pinned_packages_is_not_testable(self) -> None:
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0"}, {"python": "3.12.14", "numpy": "2.5.5"})
        self.assertEqual((result["status"], result["code"]), ("not_testable", "pinned_package_not_recorded"), result)
        self.assertEqual((result["data"]["agree"], result["data"]["not_recorded"]), ([], ["duckdb", "h3"]))

    def test_a_recorded_value_that_is_no_version_is_not_a_difference(self) -> None:
        for value in ("unknown", "EPSG:32618", "", None):
            with self.subTest(recorded=value):
                result = self.project({"duckdb": "1.5.5"}, {"duckdb": value, "python": "3.12.14"})
                self.assertEqual((result["status"], result["code"]), ("not_testable", "pinned_package_not_recorded"), result)
                beside = self.project({"duckdb": "1.5.5", "h3": "4.5.0"}, {"duckdb": value, "h3": "4.5.0"})
                self.assertEqual((beside["status"], beside["data"]["not_recorded"]), ("passed", ["duckdb"]), beside)

    def test_a_requirement_with_a_marker_need_not_be_recorded(self) -> None:
        declared = {"duckdb": "1.5.5", "packages": ['pywin32>=300; sys_platform == "win32"']}
        result = self.project(declared, {"duckdb": "1.5.5"})
        self.assertEqual((result["status"], result["data"]["not_recorded"]), ("passed", ["pywin32"]), result)
        result = self.project(declared, {"duckdb": "1.5.5", "pywin32": "200"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)

    def test_pins_for_different_environments_are_not_one_pin(self) -> None:
        # One requirement applies where the pipeline ran; which one is not known, so either is agreement.
        by_python = {"packages": ['numpy<2; python_version < "3.9"', 'numpy>=2; python_version >= "3.9"']}
        self.assertEqual(self.project(by_python, {"numpy": "2.5.5"})["status"], "passed")
        self.assertEqual(self.project(by_python, {"numpy": "1.26.4"})["status"], "passed")
        by_platform = {"packages": ['duckdb==1.5.5; sys_platform == "win32"', 'duckdb==2.0.0; sys_platform != "win32"']}
        self.assertEqual(self.project(by_platform, {"duckdb": "2.0.0"})["status"], "passed")
        result = self.project(by_platform, {"duckdb": "2.0.1"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        self.assertEqual(result["data"]["differences"][0]["declared"],
                         '==1.5.5 (sys_platform == "win32"), ==2.0.0 (sys_platform != "win32")')
        # A pin without a marker decides alone; one with a marker beside it does not narrow it.
        mixed = {"duckdb": "2.0.0", "packages": ['duckdb<2; python_version < "3.8"']}
        self.assertEqual(self.project(mixed, {"duckdb": "2.0.0"})["status"], "passed")
        result = self.project(mixed, {"duckdb": "1.5.5"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        # ... and when it is not recorded, it is named as not compared.
        result = self.project({"h3": "4.5.0", **mixed}, {"python": "3.12.14", "h3": "4.5.0"})
        self.assertEqual((result["status"], result["code"]), ("passed", None), result)
        self.assertEqual((result["data"]["agree"], result["data"]["not_recorded"]), (["h3 4.5.0"], ["duckdb"]))

    def test_a_package_without_a_version_in_some_environment_is_not_pinned(self) -> None:
        # Where the requirement without a version applies, any version is the declared one.
        for packages in (
            ['pyarrow==17.0.0; python_version < "3.13"', 'pyarrow; python_version >= "3.13"'],
            ['pyarrow', 'pyarrow==17.0.0; sys_platform != "win32"'],
            ['pyarrow @ https://example.org/pyarrow-19.0.0.whl ; sys_platform == "win32"', 'pyarrow==17.0.0; sys_platform != "win32"'],
        ):
            result = self.project({"packages": packages}, {"python": "3.13.1", "pyarrow": "19.0.0"})
            self.assertEqual((result["status"], result["code"]), ("not_testable", "environment_not_declared"), (packages, result))
            beside = self.project({"duckdb": "1.5.5", "packages": packages}, {"duckdb": "1.5.5", "pyarrow": "19.0.0"})
            self.assertEqual((beside["status"], beside["data"]["agree"]), ("passed", ["duckdb 1.5.5"]), (packages, beside))
        # A pin without a marker still decides, and one pin under a marker alone is still compared.
        result = self.project({"pyarrow": "17.0.0", "packages": ["pyarrow"]}, {"pyarrow": "19.0.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        result = self.project({"packages": ['pyarrow==17.0.0; python_version < "3.13"']}, {"pyarrow": "19.0.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)

    def test_two_pins_without_a_marker_for_one_package_both_hold(self) -> None:
        declared = {"duckdb": ">=1.5", "packages": ["duckdb<2"]}
        self.assertEqual(self.project(declared, {"duckdb": "1.5.5"})["status"], "passed")
        result = self.project(declared, {"duckdb": "2.0.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        self.assertEqual(result["data"]["differences"][0]["declared"], ">=1.5, <2")

    def test_a_record_that_stores_no_pinned_package_compares_nothing_and_does_not_pass(self) -> None:
        # Every pin has a marker and none is recorded: nothing was compared, so it is not agreement.
        declared = {"packages": ['duckdb==1.5.5; python_version >= "3.8"']}
        result = self.project(declared, {"python": "3.12.14"})
        self.assertEqual((result["status"], result["code"]), ("not_testable", "pinned_package_not_recorded"), result)
        self.assertEqual(result["data"]["not_recorded"], ["duckdb"])

    def test_a_pre_release_is_compared_as_recorded(self) -> None:
        self.assertEqual(self.project({"duckdb": "2.0.0rc1"}, {"duckdb": "2.0.0rc1"})["status"], "passed")
        result = self.project({"duckdb": "2.0.0"}, {"duckdb": "2.0.0rc1"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        # A pre-release inside a range, and one under a marker, are the versions that ran.
        self.assertEqual(self.project({"duckdb": ">=2"}, {"duckdb": "2.1.0rc1"})["status"], "passed")
        under_marker = {"packages": ['duckdb==2.0.0rc1; sys_platform != "win32"']}
        self.assertEqual(self.project(under_marker, {"duckdb": "2.0.0rc1"})["status"], "passed")

    def test_a_version_written_with_a_leading_v_is_read(self) -> None:
        self.assertEqual(self.project({"duckdb": "1.5.x"}, {"duckdb": "v1.5.5"})["data"]["agree"], ["duckdb 1.5.5"])
        result = self.project({"duckdb": "1.5.x"}, {"duckdb": "v2.0.0"})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)

    # -- a record that stores the versions in a mapping of their own

    def test_versions_under_environment_packages_are_read(self) -> None:
        declared = {"python": "3.12", "packages": ["geopandas==1.2.0", "shapely>=2"]}
        nested = {"python": "3.12.14", "platform": "Linux", "packages": {"GeoPandas": "1.2.0", "shapely": "2.1.0", "numpy": "2.5.5"}}
        result = self.project(declared, nested)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["data"]["agree"], ["geopandas 1.2.0", "shapely 2.1.0"])
        nested["packages"]["GeoPandas"] = "1.1.0"
        result = self.project(declared, nested)
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
        self.assertEqual(result["data"]["differences"], [{"package": "geopandas", "declared": "==1.2.0", "recorded": "1.1.0"}])
        self.assertEqual(result["data"]["agree"], ["shapely 2.1.0"])

    def test_a_key_of_environment_is_read_before_the_packages_mapping(self) -> None:
        # Both shapes in one record: each package is read where it is, and the key of environment first.
        result = self.project({"duckdb": "1.5.5", "h3": "4.5.0"}, {"duckdb": "1.5.5", "packages": {"h3": "4.5.0", "duckdb": "2.0.0"}})
        self.assertEqual((result["status"], result["data"]["agree"]), ("passed", ["duckdb 1.5.5", "h3 4.5.0"]), result)
        result = self.project({"duckdb": "1.5.5"}, {"duckdb": "2.0.0", "packages": {"duckdb": "1.5.5"}})
        self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)

    def test_a_packages_value_in_the_record_that_is_no_mapping_is_not_read(self) -> None:
        for packages in (["duckdb==1.5.5"], "duckdb==1.5.5", 5, None):
            result = self.project({"duckdb": "1.5.5"}, {"python": "3.12.14", "packages": packages})
            self.assertEqual((result["status"], result["code"]), ("not_testable", "pinned_package_not_recorded"), (packages, result))
        # A record whose environment holds the mapping alone is an environment, and its entries can be no version.
        result = self.project({"duckdb": "1.5.5"}, {"packages": {"duckdb": "1.5.5"}})
        self.assertEqual(result["status"], "passed", result)
        result = self.project({"duckdb": "1.5.5"}, {"packages": {"duckdb": {"version": "1.5.5"}}})
        self.assertEqual((result["status"], result["code"]), ("not_testable", "pinned_package_not_recorded"), result)

    def test_a_packages_value_that_is_no_list_is_ignored(self) -> None:
        for packages in ("h3==4.5.0", 5, {"h3==4.5.0": 1}):
            result = self.project({"duckdb": "1.5.5", "packages": packages}, {"duckdb": "1.5.5"})
            self.assertEqual((result["status"], result["data"]["agree"]), ("passed", ["duckdb 1.5.5"]), (packages, result))
            # No pin was read from it, so nothing is named as not compared.
            self.assertEqual(result["data"]["not_recorded"], [], (packages, result))

    def test_a_missing_manifest_fails(self) -> None:
        result = run_check(CHECK, self.root)
        self.assertEqual((result["status"], result["code"]), ("failed", "manifest_missing"), result)

    # -- the record of reference is the one runs.latest names

    def test_another_record_with_another_version_does_not_count(self) -> None:
        self.project({"duckdb": "1.5.5"}, {"duckdb": "1.5.5"})
        for other in ("run-20250101-000000", "run-20260909-000000"):  # one older and one newer than runs.latest
            (self.root / "runs" / f"{other}.json").write_text(
                json.dumps({"run_id": other, "environment": {"duckdb": "2.0.0"}}), encoding="utf-8")
        self.assertEqual(run_check(CHECK, self.root)["status"], "passed")

    # -- the declaration, as the check and the verify plan read it

    def test_pins_are_the_python_packages_only(self) -> None:
        pins = declared_package_pins({"runtime": {"environment": {
            "python": "3.12", "gdal": "3.9.x", "qgis": "3.44", "DuckDB": "1.5.5", "h3": "TODO",
            "packages": ["duckdb<2", "requests"]}}})
        self.assertEqual(list(pins), ["duckdb"])
        self.assertEqual(pins["duckdb"]["declared"], "1.5.5, <2")
        self.assertTrue(pin_allows(pins["duckdb"], "1.5.5"))
        self.assertFalse(pin_allows(pins["duckdb"], "1.5.6"))
        self.assertEqual(pins["duckdb"]["conditional"], [])
        self.assertEqual(declared_package_pins({"runtime": {"environment": "duckdb 1.5.5"}}), {})
        self.assertEqual(declared_package_pins({}), {})

    def test_pins_are_what_run_installs(self) -> None:
        # Issue 260: a tools mapping and a flat entry that names a tool of another ecosystem are
        # never installed, so they are no pins; the same name under packages is installed, and is one.
        for environment in (
            {"python": "3.12", "duckdb": "1.5.5", "node": "24", "node.js": "24", " NPM ": "10",
             "tools": {"node": "24", "observable_framework": "1.13.4"}},
            {"duckdb": "1.5.5", "packages": ["node==1.0"]},
            {"duckdb": "1.5.5", "tools": "1.0"},
        ):
            with self.subTest(environment=environment):
                project = {"runtime": {"environment": environment}}
                requirements = [Requirement(item) for item in python_requirements(project)]
                installed = {canonicalize_name(item.name) for item in requirements if item.specifier and not item.url} - {"pyyaml"}
                self.assertEqual(set(declared_package_pins(project)), installed)
        self.assertEqual(sorted(declared_package_pins({"runtime": {"environment": {"duckdb": "1.5.5", "packages": ["node==1.0"]}}})),
                         ["duckdb", "node"])

    def test_a_flat_tool_of_another_ecosystem_is_neither_compared_nor_named(self) -> None:
        declared = {"duckdb": "1.5.5", "node": "24", "tools": {"java": "21"}}
        result = self.project(declared, {"duckdb": "1.5.5", "node": "v22.0.0", "java": "17"})
        self.assertEqual((result["status"], result["data"]["agree"], result["data"]["not_recorded"]),
                         ("passed", ["duckdb 1.5.5"], []), result)
        self.assertNotIn("node", result["detail"])
        result = self.project({"python": "3.12", "node": "24", "tools": {"java": "21"}}, {"node": "v22.0.0"})
        self.assertEqual((result["status"], result["code"]), ("not_testable", "environment_not_declared"), result)


class CatalogueAndPlanTests(unittest.TestCase):
    def test_the_check_is_listed_with_a_summary_and_a_hint(self) -> None:
        self.assertIn(CHECK, {check.name for check in list_checks()})
        descriptor = describe_check(CHECK)
        self.assertEqual(descriptor.dimension, "validation_integrity")
        self.assertTrue(descriptor.oracle_free)
        self.assertEqual(descriptor.summary, "The package versions stored in the run of record are inside the manifest's pins.")
        self.assertIn("only recorded packages are compared", descriptor.fix_hint)
        self.assertIn("openmapstack run installs them", descriptor.fix_hint)
        self.assertIn("an explicit command owns its environment", descriptor.fix_hint)
        self.assertIn("declared name", descriptor.fix_hint)

    def planned(self, example: str) -> dict:
        return {run.name: run.result for run in verify_project(REPOSITORY / "examples" / example / "project.yaml", fast=True).checks}

    def test_verify_plans_it_only_where_a_package_is_pinned(self) -> None:
        # New York pins duckdb and h3; the terrain example declares only python.
        self.assertIn(CHECK, self.planned("nyc-private-mobility"))
        self.assertNotIn(CHECK, self.planned("terrain-slope"))
        # The Observable example records only tools that are not Python packages.
        self.assertNotIn(CHECK, self.planned("observable-cities"))

    def test_a_flat_tool_alone_does_not_plan_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openmapstack-environment-") as scratch:
            root = Path(scratch) / "project"
            shutil.copytree(REPOSITORY / "examples" / "terrain-slope", root,
                            ignore=shutil.ignore_patterns(".env", ".env.*", "__pycache__", ".openmapstack"))
            manifest = yaml.safe_load((root / "project.yaml").read_text(encoding="utf-8"))
            manifest["runtime"]["environment"] = {"python": "3.12", "node": "24"}
            (root / "project.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
            checks = {run.name for run in verify_project(root / "project.yaml", fast=True).checks}
        self.assertNotIn(CHECK, checks)
        # ... while the check that says where the entry belongs is planned.
        self.assertIn("project.no_tool_declared_as_package", checks)

    def test_the_committed_examples_agree_with_their_declarations(self) -> None:
        for example, agree in (("nyc-private-mobility", ["duckdb", "h3"]), ("tartu-development", ["duckdb", "osmium", "pyvalhalla"])):
            with self.subTest(example=example):
                result = run_check(CHECK, REPOSITORY / "examples" / example)
                self.assertEqual(result["status"], "passed", result)
                self.assertEqual([item.split()[0] for item in result["data"]["agree"]], agree)
        # An example that pins no package has nothing to compare; that is not a pass.
        for example in ("terrain-slope", "delivery-profiles"):
            result = run_check(CHECK, REPOSITORY / "examples" / example)
            self.assertEqual((result["status"], result["code"]), ("not_testable", "environment_not_declared"), (example, result))
        # This example is committed unbuilt, without a run record.
        result = run_check(CHECK, REPOSITORY / "examples" / "established-stack")
        self.assertEqual((result["status"], result["code"]), ("not_testable", "run_record_missing"), result)

    def test_the_established_stack_example_records_the_duckdb_that_ran(self) -> None:
        # Built by the generator of eval case 024. Its manifest pins DuckDB; the record used to store
        # python only, so the check could not see with which version the outputs were made.
        try:
            # What the example's pipeline needs, as in the fixture job.
            installed = importlib.metadata.version("duckdb")
            importlib.metadata.version("jinja2")
        except importlib.metadata.PackageNotFoundError as missing:
            self.skipTest(f"the example cannot be built here: {missing}")
        with tempfile.TemporaryDirectory(prefix="openmapstack-environment-") as scratch:
            project = Path(scratch) / "project"
            built = subprocess.run([sys.executable, str(REPOSITORY / "evals/fixtures/established-stack/gen.py"), str(project)],
                                   capture_output=True, text=True, timeout=300)
            self.assertEqual(built.returncode, 0, built.stderr[-2000:])
            declared = str(yaml.safe_load((project / "project.yaml").read_text(encoding="utf-8"))["runtime"]["environment"]["duckdb"])
            result = run_check(CHECK, project)
        if installed == declared:
            self.assertEqual(result["status"], "passed", result)
            self.assertEqual(result["data"]["agree"], [f"duckdb {installed}"])
        else:
            self.assertEqual((result["status"], result["code"]), ("warning", "environment_differs"), result)
            self.assertEqual(result["data"]["differences"], [{"package": "duckdb", "declared": declared, "recorded": installed}])

    def test_the_new_york_disagreement_of_issue_257_is_a_warning_in_verify(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openmapstack-environment-") as scratch:
            copy = Path(scratch) / "nyc"
            shutil.copytree(REPOSITORY / "examples" / "nyc-private-mobility", copy,
                            ignore=shutil.ignore_patterns(".env", ".env.*", "__pycache__", ".openmapstack"))
            manifest = yaml.safe_load((copy / "project.yaml").read_text(encoding="utf-8"))
            record_path = copy / "runs" / f"{manifest['runs']['latest']['id']}.json"
            record = json.loads(record_path.read_text(encoding="utf-8"))
            declared = str(manifest["runtime"]["environment"]["duckdb"])
            self.assertEqual(record["environment"]["duckdb"], declared)
            record["environment"]["duckdb"] = "0.0.1"  # no release, so never the declared one
            record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
            checks = {run.name: run.result for run in verify_project(copy / "project.yaml", fast=True).checks}
        self.assertEqual(checks[CHECK].status, "warning")
        self.assertEqual(checks[CHECK].data["code"], "environment_differs")
        self.assertIn(f"duckdb: declared {declared}, recorded 0.0.1", checks[CHECK].detail)
        # The record's environment is in no inventory, so the older check still passes: this is the gap.
        self.assertEqual(checks["validation.run_record_matches"].status, "passed")


if __name__ == "__main__":
    unittest.main()
