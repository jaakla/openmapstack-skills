"""Tools that are not Python packages: recorded under runtime.environment.tools, never installed (issue 260)."""
from __future__ import annotations

import importlib.util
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

from openmapstack.api import describe_check, list_checks, run_check
from openmapstack.cli import main
from openmapstack.environment import (
    OTHER_ECOSYSTEM_TOOLS,
    declared_tools,
    plan_python_environment,
    python_requirements,
    runtime_warnings,
)
from openmapstack.project import ProjectError
from openmapstack.schema import project_schema_errors
from openmapstack.validation import validate_project
from openmapstack.verify import verify_project
from tests.test_cli import PIPELINE, valid_manifest

REPOSITORY = Path(__file__).resolve().parents[1]
CHECK = "project.no_tool_declared_as_package"

# What `openmapstack run` hands to the package installer for every committed manifest, as
# measured on main before this change. A row may change only with a stated reason; the one
# that does is the Observable example, whose Node tools moved under `tools`.
# The Tartu rows moved to osmium==4.4.0 when the example was rebuilt from current sources (#274).
INSTALL_LISTS = {
    "examples/delivery-profiles/project.yaml": [],
    "examples/established-stack/project.yaml": ["PyYAML<7,>=6", "duckdb==1.5.6"],
    "examples/nyc-private-mobility/project.yaml": ["PyYAML<7,>=6", "duckdb==1.5.5", "h3==4.5.0"],
    "examples/observable-cities/project.yaml": [],  # on main: PyYAML, node==24, observable_framework==1.13.4
    "examples/tartu-development/project.yaml": ["PyYAML<7,>=6", "duckdb==2.0.0", "osmium==4.4.0", "pyvalhalla==3.9.0"],
    "examples/terrain-slope/project.yaml": [],
    "skills/open-map-stack/examples/delivery-profiles/project.yaml": [],
    "skills/open-map-stack/examples/established-stack/project.yaml": ["PyYAML<7,>=6", "duckdb==1.5.6"],
    "skills/open-map-stack/examples/tartu-development/project.yaml":
        ["PyYAML<7,>=6", "duckdb==2.0.0", "osmium==4.4.0", "pyvalhalla==3.9.0"],
    "skills/reproducible-gis-project/examples/delivery-profiles/project.yaml": [],
    "skills/reproducible-gis-project/examples/established-stack/project.yaml": ["PyYAML<7,>=6", "duckdb==1.5.6"],
    "skills/reproducible-gis-project/examples/tartu-development/project.yaml":
        ["PyYAML<7,>=6", "duckdb==2.0.0", "osmium==4.4.0", "pyvalhalla==3.9.0"],
    "templates/project.yaml": "runtime.environment.duckdb needs a Python package version",
    "skills/open-map-stack/templates/project.yaml": "runtime.environment.duckdb needs a Python package version",
    "skills/reproducible-gis-project/templates/project.yaml": "runtime.environment.duckdb needs a Python package version",
}


def manifests() -> list[str]:
    patterns = ("examples/*/project.yaml", "skills/*/examples/*/project.yaml", "templates/project.yaml",
                "skills/*/templates/project.yaml")
    return sorted(str(path.relative_to(REPOSITORY)) for pattern in patterns for path in REPOSITORY.glob(pattern))


def requirements_or_error(project: dict) -> list[str] | str:
    try:
        return python_requirements(project)
    except ProjectError as exc:
        return str(exc)


