"""Raster fixture cases (033-036, 983-989) and the `requires` gate they use.

The cases themselves run in `evals/run.py --mode fixture`; these tests cover
their definitions and the gate.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.evals.helpers import REPO_ROOT  # also puts evals/ on sys.path

import run as eval_runner  # noqa: E402

CASES_DIR = REPO_ROOT / "evals" / "cases"
RASTER_CASES = sorted(
    path.name for path in CASES_DIR.iterdir()
    if "fixtures/raster/gen.py" in (path / "expected.yaml").read_text(encoding="utf-8")
)
ENV = eval_runner.REQUIRE_CASE_MODULES_ENV


class RasterCaseDefinitionTests(unittest.TestCase):
    def test_issue_minimum_of_four_positive_and_six_mutation_cases(self) -> None:
        kinds = [eval_runner._load_case(CASES_DIR / name)["case_type"] for name in RASTER_CASES]
        self.assertGreaterEqual(kinds.count("positive"), 4)
        self.assertGreaterEqual(kinds.count("mutation"), 6)

    def test_every_raster_case_declares_rasterio_and_one_generator_defect(self) -> None:
        defects = set()
        for name in RASTER_CASES:
            with self.subTest(case=name):
                case = eval_runner._load_case(CASES_DIR / name)
                self.assertEqual(case["requires"], ["rasterio"])
                self.assertEqual(case["modes"], ["fixture"])
                match = re.search(r"--break (\S+)", case["fixture"]["generator"])
                if case["case_type"] == "mutation":
                    self.assertIsNotNone(match)
                    defects.add(match.group(1))
                    self.assertNotIn("--break", case["mutation"]["control_generator"])
                else:
                    self.assertIsNone(match)
        source = (REPO_ROOT / "evals/fixtures/raster/gen.py").read_text(encoding="utf-8")
        declared = set(re.findall(r'^    "([a-z-]+)",$', source, flags=re.MULTILINE))
        self.assertEqual(defects, declared, "every generator defect has exactly the cases that use it")

    def test_ci_installs_rasterio_and_forbids_the_skip(self) -> None:
        requirements = (REPO_ROOT / "evals/requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"(?m)^rasterio>=")
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/evals.yml").read_text(encoding="utf-8"))
        steps = workflow["jobs"]["fixture-evals"]["steps"]
        step = next(s for s in steps if s.get("name") == "Run fixture evals")
        self.assertEqual(step["env"][ENV], "1")
        self.assertIn(f"{ENV}=1", (REPO_ROOT / "evals/Dockerfile.offline").read_text(encoding="utf-8"))

    def test_coverage_matrix_lists_the_cases_and_no_longer_the_gap(self) -> None:
        coverage = (REPO_ROOT / "evals/COVERAGE.md").read_text(encoding="utf-8")
        self.assertNotIn("the suite is vector-only", coverage)
        for name in RASTER_CASES:
            self.assertIn(name[:3], coverage)


class RequiresGateTests(unittest.TestCase):
    CASE = CASES_DIR / "036-raster-reprojection-grid"

    def test_missing_module_skips_with_a_stated_reason(self) -> None:
        with (
            patch.object(eval_runner, "_missing_modules", return_value=["rasterio"]),
            patch.dict(os.environ, {ENV: "0"}),
        ):
            result = eval_runner.run_case(self.CASE, "fixture")
        self.assertEqual(result["status"], "skipped")
        self.assertTrue(result["skipped"])
        self.assertEqual(result["skip_category"], "runtime_missing")
        self.assertIn("rasterio", result["reason"])
        summary = eval_runner.build_summary([result], {"mode": "fixture"})
        self.assertEqual(summary["selection"]["case_definitions_skipped"], 1)
        self.assertEqual(summary["score_types"].get("contract_ci", {}).get("passed", 0), 0)

    def test_required_modules_turn_the_skip_into_a_setup_failure(self) -> None:
        case = eval_runner._load_case(self.CASE)
        case["fixture"] = {"generator": "{python} -c \"import a_module_that_does_not_exist\""}
        with (
            patch.object(eval_runner, "_load_case", return_value=case),
            patch.object(eval_runner, "_missing_modules", return_value=["rasterio"]),
            patch.dict(os.environ, {ENV: "1"}),
        ):
            result = eval_runner.run_case(self.CASE, "fixture")
        self.assertEqual(result["status"], "setup_failed")
        self.assertFalse(result.get("skipped"))

    def test_missing_modules_reports_only_what_cannot_be_imported(self) -> None:
        self.assertEqual(eval_runner._missing_modules(["json", "a_module_that_does_not_exist"]),
                         ["a_module_that_does_not_exist"])

    def test_malformed_requires_is_rejected(self) -> None:
        text = (self.CASE / "expected.yaml").read_text(encoding="utf-8")
        for bad in ("requires: rasterio", "requires: ['not a module']"):
            with self.subTest(bad=bad):
                case = yaml.safe_load(text.replace("requires: [rasterio]", bad))
                with self.assertRaises(ValueError):
                    eval_runner._validate_case(case, self.CASE / "expected.yaml")


if __name__ == "__main__":
    unittest.main()
