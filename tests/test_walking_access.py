"""The walking-access reference (walking-access.md).

The OSM walk-network section moved from analytics.md stays whole and linked, and
it names only tools with registry entries: engine-scale routing and scheduled
transit stay in analytics.md. walking-access.md and mobility-analysis.md read as
standalone files for a skill that installs them without the rest of the product.
The shipped Python snippets run offline on a synthetic extract: the walk network
is read from a pinned file, never downloaded.

The executed classes need osmnx; they skip without it. CI runs them in
.github/workflows/osm-network-tools.yml.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
from pathlib import Path
import re
import shutil
import socket
import tempfile
import types
import unittest
from unittest import mock

from tests.test_osm_features import github_slug, no_network, section_body, working_directory
from tests.test_standalone_specialists import HANDOFF_SKILLS, _check_ids, _product, kept_lines

ROOT = Path(__file__).resolve().parents[1]
REFERENCES = ROOT / "skills/open-map-stack/references"
CANONICAL = REFERENCES / "walking-access.md"
ANALYTICS = REFERENCES / "analytics.md"
MOBILITY = REFERENCES / "mobility-analysis.md"
NETWORK_HEADING = "### Network from OSM in one line"
NETWORK_ANCHOR = "network-from-osm-in-one-line"
EUCLIDEAN_SENTENCE = "A Euclidean buffer is never reported as walking access."
MEMORY_WARNING = ("> `osmnx` builds the graph entirely in memory, so it cannot hold a whole country. "
                  "Cut a country-sized PBF to the study area with `osmium-tool` first, or stream it with "
                  "`pyosmium` handlers; `pyrosm` can then read the city- or region-sized extract into "
                  "GeoDataFrames or a graph.")
PANDANA_SENTENCE = ("For many origins, use **pandana** (contraction hierarchies, very fast on a static network; "
                    "it snaps points by planar distance, so pass projected coordinates, and check its licence "
                    "before using it in a hosted service).")
# analytics.md keeps the engine-scale and population sections (record 0013).
KEPT_ANALYTICS_HEADINGS = (
    "## Network analysis",
    "### Choosing a routing engine",
    "### Self-host pattern (Valhalla example)",
    "### Valhalla matrix limits — read this before sizing batches",
    "### Isochrones",
    "### Per-POI isochrones beat per-origin matrix for accessibility audits",
    NETWORK_HEADING,
    "## Mobility / accessibility analysis",
    "### Observed GPS trajectories and privacy",
    "## Quick selection guide",
)
# Engine-scale routing and scheduled transit have no registry entries; they stay in analytics.md.
OUT_OF_SCOPE = re.compile(r"(?i)valhalla|osrm|graphhopper|openrouteservice|pgrouting|r5py|isochrone|plain-graph")


def copies() -> list[Path]:
    return sorted(ROOT.glob("skills/*/references/walking-access.md"))


def engine_names(text: str) -> list[str]:
    """Each out-of-scope engine or method named in ``text``, as `line N: match`."""
    return [f"line {number}: {match.group(0)}"
            for number, line in enumerate(text.splitlines(), start=1)
            for match in OUT_OF_SCOPE.finditer(line)]


def stub_problems(text: str) -> list[str]:
    """Why the analytics.md stub under the moved heading is not a short link to it."""
    if NETWORK_HEADING not in text.splitlines():
        return [f"heading line missing: {NETWORK_HEADING}"]
    body = [line for line in section_body(text, NETWORK_HEADING) if line.strip()]
    problems = []
    if len(body) > 3:
        problems.append(f"stub has {len(body)} non-blank lines: {body}")
    if f"walking-access.md#{NETWORK_ANCHOR}" not in "\n".join(body):
        problems.append(f"stub does not link walking-access.md#{NETWORK_ANCHOR}: {body}")
    return problems


def unresolved_stub_anchors(analytics: str, target: str) -> list[str]:
    """Anchors in the stub's links to walking-access.md that name no heading in ``target``."""
    body = "\n".join(section_body(analytics, NETWORK_HEADING))
    links = re.findall(r"\]\(walking-access\.md#([^)]+)\)", body)
    if not links:
        return ["the stub has no anchor link to walking-access.md"]
    slugs = {github_slug(line) for line in target.splitlines() if re.match(r"#{1,6} ", line)}
    return [f"walking-access.md#{anchor} names no heading" for anchor in links if anchor not in slugs]


