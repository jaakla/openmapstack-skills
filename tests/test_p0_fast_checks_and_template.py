"""Tests for P0 fast static dashboard checks, verify --fast, template dashboard,
check catalogue fix hints, and visual.images_differ fast path."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from openmapstack import api, credits as credits_mod, delivery as delivery_mod
from openmapstack.checks import credits as credit_checks
from openmapstack.checks import delivery as delivery_checks
from openmapstack.checks import presentation as presentation_checks
from openmapstack.checks import visual as visual_checks
from openmapstack.cli import main
from openmapstack.verify import verify_project
from tests.browser_routes import EVERY_REMOTE_REQUEST, MapLibraryRoute
from tests.evals.helpers import make_workspace, minimal_project, write_project
from tests.evals.test_visual_assertions import solid_png

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_TEMPLATE = REPO_ROOT / "templates" / "dashboard.html"


def _build_template_project() -> Path:
    workspace = make_workspace()
    project = minimal_project()
    project["project"]["author"] = {"name": "Test Analyst", "email": "analyst@example.com"}
    project["project"]["generated_with"] = {"tool": "OpenMapStack", "url": "https://openmapstack.org"}
    project["runs"] = {
        "latest": {
            "id": "run-20261203-100000",
            "completed_at": "2026-12-03T10:00:00+00:00",
            "status": "passed",
            "record": {"path": "runs/run-20261203-100000.json"},
        }
    }
    project["warnings"] = [{"id": "W1", "statement": "Optimistic flat-speed pedestrian bound"}]
    project["outputs"] = {
        "result": {"path": "data/derived/final.json", "format": "GeoJSON (EPSG:4326)", "generated_by": "step1"},
        "dashboard": {"path": "dashboard.html", "format": "HTML", "kind": "document", "generated_by": "step1"},
        "dashboard_evidence": {"path": "validation/dashboard-evidence.json", "format": "JSON", "kind": "document", "generated_by": "step1"},
    }
    project["delivery"] = delivery_mod.default_delivery(["result"])
    project["presentation"] = {
        "design_language": "openmapstack-views/0.1",
        "primary_view": "map",
        "legend": {"visible": True},
        "provenance_ui": {"sources": True},
        "map": {
            "basemap": {
                "id": "goplex-protomaps",
                "kind": "vector-style",
                "url": "https://tiles.goplex.ee/styles/5.7.2/white.json",
                "attribution": "© OpenStreetMap contributors, Protomaps tiles by goplex.ee",
            },
            "layers": [{"source": "result", "semantic_role": "primary_result", "group": "results"}],
            "layer_groups": [{"id": "results", "title": "Results", "default_open": True}],
        },
        "controls": {
            "filters": [{"id": "threshold", "canonical": "15", "options": ["5", "10", "15"], "effect": "exploratory"}],
        },
    }
    (workspace / "data" / "derived").mkdir(parents=True, exist_ok=True)
    (workspace / "data" / "derived" / "final.json").write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    (workspace / "validation").mkdir(parents=True, exist_ok=True)
    write_project(workspace, project)

    target = delivery_mod.targets(project)[0]
    credits_html = credits_mod.html_credits(credits_mod.credit_payload(project, completed_at="2026-12-03T10:00:00+00:00"))
    app_data = {
        "title": project["project"]["title"],
        "summary": "Template smoke test",
        "layer_groups": project["presentation"]["map"]["layer_groups"],
        "controls": project["presentation"]["controls"]["filters"],
        "basemap": project["presentation"]["map"]["basemap"],
        "layers": [],
    }
    html = (
        DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
        .replace("__TITLE__", project["project"]["title"])
        .replace("__CREDITS_HTML__", credits_html)
        .replace("__VIEW_METADATA__", delivery_mod.metadata_json(workspace, project, target))
        .replace("__APP_DATA_JSON__", json.dumps(app_data).replace("<", "\\u003c"))
    )
    (workspace / "dashboard.html").write_text(html, encoding="utf-8")
    delivery_mod.write_evidence(workspace, project)
    return workspace


class TemplateAndStaticHooksTests(unittest.TestCase):
    def test_dashboard_template_passes_static_hooks_credits_and_delivery_evidence(self) -> None:
        workspace = _build_template_project()
        self.assertEqual(presentation_checks.dashboard_hooks_static(workspace).status, "passed")
        self.assertEqual(delivery_checks.evidence_matches(workspace, "dashboard").status, "passed")
        credits_res = credit_checks.rendered_matches(workspace)
        self.assertEqual(credits_res.status, "passed", credits_res.detail)

    def test_dashboard_hooks_static_catches_missing_hooks_with_actionable_errors(self) -> None:
        workspace = _build_template_project()
        html_path = workspace / "dashboard.html"
        original = html_path.read_text(encoding="utf-8")

        for token, expected_fragment in (
            ("data-openmapstack-provenance", "data-openmapstack-provenance"),
            ('id="openmapstack-view"', "openmapstack-view"),
            ('data-testid="legend"', "legend"),
            ('data-testid="warnings"', "warnings"),
            ("data-oms-layer-group", "data-oms-layer-group"),
            ("data-oms-control", "data-oms-control"),
            ("data-oms-reset", "data-oms-reset"),
        ):
            html_path.write_text(original.replace(token, "data-removed-for-test"), encoding="utf-8")
            res = presentation_checks.dashboard_hooks_static(workspace)
            self.assertEqual(res.status, "failed", f"expected failure when removing {token}")
            self.assertEqual(res.data.get("code"), "dashboard_hooks_missing")
            self.assertIn(expected_fragment, res.detail)

    def test_verify_fast_skips_runtime_checks_without_false_pass(self) -> None:
        workspace = _build_template_project()
        result = verify_project(workspace / "project.yaml", fast=True)
        by_name = {run.name: run for run in result.checks}
        self.assertEqual(by_name["presentation.dashboard_hooks_static"].result.status, "passed")
        self.assertEqual(by_name["visual.dashboard_loads_in_browser"].result.status, "not_testable")
        self.assertEqual(by_name["visual.dashboard_loads_in_browser"].result.data.get("code"), "skipped_fast")
        self.assertEqual(by_name["delivery.dashboard.web_view_loads"].result.status, "not_testable")
        self.assertEqual(by_name["geodata.geometry_all_valid"].result.status, "not_testable")
        self.assertNotEqual(result.status, "passed")

    def test_verify_fast_skips_attested_geodata_expectation_execution(self) -> None:
        import yaml
        from openmapstack.expectations import expectation_digest

        workspace = _build_template_project()
        project = yaml.safe_load((workspace / "project.yaml").read_text(encoding="utf-8"))
        inputs_hash = "sha256:" + "a" * 64
        project["runs"]["latest"]["inputs_hash"] = inputs_hash
        args = {"path": "data/derived/final.json", "equals": 0}
        project["validation"]["expectations"] = [
            {
                "id": "exp-valid-attested",
                "check": "geodata.row_count",
                "args": args,
                "attestation": {
                    "status": "verified",
                    "verified_by": "analyst@example.com",
                    "verified_against": "manual inspection",
                    "verified_at": "2026-12-03T10:00:00+00:00",
                    "evidence_sha256": "sha256:" + "b" * 64,
                    "expectation_sha256": expectation_digest("geodata.row_count", args),
                    "inputs_hash": inputs_hash,
                },
            },
            {
                "id": "exp-bad-check",
                "check": "geodata.unknown_check",
                "args": {"path": "data/derived/final.json"},
            },
        ]
        write_project(workspace, project)

        with patch.dict(
            "openmapstack.expectations.EXPECTATION_CHECKS",
            {"geodata.row_count": lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("DuckDB ran in --fast"))},
        ):
            result = verify_project(workspace / "project.yaml", fast=True)
        by_name = {run.name: run for run in result.checks}
        self.assertEqual(by_name["expectation.exp-valid-attested"].result.status, "not_testable")
        self.assertEqual(by_name["expectation.exp-valid-attested"].result.data.get("code"), "skipped_fast")
        # Inexpensive declaration validation still catches invalid expectations in --fast mode.
        self.assertEqual(by_name["expectation.exp-bad-check"].result.status, "failed")
        self.assertEqual(by_name["expectation.exp-bad-check"].result.data.get("code"), "expectation_check_unsupported")

    def test_dashboard_template_builds_raster_and_vector_styles(self) -> None:
        html = DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
        # Verify the template explicitly handles raster-xyz, raster-wms, tiles-only, and vector-style basemaps.
        self.assertIn('kind === "raster-xyz" || kind === "raster-wms"', html)
        self.assertIn('type: "raster"', html)
        self.assertIn("buildStyle()", html)
        # Also verify the shipped guidance does not hardcode volatile Overture index filenames,
        # in every installed copy: each skill whose shared_references include the file.
        names = ("data-sources.md", "quickstart.md")
        skills = json.loads((REPO_ROOT / "collection.json").read_text(encoding="utf-8"))["skills"]
        copies = [f"skills/open-map-stack/references/{name}" for name in names]
        copies += [f"{skill['path']}/references/{name}" for skill in skills for name in names
                   if name in skill["shared_references"]]
        on_disk = sorted(str(path.relative_to(REPO_ROOT)) for name in names
                         for path in (REPO_ROOT / "skills").glob(f"*/references/{name}"))
        self.assertEqual(sorted(copies), on_disk)
        for rel in copies:
            self.assertNotIn("collections.parquet", (REPO_ROOT / rel).read_text(encoding="utf-8"), rel)

    def _render_findings_dashboard(
        self,
        *,
        findings_path: str = "findings.md",
        report_status: str = "passed",
        statement: str = (
            "Area covers 3.37 km² (<script>alert(1)</script> escaped), "
            "see [docs](https://example.com/spec?a=1&b=2), "
            "[xss](javascript:alert(1)), [proto](//evil.example/phish), "
            "and `**literal**`."
        ),
        embed_findings: bool = True,
    ) -> tuple[Path, str]:
        from openmapstack import findings as findings_mod
        import yaml

        workspace = _build_template_project()
        project = yaml.safe_load((workspace / "project.yaml").read_text(encoding="utf-8"))
        project["findings"] = {"schema": "openmapstack-findings/v1", "output": "findings"}
        project["outputs"]["summary_table"] = {
            "path": "data/derived/summary.csv",
            "kind": "table",
            "format": "CSV",
            "generated_by": "step1",
            "downloads": ["csv"],
            "table": {"columns": ["id", {"name": "area_m2", "unit": "m²"}]},
        }
        (workspace / "data" / "derived" / "summary.csv").write_text("id,area_m2\np1,3370000\n", encoding="utf-8")
        project["outputs"]["findings"] = {
            "path": findings_path,
            "kind": "document",
            "format": "Markdown",
            "generated_by": "step1",
        }
        write_project(workspace, project)
        report = {
            "run_id": project["runs"]["latest"]["id"],
            "status": report_status,
            "checks": [{"id": "geometry_valid", "status": report_status}],
        }
        findings_mod.write_findings(
            workspace,
            project,
            report=report,
            scope="synthetic test area",
            findings=[{
                "id": "headline_result",
                "statement": statement,
                "evidence": ["result", "summary_table"],
            }],
        )
        parsed = findings_mod.read_findings(workspace, project)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["metadata"]["schema"], "openmapstack-findings/v1")

        target = delivery_mod.targets(project)[0]
        credits_html = credits_mod.html_credits(
            credits_mod.credit_payload(project, completed_at="2026-12-03T10:00:00+00:00")
        )
        app_data = {
            "title": project["project"]["title"],
            "summary": "Template smoke test",
            "layer_groups": project["presentation"]["map"]["layer_groups"],
            "controls": project["presentation"]["controls"]["filters"],
            "basemap": project["presentation"]["map"]["basemap"],
            "layers": [],
        }
        if embed_findings:
            app_data["findings"] = parsed
        html = (
            DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
            .replace("__TITLE__", project["project"]["title"])
            .replace("__CREDITS_HTML__", credits_html)
            .replace("__VIEW_METADATA__", delivery_mod.metadata_json(workspace, project, target))
            .replace("__APP_DATA_JSON__", json.dumps(app_data).replace("<", "\\u003c"))
        )
        (workspace / "dashboard.html").write_text(html, encoding="utf-8")
        delivery_mod.write_evidence(workspace, project)
        return workspace, html

    def test_dashboard_template_renders_findings_tab_metadata_and_markdown(self) -> None:
        workspace, html = self._render_findings_dashboard()
        self.assertEqual(presentation_checks.dashboard_hooks_static(workspace).status, "passed")
        self.assertEqual(delivery_checks.evidence_matches(workspace, "dashboard").status, "passed")
        self.assertEqual(credit_checks.rendered_matches(workspace).status, "passed")
        self.assertIn('id="tab-findings"', html)
        self.assertIn('data-testid="findings"', html)

    def test_dashboard_template_findings_tab_in_browser(self) -> None:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")

        workspace, _ = self._render_findings_dashboard(
            findings_path="reports/analysis findings.md",
            report_status="failed",
        )
        fallback_workspace, _ = self._render_findings_dashboard(embed_findings=False)

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Error as exc:
                self.skipTest(f"Chromium unavailable: {exc}")
            try:
                # No network: the map library comes from the vendored copy, every other remote
                # request is refused, and a request that slips past the route fails offline.
                page = browser.new_page(viewport={"width": 1200, "height": 800}, offline=True)
                remote = MapLibraryRoute()
                page.route(EVERY_REMOTE_REQUEST, remote)
                page_errors = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.goto((workspace / "dashboard.html").as_uri(), wait_until="domcontentloaded")
                remote.assert_library_ran(self, page)
                page.click("#tab-findings")
                panel = page.locator('[data-testid="findings"]')
                self.assertTrue(panel.is_visible())

                meta_text = page.locator("#findings-meta").inner_text()
                self.assertIn("openmapstack-findings/v1", meta_text)
                self.assertIn("run-20261203-100000", meta_text)
                self.assertIn("synthetic test area", meta_text)
                self.assertIn("1 check", meta_text.lower())
                self.assertNotIn("1 checks", meta_text.lower())
                self.assertTrue(page.locator("#findings-meta .pill.err").is_visible())
                raw_link = page.locator("#findings-meta .findings-head a")
                self.assertEqual(raw_link.get_attribute("href"), "reports/analysis%20findings.md")
                self.assertIn("reports/analysis findings.md", raw_link.inner_text())

                md_html = page.locator("#findings-markdown").inner_html()
                self.assertIn("<h2>headline_result</h2>", md_html)
                self.assertNotIn("<script>", md_html)
                self.assertIn("&lt;script&gt;", md_html)
                self.assertIn("<code>**literal**</code>", md_html)
                docs_link = page.locator('#findings-markdown a:has-text("docs")')
                self.assertEqual(docs_link.get_attribute("href"), "https://example.com/spec?a=1&b=2")
                self.assertEqual(docs_link.get_attribute("rel"), "noopener noreferrer")
                self.assertEqual(page.locator('#findings-markdown a:has-text("xss")').get_attribute("href"), "#")
                self.assertEqual(page.locator('#findings-markdown a:has-text("proto")').get_attribute("href"), "#")
                # Nested findings.md writes ../data/derived/final.json; dashboard resolves it to project root
                self.assertEqual(
                    page.locator('#findings-markdown a:has-text("result")').get_attribute("href"),
                    "data/derived/final.json",
                )

                ev_text = page.locator("#findings-evidence").inner_text()
                self.assertIn("data/derived/final.json", ev_text)
                self.assertIn("data/derived/summary.csv", ev_text)
                self.assertIn("Columns: id, area_m2 (m²)", ev_text)
                self.assertNotIn("undefined", ev_text)
                self.assertIn("sha256:", ev_text)
                self.assertIn("schema: openmapstack-findings/v1", page.locator("#findings-frontmatter").text_content())

                # Without app_data.findings, the tab shows the fallback hint and hides the report card
                remote.served.clear()
                page.goto((fallback_workspace / "dashboard.html").as_uri(), wait_until="domcontentloaded")
                remote.assert_library_ran(self, page)
                page.click("#tab-findings")
                self.assertIn("No pipeline findings embedded", page.locator("#findings-meta").inner_text())
                # Both pages asked for nothing but the library and the test project's basemap.
                remote.assert_refused_only(self, "https://tiles.goplex.ee/")
                self.assertFalse(page.locator("#findings-report-card").is_visible())
                self.assertEqual(page_errors, [])
            finally:
                browser.close()

    def test_cli_verify_fast_rejects_rerun_combination(self) -> None:
        workspace = _build_template_project()
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["verify", str(workspace / "project.yaml"), "--fast", "--rerun"])
        self.assertEqual(code, 2)
        self.assertIn("--fast cannot be combined", err.getvalue())


class CheckCatalogueGuidanceTests(unittest.TestCase):
    def test_every_check_has_non_empty_summary_and_key_checks_have_fix_hints(self) -> None:
        descriptors = {d.name: d for d in api.list_checks()}
        empty = [name for name, d in descriptors.items() if not d.summary.strip()]
        self.assertEqual(empty, [], f"checks with empty summary: {empty}")
        for key in (
            "delivery.web_view_loads",
            "visual.dashboard_loads_in_browser",
            "presentation.dashboard_hooks_static",
            "credits.rendered_matches",
            "rerun.clean_execution_succeeded",
        ):
            self.assertTrue(descriptors[key].fix_hint, f"missing fix_hint for {key}")
            payload = descriptors[key].to_dict()
            self.assertEqual(payload["fix_hint"], descriptors[key].fix_hint)


class VisualFastPathTests(unittest.TestCase):
    def test_images_differ_byte_equal_fast_path_skips_png_decode(self) -> None:
        workspace = make_workspace()
        a = solid_png(workspace / "a.png", 16, 16)
        b = solid_png(workspace / "b.png", 16, 16)
        with patch("openmapstack.checks.visual.decode_png", side_effect=AssertionError("should not decode")):
            differ, fraction = visual_checks.images_differ(a, b)
        self.assertFalse(differ)
        self.assertEqual(fraction, 0.0)

    def test_images_differ_still_rejects_identical_corrupt_files(self) -> None:
        workspace = make_workspace()
        a = workspace / "bad_a.png"
        b = workspace / "bad_b.png"
        a.write_bytes(b"not a png")
        b.write_bytes(b"not a png")
        with self.assertRaises(ValueError):
            visual_checks.images_differ(a, b)


if __name__ == "__main__":
    unittest.main()
