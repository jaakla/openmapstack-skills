from __future__ import annotations

import importlib.util
import json
import random
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER_PATH = REPO_ROOT / "evals" / "run.py"
SPEC = importlib.util.spec_from_file_location("openmapstack_clean_rerun_tests", RUNNER_PATH)
assert SPEC and SPEC.loader
eval_runner = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = eval_runner
SPEC.loader.exec_module(eval_runner)

from openmapstack import rerun as openmapstack_rerun  # noqa: E402
from openmapstack.checks import rerun as rerun_assertions  # noqa: E402


class FakeValidation:
    @staticmethod
    def ok() -> bool:
        return True

    @staticmethod
    def to_dict() -> dict[str, object]:
        return {"schema": "test", "status": "passed", "checks": []}


class CleanRerunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="openmapstack-clean-rerun-test-")
        self.root = Path(self.tempdir.name)
        self.project = self.root / "original"
        self.rerun = self.root / "rerun"
        self.project.mkdir()
        self.rerun.mkdir()

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def write_manifest(
        self,
        *,
        pipeline: str = "pipeline.py",
        dependencies: list[str] | None = None,
        command: list[str] | None = None,
    ) -> None:
        implementation: dict[str, object] = {"pipeline": pipeline}
        if dependencies is not None:
            implementation["dependencies"] = dependencies
        if command is not None:
            implementation = {"command": command}
            if dependencies is not None:
                implementation["dependencies"] = dependencies
        manifest = {"runtime": {"implementation": implementation}}
        (self.project / "project.yaml").write_text(
            yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
        )

    def test_clean_workspace_preserves_only_inputs_entrypoint_and_declared_dependencies(self) -> None:
        self.write_manifest(dependencies=["config.json"])
        (self.project / "pipeline.py").write_text(
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            "assert (root / 'config.json').is_file()\n"
            "assert (root / 'data/source/input.txt').is_file()\n"
            "(root / 'rebuilt.txt').write_text('rebuilt')\n",
            encoding="utf-8",
        )
        (self.project / "config.json").write_text("{}\n", encoding="utf-8")
        for relative in (
            "data/source/input.txt",
            "data/overrides/override.geojson",
            "data/derived/stale.json",
            "validation/latest-report.json",
            "runs/old.json",
            "prompt.md",
            "project.qgz",
        ):
            path = self.project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("stale\n", encoding="utf-8")

        with patch.object(openmapstack_rerun, "validate_project", return_value=FakeValidation()):
            evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)

        self.assertEqual(evidence["status"], "passed", evidence)
        self.assertTrue((self.rerun / "rebuilt.txt").is_file())
        self.assertEqual(
            evidence["preserved_paths"],
            ["config.json", "data/overrides", "data/source", "pipeline.py", "project.yaml"],
        )
        for excluded in (
            "data/derived/stale.json",
            "validation/latest-report.json",
            "runs/old.json",
            "prompt.md",
            "project.qgz",
        ):
            self.assertFalse((self.rerun / excluded).exists(), excluded)

    def test_readme_is_carried_as_documentation_not_as_an_immutable_input(self) -> None:
        # A validated live project failed its clean rerun only because the
        # rerun copy had no README and artifact validation warned about it.
        self.write_manifest()
        (self.project / "README.md").write_text("# Project\n", encoding="utf-8")
        (self.project / "pipeline.py").write_text(
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            "assert (root / 'README.md').read_text() == '# Project\\n'\n"
            "(root / 'README.md').write_text('# Regenerated\\n')\n",
            encoding="utf-8",
        )

        with patch.object(openmapstack_rerun, "validate_project", return_value=FakeValidation()):
            evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)

        self.assertEqual(evidence["status"], "passed", evidence)
        self.assertNotIn("README.md", evidence["preserved_paths"])
        self.assertEqual((self.rerun / "README.md").read_text(encoding="utf-8"), "# Regenerated\n")

    def test_missing_canonical_entrypoint_is_a_graded_rerun_failure(self) -> None:
        self.write_manifest(pipeline="missing.py")
        evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)
        self.assertEqual(evidence["status"], "failed")
        self.assertEqual(evidence["stage"], "preparation")
        self.assertIn("canonical pipeline does not exist", evidence["error"])
        assertion = rerun_assertions.clean_execution_succeeded(self.project, str(self.rerun))
        self.assertEqual(assertion.status, "failed")

    def test_missing_declared_dependency_fails_before_execution(self) -> None:
        self.write_manifest(dependencies=["missing-config.json"])
        (self.project / "pipeline.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)
        self.assertEqual(evidence["stage"], "preparation")
        self.assertIn("declared clean-rerun dependency does not exist", evidence["error"])
        self.assertNotIn("execution", evidence)

    def test_pipeline_that_only_reuses_existing_output_fails_clean_rerun(self) -> None:
        self.write_manifest()
        stale = self.project / "data/derived/result.json"
        stale.parent.mkdir(parents=True)
        stale.write_text('{"result": "looks valid"}\n', encoding="utf-8")
        (self.project / "pipeline.py").write_text(
            "from pathlib import Path\n"
            "output = Path(__file__).resolve().parent / 'data/derived/result.json'\n"
            "raise SystemExit(0 if output.exists() else 9)\n",
            encoding="utf-8",
        )
        evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)
        self.assertEqual(evidence["status"], "failed")
        self.assertEqual(evidence["stage"], "canonical_execution")
        self.assertEqual(evidence["execution"]["returncode"], 9)
        self.assertFalse((self.rerun / "data/derived/result.json").exists())

    def test_pipeline_that_mutates_immutable_source_fails_clean_rerun(self) -> None:
        self.write_manifest()
        source_file = self.project / "data/source/input.txt"
        source_file.parent.mkdir(parents=True)
        source_file.write_text("original\n", encoding="utf-8")
        (self.project / "pipeline.py").write_text(
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            "(root / 'data/source/input.txt').write_text('mutated by pipeline\\n')\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        with patch.object(openmapstack_rerun, "validate_project", return_value=FakeValidation()):
            evidence = eval_runner.perform_clean_rerun(self.project, self.rerun, 10)
        self.assertEqual(evidence["status"], "failed", evidence)
        self.assertEqual(evidence["stage"], "source_integrity")
        self.assertIn("data/source/input.txt", evidence["mutated_source_files"])
        assertion = rerun_assertions.clean_execution_succeeded(self.project, str(self.rerun))
        self.assertEqual(assertion.status, "failed")

    def test_command_cannot_escape_to_eval_generator(self) -> None:
        self.write_manifest(command=["python3", "../../evals/fixtures/reference_pipeline/gen.py"])
        evidence = eval_runner.perform_clean_rerun(
            self.project,
            self.rerun,
            10,
            forbidden_fragments=eval_runner.eval_forbidden_rerun_fragments(),
        )
        self.assertEqual(evidence["stage"], "preparation")
        self.assertIn("excluded machinery", evidence["error"])

    def test_case005_reruns_the_generated_canonical_pipeline(self) -> None:
        case_dir = REPO_ROOT / "evals/cases/005-reproducible-rerun"
        result = eval_runner.run_case(case_dir, "fixture", timeout_s=30)
        self.assertEqual(result["status"], "passed", result)
        self.assertIsNone(result["rerun_generator"])
        clean_rerun = result["clean_rerun"]
        self.assertEqual(clean_rerun["status"], "passed", clean_rerun)
        self.assertEqual(clean_rerun["command"][1], "pipeline.py")
        self.assertNotIn("reference_pipeline", json.dumps(clean_rerun["command"]))
        self.assertNotIn("data/derived", clean_rerun["preserved_paths"])


class RerunNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="openmapstack-rerun-normalize-test-")
        self.original = Path(self.tempdir.name) / "original"
        self.rerun = Path(self.tempdir.name) / "rerun"
        self.original.mkdir()
        self.rerun.mkdir()

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def write_json_pair(self, relative: str, original: object, rerun: object) -> None:
        for root, value in ((self.original, original), (self.rerun, rerun)):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value), encoding="utf-8")

    def test_geojson_feature_order_ring_representation_and_declared_timestamp_are_normalized(self) -> None:
        feature_a = {
            "type": "Feature",
            "properties": {"id": "a", "generated_at": "first"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 0]]],
            },
        }
        feature_b = {
            "type": "Feature",
            "properties": {"id": "b"},
            "geometry": {"type": "Point", "coordinates": [3, 4]},
        }
        rerun_a = {
            "type": "Feature",
            "properties": {"generated_at": "second", "id": "a"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[2, 2], [2, 0], [0, 0], [2, 2]]],
            },
        }
        self.write_json_pair(
            "data/result.geojson",
            {"type": "FeatureCollection", "features": [feature_a, feature_b]},
            {"type": "FeatureCollection", "features": [feature_b, rerun_a]},
        )
        result = rerun_assertions.outputs_semantically_equal(
            self.original,
            str(self.rerun),
            ["data/result.geojson"],
            ignored_fields=["generated_at"],
        )
        self.assertEqual(result.status, "passed", result.detail)

    def write_geopackage(
        self, root: Path, *, last_change: str, name: str = "P1", geometry_type: str = "POLYGON"
    ) -> None:
        import sqlite3

        path = root / "candidates.gpkg"
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT, srs_id INTEGER,"
                " min_x REAL, min_y REAL, max_x REAL, max_y REAL, last_change TEXT)"
            )
            connection.execute(
                "INSERT INTO gpkg_contents VALUES ('candidates', 'features', 3301, 0, 0, 1, 1, ?)", (last_change,)
            )
            connection.execute(
                "CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT,"
                " geometry_type_name TEXT, srs_id INTEGER, z INTEGER, m INTEGER)"
            )
            connection.execute(
                "INSERT INTO gpkg_geometry_columns VALUES ('candidates', 'geom', ?, 3301, 0, 0)", (geometry_type,)
            )
            connection.execute("CREATE TABLE candidates (fid INTEGER PRIMARY KEY, id TEXT, geom BLOB)")
            connection.execute("INSERT INTO candidates VALUES (1, ?, ?)", (name, b"GP\x00\x01"))
        connection.close()

    def test_geopackage_write_timestamp_is_not_a_semantic_change(self) -> None:
        # A live 001 rebuild differed from the delivered GeoPackage only in
        # gpkg_contents.last_change, and a byte hash called it changed.
        self.write_geopackage(self.original, last_change="2026-09-24T13:14:45.510Z")
        self.write_geopackage(self.rerun, last_change="2026-09-24T13:16:29.794Z")
        result = rerun_assertions.outputs_semantically_equal(self.original, str(self.rerun), ["candidates.gpkg"])
        self.assertEqual(result.status, "passed", result.detail)

    def test_geopackage_feature_change_fails(self) -> None:
        self.write_geopackage(self.original, last_change="t1")
        self.write_geopackage(self.rerun, last_change="t1", name="P2")
        result = rerun_assertions.outputs_semantically_equal(self.original, str(self.rerun), ["candidates.gpkg"])
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data["code"], "output_semantically_changed")

    def test_geopackage_metadata_change_fails_with_identical_rows(self) -> None:
        # Review feedback: rows alone miss a geometry type, column or CRS change.
        self.write_geopackage(self.original, last_change="t1")
        self.write_geopackage(self.rerun, last_change="t2", geometry_type="MULTIPOLYGON")
        result = rerun_assertions.outputs_semantically_equal(self.original, str(self.rerun), ["candidates.gpkg"])
        self.assertEqual(result.status, "failed", result.detail)

    def test_semantically_changed_output_fails(self) -> None:
        self.write_json_pair("result.json", {"count": 3}, {"count": 4})
        result = rerun_assertions.outputs_semantically_equal(
            self.original, str(self.rerun), ["result.json"]
        )
        self.assertEqual(result.status, "failed")

    def test_byte_stability_passes_fails_and_reports_missing_output(self) -> None:
        original = self.original / "result.bin"
        rerun = self.rerun / "result.bin"
        original.write_bytes(b"same")
        rerun.write_bytes(b"same")
        result = rerun_assertions.outputs_hash_stable(
            self.original, str(self.rerun), ["result.bin"]
        )
        self.assertEqual(result.status, "passed")

        rerun.write_bytes(b"changed")
        result = rerun_assertions.outputs_hash_stable(
            self.original, str(self.rerun), ["result.bin"]
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data.get("code"), "output_hash_changed")

        rerun.unlink()
        result = rerun_assertions.outputs_hash_stable(
            self.original, str(self.rerun), ["result.bin"]
        )
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data.get("code"), "output_missing")

    def test_chat_dependency_positive_negative_and_undeclared(self) -> None:
        manifest = {
            "runtime": {
                "implementation": {
                    "pipeline": "pipeline.py",
                    "dependencies": ["config.txt"],
                }
            }
        }
        (self.original / "project.yaml").write_text(
            yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
        )
        (self.original / "pipeline.py").write_text("print('offline')\n", encoding="utf-8")
        (self.original / "config.txt").write_text("deterministic=true\n", encoding="utf-8")
        result = rerun_assertions.no_chat_dependency(self.original)
        self.assertEqual(result.status, "passed")

        (self.original / "config.txt").write_text("chat_history=state.json\n", encoding="utf-8")
        result = rerun_assertions.no_chat_dependency(self.original)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.data.get("code"), "chat_dependency_found")

        (self.original / "project.yaml").write_text("runtime: {}\n", encoding="utf-8")
        result = rerun_assertions.no_chat_dependency(self.original)
        self.assertEqual(result.status, "not_testable")
        self.assertEqual(result.data.get("code"), "dependencies_undeclared")

    def test_validation_timestamps_hashes_and_order_are_ignored_but_status_is_not(self) -> None:
        base_checks = [
            {"id": "geometry_valid", "status": "passed", "count": 3},
            {"id": "crs_known", "status": "passed", "actual": "EPSG:3301"},
        ]
        original = {
            "status": "passed",
            "run_id": "run-one",
            "started_at": "2026-01-01T00:00:00Z",
            "outputs_hash": "sha256:one",
            "checks": base_checks,
        }
        rerun = {
            "status": "passed",
            "run_id": "run-two",
            "started_at": "2026-02-01T00:00:00Z",
            "outputs_hash": "sha256:two",
            "checks": [dict(check) for check in reversed(base_checks)],
        }
        self.write_json_pair("validation/latest-report.json", original, rerun)
        result = rerun_assertions.validation_report_reproducible(
            self.original, str(self.rerun)
        )
        self.assertEqual(result.status, "passed", result.detail)

        rerun["checks"][0]["status"] = "failed"
        self.write_json_pair("validation/latest-report.json", original, rerun)
        result = rerun_assertions.validation_report_reproducible(
            self.original, str(self.rerun)
        )
        self.assertEqual(result.status, "failed")

    def test_outputs_semantically_equal_byte_equal_fast_path_skips_snapshot(self) -> None:
        small = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"id": 1}, "geometry": None}]}
        large = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"id": idx, "pad": "x" * 100},
                    "geometry": {"type": "Point", "coordinates": [idx, idx + 1]},
                }
                for idx in range(700)
            ],
        }
        self.write_json_pair("small.geojson", small, small)
        self.write_json_pair("large.geojson", large, large)
        self.assertGreater((self.original / "large.geojson").stat().st_size, rerun_assertions._BYTE_COMPARE_CHUNK_SIZE)

        with patch.object(
            rerun_assertions,
            "_semantic_snapshot",
            side_effect=AssertionError("snapshot must not run on byte-identical outputs"),
        ):
            result = rerun_assertions.outputs_semantically_equal(
                self.original, str(self.rerun), ["small.geojson", "large.geojson"]
            )
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(result.detail, "all 2 outputs are semantically equal across the clean rerun")

    def test_outputs_semantically_equal_different_bytes_uses_full_comparison(self) -> None:
        # Different bytes (reordered keys), semantically equal: must run full snapshot and pass.
        (self.original / "reordered.json").write_text('{"a":1,"b":2}\n', encoding="utf-8")
        (self.rerun / "reordered.json").write_text('{"b":2,"a":1}\n', encoding="utf-8")
        with patch.object(
            rerun_assertions, "_semantic_snapshot", wraps=rerun_assertions._semantic_snapshot
        ) as snapshot_spy:
            result = rerun_assertions.outputs_semantically_equal(
                self.original, str(self.rerun), ["reordered.json"]
            )
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(snapshot_spy.call_count, 2)

        # Equal byte length exceeding one chunk, differing only near the end: must run full snapshot and fail.
        padding = "a" * (rerun_assertions._BYTE_COMPARE_CHUNK_SIZE + 512)
        self.write_json_pair("late_diff.json", {"pad": padding, "tail": "1"}, {"pad": padding, "tail": "2"})
        self.assertEqual(
            (self.original / "late_diff.json").stat().st_size,
            (self.rerun / "late_diff.json").stat().st_size,
        )
        with patch.object(
            rerun_assertions, "_semantic_snapshot", wraps=rerun_assertions._semantic_snapshot
        ) as snapshot_spy:
            result = rerun_assertions.outputs_semantically_equal(
                self.original, str(self.rerun), ["late_diff.json"]
            )
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(snapshot_spy.call_count, 2)

    def test_tables_semantically_equal_byte_equal_fast_path_skips_snapshot(self) -> None:
        small_csv = "id,value\n1,10\n2,20\n"
        large_csv = "id,value,note\n" + "".join(f"{idx},{idx * 2},{'z' * 80}\n" for idx in range(1000))
        for root in (self.original, self.rerun):
            (root / "small.csv").write_text(small_csv, encoding="utf-8")
            (root / "large.csv").write_text(large_csv, encoding="utf-8")
        self.assertGreater((self.original / "large.csv").stat().st_size, rerun_assertions._BYTE_COMPARE_CHUNK_SIZE)

        with patch.object(
            rerun_assertions,
            "_table_snapshot",
            side_effect=AssertionError("table snapshot must not run on byte-identical tables"),
        ):
            result = rerun_assertions.tables_semantically_equal(
                self.original, str(self.rerun), ["small.csv", "large.csv"]
            )
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(result.detail, "all 2 tables hold the same values across the clean rerun")

    def test_tables_semantically_equal_different_bytes_uses_full_comparison(self) -> None:
        # Different bytes (reordered rows), semantically equal: must run full snapshot and pass.
        (self.original / "reordered.csv").write_text("id,value\n1,10\n2,20\n", encoding="utf-8")
        (self.rerun / "reordered.csv").write_text("id,value\n2,20\n1,10\n", encoding="utf-8")
        with patch.object(
            rerun_assertions, "_table_snapshot", wraps=rerun_assertions._table_snapshot
        ) as snapshot_spy:
            result = rerun_assertions.tables_semantically_equal(
                self.original, str(self.rerun), ["reordered.csv"]
            )
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(snapshot_spy.call_count, 2)

        # Equal byte length exceeding one chunk, differing only near the end: must run full snapshot and fail.
        prefix = "id,note\n" + "".join(f"{idx:04d},{'y' * 80}\n" for idx in range(900))
        (self.original / "late_diff.csv").write_text(prefix + "9999,alpha\n", encoding="utf-8")
        (self.rerun / "late_diff.csv").write_text(prefix + "9999,beta!\n", encoding="utf-8")
        self.assertEqual(
            (self.original / "late_diff.csv").stat().st_size,
            (self.rerun / "late_diff.csv").stat().st_size,
        )
        with patch.object(
            rerun_assertions, "_table_snapshot", wraps=rerun_assertions._table_snapshot
        ) as snapshot_spy:
            result = rerun_assertions.tables_semantically_equal(
                self.original, str(self.rerun), ["late_diff.csv"]
            )
        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")
        self.assertEqual(snapshot_spy.call_count, 2)

    def test_geopackage_wal_change_with_byte_identical_main_file_fails(self) -> None:
        orig_gpkg = self.original / "candidates.gpkg"
        rerun_gpkg = self.rerun / "candidates.gpkg"

        conn_orig = sqlite3.connect(orig_gpkg)
        try:
            conn_orig.execute("PRAGMA journal_mode=WAL")
            conn_orig.execute(
                "CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT, srs_id INTEGER,"
                " min_x REAL, min_y REAL, max_x REAL, max_y REAL, last_change TEXT)"
            )
            conn_orig.execute(
                "INSERT INTO gpkg_contents VALUES ('candidates', 'features', 3301, 0, 0, 1, 1, 't1')"
            )
            conn_orig.execute(
                "CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT,"
                " geometry_type_name TEXT, srs_id INTEGER, z INTEGER, m INTEGER)"
            )
            conn_orig.execute(
                "INSERT INTO gpkg_geometry_columns VALUES ('candidates', 'geom', 'POLYGON', 3301, 0, 0)"
            )
            conn_orig.execute("CREATE TABLE candidates (fid INTEGER PRIMARY KEY, id TEXT, geom BLOB)")
            conn_orig.execute("INSERT INTO candidates VALUES (1, 'P1', ?)", (b"GP\x00\x01",))
            conn_orig.commit()
            conn_orig.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn_orig.close()

        shutil.copy2(orig_gpkg, rerun_gpkg)

        conn_rerun = sqlite3.connect(rerun_gpkg)
        try:
            conn_rerun.execute("PRAGMA wal_autocheckpoint=0")
            conn_rerun.execute("UPDATE candidates SET id = 'P2' WHERE fid = 1")
            conn_rerun.commit()

            # Main .gpkg files are byte-identical while the committed update sits in the WAL sidecar.
            self.assertEqual(orig_gpkg.read_bytes(), rerun_gpkg.read_bytes())
            self.assertTrue(rerun_gpkg.with_name("candidates.gpkg-wal").is_file())

            result = rerun_assertions.outputs_semantically_equal(
                self.original, str(self.rerun), ["candidates.gpkg"]
            )
        finally:
            conn_rerun.close()

        self.assertEqual(result.status, "failed", result.detail)
        self.assertEqual(result.data.get("code"), "output_semantically_changed")

    def test_byte_equal_fast_path_skipped_for_sqlite_suffixes_and_sidecars(self) -> None:
        # Byte-identical GeoPackage with no sidecar still runs full snapshot.
        self.write_geopackage(self.original, last_change="t1")
        shutil.copy2(self.original / "candidates.gpkg", self.rerun / "candidates.gpkg")
        self.assertEqual(
            (self.original / "candidates.gpkg").read_bytes(),
            (self.rerun / "candidates.gpkg").read_bytes(),
        )
        with patch.object(
            rerun_assertions, "_semantic_snapshot", wraps=rerun_assertions._semantic_snapshot
        ) as snapshot_spy:
            result = rerun_assertions.outputs_semantically_equal(
                self.original, str(self.rerun), ["candidates.gpkg"]
            )
        self.assertEqual(result.status, "passed", result.detail)
        self.assertEqual(snapshot_spy.call_count, 2)

        # Every guarded SQLite suffix (case-insensitive) declines the byte-equal shortcut.
        for filename in ("a.gpkg", "A.GPKG", "b.sqlite", "c.sqlite3", "d.db"):
            left = self.original / filename
            right = self.rerun / filename
            left.write_bytes(b"same-bytes")
            right.write_bytes(b"same-bytes")
            self.assertFalse(rerun_assertions._files_byte_equal(left, right), filename)

        # A -wal or -journal sidecar next to either file disables the shortcut for outputs and tables.
        for sidecar_suffix in ("-wal", "-journal"):
            for sidecar_root in (self.original, self.rerun):
                geojson_name = f"out_{sidecar_suffix}_{sidecar_root.name}.geojson"
                csv_name = f"tbl_{sidecar_suffix}_{sidecar_root.name}.csv"
                payload = {"type": "FeatureCollection", "features": []}
                self.write_json_pair(geojson_name, payload, payload)
                for root in (self.original, self.rerun):
                    (root / csv_name).write_text("id,val\n1,2\n", encoding="utf-8")

                (sidecar_root / f"{geojson_name}{sidecar_suffix}").write_bytes(b"sidecar")
                (sidecar_root / f"{csv_name}{sidecar_suffix}").write_bytes(b"sidecar")

                with patch.object(
                    rerun_assertions, "_semantic_snapshot", wraps=rerun_assertions._semantic_snapshot
                ) as out_spy:
                    out_res = rerun_assertions.outputs_semantically_equal(
                        self.original, str(self.rerun), [geojson_name]
                    )
                self.assertEqual(out_res.status, "passed", out_res.detail)
                self.assertEqual(out_spy.call_count, 2)

                with patch.object(
                    rerun_assertions, "_table_snapshot", wraps=rerun_assertions._table_snapshot
                ) as tbl_spy:
                    tbl_res = rerun_assertions.tables_semantically_equal(
                        self.original, str(self.rerun), [csv_name]
                    )
                self.assertEqual(tbl_res.status, "passed", tbl_res.detail)
                self.assertEqual(tbl_spy.call_count, 2)

    def test_byte_identical_malformed_files_pass_and_differing_malformed_are_not_testable(self) -> None:
        # Identical malformed GeoJSON passes without normalization.
        for root in (self.original, self.rerun):
            (root / "bad.geojson").write_text("{not valid json", encoding="utf-8")
        same_bad_geo = rerun_assertions.outputs_semantically_equal(
            self.original, str(self.rerun), ["bad.geojson"]
        )
        self.assertEqual(same_bad_geo.status, "passed", same_bad_geo.detail)

        # Differing malformed GeoJSON attempts normalization and reports not_testable(normalize_error).
        (self.rerun / "bad.geojson").write_text("{still not valid json", encoding="utf-8")
        diff_bad_geo = rerun_assertions.outputs_semantically_equal(
            self.original, str(self.rerun), ["bad.geojson"]
        )
        self.assertEqual(diff_bad_geo.status, "not_testable", diff_bad_geo.detail)
        self.assertEqual(diff_bad_geo.data.get("code"), "normalize_error")

        # Identical empty CSV passes without normalization.
        for root in (self.original, self.rerun):
            (root / "empty.csv").write_text("", encoding="utf-8")
        same_empty_csv = rerun_assertions.tables_semantically_equal(
            self.original, str(self.rerun), ["empty.csv"]
        )
        self.assertEqual(same_empty_csv.status, "passed", same_empty_csv.detail)

        # Differing malformed/empty tables attempt normalization and report not_testable(normalize_error).
        (self.rerun / "empty.csv").write_text("id\n1\n", encoding="utf-8")
        diff_empty_csv = rerun_assertions.tables_semantically_equal(
            self.original, str(self.rerun), ["empty.csv"]
        )
        self.assertEqual(diff_empty_csv.status, "not_testable", diff_empty_csv.detail)
        self.assertEqual(diff_empty_csv.data.get("code"), "normalize_error")

        (self.original / "bad_table.json").write_text("{bad 1", encoding="utf-8")
        (self.rerun / "bad_table.json").write_text("{bad 2", encoding="utf-8")
        diff_bad_table = rerun_assertions.tables_semantically_equal(
            self.original, str(self.rerun), ["bad_table.json"]
        )
        self.assertEqual(diff_bad_table.status, "not_testable", diff_bad_table.detail)
        self.assertEqual(diff_bad_table.data.get("code"), "normalize_error")