def module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class EnvironmentToolsTests(unittest.TestCase):
    def project(self, **environment):
        project = valid_manifest()
        project["runtime"]["environment"] = environment
        return project

    def test_the_tools_mapping_is_never_a_requirement(self):
        project = self.project(python="3.12", duckdb="1.2.2", tools={"node": "24", "observable_framework": "1.13.4"})
        self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.2.2"])
        self.assertEqual(declared_tools(project), {"node": "24", "observable_framework": "1.13.4"})
        self.assertEqual(python_requirements(self.project(python="3.12", tools={"node": "24"})), [])
        self.assertIsNone(plan_python_environment(Path("/project/project.yaml"), self.project(tools={"node": "24"})))

    def test_a_scalar_tools_value_is_a_flat_package_pin_as_before(self):
        self.assertEqual(python_requirements(self.project(tools="1.0")), ["PyYAML<7,>=6", "tools==1.0"])
        self.assertEqual(declared_tools(self.project(tools="1.0")), {})

    def test_a_flat_tool_of_another_ecosystem_is_not_installed_and_gets_an_advisory(self):
        project = self.project(python="3.12", duckdb="1.2.2", node="24", NPM="10.x")
        self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.2.2"])
        advisories = {item["code"]: item["message"] for item in runtime_warnings(project)}
        self.assertIn("runtime.node_not_a_python_package", advisories)
        # The code is spelled as the list spells the tool, whatever the manifest's spelling.
        self.assertIn("runtime.npm_not_a_python_package", advisories)
        self.assertIn("runtime.environment.NPM", advisories["runtime.npm_not_a_python_package"])
        self.assertIn("runtime.environment.tools", advisories["runtime.node_not_a_python_package"])
        # A listed name can also be a real distribution: the message names the one-line way to install it.
        self.assertIn("declare it under runtime.environment.packages", advisories["runtime.node_not_a_python_package"])
        # Declared under packages, the same name is a Python requirement: that is how to install one.
        self.assertIn("node==1.0", python_requirements(self.project(packages=["node==1.0"])))

    def test_other_spellings_of_a_known_tool_are_not_installed_either(self):
        for key in ("node.js", "node_js", "node-js", "Node.JS", " node", "node ", "node[extra]", "node>=20"):
            with self.subTest(key=key):
                project = self.project(duckdb="1.2.2", **{key: "24"})
                self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.2.2"])
                self.assertEqual([item["code"] for item in runtime_warnings(project)],
                                 [f"runtime.{'nodejs' if 'js' in key.lower() else 'node'}_not_a_python_package"])

    def test_the_known_names_are_a_reviewed_list(self):
        # A change of the list is a reviewed change of what run installs, so it is spelled out here.
        self.assertEqual(OTHER_ECOSYSTEM_TOOLS, {"bun", "deno", "java", "node", "nodejs", "npm", "npx", "pnpm", "yarn"})

    def test_the_schema_describes_the_mapping_and_constrains_no_value(self):
        # `tools` was free metadata within v1 before; a manifest that used it so must still conform.
        for tools in ({"node": "24"}, {"node": 24}, {"node": None, "npm_packages": ["a", "b"]}, "1.0", 3, None, []):
            with self.subTest(tools=tools):
                project = self.project(python="3.12", tools=tools)
                self.assertEqual(project_schema_errors(project), [])

    @patch("openmapstack.environment.shutil.which", return_value="/tools/uv")
    def test_a_listed_name_declared_under_packages_is_still_installed(self, _which):
        # The list is a list of tools, not of names that no Python distribution uses: a project
        # that wants a distribution of such a name declares it under packages, and run installs it.
        for name in sorted(OTHER_ECOSYSTEM_TOOLS):
            with self.subTest(name=name):
                project = self.project(python="3.12", packages=[f"{name}==1.0"])
                self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", f"{name}==1.0"])
                plan = plan_python_environment(Path("/project/project.yaml"), project)
                self.assertIsNotNone(plan)
                self.assertIn(f"{name}==1.0", plan.commands[-1])
                self.assertNotIn(f"runtime.{name}_not_a_python_package", {item["code"] for item in runtime_warnings(project)})

    def test_a_name_that_is_not_known_is_still_read_as_a_package(self):
        # The stated limit: such a name cannot be told apart from a Python package offline.
        self.assertEqual(python_requirements(self.project(observable_framework="1.13.4")),
                         ["PyYAML<7,>=6", "observable_framework==1.13.4"])

    def test_the_known_names_are_no_python_package_that_a_committed_manifest_or_the_registry_installs(self):
        # The Tartu manifest pins osmium, a Python distribution that shares its name with a
        # command-line program: a list built from executable names would drop it.
        for path in manifests():
            environment = (yaml.safe_load((REPOSITORY / path).read_text(encoding="utf-8")).get("runtime") or {}).get("environment") or {}
            self.assertEqual({str(name).lower() for name in environment} & OTHER_ECOSYSTEM_TOOLS, set(), path)
        for entry in sorted((REPOSITORY / "registry" / "tools").glob("*.yaml")):
            tool = yaml.safe_load(entry.read_text(encoding="utf-8"))
            names = {str(tool.get("id", "")).lower(), *(str(module).lower() for module in tool.get("modules") or [])}
            if tool.get("kind") == "python-package":
                self.assertFalse(names & OTHER_ECOSYSTEM_TOOLS, entry.name)

    def test_validate_counts_the_tools_and_judges_a_placeholder_among_them(self):
        def rule(environment):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                project = self.project(**environment)
                (root / "pipeline.py").write_text(PIPELINE)
                (root / "README.md").write_text("# Test project\n")
                (root / "project.yaml").write_text(yaml.safe_dump(project))
                result = validate_project(root / "project.yaml", artifacts=False)
            return next(check for check in result.checks if check.id == "runtime.environment")

        check = rule({"python": "3.12", "tools": {"node": "24", "npm": "10"}})
        self.assertEqual((check.status, check.message), ("passed", "3 runtime versions are recorded"))
        self.assertEqual(rule({"python": "3.12", "tools": {"node": "TODO"}}).status, "warning")
        # An empty mapping is judged as it was before the mapping had a meaning.
        self.assertEqual(rule({"python": "3.12", "tools": {}}).status, "warning")
        self.assertEqual(rule({"python": "3.12", "duckdb": "1.2.2"}).message, "2 runtime versions are recorded")


class RunShowsToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "project.yaml"
        self.project = valid_manifest()
        (self.root / "pipeline.py").write_text(PIPELINE)
        (self.root / "README.md").write_text("# Test project\n")

    def dry_run(self, *args):
        self.path.write_text(yaml.safe_dump(self.project))
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["run", str(self.path), "--dry-run", *args])
        return code, stdout.getvalue(), stderr.getvalue()

    @patch("openmapstack.environment.shutil.which", return_value="/tools/uv")
    @patch("openmapstack.cli.subprocess.run")
    def test_the_install_command_names_no_tool(self, run, _which):
        self.project["runtime"]["environment"] = {"python": "3.12", "duckdb": "1.2.2", "node": "24",
                                                  "tools": {"java": "21", "observable_framework": "1.13.4"}}
        code, stdout, _ = self.dry_run("--json")
        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["environment"]["requirements"], ["PyYAML<7,>=6", "duckdb==1.2.2"])
        installed = " ".join(" ".join(command) for command in payload["environment"]["commands"])
        for name in ("node", "java", "observable_framework"):
            self.assertNotIn(name, installed)
        self.assertEqual(payload["tools"], {"java": "21", "observable_framework": "1.13.4"})
        self.assertIn("runtime.node_not_a_python_package", {item["code"] for item in payload["warnings"]})
        run.assert_not_called()

    def test_a_real_run_shows_the_tools_in_text_and_json(self):
        self.project["runtime"]["environment"] = {"python": "3.12", "tools": {"node": "24"}}
        self.path.write_text(yaml.safe_dump(self.project))
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["run", str(self.path)])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("Tools (recorded, not installed or verified): node 24", stdout.getvalue())
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = main(["run", str(self.path), "--json"])
        payload = json.loads(stdout.getvalue())
        self.assertEqual((code, payload["phase"], payload["tools"]), (0, "complete", {"node": "24"}))

    def test_the_tools_are_shown_in_text(self):
        self.project["runtime"]["environment"] = {"python": "3.12", "tools": {"node": "24"}}
        code, stdout, _ = self.dry_run()
        self.assertEqual(code, 0)
        self.assertIn("Tools (recorded, not installed or verified): node 24", stdout)
        self.project["runtime"]["environment"] = {"python": "3.12"}
        code, stdout, _ = self.dry_run("--json")
        self.assertNotIn("tools", json.loads(stdout))


