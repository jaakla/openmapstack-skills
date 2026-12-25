"""`qgis.runtime_load` fails when QGIS did not create a layer the project declares (issue 246).

QGIS drops some declared layers at load without an error: a layer of a type it does not know, an
embedded layer that the other project does not hold, a second layer under an id already used. Such
a layer is in no list QGIS gives, so the check reads the declared layers from the document and
compares them with the loaded ones.

The comparison is tested here without QGIS; `InQgisTests` asks QGIS itself and runs in the QGIS
container (workflow `qgis-layer-tree`), where PyQGIS is required.
"""

from __future__ import annotations

import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from openmapstack.checks import qgis as qgis_checks
from openmapstack.cli import main
import tests.test_qgis_layer_ids as layer_id_tests  # its test classes are not imported by name: unittest would run them again here
from tests.test_qgis_layer_ids import (
    EMBEDDED_PROPERTIES, HAS_PYQGIS, NOT_PLAIN, PLAIN_KEPT, REPO_ROOT, document, embedding_project, entry,
    outcome, project, qgs, raw_project, without_pyqgis,
)

TWO_LAYERS = qgs([("candidates_layer", "A"), ("second_layer_id", "B")], ["candidates_layer", "second_layer_id"])
SECOND_LAYER = '<maplayer type="vector" geometry="Polygon"><id>second_layer_id'
# What QGIS does not make a layer of. Each replaces the opening tag of the second layer.
NOT_A_LAYER = {
    "unknown type": '<maplayer type="no_such_type" geometry="Polygon"><id>second_layer_id',
    "empty type": '<maplayer type="" geometry="Polygon"><id>second_layer_id',
    "plugin layer nobody registered": '<maplayer type="plugin" name="nothing_registered"><id>second_layer_id',
    "no type attribute": '<maplayer geometry="Polygon"><id>second_layer_id',
}


def with_second_layer(opening_tag: str, text: str = TWO_LAYERS) -> str:
    assert text.count(SECOND_LAYER) == 1
    return text.replace(SECOND_LAYER, opening_tag)


def compared(xml: str, loaded: list[str]) -> dict:
    return qgis_checks._declared_layers_not_created(qgis_checks._layer_ids_and_tree(xml), loaded)


