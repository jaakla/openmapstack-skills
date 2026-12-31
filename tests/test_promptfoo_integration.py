"""Tests for the optional Promptfoo integration and visual map comparator."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from evals.integrations.promptfoo import assert_openmapstack, prepare_workspaces, render_map_comparison
from evals.integrations.promptfoo.providers import fixture_provider


ROOT = Path(__file__).resolve().parents[1]


class PromptfooIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="oms-pf-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_configs_parse_and_declare_openai_providers(self) -> None:
        pf_dir = Path("evals/integrations/promptfoo")
        for name in ("promptfooconfig.yaml", "promptfooconfig.openai-api.yaml", "promptfooconfig.smoke.yaml"):
            cfg = yaml.safe_load((pf_dir / name).read_text(encoding="utf-8"))
            self.assertIsInstance(cfg, dict)
            self.assertTrue(cfg.get("providers"), f"{name} has no providers")
            self.assertTrue(cfg.get("tests"), f"{name} has no tests")

        codex_cfg = yaml.safe_load((pf_dir / "promptfooconfig.yaml").read_text(encoding="utf-8"))
        provider_ids = [p["id"] for p in codex_cfg["providers"]]
        self.assertTrue(any(pid.startswith("openai:codex-sdk:") for pid in provider_ids))
        for provider in codex_cfg["providers"]:
            self.assertEqual(provider["config"].get("copy_working_dir"), "copy")
            self.assertEqual(provider["config"].get("sandbox_mode"), "workspace-write")
        self.assertEqual(codex_cfg.get("tests"), "file://../../results/promptfoo/workspaces/tests.yaml")

    def test_prepare_workspaces_isolates_skill_and_plain_arms(self) -> None:
        out = self._tmp / "workspaces"
        manifest = prepare_workspaces.prepare_workspaces(
            ["001-basic-spatial-analysis"],
            out,
            include_reference=True,
        )
        case_info = manifest["cases"]["001-basic-spatial-analysis"]
        with_skill = Path(case_info["with_skill_dir"])
        plain = Path(case_info["plain_dir"])
        reference = Path(case_info["reference_dir"])

        self.assertTrue((with_skill / ".agents/skills/open-map-stack/SKILL.md").is_file())
        self.assertFalse((plain / ".agents").exists())
        self.assertTrue((with_skill / "data/source/parcels.geojson").is_file())
        self.assertTrue((plain / "data/source/parcels.geojson").is_file())
        self.assertTrue((reference / "dashboard.html").is_file())
        self.assertTrue((out / "codex-home").is_dir())
        codex_home_txt = (out / "codex-home-path.txt").read_text(encoding="utf-8")
        self.assertEqual(codex_home_txt, str((out / "codex-home").resolve()))
        self.assertFalse(codex_home_txt.endswith("\n"))
        tests_yaml = yaml.safe_load((out / "tests.yaml").read_text(encoding="utf-8"))
        self.assertEqual(len(tests_yaml), 1)
        self.assertEqual(tests_yaml[0]["vars"]["codex_home"], str((out / "codex-home").resolve()))
        self.assertTrue(Path(tests_yaml[0]["vars"]["with_skill_dir"]).is_absolute())
        self.assertEqual(
            assert_openmapstack._detect_skills_used(
                {"skillCalls": [{"name": "open-map-stack", "path": ".agents/skills/open-map-stack/SKILL.md"}]}
            ),
            ["open-map-stack"],
        )
        self.assertTrue(manifest["skill_snapshot"]["content_hash"].startswith("sha256:"))

    def test_skill_detection_reads_the_skill_names_from_collection_json(self) -> None:
        from evals.integrations.promptfoo.providers import openai_agent_provider

        root = self._tmp / "checkout"
        root.mkdir()
        (root / "collection.json").write_text(json.dumps({"skills": [
            {"name": "open-map-stack", "path": "skills/open-map-stack"},
            {"name": "demo-skill", "path": "skills/demo-skill"},
        ]}), encoding="utf-8")
        call = {"name": "shell", "arguments": {"cmd": "cat .agents/skills/demo-skill/SKILL.md"}}
        self.assertEqual(assert_openmapstack._detect_skills_used({"toolCalls": [call]}, root=root), ["demo-skill"])
        self.assertEqual(openai_agent_provider.skills_read([call], root=root), ["demo-skill"])
        # Every repository skill is known by default.
        names = [skill["name"] for skill in json.loads((ROOT / "collection.json").read_text(encoding="utf-8"))["skills"]]
        calls = [{"name": "shell", "arguments": {"cmd": f"cat .agents/skills/{name}/SKILL.md"}} for name in names]
        self.assertEqual(assert_openmapstack._detect_skills_used({"toolCalls": calls}), names)
        self.assertEqual(openai_agent_provider.skills_read(calls), names)

    def test_grade_capture_and_render_healthy_vs_broken_maps(self) -> None:
        workspaces = self._tmp / "workspaces"
        prepare_workspaces.prepare_workspaces(
            ["001-basic-spatial-analysis"],
            workspaces,
            include_reference=True,
        )
        captures_dir = self._tmp / "captures"

        healthy_resp = fixture_provider.call_api(
            "Test prompt",
            {"config": {"arm": "with-skill", "simulate_skill_used": True}},
            {"vars": {"case_id": "001-basic-spatial-analysis"}},
        )
        broken_resp = fixture_provider.call_api(
            "Test prompt",
            {"config": {"arm": "plain", "break_mode": "dashboard_no_basemap", "simulate_skill_used": False}},
            {"vars": {"case_id": "001-basic-spatial-analysis"}},
        )
        self.addCleanup(shutil.rmtree, healthy_resp["metadata"]["tempRoot"], True)
        self.addCleanup(shutil.rmtree, broken_resp["metadata"]["tempRoot"], True)

        with mock.patch.dict(os.environ, {"OPENMAPSTACK_PF_CAPTURES_DIR": str(captures_dir)}):
            healthy_ctx = {
                "vars": {
                    "case_id": "001-basic-spatial-analysis",
                    "with_skill_dir": str(workspaces / "001-basic-spatial-analysis/with-skill"),
                },
                "provider": {"id": "fixture:healthy", "label": "Healthy OpenMapStack"},
                "providerResponse": healthy_resp,
                "metadata": healthy_resp["metadata"],
            }
            broken_ctx = {
                "vars": {
                    "case_id": "001-basic-spatial-analysis",
                    "plain_dir": str(workspaces / "001-basic-spatial-analysis/plain"),
                },
                "provider": {"id": "fixture:broken", "label": "Broken No Basemap"},
                "providerResponse": broken_resp,
                "metadata": broken_resp["metadata"],
            }

            healthy_grade = assert_openmapstack.grade_openmapstack(healthy_resp["output"], healthy_ctx)
            healthy_dash = assert_openmapstack.assert_dashboard_present(healthy_resp["output"], healthy_ctx)
            healthy_route = assert_openmapstack.assert_skill_routing(healthy_resp["output"], healthy_ctx)

            broken_grade = assert_openmapstack.grade_openmapstack(broken_resp["output"], broken_ctx)
            broken_dash = assert_openmapstack.assert_dashboard_present(broken_resp["output"], broken_ctx)
            broken_route = assert_openmapstack.assert_skill_routing(broken_resp["output"], broken_ctx)

        self.assertTrue(healthy_grade["pass"], healthy_grade["reason"])
        self.assertTrue(healthy_dash["pass"], healthy_dash["reason"])
        self.assertTrue(healthy_route["pass"], healthy_route["reason"])
        self.assertIn("[oms-capture:", healthy_grade["reason"])

        # Missing basemap must fail the dashboard assertion cleanly.
        self.assertFalse(broken_dash["pass"], broken_dash["reason"])
        self.assertTrue(broken_route["pass"], broken_route["reason"])

        # Simulate Promptfoo results.json and build visual map comparison site.
        results_json = self._tmp / "results.json"
        results_payload = {
            "evalId": "eval-test-001",
            "config": {"description": "Unit test comparison"},
            "results": {
                "timestamp": "2026-12-29T12:00:00Z",
                "results": [
                    {
                        "provider": {"id": "fixture:healthy", "label": "Healthy OpenMapStack"},
                        "vars": {"case_id": "001-basic-spatial-analysis"},
                        "success": True,
                        "score": 1.0,
                        "cost": 0.0,
                        "latencyMs": 1200,
                        "response": healthy_resp,
                        "gradingResult": {
                            "pass": True,
                            "score": 1.0,
                            "reason": healthy_grade["reason"],
                            "componentResults": [
                                {"pass": healthy_grade["pass"], "score": healthy_grade["score"], "reason": healthy_grade["reason"], "assertion": {"metric": "openmapstack_checks"}},
                                {"pass": healthy_dash["pass"], "score": healthy_dash["score"], "reason": healthy_dash["reason"], "assertion": {"metric": "dashboard_present"}},
                            ],
                        },
                    },
                    {
                        "provider": {"id": "fixture:broken", "label": "Broken No Basemap"},
                        "vars": {"case_id": "001-basic-spatial-analysis"},
                        "success": False,
                        "score": 0.5,
                        "cost": 0.0,
                        "latencyMs": 950,
                        "response": broken_resp,
                        "gradingResult": {
                            "pass": False,
                            "score": 0.5,
                            "reason": broken_grade["reason"],
                            "componentResults": [
                                {"pass": broken_grade["pass"], "score": broken_grade["score"], "reason": broken_grade["reason"], "assertion": {"metric": "openmapstack_checks"}},
                                {"pass": broken_dash["pass"], "score": broken_dash["score"], "reason": broken_dash["reason"], "assertion": {"metric": "dashboard_present"}},
                            ],
                        },
                    },
                ],
            },
        }
        results_json.write_text(json.dumps(results_payload), encoding="utf-8")

        compare_dir = self._tmp / "compare"
        index_html = render_map_comparison.build_comparison(
            results_json,
            captures_dir=captures_dir,
            out_dir=compare_dir,
            workspaces_dir=workspaces,
        )
        self.assertTrue(index_html.is_file())
        matrix_html = compare_dir / "matrix.html"
        self.assertTrue(matrix_html.is_file())
        matrix_text = matrix_html.read_text(encoding="utf-8")
        self.assertNotIn("<iframe", matrix_text)
        self.assertIn("Healthy OpenMapStack", matrix_text)
        self.assertIn("Broken No Basemap", matrix_text)
        compare_data = json.loads((compare_dir / "compare-data.json").read_text(encoding="utf-8"))
        # Reference + 2 trials = 3 map cards.
        self.assertEqual(len(compare_data["entries"]), 3)
        labels = [e["label"] for e in compare_data["entries"]]
        self.assertIn("Reference · Deterministic Fixture", labels)
        self.assertIn("Healthy OpenMapStack", labels)
        self.assertIn("Broken No Basemap", labels)
        for entry in compare_data["entries"]:
            self.assertIsNotNone(entry["dashboard_url"])
            self.assertTrue((compare_dir / entry["dashboard_url"]).is_file())
        # Broken card must clearly flag missing basemap.
        broken_entry = next(e for e in compare_data["entries"] if e["label"] == "Broken No Basemap")
        self.assertFalse(broken_entry["dashboard_signals"]["has_basemap_tiles"])


if __name__ == "__main__":
    unittest.main()
