"""A map layer's `source` names an output, that name with or without a format suffix, or override geometry (#67).

`presentation.layers_reference_outputs` resolves it from the manifest alone. It used
to be planned only for projects with a `delivery` block, so a project without one
learnt of a layer that names a source only from `qgis.layers_match_manifest`, under
PyQGIS. These tests use the reference project of the fixture evals, which has no
`delivery` block.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from openmapstack.validation import validate_project
from openmapstack.verify import verify_project

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "evals/fixtures/reference_pipeline/gen.py"
DELIVERY_GENERATOR = ROOT / "evals/fixtures/delivery/gen.py"
CHECK = "presentation.layers_reference_outputs"


class MapLayerSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="openmapstack-map-layer-source-")
        self.root = Path(self.tempdir.name) / "project"
        subprocess.run([sys.executable, str(GENERATOR), str(self.root)], check=True, capture_output=True)
        self.manifest_path = self.root / "project.yaml"
        self.manifest = yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn("delivery", self.manifest, "the fixture must stay a project without delivery")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def save(self) -> None:
        self.manifest_path.write_text(yaml.safe_dump(self.manifest, sort_keys=False), encoding="utf-8")

    @property
    def layers(self) -> list[dict]:
        return self.manifest["presentation"]["map"]["layers"]

    def validated(self) -> dict | None:
        result = validate_project(self.manifest_path)
        found = [check for check in result.checks if check.id == CHECK]
        self.assertLessEqual(len(found), 1)
        return found[0].to_dict() if found else None

    def verified(self) -> dict | None:
        plan = verify_project(self.manifest_path, fast=True)
        found = [check for check in plan.checks if check.name == CHECK]
        self.assertLessEqual(len(found), 1)
        if not found:
            return None
        return {"status": found[0].result.status, "message": found[0].result.detail, "data": found[0].result.data}

    def assert_both(self, status: str) -> tuple[dict, dict]:
        validated, verified = self.validated(), self.verified()
        self.assertIsNotNone(validated, f"validate does not plan {CHECK}")
        self.assertIsNotNone(verified, f"verify does not plan {CHECK}")
        self.assertEqual(validated["status"], status, validated)
        self.assertEqual(verified["status"], status, verified)
        return validated, verified

    def test_layers_that_name_outputs_pass_without_delivery(self) -> None:
        self.assert_both("passed")

    def test_a_layer_that_names_a_source_fails_without_delivery_and_without_qgis(self) -> None:
        self.assertIn("pois", self.manifest["sources"])
        self.layers[1]["source"] = "pois"
        self.save()
        validated, verified = self.assert_both("failed")
        self.assertEqual(validated["details"]["code"], "presentation_source_unresolved")
        self.assertEqual(verified["data"]["code"], "presentation_source_unresolved")
        self.assertIn("'pois'", validated["message"])
        self.assertEqual(validate_project(self.manifest_path).status, "failed")

    def test_a_format_variant_of_an_output_passes(self) -> None:
        self.assertNotIn("candidate_parcels_parquet", self.manifest["outputs"])
        self.layers[0]["source"] = "candidate_parcels_parquet"
        self.save()
        self.assert_both("passed")

    def test_an_override_layer_passes(self) -> None:
        self.manifest.setdefault("overrides", []).append({
            "id": "planned-roads",
            "layer": "planned_roads",
            "geometry_file": {"path": "data/overrides/planned-roads.geojson"},
        })
        self.layers.append({"source": "planned_roads", "group": "user_overrides", "semantic_role": "planned", "geometry": "line"})
        self.save()
        self.assert_both("passed")

    def test_a_browser_local_draft_layer_names_no_file_and_passes(self) -> None:
        self.layers.append({"source": "draft_edits", "group": "user_overrides", "semantic_role": "user_override",
                            "persistence": "local_storage"})
        self.save()
        self.assert_both("passed")

    def test_a_project_without_map_layers_does_not_plan_the_check(self) -> None:
        self.manifest["presentation"]["map"]["layers"] = []
        self.save()
        self.assertIsNone(self.verified())
        self.assertIsNone(self.validated())

    def test_a_name_off_the_suffix_list_must_match_the_output_key_exactly(self) -> None:
        # `_cog` is not one of the eight format suffixes, so `slope` does not resolve to `slope_cog`.
        path = self.manifest["outputs"]["candidate_parcels"]["path"]
        self.manifest["outputs"]["slope_cog"] = {**self.manifest["outputs"]["candidate_parcels"], "path": path}
        self.layers[1]["source"] = "slope"
        self.save()
        validated, verified = self.assert_both("failed")
        self.assertIn("point it at an `outputs` key written by the pipeline", validated["message"])
        self.assertIn("point it at an `outputs` key written by the pipeline", verified["message"])
        self.layers[1]["source"] = "slope_cog"
        self.save()
        self.assert_both("passed")

    def test_the_check_is_planned_at_preflight(self) -> None:
        found = [c for c in validate_project(self.manifest_path, artifacts=False).checks if c.id == CHECK]
        self.assertEqual(len(found), 1, "validate --preflight must plan the check once")


class DeliveryPlanningTests(unittest.TestCase):
    """With `delivery` the check keeps its single place in both plans and at preflight."""

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="openmapstack-map-layer-source-delivery-")
        self.root = Path(self.tempdir.name) / "project"
        subprocess.run(
            [sys.executable, str(DELIVERY_GENERATOR), str(self.root), "--targets", "qgis"], check=True, capture_output=True
        )
        self.manifest_path = self.root / "project.yaml"
        manifest = yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))
        self.assertIn("delivery", manifest)
        self.assertTrue(manifest["presentation"]["map"]["layers"], "the fixture must declare map layers")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_planned_exactly_once_in_validate_preflight_and_verify(self) -> None:
        for label, ids in (
            ("validate", [c.id for c in validate_project(self.manifest_path).checks]),
            ("validate --preflight", [c.id for c in validate_project(self.manifest_path, artifacts=False).checks]),
            ("verify", [c.name for c in verify_project(self.manifest_path, fast=True).checks]),
        ):
            with self.subTest(plan=label):
                self.assertEqual(ids.count(CHECK), 1, ids)


class MapLayerSourceCatalogueTests(unittest.TestCase):
    def test_the_check_is_listed_with_a_summary_and_a_fix_hint(self) -> None:
        import io
        import json
        from contextlib import redirect_stderr, redirect_stdout

        from openmapstack.cli import main

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["checks", "--json"]), 0, err.getvalue())
        entries = {entry["name"]: entry for entry in json.loads(out.getvalue())["checks"]}
        entry = entries[CHECK]
        self.assertTrue(entry["oracle_free"])
        self.assertIn("map layer's source", entry["summary"])
        self.assertIn("a `sources` key does not resolve", entry["fix_hint"])
        self.assertIn("`presentation.map.basemap`", entry["fix_hint"])


class MapLayerSourceGuidanceTests(unittest.TestCase):
    """The rule is stated where an agent writes map layers, in every shipped copy."""

    SPEC_COPIES = [ROOT / "skills" / skill / "references/project-spec.md" for skill in ("open-map-stack", "reproducible-gis-project")]
    QGIS_COPIES = sorted((ROOT / "skills").glob("*/references/qgis.md"))

    def test_the_project_spec_states_the_rule_beside_the_map_layers(self) -> None:
        for path in self.SPEC_COPIES:
            text = " ".join(path.read_text(encoding="utf-8").split())
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertIn(
                    "A layer's `source` names an `outputs` key, that key with one of eight format suffixes added or "
                    "removed (`_geojson`, `_parquet`, `_gpkg`, `_geoparquet`, `_fgb`, `_csv`, `_pmtiles`, `_json`), or the "
                    "`layer` of an override that has a `geometry_file`. Any other name must match an output key exactly: "
                    "a layer `slope` beside an output `slope_cog` fails. A `sources` key that names no output fails. "
                    "A remote tile or WMS background is declared as `presentation.map.basemap`, not as a layer.",
                    text,
                )
                self.assertIn("give context data such as roads or POIs a copy written by the pipeline", text)

    def test_the_guidance_names_exactly_the_suffixes_the_resolver_accepts(self) -> None:
        from openmapstack.checks.qgis import _OUTPUT_FORMAT_SUFFIXES

        self.assertEqual(len(_OUTPUT_FORMAT_SUFFIXES), 8)
        for path in [*self.SPEC_COPIES, *self.QGIS_COPIES]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertIn("one of eight format", " ".join(text.split()))
                for suffix in _OUTPUT_FORMAT_SUFFIXES:
                    self.assertIn(f"`{suffix}`", text)

    def test_qgis_reference_states_the_rule(self) -> None:
        self.assertTrue(self.QGIS_COPIES)
        for path in self.QGIS_COPIES:
            text = " ".join(path.read_text(encoding="utf-8").split())
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertIn(
                    "Each `presentation.map.layers` entry's `source` names an `outputs` key, that key with one of eight "
                    "format suffixes added or removed (`_geojson`, `_parquet`, `_gpkg`, `_geoparquet`, `_fgb`, `_csv`, "
                    "`_pmtiles`, `_json`), or the `layer` of an override that has a `geometry_file`; any other name must "
                    "match an output key exactly",
                    text,
                )


if __name__ == "__main__":
    unittest.main()