class ComparisonTests(unittest.TestCase):
    """Declared layers against loaded ids, without QGIS."""

    def test_every_declared_layer_loaded_is_no_finding(self) -> None:
        result = compared(TWO_LAYERS, ["candidates_layer", "second_layer_id"])
        self.assertEqual((result["not_created"], result["shortfall"]), ([], 0))
        self.assertEqual((result["declared_layers"], result["created_layers"]), (2, 2))

    def test_a_kept_id_that_is_not_loaded_is_named(self) -> None:
        result = compared(TWO_LAYERS, ["candidates_layer"])
        self.assertEqual((result["not_created"], result["shortfall"]), (["second_layer_id"], 0))
        self.assertEqual((result["declared_layers"], result["created_layers"]), (2, 1))
        # A loaded layer under another id does not stand in for it: QGIS would have kept this id.
        result = compared(TWO_LAYERS, ["candidates_layer", "_generated_0f3a_id"])
        self.assertEqual(result["not_created"], ["second_layer_id"])

    def test_a_second_layer_under_one_id_is_named(self) -> None:
        twice = qgs([("candidates_layer", "A"), ("candidates_layer", "B")], ["candidates_layer"])
        result = compared(twice, ["candidates_layer"])
        self.assertEqual((result["not_created"], result["shortfall"]), (["candidates_layer"], 0))

    def test_a_replaced_id_is_counted_against_the_ids_the_document_does_not_declare(self) -> None:
        short = qgs([("candidates_layer", "A"), ("roads", "B")], ["candidates_layer", "roads"])
        created = compared(short, ["candidates_layer", "_generated_0f3a_id"])
        self.assertEqual((created["not_created"], created["shortfall"]), ([], 0))
        dropped = compared(short, ["candidates_layer"])
        self.assertEqual((dropped["not_created"], dropped["shortfall"], dropped["replaced_ids"]), ([], 1, ["roads"]))
        # Two replaced ids and one loaded layer to account for them: one is missing, and it cannot be said which.
        two = qgs([("roads", "A"), ("rails", "B")], ["roads", "rails"])
        result = compared(two, ["_generated_0f3a_id"])
        self.assertEqual((result["not_created"], result["shortfall"], result["replaced_ids"]), ([], 1, ["rails", "roads"]))
        # A missing or empty id is replaced too.
        self.assertEqual(compared(qgs([(None, "A"), ("", "B")], []), ["_generated_0f3a_id"])["shortfall"], 1)

    def test_embedded_layers_are_declared_layers(self) -> None:
        workspace = embedding_project("roads_layer_long_id")
        text = (workspace / "project.qgs").read_text(encoding="utf-8")
        self.assertEqual(compared(text, ["own_layer_id_1", "roads_layer_long_id"])["not_created"], [])
        self.assertEqual(compared(text, ["own_layer_id_1"])["not_created"], ["roads_layer_long_id"])
        marked = (embedding_project("roads_layer_long_id", shape="tree entry") / "project.qgs").read_text(encoding="utf-8")
        self.assertEqual(compared(marked, ["own_layer_id_1"])["not_created"], ["roads_layer_long_id"])
        # Written both ways, as QGIS writes it, the layer is still one layer.
        both = text.replace(entry("roads_layer_long_id"),
                            '<layer-tree-layer id="roads_layer_long_id" name="L" checked="Qt::Checked">'
                            + EMBEDDED_PROPERTIES["options"] + "</layer-tree-layer>")
        self.assertNotEqual(both, text)
        result = compared(both, ["own_layer_id_1", "roads_layer_long_id"])
        self.assertEqual((result["not_created"], result["shortfall"], result["declared_layers"]), ([], 0, 2))

    def test_an_embedded_group_adds_loaded_layers_and_never_a_finding(self) -> None:
        text = (embedding_project("roads_layer_long_id", shape="group") / "project.qgs").read_text(encoding="utf-8")
        for loaded in (["own_layer_id_1", "roads_layer_long_id"], ["own_layer_id_1", "_generated_0f3a_id"], ["own_layer_id_1"]):
            result = compared(text, loaded)
            self.assertEqual((result["not_created"], result["shortfall"], result["declared_layers"]), ([], 0, 1), loaded)

    def test_an_id_that_is_not_plain_text_is_counted_never_named(self) -> None:
        # QGIS may read such an id in another way than the document shows, so its absence proves nothing by name.
        for label, id_markup, tree_markup in NOT_PLAIN:
            with self.subTest(shape=label):
                text = document(id_markup, tree_markup)
                self.assertEqual(compared(text, ["some_id_qgis_read"])["not_created"], [])
                self.assertEqual(compared(text, ["some_id_qgis_read"])["shortfall"], 0)
                self.assertEqual(compared(text, [])["not_created"], [])
                self.assertEqual(compared(text, [])["shortfall"], 1)
        tabbed = (embedding_project("roads layer_one", attribute_id="roads\tlayer_one") / "project.qgs").read_text(encoding="utf-8")
        result = compared(tabbed, ["own_layer_id_1"])
        self.assertEqual((result["not_created"], result["shortfall"]), ([], 1))

    def test_an_id_with_an_invalid_byte_is_counted_never_named(self) -> None:
        # This reader writes one U+FFFD for a broken UTF-8 sequence and QGIS one for each byte, so the ids differ.
        data = qgs([("temp_PLACEHOLDER_layer", "A"), ("second_layer_id", "B")], []).encode("utf-8")
        text = qgis_checks._decode_qgs(data.replace(b"PLACEHOLDER", b"\xe9\xb0"))
        self.assertIn("temp_\ufffd_layer", text)
        result = compared(text, ["temp_\ufffd\ufffd_layer", "second_layer_id"])
        self.assertEqual((result["not_created"], result["shortfall"]), ([], 0))
        result = compared(text, ["second_layer_id"])
        self.assertEqual((result["not_created"], result["shortfall"]), ([], 1))

    def test_a_tree_entry_marked_as_embedded_for_a_layer_of_the_document_is_that_layer(self) -> None:
        marked = ('<layer-tree-layer id="second_layer_id" name="second_layer_id" checked="Qt::Checked">'
                  + EMBEDDED_PROPERTIES["options"] + "</layer-tree-layer>")
        plain = '<layer-tree-layer id="second_layer_id" name="second_layer_id" checked="Qt::Checked"/>'
        self.assertEqual(TWO_LAYERS.count(plain), 1)
        text = TWO_LAYERS.replace(plain, marked)
        self.assertEqual(qgis_checks._layer_ids_and_tree(text)["embedded_ids"], [])
        result = compared(text, ["candidates_layer", "second_layer_id"])
        self.assertEqual((result["not_created"], result["shortfall"], result["declared_layers"]), ([], 0, 2))

    def test_plain_ids_that_qgis_keeps_are_named_when_missing(self) -> None:
        for label, id_markup, tree_markup in PLAIN_KEPT:
            with self.subTest(shape=label):
                result = compared(document(id_markup, tree_markup), [])
                self.assertEqual(len(result["not_created"]), 1)


