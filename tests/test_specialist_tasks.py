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
import json
from pathlib import Path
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


def module_source(dotted):
    return (ROOT / "tests" / f"{dotted.split('.')[1]}.py").read_text(encoding="utf-8")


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
                    self.assertTrue(f'"{case["id"]}"' in module_source(evidence),
                                    f"{evidence.rsplit('.', 2)[0]} does not read {case['id']}")

    def test_each_evidence_module_runs_where_a_task_change_triggers_it(self):
        """A changed case must start a workflow that runs its executed test."""
        workflows = []
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            on = yaml.safe_load(text).get(True) or {}
            paths = (on.get("pull_request") or {}).get("paths") or []
            if "evals/specialist-tasks/**" in paths:
                workflows.append(text)
        for skill in task_skills():
            for case in load_tasks(skill)["cases"]:
                module = ".".join(case["evidence"].split(".")[:2])
                with self.subTest(skill=skill, case=case["id"]):
                    self.assertTrue(any(f" {module}" in text for text in workflows),
                                    f"no workflow with evals/specialist-tasks/** in its paths runs {module}")

    def test_task_refuses_an_unknown_case(self):
        with self.assertRaisesRegex(KeyError, "found 0"):
            task("raster-analysis", "absent")


if __name__ == "__main__":
    unittest.main()