def _canonical_ring_reference(coordinates: list[Any]) -> list[Any]:
    if not coordinates:
        return []
    points = [rerun_assertions._normalize_json(point, set()) for point in coordinates]
    if len(points) > 1 and points[0] == points[-1]:
        points = points[:-1]
    if not points:
        return []
    rotations: list[list[Any]] = []
    for sequence in (points, list(reversed(points))):
        rotations.extend(sequence[index:] + sequence[:index] for index in range(len(sequence)))
    canonical = min(rotations, key=rerun_assertions._stable_json)
    return canonical + [canonical[0]]


class CanonicalRingTests(unittest.TestCase):
    def assertMatchesReference(self, ring: list[Any], msg: str | None = None) -> None:
        expected = _canonical_ring_reference(ring)
        actual = rerun_assertions._canonical_ring(ring)
        self.assertEqual(actual, expected, msg or f"ring={ring!r}")
        self.assertEqual([type(item) for item in actual], [type(item) for item in expected], msg or f"ring={ring!r}")

    def test_matches_reference_on_edge_and_structured_rings(self) -> None:
        base_ring = [[0, 0], [2, 0], [2, 2], [1, 3], [0, 2]]
        rotations = [base_ring[i:] + base_ring[:i] for i in range(len(base_ring))]
        reversed_base = list(reversed(base_ring))
        reversed_rotations = [reversed_base[i:] + reversed_base[:i] for i in range(len(reversed_base))]

        cases: list[list[Any]] = [
            # Empty, one-point, two-point (closed and unclosed)
            [],
            [[1, 2]],
            [[1, 2], [1, 2]],
            [[0, 0], [1, 1]],
            [[1, 1], [0, 0]],
            [[0, 0], [1, 1], [0, 0]],
            [[1, 1], [0, 0], [1, 1]],
            # Repeated vertices and periodic rings (closed and unclosed)
            [[0, 0], [0, 0], [0, 0]],
            [[1, 0], [0, 0], [1, 0], [0, 0]],
            [[0, 0], [1, 0], [0, 0], [1, 0], [0, 0]],
            [[2, 1], [0, 0], [0, 0], [2, 1], [0, 0]],
            [[2, 1], [0, 0], [0, 0], [2, 1], [0, 0], [2, 1]],
            # Negative, -0.0, and mixed int/float coordinates
            [[-0.0, 0.0], [0, -0.0], [-1, 1.0], [-1.0, 1]],
            [[-10, -1], [-1, -10], [1, 10], [10, 1], [1.0, 10.0], [-10, -1]],
            [[1, 2], [1.0, 2.0], [1, 2.0], [1.0, 2]],
            [[1e-12, -1e-12], [1e-13, -1e-13], [0, 0.0]],
            # Prefix-like JSON keys, chars sorting before ",", mixed dimensions, tie-breaking
            [1, 10, 100, 1.0, 1.5, -1, -10, 0, 0.0],
            ["", " ", "!", "a", "a ", "a!", "a,", "a,b", "b", '"', "\\"],
            [[0, 0], [0, 0, 0], [0, 0, -1], [0, 0, 1]],
            [{"b": 2, "a": 1}, {"a": 1, "b": 2}, {"a": 1}],
            [(0, 0), [0, 0], (1, 0), [1, 0]],
            [[0, 0], (0, 0), [1, 0], (1, 0)],
        ]
        # Add all forward and reversed rotations, both unclosed and closed
        for ring in rotations + reversed_rotations:
            cases.append(ring)
            cases.append(ring + [ring[0]])

        for case in cases:
            self.assertMatchesReference(case)

        # All rotations (forward and reversed, closed and unclosed) of base_ring must canonicalise identically.
        expected_base = _canonical_ring_reference(base_ring)
        for ring in rotations + reversed_rotations:
            self.assertEqual(rerun_assertions._canonical_ring(ring), expected_base)
            self.assertEqual(rerun_assertions._canonical_ring(ring + [ring[0]]), expected_base)

    def test_matches_reference_on_seeded_random_rings(self) -> None:
        rng = random.Random(157)
        # 2,000+ small-integer rings where ties and repeated vertices are common
        for idx in range(2200):
            length = rng.randint(1, 18)
            if idx % 5 == 0 and length >= 2:
                half = [[rng.randint(-1, 1), rng.randint(-1, 1)] for _ in range(max(1, length // 2))]
                ring = half * 2
            else:
                bound = 2 if idx % 2 == 0 else 4
                ring = [[rng.randint(-bound, bound), rng.randint(-bound, bound)] for _ in range(length)]
            if rng.random() < 0.5:
                ring = ring + [ring[0]]
            self.assertMatchesReference(ring, f"small-int trial {idx}")

        # 500 rings with negative and mixed int/float coordinates
        mixed_pool: list[int | float] = [-10, -1, -1.0, -0.5, -0.0, 0, 0.0, 0.5, 1, 1.0, 10, 10.0]
        for idx in range(500):
            length = rng.randint(1, 14)
            ring = [[rng.choice(mixed_pool), rng.choice(mixed_pool)] for _ in range(length)]
            if rng.random() < 0.5:
                ring = ring + [ring[0]]
            self.assertMatchesReference(ring, f"mixed-num trial {idx}")

    def test_least_rotation_index_returns_smallest_index_on_periodic_and_equal_sequences(self) -> None:
        cases = [
            ([], 0),
            (["a,"], 0),
            (["a,", "a,", "a,", "a,"], 0),
            (["a,", "b,", "a,", "b,"], 0),
            (["b,", "a,", "b,", "a,"], 1),
            (["c,", "b,", "a,", "c,", "b,", "a,"], 2),
            (["b,", "a,", "a,", "b,", "a,", "a,"], 1),
            (["b,", "b,", "a,", "b,", "b,", "a,", "b,", "b,", "a,"], 2),
        ]
        for seq, expected in cases:
            with self.subTest(seq=seq):
                self.assertEqual(rerun_assertions._least_rotation_index(seq), expected)

    def test_canonical_ring_tie_breaking_preserves_tuple_and_list_order_after_normalize_json(self) -> None:
        # _normalize_json only recurses into dicts and lists, so tuple coordinates
        # passed in-memory reach _canonical_ring intact.
        polygon = {"type": "Polygon", "coordinates": [[[0, 0], (0, 0)]]}
        normalized = rerun_assertions._normalize_json(polygon, set())
        expected_ring = _canonical_ring_reference([[0, 0], (0, 0)])
        self.assertEqual(normalized["coordinates"][0], expected_ring)
        self.assertEqual(
            [type(item) for item in normalized["coordinates"][0]],
            [type(item) for item in expected_ring],
        )

        for ring in (
            [[0, 0], (0, 0)],
            [(0, 0), [0, 0]],
            [[1, 1], [0, 0], [1, 1], (0, 0)],
        ):
            self.assertMatchesReference(ring)

    def test_canonical_ring_5000_vertices_performance(self) -> None:
        rng = random.Random(157000)
        vertices = [[round(rng.uniform(-180.0, 180.0), 6), round(rng.uniform(-90.0, 90.0), 6)] for _ in range(5000)]
        closed_ring = vertices + [vertices[0]]

        started = time.perf_counter()
        canonical = rerun_assertions._canonical_ring(closed_ring)
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 1.0, f"5,000-vertex ring took {elapsed:.3f}s (limit 1.0s)")
        self.assertEqual(len(canonical), 5001)
        self.assertEqual(canonical[0], canonical[-1])

        rotated_reversed = list(reversed(vertices[1234:] + vertices[:1234]))
        self.assertEqual(rerun_assertions._canonical_ring(rotated_reversed), canonical)


if __name__ == "__main__":
    unittest.main()
