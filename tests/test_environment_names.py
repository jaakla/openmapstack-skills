"""Descriptive runtime names in any spelling, the tools entry's shape, escaped text output (issue 262)."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from openmapstack.api import run_check
from openmapstack.cli import main
from openmapstack.environment import (
    declared_package_pins,
    descriptive_name,
    python_requirements,
    runtime_warnings,
)
from openmapstack.project import ProjectError
from openmapstack.validation import validate_project
from tests.test_cli import PIPELINE, valid_manifest

# The usual written names of the descriptive entries, and the lowercase key each one is.
CAPITALISED = {"Python": "python", "GDAL": "gdal", "PROJ": "proj", "QGIS": "qgis", "PostGIS": "postgis",
               "PostgreSQL": "postgresql", "Postgres": "postgres", " qgis ": "qgis"}
RUN = "run-20260101-000000"


def environment_project(**environment) -> dict:
    project = valid_manifest()
    project["runtime"]["environment"] = environment
    return project


class DescriptiveNamesInAnyCaseTests(unittest.TestCase):
    def test_every_usual_spelling_is_the_descriptive_key(self):
        for name, key in CAPITALISED.items():
            with self.subTest(name=name):
                self.assertEqual(descriptive_name(name), key)
        for name in ("duckdb", "pyproj", "gdal-utils", "QGIS-plugin", "packages", "tools"):
            with self.subTest(name=name):
                self.assertIsNone(descriptive_name(name))

    def test_a_capitalised_native_name_is_not_installed_and_gets_the_advisory(self):
        for name, key in CAPITALISED.items():
            if key == "python":
                continue
            with self.subTest(name=name):
                project = environment_project(duckdb="1.2.2", **{name: "3.9.2"})
                self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.2.2"])
                codes = [item["code"] for item in runtime_warnings(project)]
                self.assertEqual(codes, [f"runtime.{key}_unverified"])

    def test_two_spellings_of_python_are_both_named(self):
        codes = {item["code"]: item["message"] for item in runtime_warnings(environment_project(python="3.13", Python="3.11"))}
        self.assertIn("runtime.python_declared_more_than_once", codes)
        self.assertIn("python: 3.13, Python: 3.11", codes["runtime.python_declared_more_than_once"])
        self.assertIn("compared: python", codes["runtime.python_declared_more_than_once"])
        # One spelling alone gives no such advisory.
        self.assertNotIn("runtime.python_declared_more_than_once",
                         {item["code"] for item in runtime_warnings(environment_project(Python="3.13"))})

    def test_a_capitalised_python_is_not_installed_and_is_compared_with_the_interpreter(self):
        project = environment_project(duckdb="1.2.2", Python="0.0")
        self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.2.2"])
        self.assertIn("runtime.python_mismatch", [item["code"] for item in runtime_warnings(project)])

    def test_the_gdal_advisory_says_where_the_bindings_go(self):
        message = runtime_warnings(environment_project(GDAL="3.9.2"))[0]["message"]
        self.assertIn("to have run install the Python bindings, declare their distribution under environment.packages",
                      message)

    def test_every_spelling_is_named_when_more_than_one_is_written(self):
        advisories = runtime_warnings(environment_project(QGIS="3.40", qgis="3.44"))
        self.assertEqual([item["code"] for item in advisories], ["runtime.qgis_unverified"])
        self.assertIn("(qgis: 3.44, QGIS: 3.40)", advisories[0]["message"])
        # The lowercase form alone reads as it always did.
        self.assertIn("Native dependency qgis (3.44)", runtime_warnings(environment_project(qgis="3.44"))[0]["message"])

    def test_a_gdal_pin_beside_the_bundled_gdal_is_not_dropped_without_a_word(self):
        # GDAL 3.9.2 here was likely meant as the Python bindings, next to DuckDB's bundled GDAL.
        project = environment_project(gdal="DuckDB spatial extension", GDAL="3.9.2")
        self.assertEqual(python_requirements(project), [])
        advisories = runtime_warnings(project)
        self.assertEqual([item["code"] for item in advisories], ["runtime.gdal_unverified"])
        self.assertIn("(GDAL: 3.9.2)", advisories[0]["message"])
        self.assertIn("declare their distribution under environment.packages", advisories[0]["message"])

    def test_the_bundled_gdal_in_any_case_gets_no_advisory(self):
        for name in ("gdal", "GDAL", " Gdal "):
            with self.subTest(name=name):
                project = environment_project(**{name: "DuckDB spatial extension"})
                self.assertEqual((python_requirements(project), runtime_warnings(project)), ([], []))

    def test_a_distribution_under_packages_is_installed_whatever_its_name(self):
        packages = ["GDAL==3.9.2", "QGIS==1.0", "Python==1.0", "PostGIS==1.0", "proj==1.0"]
        self.assertEqual(python_requirements(environment_project(packages=packages)),
                         sorted(["PyYAML<7,>=6", *packages]))

    def test_no_capitalised_name_is_compared_by_the_run_record_check(self):
        with tempfile.TemporaryDirectory(prefix="openmapstack-names-") as scratch:
            root = Path(scratch)
            for name in CAPITALISED:
                with self.subTest(name=name):
                    self.assertEqual(sorted(declared_package_pins(environment_project(duckdb="1.5.5", **{name: "3.9.2"}))),
                                     ["duckdb"])
                    manifest = {"runs": {"latest": {"id": RUN}},
                                "runtime": {"implementation": {"pipeline": "pipeline.py"},
                                            "environment": {"duckdb": "1.5.5", name: "3.9.2"}}}
                    (root / "project.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
                    (root / "runs").mkdir(exist_ok=True)
                    (root / "runs" / f"{RUN}.json").write_text(json.dumps(
                        {"run_id": RUN, "environment": {"duckdb": "1.5.5", name.strip(): "1.0.0"}}), encoding="utf-8")
                    result = run_check("validation.run_environment_matches_declared", root)
                    self.assertEqual((result["status"], result["data"]["agree"], result["data"]["not_recorded"]),
                                     ("passed", ["duckdb 1.5.5"], []), result)
                    # Nor is it a tool in the wrong place: it is descriptive.
                    self.assertEqual(run_check("project.no_tool_declared_as_package", root)["status"], "passed")


class ToolsEntryShapeTests(unittest.TestCase):
    def test_a_tools_entry_that_is_no_mapping_says_a_mapping_is_expected(self):
        for environment, message in (
            ({"tools": ["node", "npm"]}, "runtime.environment.tools holds a mapping of tool name to version, such as tools: {node: '24'}, not a list"),
            ({"tools": None}, "runtime.environment.tools is empty: give a mapping of tool name to version"),
            ({"Tools": {"node": "24"}}, "runtime.environment key 'Tools': write it as `tools`, which holds a mapping"),
            ({"tools ": {"node": "24"}}, "runtime.environment key 'tools ': write it as `tools`"),
            ({"\ntools": ["node"]}, "runtime.environment key '\\ntools': write it as `tools`"),
        ):
            with self.subTest(environment=environment), self.assertRaises(ProjectError) as raised:
                python_requirements(environment_project(**environment))
            self.assertIn(message, str(raised.exception))
        # A scalar is a flat package pin, as before, in any spelling of the key, and the mapping
        # itself is never a requirement.
        self.assertEqual(python_requirements(environment_project(tools="1.0")), ["PyYAML<7,>=6", "tools==1.0"])
        self.assertEqual(python_requirements(environment_project(Tools="1.0")), ["PyYAML<7,>=6", "Tools==1.0"])
        self.assertEqual(python_requirements(environment_project(tools={"node": "24"})), [])


class ShownTests(unittest.TestCase):
    def test_one_rule_escapes_what_moves_or_reorders_a_terminal_line_and_keeps_the_rest(self):
        from openmapstack.cli import _shown

        for raw, shown in (("a\nb", "a\\nb"), ("a\rb", "a\\rb"), ("a\tb", "a\\tb"), ("\x1b[31m", "\\x1b[31m"),
                           ("\x07\x7f\x85\x9b", "\\x07\\x7f\\x85\\x9b"), ("a\u2028b", "a\\u2028b"),
                           ("\u202eabc", "\\u202eabc"), ("\u2067x\u2069", "\\u2067x\\u2069")):
            with self.subTest(raw=raw):
                self.assertEqual(_shown(raw), shown)
        for kept in ("Tartu ülikool", "東京", "🎉", "👨\u200d👩\u200d👧", "no\u00a0break", "a b"):
            with self.subTest(kept=kept):
                self.assertEqual(_shown(kept), kept)


class RunOutputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "project.yaml"
        self.project = valid_manifest()
        (self.root / "pipeline.py").write_text(PIPELINE)
        (self.root / "README.md").write_text("# Test project\n")

    def run_cli(self, *args) -> tuple[int, str, str]:
        self.path.write_text(yaml.safe_dump(self.project))
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["run", str(self.path), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_an_error_on_a_key_is_printed_escaped(self):
        # A project still in progress passes preflight with a placeholder; run then refuses the
        # placeholder, and its error names the key.
        self.project["project"]["status"] = "in_progress"
        self.project["runtime"]["environment"] = {"python": "3.12", "duck\ndb": "TODO"}
        code, _, stderr = self.run_cli("--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("runtime.environment.duck\\ndb needs a Python package version", stderr)
        self.assertEqual(len(stderr.strip().splitlines()), 1, stderr)

    def test_manifest_values_are_printed_escaped(self):
        self.project["runtime"]["environment"] = {"python": "3.12", "gdal": "3.9\nPreflight: passed",
                                                  "tools": {"node": "24\x1b[2K\rRunning (canonical): ok",
                                                            "np\nm": "10"}}
        code, stdout, stderr = self.run_cli("--dry-run")
        self.assertEqual(code, 0, stderr)
        self.assertIn("node 24\\x1b[2K\\rRunning (canonical): ok", stdout)
        self.assertIn("np\\nm 10", stdout)  # the tool's name is escaped too
        self.assertNotIn("\x1b", stdout + stderr)
        self.assertEqual([line for line in stdout.splitlines() if line.startswith("Preflight")], ["Preflight: passed"])
        # The advisory on stderr quotes the value; it must not start a line of its own.
        self.assertEqual([line for line in stderr.splitlines() if line.startswith("Preflight")], [])
        self.assertIn("(3.9\\nPreflight: passed)", stderr)
        # A real run prints the same tools line, escaped.
        code, stdout, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)
        self.assertIn("node 24\\x1b[2K\\rRunning (canonical): ok", stdout)
        self.assertNotIn("\x1b", stdout)
        # JSON carries the values as declared; json escapes them by itself.
        code, stdout, _ = self.run_cli("--dry-run", "--json")
        self.assertEqual(json.loads(stdout)["tools"], {"node": "24\x1b[2K\rRunning (canonical): ok", "np\nm": "10"})


@patch("openmapstack.environment.shutil.which", return_value="/tools/uv")
@patch("openmapstack.cli.subprocess.run")
class ToolsInEveryRunResultTests(unittest.TestCase):
    """Every JSON run result names the declared tools, also when the run fails or is sampled."""

    TOOLS = {"node": "24"}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "project.yaml"
        self.project = valid_manifest()
        self.project["runtime"]["environment"] = {"python": "3.12", "tools": dict(self.TOOLS)}
        (self.root / "pipeline.py").write_text(PIPELINE)
        (self.root / "README.md").write_text("# Test project\n")

    def run_json(self, *args) -> tuple[int, dict]:
        self.path.write_text(yaml.safe_dump(self.project))
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = main(["run", str(self.path), "--json", *args])
        return code, json.loads(stdout.getvalue())

    def test_a_failed_environment_setup(self, run, _which):
        self.project["runtime"]["environment"]["duckdb"] = "1.2.2"
        run.side_effect = [subprocess.CompletedProcess([], 0, "", "created"),
                           subprocess.CompletedProcess([], 1, "", "no matching distribution")]
        code, payload = self.run_json()
        self.assertEqual((code, payload["phase"], payload["tools"]), (1, "environment", self.TOOLS))

    def test_a_pipeline_that_cannot_start(self, run, _which):
        run.side_effect = OSError("no interpreter")
        code, payload = self.run_json()
        self.assertEqual((code, payload["phase"], payload["tools"]), (2, "execute", self.TOOLS))

    def test_a_failed_pipeline(self, run, _which):
        run.return_value = subprocess.CompletedProcess([], 7, "out", "err")
        code, payload = self.run_json()
        self.assertEqual((code, payload["phase"], payload["tools"]), (1, "execute", self.TOOLS))

    def test_a_sampled_run(self, run, _which):
        self.project["runtime"]["implementation"]["parameters"] = [{
            "id": "rows", "type": "integer", "canonical": 0,
            "role": "sample_rows", "sample": 5, "binding": {"environment": "OMS_SAMPLE_ROWS"},
        }]
        run.return_value = subprocess.CompletedProcess([], 0, "", "")
        code, payload = self.run_json("--sample")
        self.assertEqual((payload["mode"], payload["tools"]), ("sampled", self.TOOLS), payload)


class ValidateSharesTheToolsTestTests(unittest.TestCase):
    def test_a_misspelt_tools_key_is_judged_as_a_flat_value(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "pipeline.py").write_text(PIPELINE)
            (root / "README.md").write_text("# Test project\n")
            for environment, message in (({"python": "3.12", "tools": {"node": "24", "npm": "10"}}, "3 runtime versions are recorded"),
                                         ({"python": "3.12", "Tools": {"node": "24", "npm": "10"}}, "2 runtime versions are recorded")):
                with self.subTest(environment=environment):
                    (root / "project.yaml").write_text(yaml.safe_dump(environment_project(**environment)))
                    result = validate_project(root / "project.yaml", artifacts=False)
                    check = next(item for item in result.checks if item.id == "runtime.environment")
                    self.assertEqual(check.message, message)


if __name__ == "__main__":
    unittest.main()