class MovedSectionTests(unittest.TestCase):
    def test_every_shipped_copy_holds_the_moved_section(self, texts: dict[str, str] | None = None):
        if texts is None:
            self.assertIn(CANONICAL, copies())
            texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        for where, text in texts.items():
            with self.subTest(path=where):
                self.assertIn(NETWORK_HEADING, text.splitlines(), f"heading line missing: {NETWORK_HEADING}")
                self.assertIn(MEMORY_WARNING, text)
                self.assertIn(PANDANA_SENTENCE, text)
                self.assertIn(EUCLIDEAN_SENTENCE, text)

    def test_analytics_keeps_a_short_stub_that_links_to_the_section(self, text: str | None = None):
        text = ANALYTICS.read_text(encoding="utf-8") if text is None else text
        self.assertEqual(stub_problems(text), [])

    def test_stub_anchor_matches_the_heading_slug(self, target: str | None = None):
        target = CANONICAL.read_text(encoding="utf-8") if target is None else target
        self.assertEqual(unresolved_stub_anchors(ANALYTICS.read_text(encoding="utf-8"), target), [])

    def test_analytics_keeps_the_engine_and_population_sections(self, text: str | None = None):
        lines = (ANALYTICS.read_text(encoding="utf-8") if text is None else text).splitlines()
        self.assertEqual([heading for heading in KEPT_ANALYTICS_HEADINGS if heading not in lines], [])

    def test_no_engine_scale_routing_or_transit(self, texts: dict[str, str] | None = None):
        if texts is None:
            texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        for where, text in texts.items():
            with self.subTest(path=where):
                self.assertEqual(engine_names(text), [], f"{where} names an out-of-scope engine")


# The references a walking-access skill installs with these two files (record 0013).
INSTALLED_WITH = frozenset({"walking-access.md", "mobility-analysis.md", "data-sources.md",
                            "formats-and-crs.md", "companion-skills.md"})
STANDALONE = ("walking-access.md", "mobility-analysis.md")
# The preset label and both sentences that use it stay as they are (record 0013).
OMS_GENERAL_SENTENCES = (
    "Label results that use them `oms_general_v1` and record every value you override.",
    "`methodology_id` and its version, for example `oms_general_v1` or `oecd_local_data` "
    "with the date the method page was read;",
)
MARKDOWN_LINK = re.compile(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)")


def standalone_problems(name: str, text: str) -> list[str]:
    """`name:line: reason` for each line a reader without the rest of the product cannot use.

    Outside marked optional blocks: a product name, a check id, or a product reference
    that is not installed with these files. Anywhere, even inside a block: a Markdown
    link to a reference outside the installed set, because every installed link must resolve.
    """
    product, check_ids = _product(), _check_ids()
    references = {path.name for path in REFERENCES.glob("*.md")}
    found = []
    for number, line, _ in kept_lines(text):
        if product.search(line) or check_ids.search(line) or HANDOFF_SKILLS.search(line):
            found.append(f"{name}:{number}: product name or check id: {line.strip()[:120]}")
        for ref in re.findall(r"[\w-]+\.md\b", line):
            if ref in references and ref not in INSTALLED_WITH:
                found.append(f"{name}:{number}: missing reference {ref}")
    for number, line in enumerate(text.splitlines(), start=1):
        for target in MARKDOWN_LINK.findall(line):
            if target not in INSTALLED_WITH:
                found.append(f"{name}:{number}: link does not resolve in the install: {target}")
    return sorted(set(found))


def flat(text: str) -> str:
    """The text with every run of whitespace, line breaks included, as one space."""
    return re.sub(r"\s+", " ", text)


