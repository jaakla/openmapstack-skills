"""`qgis.layer_ids_survive_load` and `qgis.layer_tree_resolves` (issue 236).

QGIS keeps a layer id read from a project file only when it is longer than
ten characters. A shorter id is replaced on load and the layer tree, which
still names the id in the file, then shows no layer.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
import zipfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

from openmapstack import api
from openmapstack.checks import qgis as qgis_checks
from openmapstack.cli import main
from tests.evals.helpers import make_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]

GEOJSON = json.dumps({
    "type": "FeatureCollection",
    "features": [{"type": "Feature", "properties": {"name": "a"},
                  "geometry": {"type": "Polygon", "coordinates": [[[26.7, 58.3], [26.8, 58.3], [26.8, 58.4], [26.7, 58.3]]]}}],
})
SRS = ('<spatialrefsys><authid>EPSG:4326</authid><srid>4326</srid><description>WGS 84</description>'
       '<proj4>+proj=longlat +datum=WGS84 +no_defs</proj4><geographicflag>true</geographicflag></spatialrefsys>')


def qgs(layers: list[tuple[str | None, str]], tree: list[str], extra: str = "") -> str:
    """A minimal project: `layers` are (id text or None for no <id>, layer name), `tree` the tree entry ids."""
    nodes = "".join(f'<layer-tree-layer id="{tree_id}" name="{tree_id}" checked="Qt::Checked"/>' for tree_id in tree)
    maplayers = "".join(
        '<maplayer type="vector" geometry="Polygon">'
        + ("" if layer_id is None else f"<id>{layer_id}</id>")
        + f"<layername>{name}</layername><datasource>./zones.geojson</datasource>"
        f'<provider encoding="UTF-8">ogr</provider><srs>{SRS}</srs>'
        '<renderer-v2 type="singleSymbol"><symbols><symbol name="0" type="fill"><layer class="SimpleFill"/></symbol></symbols></renderer-v2>'
        "</maplayer>"
        for layer_id, name in layers
    )
    return (f'<qgis version="3.44.0"><projectCrs>{SRS}</projectCrs>'
            '<properties><SpatialRefSys><ProjectionsEnabled type="int">1</ProjectionsEnabled></SpatialRefSys></properties>'
            f'<layer-tree-group name=""><layer-tree-group name="Analysis">{nodes}</layer-tree-group></layer-tree-group>'
            f"<projectlayers>{maplayers}</projectlayers>{extra}</qgis>")


def project(layers: list[tuple[str | None, str]], tree: list[str], *, suffix: str = ".qgz", extra: str = "") -> Path:
    workspace = make_workspace()
    (workspace / "zones.geojson").write_text(GEOJSON, encoding="utf-8")
    xml = qgs(layers, tree, extra)
    if suffix == ".qgz":
        with zipfile.ZipFile(workspace / "project.qgz", "w") as archive:
            archive.writestr("project.qgs", xml)
    else:
        (workspace / "project.qgs").write_text(xml, encoding="utf-8")
    return workspace


@contextmanager
def without_pyqgis():
    """Make `import qgis.core` fail, and put back only these two entries afterwards.

    `patch.dict(sys.modules, ...)` would also drop every module first imported
    inside the block, and an extension module cannot be loaded twice.
    """
    missing = object()
    before = {name: sys.modules.get(name, missing) for name in ("qgis", "qgis.core")}
    sys.modules["qgis"] = sys.modules["qgis.core"] = None
    try:
        yield
    finally:
        for name, module in before.items():
            if module is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def outcome(result) -> tuple[str, str | None]:
    return result.status, result.data.get("code")


class StaticLayerIdTests(unittest.TestCase):
    """The rule read from the document; no QGIS needed."""

    def check(self, workspace: Path, path: str = "project.qgz"):
        return qgis_checks.layer_ids_survive_load(workspace, path=path)

    def test_bare_one_word_id_fails_and_the_same_project_with_a_kept_id_passes(self) -> None:
        failing = self.check(project([("slope", "Slope")], ["slope"]))
        self.assertEqual(outcome(failing), ("failed", "layer_id_too_short"))
        self.assertEqual(failing.data["replaced"], ["slope"])
        self.assertIn("slope_layer", failing.detail)
        passing = self.check(project([("slope_layer", "Slope")], ["slope_layer"]))
        self.assertEqual(outcome(passing), ("passed", None), passing.detail)

    def test_the_boundary_is_ten_characters_and_nothing_else_matters(self) -> None:
        for layer_id, kept in (
            ("xxxxxxxxxx", False), ("xxxxxxxxxxx", True),          # 10 and 11 letters
            ("candidates", False), ("abcd_efghi", False), ("abcd_efghij", True),
            ("1234567890", False), ("12345678901", True),
            ("SLOPELAYER", False), ("slope-layer", True), ("slope.layer", True),
            ("kõrgusõõõõ", False), ("kõrgusõõõõõ", True),          # characters, not bytes
        ):
            with self.subTest(layer_id=layer_id):
                result = self.check(project([(layer_id, "Layer")], [layer_id]))
                self.assertEqual(result.status == "passed", kept, result.detail)
                if not kept:
                    self.assertEqual(result.data["code"], "layer_id_too_short")

    def test_length_is_counted_in_utf16_units_as_qgis_counts_it(self) -> None:
        globe = "\U0001F5FA"  # outside the basic plane: two UTF-16 units each
        self.assertEqual(outcome(self.check(project([(globe * 5, "Layer")], [globe * 5]))), ("failed", "layer_id_too_short"))
        self.assertEqual(self.check(project([(globe * 6, "Layer")], [globe * 6])).status, "passed")
        self.assertEqual(outcome(self.check(project([("õ" * 6, "Layer")], ["õ" * 6]))), ("failed", "layer_id_too_short"))

    def test_missing_empty_or_blank_id_is_replaced(self) -> None:
        for label, layer_id in (("missing", None), ("empty", ""), ("blank", " " * 12)):
            with self.subTest(label=label):
                result = self.check(project([(layer_id, "Layer")], ["candidates_layer"]))
                self.assertEqual(outcome(result), ("failed", "layer_id_too_short"))

    def test_white_space_around_an_id_is_part_of_it_so_the_tree_entry_does_not_match(self) -> None:
        result = self.check(project([("\n  slope_layer\n", "Slope")], ["slope_layer"]))
        self.assertEqual(outcome(result), ("failed", "layer_tree_unresolved"))
        self.assertEqual(result.data["unresolved"], ["slope_layer"])
        # Padded to eleven characters QGIS keeps the id; the tree entry still names another text.
        result = self.check(project([("slope      ", "Slope")], ["slope"]))
        self.assertEqual(outcome(result), ("failed", "layer_tree_unresolved"))

    def test_each_layer_is_judged_on_its_own(self) -> None:
        result = self.check(project([("candidates_layer", "Candidates"), ("roads", "Roads")],
                                    ["candidates_layer", "roads"]))
        self.assertEqual(outcome(result), ("failed", "layer_id_too_short"))
        self.assertEqual(result.data["replaced"], ["roads"])

    def test_tree_entry_that_names_no_layer_fails(self) -> None:
        result = self.check(project([("candidates_layer", "Candidates")], ["candidates_layer", "main_roads_layer"]))
        self.assertEqual(outcome(result), ("failed", "layer_tree_unresolved"))
        self.assertEqual(result.data["unresolved"], ["main_roads_layer"])

    def test_two_layers_with_one_id_fail(self) -> None:
        result = self.check(project([("candidates_layer", "First"), ("candidates_layer", "Second")], ["candidates_layer"]))
        self.assertEqual(outcome(result), ("failed", "layer_id_duplicate"))

    def test_layer_outside_the_tree_is_a_warning(self) -> None:
        result = self.check(project([("candidates_layer", "Candidates"), ("lookup_table_layer", "Lookup")],
                                    ["candidates_layer"]))
        self.assertEqual(outcome(result), ("warning", "layer_not_in_tree"))
        self.assertEqual(result.data["outside_tree"], ["lookup_table_layer"])

    def test_legend_copies_of_the_tree_inside_a_layout_are_not_the_layer_panel(self) -> None:
        layout = ('<Layouts><Layout><LayoutItem><layer-tree-group name="">'
                  '<layer-tree-layer id="stale_legend_entry" name="old"/></layer-tree-group></LayoutItem></Layout></Layouts>')
        result = self.check(project([("candidates_layer", "Candidates")], ["candidates_layer"], extra=layout))
        self.assertEqual(result.status, "passed", result.detail)

    def test_qgs_and_qgz_are_read_alike(self) -> None:
        self.assertEqual(self.check(project([("candidates_layer", "C")], ["candidates_layer"], suffix=".qgs"),
                                    path="project.qgs").status, "passed")
        self.assertEqual(outcome(self.check(project([("candidates", "C")], ["candidates"], suffix=".qgs"),
                                            path="project.qgs")), ("failed", "layer_id_too_short"))

    def test_unreadable_inputs_never_pass(self) -> None:
        empty = make_workspace()
        self.assertEqual(outcome(self.check(empty)), ("failed", "file_missing"))
        (empty / "project.qgz").write_bytes(b"not a zip")
        self.assertEqual(outcome(self.check(empty)), ("failed", "not_a_zip"))
        with zipfile.ZipFile(empty / "project.qgz", "w") as archive:
            archive.writestr("readme.txt", "no project here")
        self.assertEqual(outcome(self.check(empty)), ("failed", "no_qgs_document"))
        with zipfile.ZipFile(empty / "project.qgz", "w") as archive:
            archive.writestr("project.qgs", "<qgis><projectlayers>")
        self.assertEqual(outcome(self.check(empty)), ("failed", "qgs_malformed"))
        self.assertEqual(outcome(self.check(project([], []))), ("not_testable", "no_layers"))

    def test_both_checks_are_in_the_catalogue_with_a_fix_hint(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["checks", "--json"]), 0, err.getvalue())
        entries = {entry["name"]: entry for entry in json.loads(out.getvalue())["checks"]}
        for name in ("qgis.layer_ids_survive_load", "qgis.layer_tree_resolves"):
            with self.subTest(check=name):
                self.assertEqual(entries[name]["dimension"], "presentation_contract")
                self.assertTrue(entries[name]["oracle_free"])
                self.assertTrue(entries[name]["summary"] and entries[name]["fix_hint"])
        record = api.run_check("qgis.layer_ids_survive_load", project([("slope", "Slope")], ["slope"]), {})
        self.assertEqual((record["status"], record["code"]), ("failed", "layer_id_too_short"))


class RuntimeWithoutQgisTests(unittest.TestCase):
    def test_runtime_check_is_not_testable_without_pyqgis_never_passed(self) -> None:
        workspace = project([("candidates_layer", "Candidates")], ["candidates_layer"])
        with without_pyqgis():
            result = qgis_checks.layer_tree_resolves(workspace)
        self.assertEqual(outcome(result), ("not_testable", "pyqgis_unavailable"))


class PlanTests(unittest.TestCase):
    """`verify` and `validate` run the new checks on a selected QGIS project."""

    def build(self, name: str) -> Path:
        import importlib.util

        spec = importlib.util.spec_from_file_location("delivery_profiles_create", REPO_ROOT / "examples/delivery-profiles/create.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        destination = make_workspace() / name
        module.create(destination, ["qgis"])
        subprocess.run([sys.executable, str(destination / "pipeline.py")], check=True, cwd=REPO_ROOT,
                       env={**os.environ, "PYTHONPATH": str(REPO_ROOT)}, capture_output=True)
        return destination

    def shorten_ids(self, root: Path) -> None:
        with zipfile.ZipFile(root / "project.qgz") as archive:
            xml = archive.read("project.qgs").decode("utf-8")
        self.assertIn("<id>candidates_layer</id>", xml)
        xml = xml.replace("<id>candidates_layer</id>", "<id>candidates</id>").replace('id="candidates_layer"', 'id="candidates"')
        with zipfile.ZipFile(root / "project.qgz", "w") as archive:
            archive.writestr("project.qgs", xml)

    def test_the_delivery_example_writes_ids_qgis_keeps(self) -> None:
        root = self.build("kept")
        self.assertEqual(qgis_checks.layer_ids_survive_load(root).status, "passed")
        source = (REPO_ROOT / "examples/delivery-profiles/pipeline.py").read_text(encoding="utf-8")
        self.assertNotIn("<id>candidates</id>", source)

    def test_verify_plans_both_checks_and_fails_on_a_short_id(self) -> None:
        from openmapstack.verify import verify_project

        root = self.build("verify")
        with without_pyqgis():
            result = verify_project(root / "project.yaml")
        runs = {run.name: run.result for run in result.checks}
        self.assertEqual(runs["delivery.qgis.qgis.layer_ids_survive_load"].status, "passed")
        self.assertEqual(outcome(runs["delivery.qgis.qgis.layer_tree_resolves"]), ("not_testable", "pyqgis_unavailable"))

        fast = {run.name: run.result for run in verify_project(root / "project.yaml", fast=True).checks}
        self.assertEqual(fast["delivery.qgis.qgis.layer_ids_survive_load"].status, "passed", "static: runs in --fast")
        self.assertEqual(outcome(fast["delivery.qgis.qgis.layer_tree_resolves"]), ("not_testable", "skipped_fast"))

        self.shorten_ids(root)
        with without_pyqgis():
            result = verify_project(root / "project.yaml")
        runs = {run.name: run.result for run in result.checks}
        self.assertEqual(outcome(runs["delivery.qgis.qgis.layer_ids_survive_load"]), ("failed", "layer_id_too_short"))
        self.assertEqual(result.status, "failed")

    def test_validate_reports_a_short_id_for_a_selected_qgis_target(self) -> None:
        from openmapstack.validation import validate_project

        root = self.build("validate")
        checks = {check.id: check for check in validate_project(root / "project.yaml").checks}
        self.assertEqual(checks["delivery.qgis.qgis.layer_ids_survive_load"].status, "passed")
        self.shorten_ids(root)
        checks = {check.id: check for check in validate_project(root / "project.yaml").checks}
        self.assertEqual(checks["delivery.qgis.qgis.layer_ids_survive_load"].status, "failed")
        self.assertIn("10 characters or fewer", checks["delivery.qgis.qgis.layer_ids_survive_load"].message)

    def test_committed_projects_keep_their_ids(self) -> None:
        for relative in ("examples/tartu-development/project.qgz", "examples/nyc-private-mobility/project.qgz",
                         "examples/nyc-private-mobility/project.qgs"):
            with self.subTest(project=relative):
                path = REPO_ROOT / relative
                result = qgis_checks.layer_ids_survive_load(path.parent, path=path.name)
                self.assertEqual(result.status, "passed", result.detail)

    def test_ci_runs_the_qgis_tests_in_the_container_and_requires_pyqgis(self) -> None:
        import yaml

        text = (REPO_ROOT / ".github/workflows/qgis-layer-tree.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        paths = set((workflow.get("on") or workflow.get(True))["pull_request"]["paths"])
        for needed in ("openmapstack/checks/qgis.py", "tests/test_qgis_layer_ids.py", "examples/delivery-profiles/**"):
            self.assertIn(needed, paths)
        self.assertIn("qgis/qgis:3.44-trixie", text)
        self.assertIn("OPENMAPSTACK_REQUIRE_QGIS=1", text)
        self.assertIn("tests.test_qgis_layer_ids", text)


try:
    import qgis.core  # noqa: F401
    HAS_PYQGIS = True
except ImportError:
    HAS_PYQGIS = False


class QgisRequiredTests(unittest.TestCase):
    def test_pyqgis_is_importable_where_ci_requires_it(self) -> None:
        # In the QGIS container a failed import must not turn the tests below into skips.
        if os.environ.get("OPENMAPSTACK_REQUIRE_QGIS") == "1":
            self.assertTrue(HAS_PYQGIS, "OPENMAPSTACK_REQUIRE_QGIS=1 but PyQGIS cannot be imported")


@unittest.skipUnless(HAS_PYQGIS, "PyQGIS is not installed")
class InQgisTests(unittest.TestCase):
    """The same projects opened by QGIS itself: the static rule must agree with it."""

    def test_bare_id_fails_in_qgis_and_the_kept_id_passes(self) -> None:
        failing = project([("slope", "Slope")], ["slope"])
        result = qgis_checks.layer_tree_resolves(failing)
        self.assertEqual(outcome(result), ("failed", "layer_tree_unresolved"), result.detail)
        self.assertEqual(result.data["unresolved"], ["slope"])
        self.assertNotIn("slope", result.data["loaded_layer_ids"], "QGIS gave the layer a generated id")
        # Every layer still loads as valid: the existing runtime check does not see it.
        self.assertEqual(qgis_checks.runtime_load(failing).status, "passed")
        passing = project([("slope_layer", "Slope")], ["slope_layer"])
        self.assertEqual(qgis_checks.layer_tree_resolves(passing).status, "passed")

    def test_static_prediction_agrees_with_qgis_on_every_shape(self) -> None:
        globe = "\U0001F5FA"
        shapes = [
            ([("xxxxxxxxxx", "L")], ["xxxxxxxxxx"]), ([("xxxxxxxxxxx", "L")], ["xxxxxxxxxxx"]),
            ([("candidates", "L")], ["candidates"]), ([("candidates_layer", "L")], ["candidates_layer"]),
            ([("kõrgusõõõõ", "L")], ["kõrgusõõõõ"]), ([("kõrgusõõõõõ", "L")], ["kõrgusõõõõõ"]),
            ([(globe * 5, "L")], [globe * 5]), ([(globe * 6, "L")], [globe * 6]),
            ([(None, "L")], ["candidates_layer"]), ([("", "L")], ["candidates_layer"]),
            ([(" " * 12, "L")], ["candidates_layer"]),
            ([("\n  slope_layer\n", "L")], ["slope_layer"]), ([("slope      ", "L")], ["slope"]),
            ([("candidates_layer", "A"), ("roads", "B")], ["candidates_layer", "roads"]),
            ([("candidates_layer", "A")], ["candidates_layer", "main_roads_layer"]),
            ([("candidates_layer", "A"), ("candidates_layer", "B")], ["candidates_layer"]),
        ]
        for layers, tree in shapes:
            with self.subTest(layers=layers, tree=tree):
                workspace = project(layers, tree)
                static = qgis_checks.layer_ids_survive_load(workspace)
                runtime = qgis_checks.layer_tree_resolves(workspace)
                # Two layers under one id: QGIS loads the first and its tree entry resolves, so the
                # runtime check has nothing to report; the static check names the dropped layer.
                if static.data.get("code") == "layer_id_duplicate":
                    self.assertEqual(runtime.status, "passed", runtime.detail)
                    continue
                self.assertEqual(static.status == "failed", runtime.status == "failed",
                                 f"static {outcome(static)} {static.detail} | runtime {outcome(runtime)} {runtime.detail}")

    def test_layer_outside_the_tree_is_a_warning_in_qgis_too(self) -> None:
        workspace = project([("candidates_layer", "A"), ("lookup_table_layer", "B")], ["candidates_layer"])
        result = qgis_checks.layer_tree_resolves(workspace)
        self.assertEqual(outcome(result), ("warning", "layer_not_in_tree"), result.detail)
        self.assertEqual(result.data["outside_tree"], ["lookup_table_layer"])

    def test_every_example_project_resolves_in_qgis(self) -> None:
        projects = [(REPO_ROOT / "examples/nyc-private-mobility", "project.qgz"),
                    (REPO_ROOT / "examples/nyc-private-mobility", "project.qgs"),
                    (REPO_ROOT / "examples/tartu-development", "project.qgz")]
        delivery = PlanTests("build").build("in-qgis")
        projects.append((delivery, "project.qgz"))
        for root, name in projects:
            with self.subTest(project=str(root / name)):
                result = qgis_checks.layer_tree_resolves(root, path=name)
                self.assertEqual(result.status, "passed", result.detail)
        # The delivery example was the affected one: with its old id QGIS shows an empty panel.
        PlanTests("shorten_ids").shorten_ids(delivery)
        self.assertEqual(outcome(qgis_checks.layer_tree_resolves(delivery)), ("failed", "layer_tree_unresolved"))
        self.assertEqual(qgis_checks.runtime_load(delivery).status, "passed", "layers still load as valid")


if __name__ == "__main__":
    unittest.main()