class InstallListsTests(unittest.TestCase):
    def test_every_committed_manifest_installs_what_it_did_on_main(self):
        self.assertEqual(manifests(), sorted(INSTALL_LISTS), "a manifest was added or removed: record its install list")
        for path, expected in INSTALL_LISTS.items():
            with self.subTest(path=path):
                project = yaml.safe_load((REPOSITORY / path).read_text(encoding="utf-8"))
                self.assertEqual(requirements_or_error(project), expected)

    def test_generated_projects_install_what_they_did_on_main(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run([sys.executable, str(REPOSITORY / "evals/fixtures/reference_pipeline/gen.py"), str(root / "reference")],
                           check=True, capture_output=True)
            reference = yaml.safe_load((root / "reference/project.yaml").read_text(encoding="utf-8"))
            pinned = reference["runtime"]["environment"]["duckdb"]
            self.assertEqual(python_requirements(reference), ["PyYAML<7,>=6", f"duckdb=={pinned}"])
            subprocess.run([sys.executable, str(REPOSITORY / "examples/established-stack/create.py"), str(root / "established")],
                           check=True, capture_output=True)
            project = yaml.safe_load((root / "established/project.yaml").read_text(encoding="utf-8"))
            self.assertEqual(python_requirements(project), ["PyYAML<7,>=6", "duckdb==1.5.6"])


class ObservableExampleTests(unittest.TestCase):
    """The acceptance of issue 260: a project made by the example's create.py installs neither Node tool."""

    @patch("openmapstack.environment.shutil.which", return_value="/tools/uv")
    @patch("openmapstack.cli.subprocess.run")
    def test_the_dry_run_lists_no_node_tool(self, run, _which):
        create = module(REPOSITORY / "examples/observable-cities/create.py", "observable_cities_create").create
        for city in ("tartu", "nyc"):
            with self.subTest(city=city), tempfile.TemporaryDirectory() as temporary:
                project_file = create(Path(temporary) / city, city)
                project = yaml.safe_load(project_file.read_text(encoding="utf-8"))
                self.assertEqual(python_requirements(project), [])
                stdout = io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                    code = main(["run", str(project_file), "--dry-run", "--json"])
                payload = json.loads(stdout.getvalue())
                self.assertEqual((code, payload["phase"]), (0, "dry_run"), payload.get("validation"))
                self.assertNotIn("environment", payload)
                self.assertEqual(payload["command"][0], sys.executable)
                self.assertEqual(payload["tools"], {"node": "24", "observable_framework": "1.13.4"})
                self.assertNotIn("node", json.dumps(payload["command"]))
                # With a Python pin added, an install command exists, and it still names neither tool.
                project["runtime"]["environment"]["duckdb"] = "1.2.2"
                project_file.write_text(yaml.safe_dump(project, sort_keys=False))
                stdout = io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                    main(["run", str(project_file), "--dry-run", "--json"])
                installed = json.dumps(json.loads(stdout.getvalue())["environment"]["commands"])
                self.assertIn("duckdb==1.2.2", installed)
                self.assertNotIn("node", installed)
                self.assertNotIn("observable_framework", installed)
                self.assertFalse((Path(temporary) / city / ".openmapstack").exists())
                run.assert_not_called()


class NoToolDeclaredAsPackageCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="openmapstack-tools-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def check(self, environment) -> dict:
        manifest: dict = {"runtime": {"implementation": {"pipeline": "pipeline.py"}}}
        if environment is not None:
            manifest["runtime"]["environment"] = environment
        (self.root / "project.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        return run_check(CHECK, self.root)

    def test_a_known_tool_as_a_flat_entry_is_a_warning(self):
        result = self.check({"python": "3.12", "duckdb": "1.5.5", "node": "24", "NodeJS": "24", "npx": "10", "node.js": "24"})
        self.assertEqual((result["status"], result["code"]), ("warning", "tool_declared_as_package"), result)
        self.assertEqual(sorted(result["data"]["entries"]), ["NodeJS", "node", "node.js", "npx"])
        self.assertIn("runtime.environment.tools", result["detail"])
        self.assertIn("declare it under runtime.environment.packages", result["detail"])

    def test_every_known_name_is_found(self):
        for name in sorted(OTHER_ECOSYSTEM_TOOLS):
            with self.subTest(name=name):
                self.assertEqual(self.check({name: "1"})["status"], "warning")

    def test_tools_in_their_place_and_python_packages_pass(self):
        for environment in ({"python": "3.12", "duckdb": "1.5.5", "tools": {"node": "24"}},
                            {"python": "3.12"}, {}, {"packages": ["node==1.0"]},
                            {"gdal": "3.9.x", "proj": "9.4.x", "qgis": "3.40"}, {"tools": "1.0"}):
            with self.subTest(environment=environment):
                result = self.check(environment)
                self.assertEqual((result["status"], result["code"]), ("passed", None), result)

    def test_the_limit_is_stated_and_an_unknown_name_passes(self):
        result = self.check({"observable_framework": "1.13.4"})
        self.assertEqual(result["status"], "passed")
        self.assertIn("cannot be told apart offline", result["detail"])

    def test_no_environment_mapping_is_not_testable_and_no_manifest_fails(self):
        for environment in (None, "python 3.12", ["node==24"]):
            with self.subTest(environment=environment):
                result = self.check(environment)
                self.assertEqual((result["status"], result["code"]), ("not_testable", "environment_not_declared"), result)
        (self.root / "project.yaml").unlink()
        self.assertEqual(run_check(CHECK, self.root)["code"], "manifest_missing")

    def test_the_check_is_listed_with_a_summary_and_a_hint(self):
        self.assertIn(CHECK, {check.name for check in list_checks()})
        descriptor = describe_check(CHECK)
        self.assertIn("cannot be told apart offline", descriptor.summary)
        self.assertIn("runtime.environment.tools", descriptor.fix_hint)
        self.assertIn("runtime.environment.packages", descriptor.fix_hint)

    def planned(self, path: Path) -> dict:
        return {run.name: run.result for run in verify_project(path, fast=True).checks}

    def test_verify_plans_it_only_where_a_flat_entry_could_be_a_package(self):
        self.assertIn(CHECK, self.planned(REPOSITORY / "examples/nyc-private-mobility/project.yaml"))
        self.assertEqual(self.planned(REPOSITORY / "examples/nyc-private-mobility/project.yaml")[CHECK].status, "passed")
        for example in ("terrain-slope", "delivery-profiles", "observable-cities"):
            with self.subTest(example=example):
                self.assertNotIn(CHECK, self.planned(REPOSITORY / "examples" / example / "project.yaml"))

    def test_the_committed_examples_pass(self):
        for path in manifests():
            if "/templates/" in f"/{path}":
                continue
            with self.subTest(path=path):
                result = run_check(CHECK, (REPOSITORY / path).parent)
                self.assertEqual(result["status"], "passed", result)

    def test_the_observable_example_as_it_was_on_main_warns(self):
        manifest = yaml.safe_load((REPOSITORY / "examples/observable-cities/project.yaml").read_text(encoding="utf-8"))
        environment = manifest["runtime"]["environment"]
        environment.update(environment.pop("tools"))
        result = self.check(environment)
        # observable_framework is not on the known list: the limit, shown on the very case that raised the issue.
        self.assertEqual((result["status"], result["data"]["entries"]), ("warning", ["node"]), result)


if __name__ == "__main__":
    unittest.main()
