"""`qgis.layer_ids_survive_load` and `qgis.layer_tree_resolves` (issue 236).

QGIS keeps a layer id read from a project file only when it is longer than
ten characters. A shorter id is replaced on load, and the layer tree entry,
which still names the id in the file, then holds no layer.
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


def raw_project(document: str | bytes, name: str = "project.qgs") -> Path:
    """A workspace holding exactly this document, as a .qgs or inside a .qgz."""
    workspace = make_workspace()
    (workspace / "zones.geojson").write_text(GEOJSON, encoding="utf-8")
    data = document.encode("utf-8") if isinstance(document, str) else document
    if name.lower().endswith(".qgz"):
        with zipfile.ZipFile(workspace / name, "w") as archive:
            archive.writestr("project.qgs", data)
    else:
        (workspace / name).write_bytes(data)
    return workspace


LAYER = ('<maplayer type="vector" geometry="Polygon">{id}<layername>L</layername><datasource>./zones.geojson</datasource>'
         '<provider encoding="UTF-8">ogr</provider><srs>' + SRS + '</srs>'
         '<renderer-v2 type="singleSymbol"><symbols><symbol name="0" type="fill"><layer class="SimpleFill"/></symbol></symbols></renderer-v2>'
         "</maplayer>")


def document(id_markup: str, tree_markup: str, *, root: str = '<qgis version="3.44.0">', after: str = "") -> str:
    """One layer whose `<id>` markup and tree markup are given verbatim."""
    return (f"{root}<projectCrs>{SRS}</projectCrs>"
            '<properties><SpatialRefSys><ProjectionsEnabled type="int">1</ProjectionsEnabled></SpatialRefSys></properties>'
            f'<layer-tree-group name="">{tree_markup}</layer-tree-group>'
            f"<projectlayers>{LAYER.format(id=id_markup)}</projectlayers>{after}</qgis>")


def entry(tree_id: str) -> str:
    return f'<layer-tree-layer id="{tree_id}" name="L" checked="Qt::Checked"/>'


# How a layer tree node says that it is embedded from another project: QGIS 3 writes the first form, QGIS 2 the second.
EMBEDDED_PROPERTIES = {
    "options": ('<customproperties><Option type="Map"><Option name="embedded" type="QString" value="1"/>'
                '<Option name="embedded_project" type="QString" value="./other.qgs"/></Option></customproperties>'),
    "properties": ('<customproperties><property key="embedded" value="1"/>'
                   '<property key="embedded_project" value="./other.qgs"/></customproperties>'),
}


def embedding_project(embedded_id: str, *, shape: str = "maplayer", attribute_id: str | None = None,
                      properties: str = "options") -> Path:
    """A project with one layer of its own and something embedded from `other.qgs`, whose one layer has this id.

    `shape` is how the project embeds it: "maplayer" (an embedded `<maplayer>` and a plain tree entry),
    "tree entry" (a tree entry marked as embedded, no `<maplayer>`) or "group" (an embedded group).
    `attribute_id` is the id as written in the embedded `<maplayer>`, when it differs.
    """
    marked = EMBEDDED_PROPERTIES[properties]
    tree = entry("own_layer_id_1") + {
        "maplayer": entry(embedded_id),
        "tree entry": f'<layer-tree-layer id="{embedded_id}" name="L" checked="Qt::Checked">{marked}</layer-tree-layer>',
        # QGIS finds an embedded group in the other project by its name: `qgs()` names its group "Analysis".
        "group": f'<layer-tree-group name="Analysis">{marked}</layer-tree-group>',
    }[shape]
    text = document("<id>own_layer_id_1</id>", tree)
    if shape == "maplayer":
        text = text.replace("</projectlayers>",
                            f'<maplayer embedded="1" project="./other.qgs" id="{attribute_id or embedded_id}"/></projectlayers>')
    workspace = raw_project(text)
    (workspace / "other.qgs").write_text(qgs([(embedded_id, "Roads")], [embedded_id]), encoding="utf-8")
    return workspace


# Shapes whose `<id>` or tree id is not plain text: (label, <id> markup, tree markup).
NOT_PLAIN = [
    ("id wrapped in line breaks", "<id>\n  slope_layer\n</id>", entry("slope_layer")),
    ("id padded with spaces", "<id>slope      </id>", entry("slope")),
    ("id of spaces only", "<id>" + " " * 12 + "</id>", entry("candidates_layer")),
    ("tab inside the id", "<id>slope\tlayer_one</id>", entry("slope\tlayer_one")),
    ("comment inside id", "<id>slope_layer<!-- x --></id>", entry("slope_layer")),
    ("CDATA id", "<id><![CDATA[slope_layer]]></id>", entry("slope_layer")),
    ("element inside id", "<id>slope_layer_<x>extra</x></id>", entry("slope_layer_")),
    ("astral character as a numeric reference", "<id>roads_&#128506;_ab</id>", entry("roads_&#128506;_ab")),
    ("tab inside the tree id only", "<id>slope layer_one</id>", entry("slope\tlayer_one")),
]
# Shapes that are plain and that QGIS keeps: the check must pass them.
PLAIN_KEPT = [
    ("single spaces inside the id", "<id>slope layer one</id>", entry("slope layer one")),
    ("entity in id and tree", "<id>roads &amp; rails</id>", entry("roads &amp; rails")),
    ("character reference inside the basic plane", "<id>k&#245;rgus_kiht</id>", entry("k&#245;rgus_kiht")),
    ("literal astral characters", "<id>roads_\U0001F5FA_ab</id>", entry("roads_\U0001F5FA_ab")),
    ("nested groups", "<id>candidates_layer</id>",
     '<layer-tree-group name="A"><layer-tree-group name="B">' + entry("candidates_layer") + "</layer-tree-group></layer-tree-group>"),
]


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

    def test_missing_or_empty_id_is_replaced(self) -> None:
        for label, layer_id in (("missing", None), ("empty", "")):
            with self.subTest(label=label):
                result = self.check(project([(layer_id, "Layer")], ["candidates_layer"]))
                self.assertEqual(outcome(result), ("failed", "layer_id_too_short"))

    def test_the_suggested_id_is_one_qgis_keeps(self) -> None:
        # `<id>_layer` is itself too short for an id of four characters or fewer.
        for layer_id in ("a", "poi", "pois", "road", "roads", "", "õ", "\U0001F5FA", "my id", "a-b"):
            with self.subTest(layer_id=layer_id):
                result = self.check(project([(layer_id, "Layer")], [layer_id]))
                self.assertEqual(outcome(result), ("failed", "layer_id_too_short"))
                example = result.data["example"]
                self.assertIn(repr(example), result.detail)
                self.assertGreaterEqual(len(example.encode("utf-16-le")) // 2, qgis_checks.QGIS_KEPT_LAYER_ID_MIN_LENGTH)
                self.assertEqual(self.check(project([(example, "Layer")], [example])).status, "passed", example)
        self.assertNotIn("<name>_layer", json.dumps(api._CHECK_GUIDANCE["qgis.layer_ids_survive_load"]))

    def test_an_id_that_is_not_plain_text_is_not_judged_as_if_it_were(self) -> None:
        for label, id_markup, tree_markup in NOT_PLAIN:
            with self.subTest(shape=label):
                result = self.check(raw_project(document(id_markup, tree_markup)), path="project.qgs")
                self.assertEqual(outcome(result), ("failed", "layer_id_not_plain"), result.detail)

    def test_plain_ids_with_spaces_entities_and_references_pass(self) -> None:
        for label, id_markup, tree_markup in PLAIN_KEPT:
            with self.subTest(shape=label):
                result = self.check(raw_project(document(id_markup, tree_markup)), path="project.qgs")
                self.assertEqual(outcome(result), ("passed", None), result.detail)

    def test_embedded_layer_takes_its_id_from_the_attribute(self) -> None:
        # QGIS writes an embedded layer without an <id> child; its definition is in the other project.
        embedded = '<maplayer embedded="1" project="./other.qgs" id="Roads_b0e69f78_6281_42c1_9b9a_0c2f03403407"/>'
        text = document("<id>own_layer_id_1</id>", entry("own_layer_id_1") + entry("Roads_b0e69f78_6281_42c1_9b9a_0c2f03403407"))
        text = text.replace("</projectlayers>", embedded + "</projectlayers>")
        result = self.check(raw_project(text), path="project.qgs")
        self.assertEqual(outcome(result), ("passed", None), result.detail)
        self.assertEqual(result.data["embedded_layer_ids"], ["Roads_b0e69f78_6281_42c1_9b9a_0c2f03403407"])

    def test_embedded_layer_with_a_short_id_fails_like_any_other(self) -> None:
        # QGIS reads an embedded layer from the other project by the same rule, so its short id is replaced too.
        for embedded_id, kept in (("roads", False), ("roads_laye", False), ("roads_layer", True)):
            with self.subTest(embedded_id=embedded_id):
                result = self.check(embedding_project(embedded_id), path="project.qgs")
                if kept:
                    self.assertEqual(outcome(result), ("passed", None), result.detail)
                    continue
                self.assertEqual(outcome(result), ("failed", "layer_id_too_short"), result.detail)
                self.assertEqual(result.data["replaced"], [embedded_id])
                self.assertEqual(result.data["replaced_embedded"], [embedded_id])
                self.assertIn("embedded", result.detail)
                self.assertIn("change the id there as well as here", result.detail)
        own = self.check(project([("slope", "Slope")], ["slope"]))
        self.assertEqual(own.data["replaced_embedded"], [])
        self.assertNotIn("embedded", own.detail)

    def test_tree_entry_marked_as_embedded_is_an_embedded_layer_without_a_maplayer(self) -> None:
        # QGIS loads such a layer from the tree entry alone, so the entry is not unresolved and the rule applies to it.
        for properties in EMBEDDED_PROPERTIES:
            with self.subTest(properties=properties):
                kept = self.check(embedding_project("roads_layer_long_id", shape="tree entry", properties=properties),
                                  path="project.qgs")
                self.assertEqual(outcome(kept), ("passed", None), kept.detail)
                self.assertEqual(kept.data["embedded_layer_ids"], ["roads_layer_long_id"])
                short = self.check(embedding_project("roads", shape="tree entry", properties=properties), path="project.qgs")
                self.assertEqual(outcome(short), ("failed", "layer_id_too_short"), short.detail)
                self.assertEqual(short.data["replaced_embedded"], ["roads"])

    def test_embedded_id_with_a_tab_is_not_plain(self) -> None:
        # The XML parser turns the tab into a space; QGIS keeps it and then finds no such layer.
        tabbed = self.check(embedding_project("roads layer_one", attribute_id="roads\tlayer_one"), path="project.qgs")
        self.assertEqual(outcome(tabbed), ("failed", "layer_id_not_plain"), tabbed.detail)
        padded = self.check(embedding_project("roads_layer", attribute_id="roads_layer "), path="project.qgs")
        self.assertEqual(outcome(padded), ("failed", "layer_id_not_plain"), padded.detail)
        self.assertEqual(padded.data["not_plain"], ["roads_layer "])
        spaced = self.check(embedding_project("roads layer_one"), path="project.qgs")
        self.assertEqual(outcome(spaced), ("passed", None), spaced.detail)

    def test_embedded_group_is_a_warning_never_a_pass_or_a_failure(self) -> None:
        # Its layers are in the other project only, so this document says nothing about their ids.
        for properties in EMBEDDED_PROPERTIES:
            for other_id in ("roads", "roads_layer_long_id"):
                with self.subTest(properties=properties, other_id=other_id):
                    result = self.check(embedding_project(other_id, shape="group", properties=properties), path="project.qgs")
                    self.assertEqual(outcome(result), ("warning", "embedded_group_not_judged"), result.detail)
                    self.assertEqual(result.data["embedded_groups"], ["Analysis"])
                    self.assertIn("run qgis.layer_ids_survive_load on that project", result.detail)
        # With nothing else in the tree, the tree is not empty and the document is not without layers.
        only_group = embedding_project("roads_layer_long_id", shape="group")
        text = (only_group / "project.qgs").read_text(encoding="utf-8")
        self.assertEqual(text.count(entry("own_layer_id_1")), 1)
        (only_group / "project.qgs").write_text(text.replace(entry("own_layer_id_1"), ""), encoding="utf-8")
        outside = self.check(only_group, path="project.qgs")
        self.assertEqual(outcome(outside), ("warning", "layer_not_in_tree"), outside.detail)
        self.assertEqual(outside.data["outside_tree"], ["own_layer_id_1"])
        no_own_layer = raw_project('<qgis version="3.44.0"><layer-tree-group name=""><layer-tree-group name="Analysis">'
                                   + EMBEDDED_PROPERTIES["options"] + "</layer-tree-group></layer-tree-group><projectlayers/></qgis>")
        self.assertEqual(outcome(self.check(no_own_layer, path="project.qgs")), ("warning", "embedded_group_not_judged"))
        # The other project, checked on its own, is where the short id is found.
        workspace = embedding_project("roads", shape="group")
        self.assertEqual(outcome(self.check(workspace, path="other.qgs")), ("failed", "layer_id_too_short"))
        # A group that is not embedded changes nothing, and a certain finding still comes first.
        self.assertEqual(outcome(self.check(project([("candidates_layer", "A")], ["candidates_layer"]))), ("passed", None))
        broken = embedding_project("roads", shape="group")
        text = (broken / "project.qgs").read_text(encoding="utf-8").replace("<id>own_layer_id_1</id>", "<id>own</id>")
        (broken / "project.qgs").write_text(text, encoding="utf-8")
        self.assertEqual(outcome(self.check(broken, path="project.qgs")), ("failed", "layer_id_too_short"))

    def test_only_the_tree_and_the_layers_qgis_reads_count(self) -> None:
        kept = "<id>candidates_layer</id>"
        second_tree = '<layer-tree-group name="">' + entry("candidates_layer") + "</layer-tree-group>"
        cases = (
            # The only entry sits in a second top-level tree, which QGIS does not read.
            ("entry in a second tree", document(kept, "", after=second_tree), "layer_tree_empty"),
            ("entry inside an unknown wrapper", document(kept, "<foo>" + entry("candidates_layer") + "</foo>"), "layer_tree_empty"),
            # A stale entry in a place QGIS does not read does no harm.
            ("stale entry in a second tree", document(kept, entry("candidates_layer"),
                                                      after='<layer-tree-group name="">' + entry("stale_entry_layer") + "</layer-tree-group>"), None),
            ("layer in a second projectlayers", document(kept, entry("candidates_layer") + entry("second_block_layer"),
                                                         after="<projectlayers>" + LAYER.format(id="<id>second_block_layer</id>") + "</projectlayers>"),
             "layer_tree_unresolved"),
        )
        for label, text, code in cases:
            with self.subTest(shape=label):
                result = self.check(raw_project(text), path="project.qgs")
                self.assertEqual(outcome(result), ("failed", code) if code else ("passed", None), result.detail)

    def test_layers_without_any_tree_entry_fail_and_a_legacy_legend_is_not_judged(self) -> None:
        no_tree = document("<id>candidates_layer</id>", "").replace('<layer-tree-group name=""></layer-tree-group>', "")
        self.assertNotIn("layer-tree-group", no_tree)
        self.assertEqual(outcome(self.check(raw_project(no_tree), path="project.qgs")), ("failed", "layer_tree_empty"))
        empty_tree = document("<id>candidates_layer</id>", "")
        self.assertEqual(outcome(self.check(raw_project(empty_tree), path="project.qgs")), ("failed", "layer_tree_empty"))
        legend = no_tree.replace("<projectlayers>", '<legend><legendlayer><filegroup><legendlayerfile layerid="candidates_layer"/>'
                                 "</filegroup></legendlayer></legend><projectlayers>")
        self.assertEqual(outcome(self.check(raw_project(legend), path="project.qgs")), ("warning", "legacy_legend_not_judged"))

    def test_default_namespace_on_the_root_does_not_hide_the_layers(self) -> None:
        text = document("<id>parcels</id>", entry("parcels"), root='<qgis version="3.44.0" xmlns="http://example.org/q">')
        self.assertEqual(outcome(self.check(raw_project(text), path="project.qgs")), ("failed", "layer_id_too_short"))

    def test_bytes_are_decoded_as_qgis_decodes_them(self) -> None:
        declared = '<?xml version="1.0" encoding="ISO-8859-1"?>'
        # QGIS reads UTF-8 whatever the declaration says; an invalid byte becomes one U+FFFD.
        latin_eleven = (declared + document("<id>kõrgus_laye</id>", entry("kõrgus_laye"))).encode("latin-1")
        self.assertEqual(self.check(raw_project(latin_eleven), path="project.qgs").status, "passed")
        # Nine letters and the two UTF-8 bytes of one character: ten characters to QGIS, eleven as Latin-1.
        utf8_ten = (declared + document("<id>abcdefghiõ</id>", entry("abcdefghiõ"))).encode("utf-8")
        self.assertEqual(outcome(self.check(raw_project(utf8_ten), path="project.qgs")), ("failed", "layer_id_too_short"))
        utf16 = document("<id>kõrgus_kiht</id>", entry("kõrgus_kiht")).encode("utf-16")
        self.assertEqual(self.check(raw_project(utf16), path="project.qgs").status, "passed")
        bom = b"\xef\xbb\xbf" + document("<id>candidates_layer</id>", entry("candidates_layer")).encode("utf-8")
        self.assertEqual(self.check(raw_project(bom), path="project.qgs").status, "passed")

    def test_file_and_member_names_are_matched_without_regard_to_case(self) -> None:
        text = document("<id>parcels</id>", entry("parcels"))
        self.assertEqual(outcome(self.check(raw_project(text, "project.QGS"), path="project.QGS")), ("failed", "layer_id_too_short"))
        workspace = make_workspace()
        with zipfile.ZipFile(workspace / "project.QGZ", "w") as archive:
            archive.writestr("PROJECT.QGS", text)
        self.assertEqual(outcome(self.check(workspace, path="project.QGZ")), ("failed", "layer_id_too_short"))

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

    def test_layer_outside_a_tree_that_has_entries_is_a_warning(self) -> None:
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
        # A damaged member and a directory under the project's name are findings, not exceptions.
        with zipfile.ZipFile(empty / "project.qgz", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("project.qgs", "<qgis>" + "x" * 5000 + "</qgis>")
        damaged = bytearray((empty / "project.qgz").read_bytes())
        start = damaged.index(b"project.qgs") + len(b"project.qgs")
        damaged[start:start + 8] = b"\xff" * 8
        (empty / "project.qgz").write_bytes(bytes(damaged))
        self.assertEqual(outcome(self.check(empty)), ("failed", "not_a_zip"))
        (empty / "project.qgz").unlink()
        (empty / "project.qgz").mkdir()
        self.assertEqual(outcome(self.check(empty)), ("failed", "file_missing"))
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
        # The runtime check also fails for a layer QGIS never created; `qgis.runtime_load` is the check that names it.
        hint = entries["qgis.layer_tree_resolves"]["fix_hint"]
        self.assertIn("qgis.layer_ids_survive_load", hint)
        self.assertIn("a group embedded from another project", hint)
        self.assertIn("QGIS did not create the layer: qgis.runtime_load names it", hint)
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

    def test_validate_reports_a_short_id_for_a_selected_qgis_target(self) -> None:
        from openmapstack.validation import validate_project

        root = self.build("validate")
        checks = {check.id: check for check in validate_project(root / "project.yaml").checks}
        self.assertEqual(checks["delivery.qgis.qgis.layer_ids_survive_load"].status, "passed")
        self.shorten_ids(root)
        checks = {check.id: check for check in validate_project(root / "project.yaml").checks}
        self.assertEqual(checks["delivery.qgis.qgis.layer_ids_survive_load"].status, "failed")
        self.assertIn("more than 10 characters", checks["delivery.qgis.qgis.layer_ids_survive_load"].message)

    def test_validate_reports_a_short_id_for_a_map_project_without_delivery(self) -> None:
        # The older manifest shape: no `delivery` block, a map as primary view, project.qgz beside it.
        import yaml
        from openmapstack.validation import validate_project

        def build(layer_id: str | None, tree: list[str]) -> dict:
            root = self.build("legacy")
            manifest = yaml.safe_load((root / "project.yaml").read_text(encoding="utf-8"))
            manifest.pop("delivery")
            manifest.setdefault("presentation", {})["primary_view"] = "map"
            (root / "project.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
            with zipfile.ZipFile(root / "project.qgz", "w") as archive:
                archive.writestr("project.qgs", qgs([(layer_id, "L")] if layer_id is not None else [], tree))
            return {check.id: check for check in validate_project(root / "project.yaml").checks}

        checks = build("candidates", ["candidates"])
        self.assertEqual((checks["qgis.layer_ids"].status, checks["qgis.layer_ids"].details["code"]), ("failed", "layer_id_too_short"))
        self.assertEqual(build("candidates_layer", ["candidates_layer"])["qgis.layer_ids"].status, "passed")
        self.assertNotIn("qgis.layer_ids", build(None, []), "no layers: qgis.layer_crs already reports it")

    def test_committed_projects_keep_their_ids(self) -> None:
        for relative in ("examples/tartu-development/project.qgz", "examples/nyc-private-mobility/project.qgz",
                         "examples/nyc-private-mobility/project.qgs", "examples/terrain-slope/project.qgz"):
            with self.subTest(project=relative):
                path = REPO_ROOT / relative
                result = qgis_checks.layer_ids_survive_load(path.parent, path=path.name)
                self.assertEqual(result.status, "passed", result.detail)

    def test_ci_runs_the_qgis_tests_in_the_container_and_requires_pyqgis(self) -> None:
        import yaml

        text = (REPO_ROOT / ".github/workflows/qgis-layer-tree.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        paths = set((workflow.get("on") or workflow.get(True))["pull_request"]["paths"])
        for needed in ("openmapstack/checks/**", "tests/test_qgis_layer_ids.py", "tests/evals/helpers.py",
                       "examples/delivery-profiles/**", "examples/tartu-development/project.qgz",
                       "examples/nyc-private-mobility/project.qg*", "examples/terrain-slope/project.qgz"):
            self.assertIn(needed, paths)
        self.assertIn("qgis/qgis:3.44-trixie", text)
        self.assertIn("OPENMAPSTACK_REQUIRE_QGIS=1", text)
        # The first class is the guard: without it a failed PyQGIS import turns every test into a skip.
        self.assertIn("tests.test_qgis_layer_ids.QgisRequiredTests", text)
        self.assertIn("tests.test_qgis_layer_ids.InQgisTests", text)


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
            ([("candidates_layer", "A"), ("roads", "B")], ["candidates_layer", "roads"]),
            ([("candidates_layer", "A")], ["candidates_layer", "main_roads_layer"]),
            ([("candidates_layer", "A"), ("candidates_layer", "B")], ["candidates_layer"]),
            ([("candidates_layer", "A")], []),
        ]
        documents = [(f"{layers} / {tree}", qgs(layers, tree)) for layers, tree in shapes]
        documents += [(label, document(id_markup, tree_markup)) for label, id_markup, tree_markup in NOT_PLAIN + PLAIN_KEPT]
        for label, text in documents:
            with self.subTest(shape=label):
                workspace = raw_project(text)
                static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
                runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
                summary = f"static {outcome(static)} {static.detail} | runtime {outcome(runtime)} {runtime.detail}"
                # The static check must never pass a project whose tree QGIS cannot resolve.
                if runtime.status == "failed":
                    self.assertEqual(static.status, "failed", summary)
                # It is stricter than QGIS in two declared ways only: an id that is not plain text, and two
                # layers under one id (QGIS loads the first, whose tree entry resolves).
                if static.status == "failed" and static.data["code"] not in {"layer_id_not_plain", "layer_id_duplicate"}:
                    self.assertEqual(runtime.status, "failed", summary)

    def test_qgis_reads_the_not_plain_shapes_in_ways_the_document_does_not_show(self) -> None:
        # Why the static check refuses these: the same-looking ids resolve in some shapes and not in others.
        resolved = {label: qgis_checks.layer_tree_resolves(raw_project(document(id_markup, tree_markup)), path="project.qgs").status
                    for label, id_markup, tree_markup in NOT_PLAIN}
        self.assertEqual(resolved["CDATA id"], "passed")
        self.assertEqual(resolved["comment inside id"], "passed")
        self.assertEqual(resolved["element inside id"], "failed")
        self.assertEqual(resolved["astral character as a numeric reference"], "failed")
        self.assertEqual(resolved["tab inside the tree id only"], "failed")

    def test_embedded_layer_ids_follow_the_same_rule_in_qgis(self) -> None:
        for embedded_id, kept in (("roads", False), ("roads_laye", False), ("roads_layer", True),
                                  ("Roads_b0e69f78_6281_42c1_9b9a_0c2f03403407", True)):
            with self.subTest(embedded_id=embedded_id):
                workspace = embedding_project(embedded_id)
                static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
                runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
                summary = f"static {outcome(static)} {static.detail} | runtime {outcome(runtime)} {runtime.detail}"
                if kept:
                    self.assertEqual((static.status, runtime.status), ("passed", "passed"), summary)
                    self.assertIn(embedded_id, runtime.data["loaded_layer_ids"])
                else:
                    self.assertEqual((outcome(static), outcome(runtime)),
                                     (("failed", "layer_id_too_short"), ("failed", "layer_tree_unresolved")), summary)
                    self.assertEqual(runtime.data["unresolved"], [embedded_id])
                    self.assertNotIn(embedded_id, runtime.data["loaded_layer_ids"])
                    self.assertEqual(len(runtime.data["loaded_layer_ids"]), 2, "QGIS loaded the layer, under a generated id")

    def test_other_embedded_shapes_agree_with_qgis(self) -> None:
        cases = [(f"tree entry only, {properties}, {embedded_id}",
                  embedding_project(embedded_id, shape="tree entry", properties=properties), resolves)
                 for properties in EMBEDDED_PROPERTIES
                 for embedded_id, resolves in (("roads", False), ("roads_layer_long_id", True))]
        cases += [("embedded id with a tab", embedding_project("roads layer_one", attribute_id="roads\tlayer_one"), False),
                  ("embedded id with a space", embedding_project("roads layer_one"), True)]
        for label, workspace, resolves in cases:
            with self.subTest(shape=label):
                static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
                runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
                summary = f"static {outcome(static)} {static.detail} | runtime {outcome(runtime)} {runtime.detail}"
                self.assertEqual(runtime.status, "passed" if resolves else "failed", summary)
                self.assertEqual(static.status, "passed" if resolves else "failed", summary)

    def test_embedded_group_resolves_or_not_by_the_other_projects_ids(self) -> None:
        # Why the static check only warns: the same document resolves or does not, by what the other project holds.
        for properties in EMBEDDED_PROPERTIES:
            for other_id, resolves in (("roads", False), ("roads_layer_long_id", True)):
                with self.subTest(properties=properties, other_id=other_id):
                    workspace = embedding_project(other_id, shape="group", properties=properties)
                    static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
                    runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
                    self.assertEqual(outcome(static), ("warning", "embedded_group_not_judged"), static.detail)
                    self.assertEqual(runtime.status, "passed" if resolves else "failed", runtime.detail)
                    self.assertEqual(len(runtime.data["loaded_layer_ids"]), 2, "the group's layer was loaded")
        # A layer of the project's own that is in no tree entry, beside an embedded group: a warning on both sides.
        workspace = embedding_project("roads_layer_long_id", shape="group")
        text = (workspace / "project.qgs").read_text(encoding="utf-8")
        (workspace / "project.qgs").write_text(text.replace(entry("own_layer_id_1"), ""), encoding="utf-8")
        static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
        runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
        self.assertEqual((outcome(static), outcome(runtime)),
                         (("warning", "layer_not_in_tree"), ("warning", "layer_not_in_tree")), f"{static.detail} | {runtime.detail}")

    def test_a_layer_qgis_cannot_create_fails_in_both_runtime_checks(self) -> None:
        # The document's ids are fine. The tree entry holds no layer, and `qgis.runtime_load` names the layer.
        text = qgs([("candidates_layer", "A"), ("second_layer_id", "B")], ["candidates_layer", "second_layer_id"])
        marker = '<maplayer type="vector" geometry="Polygon"><id>second_layer_id'
        self.assertEqual(text.count(marker), 1)
        workspace = raw_project(text.replace(marker, '<maplayer type="no_such_type" geometry="Polygon"><id>second_layer_id'))
        self.assertEqual(qgis_checks.layer_ids_survive_load(workspace, path="project.qgs").status, "passed")
        result = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
        self.assertEqual(outcome(result), ("failed", "layer_tree_unresolved"), result.detail)
        self.assertEqual(result.data["unresolved"], ["second_layer_id"])
        self.assertEqual(result.data["loaded_layer_ids"], ["candidates_layer"])
        loaded = qgis_checks.runtime_load(workspace, path="project.qgs")
        self.assertEqual(outcome(loaded), ("failed", "layers_not_created"), loaded.detail)
        self.assertEqual(loaded.data["not_created"], ["second_layer_id"])

    def test_decoding_and_a_default_namespace_agree_with_qgis(self) -> None:
        declared = '<?xml version="1.0" encoding="ISO-8859-1"?>'
        cases = {
            "latin-1 bytes, eleven characters": (declared + document("<id>kõrgus_laye</id>", entry("kõrgus_laye"))).encode("latin-1"),
            "utf-8 bytes declared latin-1, ten characters": (declared + document("<id>abcdefghiõ</id>", entry("abcdefghiõ"))).encode("utf-8"),
            "utf-16 with a byte order mark": document("<id>kõrgus_kiht</id>", entry("kõrgus_kiht")).encode("utf-16"),
            "default namespace": document("<id>candidates_layer</id>", entry("candidates_layer"),
                                          root='<qgis version="3.44.0" xmlns="http://example.org/q">').encode("utf-8"),
        }
        for label, data in cases.items():
            with self.subTest(shape=label):
                workspace = raw_project(data)
                static = qgis_checks.layer_ids_survive_load(workspace, path="project.qgs")
                runtime = qgis_checks.layer_tree_resolves(workspace, path="project.qgs")
                self.assertEqual(static.status == "failed", runtime.status == "failed",
                                 f"static {outcome(static)} {static.detail} | runtime {outcome(runtime)} {runtime.detail}")

    def test_runtime_check_outcomes_without_layers_file_or_tree(self) -> None:
        self.assertEqual(outcome(qgis_checks.layer_tree_resolves(make_workspace())), ("failed", "file_missing"))
        empty = raw_project('<qgis version="3.44.0"><layer-tree-group name=""/><projectlayers/></qgis>')
        self.assertEqual(outcome(qgis_checks.layer_tree_resolves(empty, path="project.qgs")), ("not_testable", "no_layers"))
        no_entry = raw_project(document("<id>candidates_layer</id>", ""))
        result = qgis_checks.layer_tree_resolves(no_entry, path="project.qgs")
        self.assertEqual(outcome(result), ("failed", "layer_tree_empty"), result.detail)
        self.assertEqual(result.data["loaded_layer_ids"], ["candidates_layer"])

    def test_layer_outside_the_tree_is_a_warning_in_qgis_too(self) -> None:
        workspace = project([("candidates_layer", "A"), ("lookup_table_layer", "B")], ["candidates_layer"])
        result = qgis_checks.layer_tree_resolves(workspace)
        self.assertEqual(outcome(result), ("warning", "layer_not_in_tree"), result.detail)
        self.assertEqual(result.data["outside_tree"], ["lookup_table_layer"])

    def test_every_example_project_resolves_in_qgis(self) -> None:
        # This proves ids, not drawable projects. The Tartu and terrain examples do not commit their derived
        # data, so on a fresh checkout their layers load as invalid; an invalid layer keeps its id and its
        # tree entry still holds it. Whether a project draws is `qgis.runtime_load`'s question.
        projects = [(REPO_ROOT / "examples/nyc-private-mobility", "project.qgz"),
                    (REPO_ROOT / "examples/nyc-private-mobility", "project.qgs"),
                    (REPO_ROOT / "examples/tartu-development", "project.qgz"),
                    (REPO_ROOT / "examples/terrain-slope", "project.qgz")]
        delivery = PlanTests("build").build("in-qgis")
        projects.append((delivery, "project.qgz"))
        for root, name in projects:
            with self.subTest(project=str(root / name)):
                result = qgis_checks.layer_tree_resolves(root, path=name)
                self.assertEqual(result.status, "passed", result.detail)
        # The delivery example was the affected one: with its old id its tree entry holds no layer.
        PlanTests("shorten_ids").shorten_ids(delivery)
        self.assertEqual(outcome(qgis_checks.layer_tree_resolves(delivery)), ("failed", "layer_tree_unresolved"))
        self.assertEqual(qgis_checks.runtime_load(delivery).status, "passed", "layers still load as valid")


if __name__ == "__main__":
    unittest.main()