class StandaloneReferenceTests(unittest.TestCase):
    def texts(self, overrides: dict[str, str] | None) -> dict[str, str]:
        texts = {name: (REFERENCES / name).read_text(encoding="utf-8") for name in STANDALONE}
        texts.update(overrides or {})
        return texts

    def test_both_files_read_standalone(self, overrides: dict[str, str] | None = None):
        for name, text in self.texts(overrides).items():
            with self.subTest(name=name):
                self.assertEqual(standalone_problems(name, text), [])

    def test_mobility_points_at_walking_access_not_analytics(self, overrides: dict[str, str] | None = None):
        links = MARKDOWN_LINK.findall(self.texts(overrides)["mobility-analysis.md"])
        self.assertIn("walking-access.md", links)
        self.assertNotIn("analytics.md", links)

    def test_the_oms_general_v1_label_is_unchanged(self, overrides: dict[str, str] | None = None):
        text = flat(self.texts(overrides)["mobility-analysis.md"])
        missing = [sentence for sentence in OMS_GENERAL_SENTENCES if sentence not in text]
        self.assertEqual(missing, [], "the oms_general_v1 label sentences changed")


try:
    import networkx as nx
    import osmnx as ox
except ImportError:  # the core test environment has no osmnx
    nx = ox = None

FIXTURE = ROOT / "evals/fixtures/walking-access/walk-network.osm"
SNIPPET_HEADINGS = (NETWORK_HEADING,)
EXTRACT_DATE = "2026-01-01"
DEFAULT_SUBSTITUTIONS = {
    '"<pinned extract file>"': f'"{FIXTURE.name}"',
    '"<source URL>"': '"https://example.invalid/osm/walk-network.osm"',
    '"<extract date>"': f'"{EXTRACT_DATE}"',
}
# OSMnx calls that reach Nominatim or Overpass; the *_from_xml readers do not.
LIVE_NETWORK = re.compile(r"ox\.(graph_from_(?!xml\b)\w+|features_from_(?!xml\b)\w+|geocode\w*)")
# Fixture node ids (see the fixture's layout in evals/fixtures/walking-access/).
ONEWAY_ENDS = (106, 107)       # One-way Street, mapped from 107 to 106 with oneway=yes
ISLAND = {201, 202}            # Island Path, across the river; a motorway and a building touch it
FIELD_PATH = {301, 302}        # a small walkable component near origin O4; nothing touches it


def python_blocks_by_heading(text: str) -> dict[str, list[str]]:
    """Each heading line mapped to the ```python blocks that follow it before the next heading."""
    blocks: dict[str, list[str]] = {}
    heading = None
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() == "```python":
            end = lines.index("```", index + 1)
            blocks.setdefault(heading, []).append("\n".join(lines[index + 1:end]))
            index = end + 1
            continue
        if re.match(r"#{1,6} ", line):
            heading = line
        index += 1
    return blocks


def live_network_calls(code: str) -> list[str]:
    return [match.group(1) for match in LIVE_NETWORK.finditer(code)]


def shipped_snippets(text: str, substitutions: dict[str, str]) -> list[str]:
    """The snippets under SNIPPET_HEADINGS, one per heading, with the placeholders filled in."""
    blocks = python_blocks_by_heading(text)
    snippets = []
    for heading in SNIPPET_HEADINGS:
        found = blocks.get(heading, [])
        if len(found) != 1:
            raise AssertionError(f"expected one python block under {heading!r}, found {len(found)}")
        snippets.append(found[0])
    joined = "\n".join(snippets)
    for placeholder in substitutions:
        if placeholder not in joined:
            raise AssertionError(f"placeholder {placeholder} is missing from the shipped snippets")
    resolved = []
    for snippet in snippets:
        for placeholder, value in substitutions.items():
            snippet = snippet.replace(placeholder, value)
        left = re.findall(r'"<[^">]+>"', snippet)
        if left:
            raise AssertionError(f"placeholder(s) left after substitution: {left}")
        resolved.append(snippet)
    return resolved


@contextmanager
def no_python_network():
    """no_network() from test_osm_features, plus name lookups and requests' own send."""
    def refuse(*args, **kwargs):
        raise OSError("network access is stubbed out in this test")

    import requests

    with no_network(), mock.patch.object(socket, "getaddrinfo", refuse), \
            mock.patch.object(socket, "gethostbyname", refuse), \
            mock.patch.object(requests.Session, "send", refuse):
        yield


@contextmanager
def osmnx_settings_restored():
    """Put back every ox.settings value a snippet changes: the tests share one process."""
    saved = {name: copy.deepcopy(value) for name, value in vars(ox.settings).items()
             if not name.startswith("_") and not isinstance(value, types.ModuleType) and not callable(value)}
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(ox.settings, name, value)


