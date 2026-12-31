"""Check the tested prompts of the raster and imagery specialists (#324).

Each bounded specialist (a collection.json skill without project_assets) that
ships sentinel-2-imagery.md or raster-grids-and-zonal.md has a file
evals/specialist-tasks/<skill>.yaml. Its cases are not routing cases and not
project fixture cases: the executed raster test named in each case's `evidence`
builds the fixture and compares the output with `expected`, read through task().
This module needs PyYAML only. It parses the test modules and never imports them.
"""

from __future__ import annotations

import ast
import fnmatch
import json
from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "evals/specialist-tasks"
SCHEMA = "openmapstack-specialist-tasks/v1"
KINDS = {"answerable", "insufficient-data"}
FIELDS = {"id", "kind", "prompt", "fixture", "expected", "evidence"}
METHOD_REFERENCES = {"sentinel-2-imagery.md", "raster-grids-and-zonal.md"}
INSTALL_HINTS = ("SKILL.md", ".agents/skills", ".claude/skills")


def collection_skills():
    return json.loads((ROOT / "collection.json").read_text(encoding="utf-8"))["skills"]


def task_skills():
    """Bounded specialists that ship a raster or imagery method reference."""
    return [skill["name"] for skill in collection_skills()
            if not skill.get("project_assets") and METHOD_REFERENCES & set(skill["shared_references"])]


def load_tasks(skill):
    return yaml.safe_load((TASKS / f"{skill}.yaml").read_text(encoding="utf-8"))


def task(skill, case_id):
    """The case with this id: executed tests read their expected values here."""
    matches = [case for case in load_tasks(skill)["cases"] if case["id"] == case_id]
    if len(matches) != 1:
        raise KeyError(f"{skill}: expected one case {case_id!r}, found {len(matches)}")
    return matches[0]


def defined(dotted):
    """True when tests/<module>.py defines this Class.method or function, by its syntax tree."""
    module, _, name = dotted.partition(".")
    if module != "tests":
        return False
    module, _, name = name.partition(".")
    path = ROOT / "tests" / f"{module}.py"
    if not path.is_file():
        return False
    scope = ast.parse(path.read_text(encoding="utf-8"))
    for part in name.split("."):
        found = [node for node in scope.body
                 if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == part]
        if not found:
            return False
        scope = found[0]
    return True


def _module_tree(dotted):
    return ast.parse((ROOT / "tests" / f"{dotted.split('.')[1]}.py").read_text(encoding="utf-8"))


def _member(scope, name):
    return next(node for node in scope.body
                if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == name)


def _calls_task(node, skill, case_id):
    """True when node holds the call task(skill, case_id) with these literal arguments."""
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "task"
                and [getattr(arg, "value", None) for arg in call.args] == [skill, case_id]):
            return True
    return False


def _assigned(scope, names):
    """The values that the body of scope (a module or class) assigns to these names."""
    for statement in scope.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else (
            [statement.target] if isinstance(statement, ast.AnnAssign) and statement.value else [])
        if any(isinstance(target, ast.Name) and target.id in names for target in targets):
            yield statement.value


