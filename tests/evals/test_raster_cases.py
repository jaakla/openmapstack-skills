"""Raster fixture cases (033-036, 983-996) and the `requires` gate they use.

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
    def test_every_mutation_comment_admits_the_assertions_it_leaves_out(self) -> None:
        # A mutation case has one failing target. Where the defect also fails other assertions
        # of its positive case, the case file must say so instead of looking isolated by silence.
        positive = {}
        for name in RASTER_CASES:
            case = eval_runner._load_case(CASES_DIR / name)
            if case["case_type"] == "positive":
                for entry in case["assertions"]:
                    positive[(entry["assert"], str(sorted((entry.get("args") or {}).items())))] = name
        for name in RASTER_CASES:
            case = eval_runner._load_case(CASES_DIR / name)
            if case["case_type"] != "mutation":
                continue
            with self.subTest(case=name):
                text = (CASES_DIR / name / "expected.yaml").read_text(encoding="utf-8")
                guards = [e for e in case["assertions"] if e.get("expect", "passed") == "passed"]
                for entry in guards:
                    self.assertIn((entry["assert"], str(sorted((entry.get("args") or {}).items()))), positive,
                                  "every guard is an assertion of a positive raster case")
                self.assertGreaterEqual(len(guards), 5)
                if "Left out:" in text:
                    self.assertIn("A mutation case has exactly one failing target", text)

    def test_positive_cases_assert_values_at_map_positions_and_the_zone_file(self) -> None:
        def names(case_id: str) -> list[str]:
            return [entry["assert"] for entry in eval_runner._load_case(CASES_DIR / case_id)["assertions"]]

        zonal = names("033-raster-zonal-statistics")
        for check in ("geodata.row_count", "geodata.no_duplicate_ids", "geodata.layer_extent_within_aoi",
                      "geodata.feature_geometries_match_source", "geodata.geometry_all_valid",
                      "geodata.dataset_crs_matches_storage_crs"):
            self.assertIn(check, zonal)
        # Pixels + two outside points + one band: 034 16 + 3, 035 21 + 3, 036 26 + 3.
        self.assertEqual(names("034-raster-categorical-resampling").count("raster.value_at"), 19)
        self.assertEqual(names("035-raster-nodata-handling").count("raster.value_at"), 24)
        self.assertEqual(names("036-raster-reprojection-grid").count("raster.value_at"), 29)
        for case_id in ("034-raster-categorical-resampling", "035-raster-nodata-handling", "036-raster-reprojection-grid"):
            bands = [entry for entry in eval_runner._load_case(CASES_DIR / case_id)["assertions"]
                     if entry.get("expect_code") == "band_missing"]
            self.assertEqual(len(bands), 1, "band 2 must not exist")
        for case_id in ("034-raster-categorical-resampling", "035-raster-nodata-handling", "036-raster-reprojection-grid"):
            outside = [entry for entry in eval_runner._load_case(CASES_DIR / case_id)["assertions"]
                       if entry.get("expect_code") == "point_outside_raster"]
            self.assertEqual(len(outside), 2, "one point east and one south of the declared extent")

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
        raster = (REPO_ROOT / "evals/requirements-raster.txt").read_text(encoding="utf-8")
        self.assertRegex(raster, r"(?m)^rasterio>=")
        # Not in the shared file: the benchmark, visual and registry jobs install that one too.
        shared = (REPO_ROOT / "evals/requirements.txt").read_text(encoding="utf-8")
        self.assertNotRegex(shared, r"(?m)^(rasterio|numpy)\b")
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/evals.yml").read_text(encoding="utf-8"))
        names = [s.get("name") for s in workflow["jobs"]["fixture-evals"]["steps"]]
        steps = {s.get("name"): s for s in workflow["jobs"]["fixture-evals"]["steps"]}
        install, unit, run = (names.index(n) for n in (
            "Install the raster runtime for the raster fixture cases",
            "Run unit tests with assertion coverage gate", "Run fixture evals"))
        self.assertLess(unit, install, "the unit suite must run before rasterio and its numpy are installed")
        self.assertLess(install, run)
        self.assertIn("evals/requirements-raster.txt", steps[names[install]]["run"])
        self.assertEqual(steps["Run fixture evals"]["env"][ENV], "1")
        offline = (REPO_ROOT / "evals/Dockerfile.offline").read_text(encoding="utf-8")
        self.assertIn(f"{ENV}=1", offline)
        self.assertIn("-r evals/requirements-raster.txt", offline)
        self.assertIn("libexpat1", offline)
        for other in ("eval-visual.yml", "eval-benchmark.yml", "tool-registry.yml"):
            text = (REPO_ROOT / ".github/workflows" / other).read_text(encoding="utf-8")
            self.assertNotIn("requirements-raster.txt", text, other)

    def test_coverage_matrix_lists_the_cases_and_no_longer_the_gap(self) -> None:
        coverage = (REPO_ROOT / "evals/COVERAGE.md").read_text(encoding="utf-8")
        self.assertNotIn("the suite is vector-only", coverage)
        raster = coverage[coverage.index("## Raster"):coverage.index("## CRS")]
        missing = [name[:3] for name in RASTER_CASES if name[:3] not in raster]
        self.assertEqual(missing, [], "raster cases the coverage table does not list")
        self.assertIn("❌", raster, "the table states what the cases cannot see")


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

    def test_summary_tells_a_missing_runtime_from_an_unsupported_mode(self) -> None:
        with patch.object(eval_runner, "_missing_modules", return_value=["rasterio"]), patch.dict(os.environ, {ENV: "0"}):
            missing = eval_runner.run_case(self.CASE, "fixture")
        unsupported = eval_runner.run_case(self.CASE, "live")
        self.assertEqual(unsupported["status"], "skipped")
        self.assertNotIn("skip_category", unsupported)
        selection = eval_runner.build_summary([missing, unsupported], {"mode": "fixture"})["selection"]
        self.assertEqual(selection["case_definitions_skipped"], 2)
        self.assertEqual(selection["case_definitions_skipped_runtime_missing"], 1)
        self.assertEqual(selection["missing_runtime_modules"], ["rasterio"])
        selection = eval_runner.build_summary([unsupported], {"mode": "fixture"})["selection"]
        self.assertEqual(selection["case_definitions_skipped_runtime_missing"], 0)
        self.assertEqual(selection["missing_runtime_modules"], [])

    def test_run_output_names_the_missing_runtime_at_the_end(self) -> None:
        import contextlib
        import io
        import tempfile

        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory(prefix="openmapstack-raster-skip-") as scratch,
            patch.object(eval_runner, "RESULTS_DIR", Path(scratch)),
            patch.object(eval_runner, "_missing_modules", side_effect=lambda names: [n for n in names if n == "rasterio"]),
            patch.dict(os.environ, {ENV: "0"}),
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()),
        ):
            code = eval_runner.main(["--mode", "fixture", "--case", "036-raster-reprojection-grid",
                                     "--case", "970-css-hidden-credits", "--case", "001-basic-spatial-analysis",
                                     "--json", str(Path(scratch) / "out.json")])
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("Skipped case definitions: 2 (1 for a missing runtime: rasterio; 1 not supported in this mode)", text)
        self.assertIn("coverage this run did not have", text)

    def test_only_zero_and_one_are_values_of_the_require_variable(self) -> None:
        import contextlib
        import io
        import tempfile

        for value, expected in (("", False), ("0", False), ("1", True)):
            with patch.dict(os.environ, {ENV: value}):
                self.assertIs(eval_runner._require_case_modules(), expected)
        for value in ("true", "yes", "on", " 1", "2"):
            with self.subTest(value=value), patch.dict(os.environ, {ENV: value}):
                with self.assertRaises(ValueError):
                    eval_runner._require_case_modules()
        # Through the command: a job that wrote `true` must not get a green run with the cases skipped.
        err = io.StringIO()
        with (
            tempfile.TemporaryDirectory(prefix="openmapstack-raster-skip-") as scratch,
            patch.object(eval_runner, "RESULTS_DIR", Path(scratch)),
            patch.object(eval_runner, "_missing_modules", side_effect=lambda names: [n for n in names if n == "rasterio"]),
            patch.dict(os.environ, {ENV: "true"}),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err),
        ):
            code = eval_runner.main(["--mode", "fixture", "--case", "036-raster-reprojection-grid",
                                     "--json", str(Path(scratch) / "out.json")])
        self.assertEqual(code, 2)
        self.assertIn(f"{ENV} must be 0 or 1", err.getvalue())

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