class WithoutQgisTests(unittest.TestCase):
    def test_runtime_load_is_not_testable_without_pyqgis_never_passed(self) -> None:
        with without_pyqgis():
            result = qgis_checks.runtime_load(raw_project(with_second_layer(NOT_A_LAYER["unknown type"])), path="project.qgs")
        self.assertEqual(outcome(result), ("not_testable", "pyqgis_unavailable"))

    def test_the_catalogue_says_what_the_check_judges_and_how_to_fix_it(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["checks", "--json"]), 0, err.getvalue())
        entries = {item["name"]: item for item in json.loads(out.getvalue())["checks"]}
        runtime = entries["qgis.runtime_load"]
        self.assertIn("creates every layer it declares", runtime["summary"])
        self.assertIn("layers_not_created", runtime["fix_hint"])
        self.assertIn("invalid_layers", runtime["fix_hint"])
        # The other runtime check no longer explains a gap in this one: it points here.
        tree_hint = entries["qgis.layer_tree_resolves"]["fix_hint"]
        self.assertIn("qgis.runtime_load names it", tree_hint)
        self.assertNotIn("does not report", tree_hint)

    def test_tests_and_checks_clear_the_shared_project_through_the_helper(self) -> None:
        # A bare clear() leaves what QGIS queued for the next project opened in the process (see
        # `_clear_project`). The example pipelines are not scanned: each clears a fresh project once, at
        # the start of its own process, where nothing is queued and no second project follows.
        # By name: the files that use the shared project call it `project` or `instance`.
        bare = re.compile(r"^\s*(project|instance)\.clear\(\)\s*(#.*)?$")
        found = []
        for folder in ("tests", "openmapstack", "evals", "scripts"):
            for path in sorted((REPO_ROOT / folder).rglob("*.py")):
                text = path.read_text(encoding="utf-8", errors="replace")
                if "QgsProject" not in text:
                    continue
                lines = text.splitlines()
                for number, line in enumerate(lines, 1):
                    if bare.match(line) and "def _clear_project" not in "\n".join(lines[max(0, number - 12):number]):
                        found.append(f"{path.relative_to(REPO_ROOT)}:{number}: {line.strip()}")
        self.assertEqual(found, [], "clear the shared QGIS project with openmapstack.checks.qgis._clear_project")

    def test_ci_runs_these_tests_in_the_qgis_container(self) -> None:
        import yaml

        text = (REPO_ROOT / ".github/workflows/qgis-layer-tree.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertIn("tests/test_qgis_layers_created.py", (workflow.get("on") or workflow.get(True))["pull_request"]["paths"])
        self.assertIn("tests.test_qgis_layers_created.InQgisTests", text)
        # The guard class of the other module turns a failed PyQGIS import into a failure for the whole run.
        self.assertIn("tests.test_qgis_layer_ids.QgisRequiredTests", text)
        self.assertIn("OPENMAPSTACK_REQUIRE_QGIS=1", text)


def with_resolvable_other_project(workspace: Path) -> Path:
    """Give the embedded project an absolute datasource: QGIS does not resolve its relative one in these fixtures."""
    other = workspace / "other.qgs"
    text = other.read_text(encoding="utf-8")
    assert text.count("./zones.geojson") == 1
    other.write_text(text.replace("./zones.geojson", str(workspace / "zones.geojson")), encoding="utf-8")
    return workspace


@unittest.skipUnless(HAS_PYQGIS, "PyQGIS is not installed")
class InQgisTests(unittest.TestCase):
    """The same shapes opened by QGIS itself."""

    @classmethod
    def setUpClass(cls) -> None:
        # Tests that use QgsProject themselves must not be the ones to start QGIS: without an
        # application it writes its style database into the working directory.
        qgis_checks._qgis_application()

    def load(self, workspace: Path, path: str = "project.qgs"):
        return qgis_checks.runtime_load(workspace, path=path)

    def assert_not_created(self, result, ids: list[str], declared: int, created: int) -> None:
        self.assertEqual(outcome(result), ("failed", "layers_not_created"), result.detail)
        self.assertEqual(result.data["not_created"], ids)
        self.assertEqual((result.data["declared_layers"], result.data["created_layers"]), (declared, created))
        for layer_id in ids:
            self.assertIn(layer_id, result.detail)

    def test_control_project_passes(self) -> None:
        result = self.load(raw_project(TWO_LAYERS))
        self.assertEqual(outcome(result), ("passed", None), result.detail)
        self.assertEqual(len(result.data["layers"]), 2)
        self.assertNotIn("not_created", result.data)

    def test_a_layer_qgis_makes_nothing_of_fails_with_its_id(self) -> None:
        for label, opening_tag in NOT_A_LAYER.items():
            with self.subTest(shape=label):
                self.assert_not_created(self.load(raw_project(with_second_layer(opening_tag))), ["second_layer_id"], 2, 1)

    def test_it_fails_when_no_tree_entry_names_the_layer_and_the_tree_check_passes(self) -> None:
        # Until now no check failed this project; the static check only warned that the layer is outside the tree.
        text = qgs([("candidates_layer", "A"), ("second_layer_id", "B")], ["candidates_layer"])
        workspace = raw_project(with_second_layer(NOT_A_LAYER["unknown type"], text))
        self.assertEqual(qgis_checks.layer_tree_resolves(workspace, path="project.qgs").status, "passed")
        self.assert_not_created(self.load(workspace), ["second_layer_id"], 2, 1)

    def test_embedded_layer_that_the_other_project_does_not_hold_fails_with_its_id(self) -> None:
        for shape in ("maplayer", "tree entry"):
            with self.subTest(shape=shape, case="the other project holds it"):
                workspace = with_resolvable_other_project(embedding_project("roads_layer_long_id", shape=shape))
                result = self.load(workspace)
                self.assertEqual(outcome(result), ("passed", None), result.detail)
                self.assertEqual(len(result.data["layers"]), 2)
            with self.subTest(shape=shape, case="the other project is missing"):
                workspace = embedding_project("roads_layer_long_id", shape=shape)
                (workspace / "other.qgs").unlink()
                self.assert_not_created(self.load(workspace), ["roads_layer_long_id"], 2, 1)
            with self.subTest(shape=shape, case="the other project lacks that id"):
                workspace = embedding_project("roads_layer_long_id", shape=shape)
                (workspace / "other.qgs").write_text(qgs([("another_layer_id", "Roads")], ["another_layer_id"]), encoding="utf-8")
                self.assert_not_created(self.load(workspace), ["roads_layer_long_id"], 2, 1)

    def test_embedded_group_is_no_false_failure(self) -> None:
        # Its layers are loaded and not declared here; under a kept id or a generated one, nothing is missing.
        for other_id in ("roads_layer_long_id", "roads"):
            with self.subTest(other_id=other_id):
                result = self.load(with_resolvable_other_project(embedding_project(other_id, shape="group")))
                self.assertEqual(outcome(result), ("passed", None), result.detail)
                self.assertEqual(len(result.data["layers"]), 2)

    def test_second_layer_under_one_id_fails(self) -> None:
        twice = qgs([("candidates_layer", "A"), ("candidates_layer", "B")], ["candidates_layer"])
        self.assert_not_created(self.load(raw_project(twice)), ["candidates_layer"], 2, 1)

    def test_layer_with_a_replaced_id_is_counted(self) -> None:
        # Created under a generated id: nothing is missing, and the id is the other checks' finding.
        created = self.load(project([("slope", "Slope")], ["slope"]), path="project.qgz")
        self.assertEqual(outcome(created), ("passed", None), created.detail)
        text = qgs([("candidates_layer", "A"), ("roads", "B")], ["candidates_layer", "roads"])
        opening = '<maplayer type="vector" geometry="Polygon"><id>roads<'
        self.assertEqual(text.count(opening), 1)
        dropped = self.load(raw_project(text.replace(opening, '<maplayer type="no_such_type" geometry="Polygon"><id>roads<')))
        self.assertEqual(outcome(dropped), ("failed", "layers_not_created"), dropped.detail)
        self.assertEqual((dropped.data["not_created"], dropped.data["shortfall"], dropped.data["replaced_ids"]), ([], 1, ["roads"]))
        self.assertIn("did not create 1 of the declared layers ['roads']", dropped.detail)

    def test_a_layer_that_is_created_and_invalid_is_the_older_finding(self) -> None:
        text = TWO_LAYERS.replace("<layername>B</layername><datasource>./zones.geojson", "<layername>B</layername><datasource>./absent.geojson")
        self.assertNotEqual(text, TWO_LAYERS)
        self.assertEqual(outcome(self.load(raw_project(text))), ("failed", "invalid_layers"))

    def test_no_shape_of_id_is_a_false_failure(self) -> None:
        # One layer, created in every case, whatever QGIS makes of its id.
        for label, id_markup, tree_markup in NOT_PLAIN + PLAIN_KEPT:
            with self.subTest(shape=label):
                result = self.load(raw_project(document(id_markup, tree_markup)))
                self.assertEqual(outcome(result), ("passed", None), result.detail)

    def test_a_project_written_by_qgis_passes(self) -> None:
        from qgis.core import QgsProject

        workspace = raw_project(TWO_LAYERS)
        instance = QgsProject.instance()
        qgis_checks._clear_project(instance)
        try:
            self.assertTrue(instance.read(str(workspace / "project.qgs")))
            self.assertTrue(instance.write(str(workspace / "written.qgz")))
        finally:
            qgis_checks._clear_project(instance)
        result = self.load(workspace, path="written.qgz")
        self.assertEqual(outcome(result), ("passed", None), result.detail)
        self.assertEqual(len(result.data["layers"]), 2)

    def test_every_example_project_has_all_its_declared_layers(self) -> None:
        # The Tartu and terrain examples do not commit their derived data, so on a fresh checkout their layers
        # are created and invalid: the older finding. No example may have a layer that was not created.
        complete = [(REPO_ROOT / "examples/nyc-private-mobility", "project.qgz"),
                    (REPO_ROOT / "examples/nyc-private-mobility", "project.qgs"),
                    (layer_id_tests.PlanTests("build").build("layers-created"), "project.qgz")]
        for root, name in complete:
            with self.subTest(project=str(root / name)):
                result = self.load(root, path=name)
                self.assertEqual(outcome(result), ("passed", None), result.detail)
        for root, name in [(REPO_ROOT / "examples/tartu-development", "project.qgz"),
                           (REPO_ROOT / "examples/terrain-slope", "project.qgz")]:
            with self.subTest(project=str(root / name)):
                result = self.load(root, path=name)
                self.assertNotEqual(result.data.get("code"), "layers_not_created", result.detail)
                self.assertIn(outcome(result), {("passed", None), ("failed", "invalid_layers")}, result.detail)

    def test_a_document_that_cannot_be_compared_is_not_testable_and_older_findings_come_first(self) -> None:
        # QGIS reads this document; a standard XML parser refuses the undefined entity.
        unparsed = TWO_LAYERS.replace("<layername>B</layername>", "<layername>B &nbsp;</layername>")
        self.assertNotEqual(unparsed, TWO_LAYERS)
        with self.assertRaises(Exception):
            qgis_checks._layer_ids_and_tree(unparsed)
        result = self.load(raw_project(unparsed))
        self.assertEqual(outcome(result), ("not_testable", "declared_layers_unreadable"), result.detail)
        # With a layer that is created and invalid, that finding is still reported.
        invalid = unparsed.replace("<layername>B &nbsp;</layername><datasource>./zones.geojson",
                                   "<layername>B &nbsp;</layername><datasource>./absent.geojson")
        self.assertNotEqual(invalid, unparsed)
        self.assertEqual(outcome(self.load(raw_project(invalid))), ("failed", "invalid_layers"))

    def test_a_project_file_of_another_name_is_read_as_qgis_reads_it(self) -> None:
        for name in ("project.xml", "project.qgs.bak"):
            with self.subTest(name=name):
                sound = self.load(raw_project(TWO_LAYERS, name=name), path=name)
                self.assertEqual(outcome(sound), ("passed", None), sound.detail)
                dropped = self.load(raw_project(with_second_layer(NOT_A_LAYER["unknown type"]), name=name), path=name)
                self.assert_not_created(dropped, ["second_layer_id"], 2, 1)

    def test_layer_that_depends_on_a_layer_the_project_does_not_have_fails(self) -> None:
        text = TWO_LAYERS.replace("<layername>B</layername>",
                                  '<layername>B</layername><layerDependencies><layer id="no_such_layer_1"/></layerDependencies>')
        self.assertNotEqual(text, TWO_LAYERS)
        result = self.load(raw_project(text))
        self.assert_not_created(result, ["second_layer_id"], 2, 1)
        self.assertIn("layerDependencies", result.detail)

    def test_one_projects_fault_does_not_reach_the_next_project(self) -> None:
        # Clearing a project whose tree names an id that no layer has leaves a removal of that id queued in
        # QGIS. Delivered while the next project is open, it removes that project's layer with the same id.
        from qgis.core import QgsProject
        from qgis.PyQt.QtCore import QCoreApplication

        orphan = raw_project(qgs([("candidates_layer", "A")], ["candidates_layer", "second_layer_id"]))
        sound = raw_project(TWO_LAYERS)
        for name, check in (("runtime_load", qgis_checks.runtime_load), ("layer_tree_resolves", qgis_checks.layer_tree_resolves)):
            with self.subTest(left_by=name):
                check(orphan, path="project.qgs")
                instance = QgsProject.instance()
                try:
                    self.assertTrue(instance.read(str(sound / "project.qgs")))
                    QCoreApplication.processEvents()  # where a queued removal would be delivered
                    self.assertEqual(sorted(instance.mapLayers()), ["candidates_layer", "second_layer_id"])
                finally:
                    qgis_checks._clear_project(instance)
        # The case it was found with: the Tartu example after a project whose tree named one of its ids.
        qgis_checks.layer_tree_resolves(raw_project(qgs([("candidates_layer", "A")], ["candidates_layer", "main_roads_layer"])),
                                        path="project.qgs")
        result = self.load(REPO_ROOT / "examples/tartu-development", path="project.qgz")
        self.assertNotEqual(result.data.get("code"), "layers_not_created", result.detail)


if __name__ == "__main__":
    unittest.main()