def run_shipped_snippets(out_dir: Path, text: str | None = None,
                         substitutions: dict[str, str] = DEFAULT_SUBSTITUTIONS,
                         working_dir: Path | None = None, while_open=None,
                         refuse_live: bool = True) -> dict:
    """Run the walking-access.md snippets in ``out_dir`` on the fixture extract.

    The fixture copied into ``out_dir`` stands in for the pinned extract. The
    snippets run in one namespace with ``out_dir`` as the working directory;
    ``working_dir`` overrides that for a negative control. ``while_open(namespace)``
    runs after the snippets, in the same working directory. Returns the namespace.
    ``refuse_live=False`` lets a mutation reach the network stub instead of this guard.
    """
    if text is None:
        text = CANONICAL.read_text(encoding="utf-8")
    snippets = shipped_snippets(text, substitutions)
    if refuse_live:
        for snippet in snippets:
            for name in live_network_calls(snippet):
                raise AssertionError(f"a shipped snippet downloads a live network: {name}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE, out_dir / FIXTURE.name)
    (out_dir / "cache").mkdir(exist_ok=True)
    namespace: dict = {"__name__": "walking_access_snippets"}
    with osmnx_settings_restored(), no_python_network(), \
            working_directory(out_dir if working_dir is None else working_dir):
        for snippet in snippets:
            exec(compile(snippet, str(CANONICAL), "exec"), namespace)
        if while_open is not None:
            while_open(namespace)
    return namespace


class LiveNetworkTextTests(unittest.TestCase):
    """No shipped copy builds the walk network from a live download (#333). Needs no osmnx."""

    def test_no_copy_downloads_a_live_network(self, texts: dict[str, str] | None = None):
        if texts is None:
            self.assertIn(CANONICAL, copies())
            texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        for where, text in texts.items():
            with self.subTest(path=where):
                self.assertEqual(live_network_calls(text), [], f"{where} downloads a live network")
                self.assertIn("ox.graph_from_xml(", text)


@unittest.skipUnless(ox, "osmnx is not installed: run in the OSM network venv (osm-network-tools.yml)")
class PinnedNetworkTests(unittest.TestCase):
    """The shipped network block builds the walk network from the pinned fixture, offline (#333)."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.temp.name) / "walk-access"
        try:
            cls.ns = run_shipped_snippets(cls.out)
        except BaseException:
            cls.temp.cleanup()
            raise
        cls.G = cls.ns["G"]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_the_pin_records_the_extract(self):
        pin = self.ns["pin"]
        self.assertEqual(pin["sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
        self.assertEqual(pin["extract_date"], EXTRACT_DATE)

    def test_only_walkable_ways_become_edges(self):
        # The fixture's motorway and building would join the island to the grid.
        bad = []
        for u, v, data in self.G.edges(data=True):
            highway = data.get("highway")
            values = highway if isinstance(highway, list) else [highway]
            if highway is None or {"motorway", "motorway_link"} & set(values):
                bad.append((u, v, highway))
        self.assertEqual(bad, [], "an edge lacks a highway tag or is a motorway")

    def test_a_one_way_street_is_walkable_both_ways(self):
        a, b = ONEWAY_ENDS
        self.assertTrue(self.G.has_edge(b, a), "the mapped direction of the one-way street is missing")
        self.assertTrue(self.G.has_edge(a, b), "walkers cannot walk the one-way street against its direction")

    def test_every_walkable_component_stays_on_its_own(self):
        # graph_from_xml drops components before the filter runs: with retain_all=False the
        # field path goes, and the island survives only because a motorway joins it.
        for name, nodes in (("island", ISLAND), ("field path", FIELD_PATH)):
            with self.subTest(component=name):
                missing = sorted(nodes - set(self.G.nodes))
                self.assertEqual(missing, [], f"{name} nodes missing")
                component = nx.node_connected_component(self.G.to_undirected(as_view=True), min(nodes))
                self.assertEqual(component, nodes, f"the {name} is joined to other nodes")

    def test_the_network_is_cached_in_the_output_directory(self):
        self.assertTrue((self.out / "cache/walk.graphml").is_file())
        self.assertEqual(Path(ox.settings.cache_folder), Path("./cache"),
                         "the snippet's settings leaked out of the run")


if __name__ == "__main__":
    unittest.main()