def reads_case(evidence, skill, case_id):
    """True when the evidence test itself reads this case: its body, or a method of its
    class that it calls through self, calls task(skill, case_id) or reads a module name
    or class attribute assigned from that call. A comment, or a call elsewhere in the
    module, does not count."""
    _, _, class_name, method_name = evidence.split(".")
    tree = _module_tree(evidence)
    cls = _member(tree, class_name)
    methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
    pending, bodies = [method_name], {}
    while pending:
        name = pending.pop()
        if name in bodies or name not in methods:
            continue
        bodies[name] = methods[name]
        pending.extend(node.attr for node in ast.walk(methods[name])
                       if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                       and node.value.id in {"self", "cls"})
    names, attributes = set(), set()
    for body in bodies.values():
        if _calls_task(body, skill, case_id):
            return True
        for node in ast.walk(body):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                names.add(node.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id in {"self", "cls", class_name}:
                attributes.add(node.attr)
    values = list(_assigned(tree, names)) + list(_assigned(cls, attributes))
    return any(_calls_task(value, skill, case_id) for value in values)


def opt_in_variables(evidence):
    """The OPENMAPSTACK_*_TESTS variables that the evidence class's skipUnless decorator reads,
    following module names and decorator functions it uses. Empty: the class always runs."""
    tree = _module_tree(evidence)
    cls = _member(tree, evidence.split(".")[2])
    definitions = {}
    for statement in tree.body:
        if isinstance(statement, ast.FunctionDef):
            definitions[statement.name] = statement
        elif isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    definitions[target.id] = statement.value
    found, skip_unless, seen = set(), False, set()
    pending = list(cls.decorator_list)
    while pending:
        node = pending.pop()
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and child.attr == "skipUnless":
                skip_unless = True
            elif isinstance(child, ast.Constant) and isinstance(child.value, str) and \
                    re.fullmatch(r"OPENMAPSTACK_[A-Z_]+_TESTS", child.value):
                found.add(child.value)
            elif isinstance(child, ast.Name) and child.id in definitions and child.id not in seen:
                seen.add(child.id)
                pending.append(definitions[child.id])
    return found if skip_unless else set()


def unittest_runs(workflow):
    """(modules named on a `python -m unittest` line, environment) for each step of each job."""
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    for job in (data.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            env = {**(data.get("env") or {}), **(job.get("env") or {}), **(step.get("env") or {})}
            for line in str(step.get("run") or "").splitlines():
                words = line.split()
                if "-m" in words and "unittest" in words:
                    modules = {".".join(word.split(".")[:2]) for word in words if word.startswith("tests.")}
                    yield modules, {name: str(value) for name, value in env.items()}


class SpecialistTaskFileTests(unittest.TestCase):
    def test_the_derived_skills_include_the_raster_and_imagery_specialists(self):
        self.assertLessEqual({"raster-analysis", "sentinel-2-analysis"}, set(task_skills()))

    def test_each_specialist_has_answerable_and_insufficient_data_cases(self):
        for skill in task_skills():
            with self.subTest(skill=skill):
                path = TASKS / f"{skill}.yaml"
                self.assertTrue(path.is_file(), f"{path.relative_to(ROOT)} is missing")
                data = load_tasks(skill)
                self.assertEqual(data["schema"], SCHEMA)
                self.assertEqual(data["skill"], skill)
                ids = [case["id"] for case in data["cases"]]
                self.assertEqual(len(ids), len(set(ids)), f"{skill}: duplicate case ids")
                for case in data["cases"]:
                    self.assertEqual(set(case), FIELDS, f"{skill}: {case.get('id')}")
                    self.assertIn(case["kind"], KINDS, f"{skill}: {case['id']}")
                    self.assertTrue(case["expected"], f"{skill}: {case['id']} has no expected values")
                    self.assertEqual(set(case["fixture"]), {"name", "builder"}, f"{skill}: {case['id']}")
                kinds = {case["kind"] for case in data["cases"]}
                self.assertEqual(kinds, KINDS, f"{skill} needs an answerable and an insufficient-data case")

    def test_prompts_name_no_skill_and_no_install_path(self):
        hints = [skill["name"] for skill in collection_skills()] + list(INSTALL_HINTS)
        for skill in task_skills():
            for case in load_tasks(skill)["cases"]:
                prompt = case["prompt"].lower()
                with self.subTest(skill=skill, case=case["id"]):
                    self.assertEqual([hint for hint in hints if hint.lower() in prompt], [],
                                     f"{case['id']}: the prompt names a skill or an install path")

    def test_evidence_and_builder_name_existing_tests_that_read_the_case(self):
        for skill in task_skills():
            for case in load_tasks(skill)["cases"]:
                with self.subTest(skill=skill, case=case["id"]):
                    evidence, builder = case["evidence"], case["fixture"]["builder"]
                    self.assertTrue(defined(evidence), f"{case['id']}: no test {evidence}")
                    self.assertTrue(evidence.rsplit(".", 1)[1].startswith("test_"), evidence)
                    self.assertTrue(defined(builder), f"{case['id']}: no fixture builder {builder}")
                    self.assertTrue(reads_case(evidence, skill, case["id"]),
                                    f"{evidence} does not call task({skill!r}, {case['id']!r}) "
                                    "or read a name assigned from that call")
                    self.assertEqual(len(opt_in_variables(evidence)), 1,
                                     f"{evidence}: its class needs one opt-in skipUnless variable")

    def test_each_evidence_module_runs_where_a_task_change_triggers_it(self):
        """A changed case must start a workflow that runs its executed test."""
        runs = []
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            on = yaml.safe_load(path.read_text(encoding="utf-8")).get(True) or {}
            paths = (on.get("pull_request") or {}).get("paths") or []
            if "evals/specialist-tasks/**" in paths:
                runs.extend(unittest_runs(path))
        for skill in task_skills():
            for case in load_tasks(skill)["cases"]:
                module = ".".join(case["evidence"].split(".")[:2])
                variables = opt_in_variables(case["evidence"])
                with self.subTest(skill=skill, case=case["id"]):
                    self.assertTrue(any(module in modules and all(env.get(name) == "1" for name in variables)
                                        for modules, env in runs),
                                    f"no workflow with evals/specialist-tasks/** in its paths runs {module} "
                                    f"with {sorted(variables)} set to 1")

    def test_raster_workflows_run_when_a_file_a_raster_specialist_ships_changes(self):
        """Decision 0012: the raster examples workflow's path filter covers every canonical file
        a raster or imagery specialist ships, and the raster stack review's covers both method
        references, whose executed tests it runs."""
        def pull_request_paths(name):
            on = yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8")).get(True) or {}
            return (on.get("pull_request") or {}).get("paths") or []

        examples = pull_request_paths("raster-examples.yml")
        for skill in collection_skills():
            if skill["name"] not in task_skills():
                continue
            shipped = [f"skills/open-map-stack/references/{name}" for name in skill["shared_references"]]
            shipped.append(f"{skill['path']}/SKILL.md")
            for path in shipped:
                with self.subTest(skill=skill["name"], path=path):
                    self.assertTrue(any(fnmatch.fnmatchcase(path, pattern) for pattern in examples),
                                    f"raster-examples.yml does not run when {path} changes")
        stack = pull_request_paths("raster-stack-review.yml")
        for name in sorted(METHOD_REFERENCES):
            path = f"skills/open-map-stack/references/{name}"
            with self.subTest(workflow="raster-stack-review.yml", path=path):
                self.assertTrue(any(fnmatch.fnmatchcase(path, pattern) for pattern in stack),
                                f"raster-stack-review.yml does not run when {path} changes")

    def test_task_refuses_an_unknown_case(self):
        with self.assertRaisesRegex(KeyError, "found 0"):
            task("raster-analysis", "absent")


if __name__ == "__main__":
    unittest.main()
