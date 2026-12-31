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
import ast
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import socket
import tempfile
import types
import unittest
from unittest import mock
import warnings

from tests.test_osm_features import github_slug, no_network, recorded_distance, section_body, spatial_connection_or_skip
from tests.test_osm_features import run_shipped_snippets as run_osm_features_snippets, working_directory
from tests.test_standalone_specialists import HANDOFF_SKILLS, _check_ids, _product, kept_lines

ROOT = Path(__file__).resolve().parents[1]
REFERENCES = ROOT / "skills/open-map-stack/references"
SKILL_MD = ROOT / "skills/accessibility-analysis/SKILL.md"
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
# Points snap to nodes, so the network keeps every node (#338 review, blocker 1).
NO_SIMPLIFY_SENTENCE = ("Do not simplify the graph with `ox.simplify_graph`: it removes every node that is not a "
                        "junction or a dead end, and points snap to nodes, so a point beside the middle of a long "
                        "street would be unsnapped or snapped to a far dead end.")
# Snapping ignores barriers (#338 review, item 5): a limit every copy states.
BARRIER_SENTENCE = ("Snapping is a straight line that crosses rivers, railways and fences: a point on one bank can "
                    "snap to a node on the far bank and take that bank's walking times, so state this limit and "
                    "check the points that snap across one.")
# The walk filter keeps a cycleway only for the foot values in FOOT_ALLOWED, so it drops one with no foot tag
# (PinnedNetworkTests: way 4008) or with foot=destination: a limit every copy states (#338 delta review, item 2;
# review of that delta, N3). test_the_cycleway_limit_names_the_foot_values_the_filter_keeps ties it to the code.
CYCLEWAY_SENTENCE = ("A cycleway stays in the walk network only when its `foot` tag is yes, designated or permissive: "
                     "one with no `foot` tag, or with another value such as `destination`, is dropped. Where walkers "
                     "may use a cycleway unless a sign forbids it, as the traffic rules of some countries allow, that "
                     "understates walking access: state this limit with the result, and record any change to the "
                     "filter.")
PANDANA_SENTENCE = ("For many origins, use **pandana** (contraction hierarchies, very fast on a static network; "
                    "it snaps points by planar distance, so pass projected coordinates, and check its licence "
                    "before using it in a hosted service).")
# pandana's three silent errors and the refusal, beside the pandana sentence in every copy (#338 review,
# blocker 2). PandanaTrapTests checks each fact with pandana itself on the fixture.
PANDANA_WARNINGS = (
    "A pair with no path gets the length 4294967.295 and only a warning: treat it as no path, never as a time.",
    "`nearest_pois` gives a node that finds no destination within the search distance that distance as its "
    "time, so with the time limit as the search distance an origin with no path counts as covered: keep only "
    "the times that come with a destination id.",
    "`get_node_ids` and `set_pois` snap a point to the nearest node at any distance, and with `mapping_distance` "
    "they drop the points beyond it without a mark: snap as [below](#snap-origins-and-destinations) and count "
    "the unsnapped points apart.",
    "Report a pandana result only after the pandana block's check has passed, and report the share it checked: "
    "networkx recomputes every snapped origin's walk to a sample of snapped destinations fixed by a seed, so a fault "
    "confined to a destination outside the sample is not caught.",
)
# What the check covers, beside the block (#338 delta review, item 1): a sample, not every destination, and
# only snapped points, since the block routes no unsnapped one (review of that delta, N2).
# PandanaSnippetTests.test_a_fault_outside_the_sample_is_not_caught shows the limit with pandana itself.
PANDANA_CHECK_SENTENCES = (
    "Before the result is used, networkx recomputes every snapped origin's walk to a sample of snapped destinations "
    "on the same cut edge times, and the block stops when a time it reports or a status within the limit disagrees "
    "with networkx by more than `TOLERANCE_S`.",
    "The sample is `CHECK_DESTINATIONS` snapped destinations drawn with the seed `CHECK_SEED`, or every snapped "
    "destination when there are no more.",
    "It catches a fault that runs through pandana's results, as its no-path value and its fill value do, but not a "
    "fault confined to a destination outside the sample, so the record states the destinations checked out of the "
    "destinations routed, and the answer reports that share.",
)
# The promise the check does not keep: every pandana result checked against networkx.
REFUTED_PANDANA_PROMISE = "never report a pandana result that was not checked against networkx"
# What to watch at city scale and when to switch (#338 review, item 6; round 2, F3-F5). The measured sizes age
# with hosts and versions, so they are in registry/reviews/walking-access-scale.md and the text carries no number.
SCALE_SENTENCES = (
    "The networkx block searches the whole network once for each destination and keeps every time it finds, so "
    "its run time and memory grow with the destinations times the nodes of `G`, and its loop over the origins adds "
    "time that grows with the origins times the destinations.",
    "Watch the node count, the destination count, the origin count and the memory of the run.",
    "Its memory grows with the nodes times the destinations, because `nearest_pois` returns a row for every node "
    "and two columns for every destination, and with the origins times the destinations, because the block keeps "
    "a time for every pair.",
    "So when many origins reach nothing within the limit, the block costs more time and memory than the networkx "
    "one.",
    "Run this block in the place of the networkx one when that block is too slow or too large and most origins "
    "reach a destination within the limit; when many origins reach nothing within it, keep the networkx block.",
)
# pandana's maintenance and its threads, which the registry entry records and a standalone install must also
# state (#338 review, round 2).
PANDANA_PLATFORM_SENTENCES = (
    "pandana's maintenance is in doubt: pyrosm deprecates its pandana export, calling pandana unmaintained and "
    "incompatible with the current NumPy on Windows, so check that pandana installs and runs on the target "
    "platform before you rely on it.",
    "pandana builds its contraction hierarchy with one thread per core by default; on a busy shared host that was "
    "many times slower than one thread, so there set `OMP_NUM_THREADS` to one before pandana is first imported.",
)
# Claims the measurements contradicted: neither may come back.
REFUTED_SCALE_CLAIMS = ("the number of origins adds little", "costs about as much as the networkx one")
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
                self.assertIn(NO_SIMPLIFY_SENTENCE, flat(text))
                self.assertIn(BARRIER_SENTENCE, flat(text))
                self.assertIn(CYCLEWAY_SENTENCE, flat(text))
                for sentence in PANDANA_WARNINGS + PANDANA_PLATFORM_SENTENCES + PANDANA_CHECK_SENTENCES:
                    self.assertIn(sentence, flat(text))
                self.assertFalse(REFUTED_PANDANA_PROMISE in flat(text).casefold(),
                                 f"{where} promises more than the pandana check covers")
                self.assertEqual(len(python_blocks_by_heading(text).get(PANDANA_HEADING, [])), 1,
                                 f"{where} has no pandana block under {PANDANA_HEADING!r}")

    def test_the_cycleway_limit_names_the_foot_values_the_filter_keeps(self):
        # The stated limit lists the foot values that keep a cycleway, so it must list FOOT_ALLOWED exactly
        # (review of the #338 delta, N3: "no foot tag" alone understated what the filter drops).
        match = re.search(r"^FOOT_ALLOWED = (\[[^\]]*\])", CANONICAL.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertIsNotNone(match, "no FOOT_ALLOWED list in the walk filter block")
        values = ast.literal_eval(match.group(1))
        phrase = f"foot tag is {', '.join(values[:-1])} or {values[-1]}"
        texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        texts[str(SKILL_MD.relative_to(ROOT))] = SKILL_MD.read_text(encoding="utf-8")
        for where, text in texts.items():
            with self.subTest(path=where):
                self.assertIn(phrase, flat(text).replace("`", ""),
                              f"{where}: the cycleway limit names other foot values than the filter keeps")

    def test_every_copy_says_what_to_watch_at_scale_without_numbers(self, texts: dict[str, str] | None = None):
        if texts is None:
            self.assertIn(CANONICAL, copies())
            texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        for where, text in texts.items():
            with self.subTest(path=where):
                body = section_body(text, PANDANA_HEADING)  # the prose before the block
                prose = flat(" ".join(body[:body.index("```python")] if "```python" in body else body))
                for sentence in SCALE_SENTENCES:
                    self.assertIn(sentence, prose)
                for claim in REFUTED_SCALE_CLAIMS:
                    self.assertNotIn(claim, flat(text), f"{where} repeats a refuted scale claim")
                self.assertEqual(re.findall(r"\d[\d,.]*", prose), [],
                                 f"{where}: a measured size belongs in the registry, not in the skill text")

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
    from pandas import isna as pd_isna
except ImportError:  # the core test environment has no osmnx
    nx = ox = pd_isna = None

FIXTURES = ROOT / "evals/fixtures/walking-access"
FIXTURE = FIXTURES / "walk-network.osm"
ORIGINS = FIXTURES / "origins.geojson"
DESTINATIONS = FIXTURES / "destinations.geojson"
# The provenance record of an OSM extraction that handed the destinations over.
DESTINATIONS_PROVENANCE = FIXTURES / "destinations-provenance.json"
# Files that already exist in the caller's repository. Each run copies them next to its output
# directory, and the snippets read them there, so no run reads or writes a committed fixture.
INPUTS = (FIXTURE, ORIGINS, DESTINATIONS, DESTINATIONS_PROVENANCE)
# Each heading holds one python block; they run in this order in one namespace.
COVERAGE_HEADING = "## Reachable destinations and coverage"
PANDANA_HEADING = "### Many origins with pandana"
SNIPPET_HEADINGS = (
    NETWORK_HEADING,
    "## Preset, speed and time limit",
    "## Snap origins and destinations",
    COVERAGE_HEADING,
    "### Status and reachable fraction",
    "## Write with provenance",
)
# The pandana block runs in the place of the networkx one; the blocks before and after are the same.
PANDANA_SNIPPET_HEADINGS = tuple(PANDANA_HEADING if heading == COVERAGE_HEADING else heading
                                 for heading in SNIPPET_HEADINGS)
CACHE_INSTRUCTION = "Make a `cache` directory inside the output directory"
CWD_INSTRUCTION = "run the snippets below with the output directory as the working directory"
EXTRACT_DATE = "2026-01-01"
# The pinned fixture stands in for an .osm file cut from a larger download.
SOURCE_PIN = {
    "source_sha256": hashlib.sha256(b"synthetic download of walk-network.osm").hexdigest(),
    "clip_bounds": "26.71,58.36,26.74,58.39",
    "osmium_commands": ("osmium extract -b 26.71,58.36,26.74,58.39 download.osm.pbf -o cut.osm.pbf && "
                        "osmium cat cut.osm.pbf -o walk-network.osm"),
    "osmium_version": "osmium version 1.16.0",
}
NETWORK_SUBSTITUTIONS = {
    '"<pinned extract file>"': f'"../{FIXTURE.name}"',
    '"<source URL>"': '"https://example.invalid/osm/walk-network.osm"',
    '"<extract date>"': f'"{EXTRACT_DATE}"',
    '"<SHA-256 of the download>"': f'"{SOURCE_PIN["source_sha256"]}"',
    '"<clip bounds or polygon file>"': f'"{SOURCE_PIN["clip_bounds"]}"',
    '"<osmium-tool commands that cut and converted it>"': f'"{SOURCE_PIN["osmium_commands"]}"',
    '"<osmium-tool version>"': f'"{SOURCE_PIN["osmium_version"]}"',
}
# The snippets run in the output directory and read the inputs where they are, one level up.
DEFAULT_SUBSTITUTIONS = {
    **NETWORK_SUBSTITUTIONS,
    '"<metric CRS>"': '"EPSG:3301"',
    '"<origins file>"': f'"../{ORIGINS.name}"',
    '"<destinations file>"': f'"../{DESTINATIONS.name}"',
    '"<destinations provenance file>"': f'"../{DESTINATIONS_PROVENANCE.name}"',
}
PROVENANCE_KEYS = {
    "source_url", "extract_date", "source_sha256", "clip_bounds", "osmium_commands", "osmium_version",
    "extract_file", "extract_sha256", "walk_filter", "preset", "profile", "walking_speed_kmh",
    "time_limit_min", "snap_max_m", "metric_crs", "origins_file", "origins_sha256", "destinations_file",
    "destinations_sha256", "destinations_provenance", "origins", "snapped", "unsnapped", "covered", "reachable_fraction",
    "osmnx_version", "networkx_version", "geopandas_version", "router", "license", "license_url", "attribution",
    "attribution_url",
}
ATTRIBUTION = "© OpenStreetMap contributors"
# OSMnx calls that reach Nominatim or Overpass, however they are imported; the *_from_xml readers do not.
LIVE_NETWORK = re.compile(r"\b(graph_from_(?!xml\b)\w+|features_from_(?!xml\b)\w+|geocode\w*)")
# Fixture node ids (see the fixture's layout in evals/fixtures/walking-access/).
ONEWAY_ENDS = (106, 107)       # One-way Street, mapped from 107 to 106 with oneway=yes
ISLAND = {201, 202}            # Island Path, across the river; a motorway and a building touch it
FIELD_PATH = {301, 302}        # a small walkable component near origin O4; nothing touches it
# O5 stands 10 m beside node 604, the middle of the 600 m Mill Street (601-607, a node every 100 m),
# which joins the grid at 101 through the 100 m Mill Link. Its nearest junction or dead end is 300 m
# away, beyond the snap limit. The hand-computed walk to D1, the nearest pharmacy, in metres:
MID_BLOCK = "O5"
SHARED_PATH = (101, 601)  # the Mill Link, the only way from Mill Street to the grid
MID_BLOCK_WALK_M = (10     # O5 to node 604
                    + 300  # 604 to 601 along Mill Street
                    + 100  # 601 to 101 along the Mill Link, a shared path (cycleway, foot=designated)
                    + 400  # 101 to 104 to 106 to 107 along West, North and One-way Street
                    + 2)   # 107 to D1
# One fixture way per walk-filter rule, far from every origin and destination: way id -> kept?
FILTER_WAYS = {
    4001: False,  # footway, foot=no
    4002: False,  # service, access=private
    4003: True,   # service, access=private, foot=yes: a private way that allows walkers
    4004: False,  # residential, sidewalk=separate: the sidewalk is mapped as its own way
    4005: False,  # pedestrian, area=yes
    4006: False,  # service, service=private
    4007: True,   # cycleway, foot=yes: a shared path
    4008: False,  # cycleway without a foot tag
}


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


def shipped_snippets(text: str, substitutions: dict[str, str],
                     headings: tuple[str, ...] = SNIPPET_HEADINGS) -> list[str]:
    """The snippets under ``headings``, one per heading, with the placeholders filled in."""
    blocks = python_blocks_by_heading(text)
    snippets = []
    for heading in headings:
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
                         refuse_live: bool = True, headings: tuple[str, ...] = SNIPPET_HEADINGS) -> dict:
    """Run the walking-access.md snippets in ``out_dir`` on the fixture extract.

    The ``INPUTS``, the pinned extract among them, stand in for files that already
    exist in the caller's repository: each is copied into ``out_dir``'s parent
    unless it is there already, and the snippets read it there. The
    snippets run in one namespace with ``out_dir`` as the working directory;
    ``working_dir`` overrides that for a negative control. ``while_open(namespace)``
    runs after the snippets, in the same working directory. Returns the namespace.
    ``refuse_live=False`` lets a mutation reach the network stub instead of this guard.
    ``headings`` runs only those blocks, in order.
    """
    if text is None:
        text = CANONICAL.read_text(encoding="utf-8")
    snippets = shipped_snippets(text, substitutions, headings)
    for instruction in (CACHE_INSTRUCTION, CWD_INSTRUCTION):
        if instruction not in text:
            raise AssertionError(f"the text no longer says: {instruction}")
    if refuse_live:
        for snippet in snippets:
            for name in live_network_calls(snippet):
                raise AssertionError(f"a shipped snippet downloads a live network: {name}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for source in INPUTS:
        if not (out_dir.parent / source.name).exists():
            shutil.copyfile(source, out_dir.parent / source.name)
    (out_dir / "cache").mkdir(exist_ok=True)
    namespace: dict = {"__name__": "walking_access_snippets"}
    with osmnx_settings_restored(), no_python_network(), \
            working_directory(out_dir if working_dir is None else working_dir):
        for snippet in snippets:
            exec(compile(snippet, str(CANONICAL), "exec"), namespace)
        if while_open is not None:
            while_open(namespace)
    return namespace


HANDOFF_SENTENCE = "The receiving task keeps the tag filter and does not decide the tags again."
HANDOFF_FIELD = "\"destinations_provenance\": "
SKILL_HANDOFF_SENTENCE = ("Destinations handed over from an OSM extraction keep their provenance record and tag filter: "
                          "do not decide the tags again.")


class HandoffTextTests(unittest.TestCase):
    """Destinations handed over from an OSM extraction keep its provenance record (#325). Needs no osmnx."""

    def test_every_copy_keeps_the_handed_over_record(self, texts: dict[str, str] | None = None):
        if texts is None:
            self.assertIn(CANONICAL, copies())
            texts = {str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in copies()}
        for where, text in texts.items():
            with self.subTest(path=where):
                self.assertIn(HANDOFF_SENTENCE, flat(text), f"{where} does not keep the tag filter")
                provenance = python_blocks_by_heading(text).get("## Write with provenance", [""])[0]
                self.assertIn(HANDOFF_FIELD, provenance, f"{where} does not copy the record into its own")

    def test_skill_md_states_the_handoff(self, text: str | None = None):
        if text is None:
            text = (ROOT / "skills/accessibility-analysis/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(SKILL_HANDOFF_SENTENCE, flat(text))


OSM_FEATURES = REFERENCES / "osm-features.md"
WORKFLOW = ROOT / ".github/workflows/osm-network-tools.yml"
REQUIREMENTS = ROOT / "evals/requirements-osm-network.txt"
# Files the executed tests read besides their imports; a change to any must run the workflow.
# collection.json: test_accessibility_analysis reads the skill's shared references from it, and
# test_standalone_specialists, which the executed tests import, builds SPECIALISTS from it on import.
WORKFLOW_READS = (CANONICAL, MOBILITY, OSM_FEATURES, FIXTURE, ORIGINS, DESTINATIONS, DESTINATIONS_PROVENANCE,
                  ROOT / "skills/accessibility-analysis/references/walking-access.md", REQUIREMENTS, WORKFLOW,
                  ROOT / "collection.json")


def local_imports(modules: list[str]) -> set[str]:
    """Every tests.* and openmapstack.* module that ``modules`` import, directly or not, with themselves."""
    import ast

    seen: set[str] = set()
    todo = list(modules)
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        path = ROOT / (module.replace(".", "/") + ".py")
        if not path.is_file():
            path = ROOT / module.replace(".", "/") / "__init__.py"
        if not path.is_file():
            continue
        seen.add(module)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            todo += [name for name in names if name.split(".")[0] in ("tests", "openmapstack")]
    return seen


def module_file(module: str) -> str:
    path = module.replace(".", "/") + ".py"
    return path if (ROOT / path).is_file() else module.replace(".", "/") + "/__init__.py"


def unwatched(paths: list[str], patterns: list[str]) -> list[str]:
    """The paths that no pull_request path pattern matches ("**" spans directories)."""
    from fnmatch import fnmatchcase

    return [path for path in paths if not any(fnmatchcase(path, pattern.replace("**", "*")) for pattern in patterns)]


class WorkflowPathTests(unittest.TestCase):
    """The osm-network-tools workflow, the only CI job with osmnx, runs on a change to any file its tests use."""

    def setUp(self) -> None:
        import yaml

        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        trigger = workflow.get("on", workflow.get(True))  # YAML 1.1 reads the key `on` as True
        self.patterns = trigger["pull_request"]["paths"]
        runs = " ".join(step.get("run", "") for job in workflow["jobs"].values() for step in job["steps"])
        self.modules = sorted(set(re.findall(r"\btests\.[\w.]+", runs)))
        self.imported = set(re.findall(r"\bimport ([\w, ]+)", runs)[0].replace(",", " ").split()) \
            if "import " in runs else set()

    def test_the_job_runs_the_executed_walking_access_tests(self):
        for module in ("tests.test_walking_access", "tests.test_accessibility_analysis", "tests.test_caller_layout"):
            self.assertIn(module, self.modules)

    def test_a_missing_package_fails_the_job_instead_of_skipping(self):
        # The executed classes skip without osmnx or pandana; the job's import step must fail first.
        self.assertLessEqual({"osmnx", "pandana"}, self.imported)

    def test_every_imported_module_and_read_file_is_watched(self):
        files = sorted({module_file(module) for module in local_imports(self.modules)}
                       | {str(path.relative_to(ROOT)) for path in WORKFLOW_READS})
        self.assertEqual(unwatched(files, self.patterns), [], "a file the executed tests use does not run the job")

    def test_the_pattern_reader(self):
        self.assertEqual(unwatched(["openmapstack/checks/spatial.py", "tests/x.py"], ["openmapstack/**"]),
                         ["tests/x.py"])

    def test_requirements_pin_the_routing_and_snapping_tools(self):
        pins = dict(line.split("==") for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                    if "==" in line and not line.startswith("#"))
        for name in ("osmnx", "networkx", "geopandas", "pandana"):
            with self.subTest(package=name):
                self.assertIn(name, pins, f"{REQUIREMENTS.name} does not pin {name}")


def producer_record_keys(text: str) -> list[str]:
    """The keys of the provenance record that osm-features.md writes, in order."""
    segment = text.split("'<source URL>' AS source_url", 1)[1].split("TO 'provenance.json'", 1)[0]
    return ["source_url", *re.findall(r" AS (\w+)", segment)]


def producer_feature_columns(text: str) -> list[str]:
    """The columns of the features file that osm-features.md writes, in order."""
    segment = text.split("COPY (\n  SELECT ", 1)[1].split("\n  FROM pois", 1)[0]
    return [part.strip().rsplit(" AS ", 1)[-1] for part in re.split(r",\s*(?![^()]*\))", segment)]


# Record keys that describe the DuckDB build that ran the extraction, not the extract or the dedup.
RUNTIME_KEYS = {"osm_config", "duckdb_version", "spatial_version"}
# The measured floats come from PROJ, whose last digits can differ between builds and platforms: one step in a
# transformed coordinate moves the distance in CRS units by about 4e-10 of its value. One part in ten million is
# a few micrometres at a dedup distance of tens of metres, and still catches a wrong unit or a wrong measurement.
FLOAT_RELATIVE_TOLERANCE = 1e-7


def producer_text_for(text: str, tag_filter: str, distance_m: int) -> str:
    """osm-features.md with its school example turned into ``tag_filter`` at ``distance_m``."""
    key, value = tag_filter.split("=", 1)
    shipped = recorded_distance(text)
    for old, new in (('"amenity"=>"school"', f'"{key}"=>"{value}"'), ("amenity = 'school'", f"{key} = '{value}'"),
                     ("'amenity=school'", f"'{tag_filter}'"),
                     (f"ST_DWithin(a.geom_m, b.geom_m, {shipped})", f"ST_DWithin(a.geom_m, b.geom_m, {distance_m})"),
                     (f"{shipped} AS dedup_distance_m", f"{distance_m} AS dedup_distance_m"),
                     (f"{shipped} / (SELECT any_value(metres_per_crs_unit)", f"{distance_m} / (SELECT any_value(metres_per_crs_unit)")):
        if text.count(old) != 1:
            raise AssertionError(f"expected {old!r} once in {OSM_FEATURES.name}, found {text.count(old)}")
        text = text.replace(old, new)
    return text


def duckdb_count(parquet: Path) -> int:
    connection = spatial_connection_or_skip()
    try:
        return connection.execute("SELECT count(*) FROM read_parquet(?)", [str(parquet)]).fetchone()[0]
    finally:
        connection.close()


class HandedOverFixtureTests(unittest.TestCase):
    """The handed-over record is one an OSM extraction would write for these destinations. Needs no osmnx."""

    def setUp(self) -> None:
        import xml.etree.ElementTree as ElementTree

        self.record = json.loads(DESTINATIONS_PROVENANCE.read_text(encoding="utf-8"))
        key, value = self.record["tag_filter"].split("=", 1)
        self.tagged = [(float(node.get("lon")), float(node.get("lat")))
                       for node in ElementTree.parse(FIXTURE).getroot().iter("node")
                       if any(tag.get("k") == key and tag.get("v") == value for tag in node.iter("tag"))]
        self.destinations = json.loads(DESTINATIONS.read_text(encoding="utf-8"))["features"]

    def test_the_record_has_the_producer_keys(self):
        self.assertEqual(list(self.record), producer_record_keys(OSM_FEATURES.read_text(encoding="utf-8")))

    def test_the_record_is_the_one_the_producer_writes_on_the_extract(self):
        """osm-features.md's snippets, run on the walk network's extract for the record's tag filter and
        distance, write this record: the extraction can read the destinations from the extract, and the
        metres per CRS unit and the distance in CRS units are what the dedup measures. Needs DuckDB Spatial."""
        text = producer_text_for(OSM_FEATURES.read_text(encoding="utf-8"), self.record["tag_filter"],
                                 self.record["dedup_distance_m"])
        substitutions = {"'<pinned extract file>'": f"'{FIXTURE.name}'",
                         "'<source URL>'": f"'{self.record['source_url']}'",
                         "'<extract date>'": f"'{self.record['extract_date']}'"}
        with tempfile.TemporaryDirectory() as temp:
            try:
                run_osm_features_snippets(Path(temp), text=text, substitutions=substitutions, fixture=FIXTURE).close()
            except Exception as error:
                # A DuckDB error; duckdb is imported only where it is installed, so it is matched by module.
                if not type(error).__module__.startswith(("duckdb", "_duckdb")):
                    raise
                # The parsed features are cached before the first statement that can fail on none of them.
                cached = Path(temp) / "cache/raw-features.parquet"
                read = "" if not cached.is_file() else (
                    f" it reads {duckdb_count(cached)} {self.record['tag_filter']} feature(s) from the extract, "
                    f"the record says {self.record['raw_features']};")
                self.fail(f"{OSM_FEATURES.name} does not run on {FIXTURE.name}:{read} "
                          f"{str(error).splitlines()[0]}")
            produced = json.loads((Path(temp) / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(list(produced), list(self.record))
        for key in sorted(set(self.record) - RUNTIME_KEYS):
            with self.subTest(key=key):
                if isinstance(self.record[key], float):
                    self.assertAlmostEqual(produced[key], self.record[key],
                                           delta=abs(self.record[key]) * FLOAT_RELATIVE_TOLERANCE,
                                           msg=f"the extraction writes another {key}")
                else:
                    self.assertEqual(produced[key], self.record[key], f"the extraction writes another {key}")

    def test_the_record_names_the_network_extract(self):
        self.assertEqual(self.record["sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
                         "the handed-over record names another extract than the walk network's")

    def test_the_counts_match_the_extract_and_the_destinations(self):
        self.assertEqual((self.record["raw_features"], self.record["features"]),
                         (len(self.tagged), len(self.destinations)))
        points = [tuple(feature["geometry"]["coordinates"]) for feature in self.destinations]
        far = [point for point in points
               if not any(abs(point[0] - lon) < 1e-7 and abs(point[1] - lat) < 1e-7 for lon, lat in self.tagged)]
        self.assertEqual(far, [], f"destinations without a {self.record['tag_filter']} node in the extract")

    def test_each_destination_states_how_many_raw_features_it_stands_for(self):
        # The OSM extraction writes merged_count with each kept feature; the counts sum to the raw count.
        self.assertIn("merged_count", producer_feature_columns(OSM_FEATURES.read_text(encoding="utf-8")))
        counts = {feature["properties"]["id"]: feature["properties"].get("merged_count")
                  for feature in self.destinations}
        self.assertEqual([name for name, count in counts.items() if not isinstance(count, int) or count < 1], [],
                         "a handed-over destination has no merged_count of 1 or more")
        self.assertEqual(sum(counts.values()), self.record["raw_features"],
                         "the destinations' merged_count values do not sum to the record's raw_features")

    def test_the_feature_column_reader_follows_the_producer(self):
        self.assertEqual(producer_feature_columns("COPY (\n  SELECT osm_id, name, merged_count,\n"
                                                  "         ST_Transform(c, 'EPSG:3301', 'EPSG:4326') AS geometry\n"
                                                  "  FROM pois\n) TO 'x.parquet'"),
                         ["osm_id", "name", "merged_count", "geometry"])

    def test_the_key_reader_follows_the_producer(self):
        self.assertEqual(producer_record_keys("COPY (\n  SELECT\n    '<source URL>' AS source_url,\n"
                                              "    (SELECT 1) AS b,\n    version() AS c\n) TO 'provenance.json'"),
                         ["source_url", "b", "c"])


class LiveNetworkTextTests(unittest.TestCase):
    """No shipped copy builds the walk network from a live download (#333). Needs no osmnx."""

    def test_the_guard_finds_each_import_form(self):
        code = ("import osmnx\nG = osmnx.graph_from_place('Tartu')\nfrom osmnx import features_from_place\n"
                "from osmnx.geocoder import geocode_to_gdf\nH = ox.graph_from_xml('a.osm')\n")
        # The geocoder module counts too: it is the part of OSMnx that calls Nominatim.
        self.assertEqual(live_network_calls(code),
                         ["graph_from_place", "features_from_place", "geocoder", "geocode_to_gdf"])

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
            cls.ns = run_shipped_snippets(cls.out, substitutions=NETWORK_SUBSTITUTIONS,
                                          headings=(NETWORK_HEADING,))
        except BaseException:
            cls.temp.cleanup()
            raise
        cls.G = cls.ns["G"]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_the_pin_records_the_extract(self):
        # The download, the cut and the file read: a rerun can download again, check and cut again.
        pin = self.ns["pin"]
        self.assertEqual(pin["extract_file"], f"../{FIXTURE.name}")
        self.assertEqual(pin["extract_sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
        self.assertEqual(pin["extract_date"], EXTRACT_DATE)
        self.assertEqual({key: pin.get(key) for key in SOURCE_PIN}, SOURCE_PIN,
                         "the pin does not record the download and the cut")

    def test_only_walkable_ways_become_edges(self):
        # The fixture's motorway and building would join the island to the grid.
        bad = []
        for u, v, data in self.G.edges(data=True):
            highway = data.get("highway")
            values = highway if isinstance(highway, list) else [highway]
            if highway is None or {"motorway", "motorway_link"} & set(values):
                bad.append((u, v, highway))
        self.assertEqual(bad, [], "an edge lacks a highway tag or is a motorway")

    def test_each_walk_filter_rule(self):
        kept = set()
        for _, _, data in self.G.edges(data=True):
            osmid = data.get("osmid")
            kept |= set(osmid) if isinstance(osmid, list) else {osmid}
        result = {way: way in kept for way in FILTER_WAYS}
        self.assertEqual(result, FILTER_WAYS, "a walk-filter rule keeps or drops the wrong way (way id: kept)")

    def test_the_walk_filter_on_access_and_foot_tags(self):
        # One set of foot values lets walkers onto a closed way and onto a cycleway; access=no and foot=private
        # close a way as access=private does (#338 review, F9).
        cases = [
            ({"highway": "footway", "access": "no"}, False),
            ({"highway": "residential", "foot": "private"}, False),
            ({"highway": "service", "access": "no", "foot": "yes"}, True),
            ({"highway": "footway", "access": "private", "foot": "designated"}, True),
            ({"highway": "footway", "access": "private", "foot": "permissive"}, True),
            ({"highway": "cycleway", "foot": "permissive"}, True),
            ({"highway": "cycleway", "foot": "designated", "access": "private"}, True),
            ({"highway": "cycleway", "foot": "designated", "sidewalk": "separate"}, False),
            ({"highway": "service", "service": "private", "foot": "yes"}, False),
            ({"highway": "motorway", "foot": "yes"}, False),
            ({"highway": "cycleway", "foot": "use_sidepath"}, False),
            ({"highway": "cycleway", "foot": "destination"}, False),
            ({"highway": "cycleway", "foot": "official"}, False),
        ]
        wrong = [(tags, kept) for tags, kept in cases if self.ns["walkable"](tags) != kept]
        self.assertEqual(wrong, [], "the walk filter keeps or drops these ways wrongly (tags, should be kept)")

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
        # A check of this harness, not of the shipped text: the snippets' settings must not reach later tests.
        self.assertEqual(Path(ox.settings.cache_folder), Path("./cache"),
                         "the harness did not restore ox.settings after the run")


@unittest.skipUnless(ox, "osmnx is not installed: run in the OSM network venv (osm-network-tools.yml)")
class ExecutedSnippetTests(unittest.TestCase):
    """Run every shipped snippet offline: snapping, reachability, coverage and provenance (#325).

    Fixture layout (see evals/fixtures/walking-access/): O1 and O2 on the grid, O3 in a field
    beyond the snap distance, O4 beside a separate footway, O5 beside the middle of a 600 m
    street; D1 at the end of a one-way street,
    D2 on an island across a river, D3 at the end of a 1.3 km spur with maxspeed=50, D4 in a
    field beyond the snap distance.
    """

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.temp.name) / "walk-access"
        try:
            cls.ns = run_shipped_snippets(cls.out)
            import geopandas as gpd
            cls.access = gpd.read_file(cls.out / "access.geojson").set_index("id")
            cls.destinations = gpd.read_file(cls.out / "destinations-access.geojson").set_index("id")
            cls.record = json.loads((cls.out / "provenance.json").read_text(encoding="utf-8"))
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_a_destination_close_in_a_straight_line_without_a_path_is_unreachable(self):
        origins, destinations = self.ns["origins"].set_index("id"), self.ns["destinations"].set_index("id")
        straight = origins.geometry["O1"].distance(destinations.geometry["D2"])
        self.assertLess(straight, 60, "the fixture no longer puts D2 close to O1")
        status = self.destinations.loc["D2", "status"]
        self.assertEqual(status, "unreachable", f"a destination with no walking path is reported {status}: D2")
        self.assertEqual(self.destinations.loc["D1", "status"], "reachable")

    def test_a_destination_past_the_time_limit_is_beyond_limit(self):
        # D3 is 1.4 km or more from every origin: 21 min at 4 km/h, under 2 min at 50 km/h.
        status = self.destinations.loc["D3", "status"]
        self.assertEqual(status, "beyond_limit", f"D3, 21 min away on foot, is reported {status}")

    def test_an_origin_without_a_node_is_unsnapped_and_counted_apart(self):
        self.assertEqual(self.record["unsnapped"], 1)
        self.assertEqual(self.access.loc["O3", "status"], "unsnapped")

    def test_a_snapped_origin_with_no_path_is_unreachable_and_counted(self):
        self.assertEqual(self.access.loc["O4", "status"], "unreachable")
        self.assertEqual(self.access.loc["O4", "reachable_destinations"], 0)

    def test_a_destination_without_a_node_is_unsnapped_and_never_reached(self):
        self.assertEqual(self.destinations.loc["D4", "status"], "unsnapped")
        self.assertTrue(pd_isna(self.destinations.loc["D4", "best_time_s"]))
        self.assertNotIn("D4", self.ns["to_destination"], "an unsnapped destination was routed to")
        # Only D1 is within the limit, from O1 and O2; D4 adds nothing to any origin's count.
        self.assertEqual(self.access["reachable_destinations"].to_dict(),
                         {"O1": 1, "O2": 1, "O3": 0, "O4": 0, "O5": 1})

    def test_times_include_the_walks_between_each_point_and_its_node(self):
        # An independent computation: network time between the nodes plus both snap walks at the speed.
        ns = self.ns
        G, speed = ns["G"], ns["WALK_KMH"] / 3.6
        origins, destinations = ns["origins"].set_index("id"), ns["destinations"].set_index("id")
        snapped = destinations[destinations["snapped"]]
        for origin in ("O1", "O2"):
            o = origins.loc[origin]
            times = []
            for d in snapped.itertuples():
                try:
                    network = nx.shortest_path_length(G, int(o.node), int(d.node), weight="travel_time")
                except nx.NetworkXNoPath:
                    continue
                times.append(network + (o.snap_m + d.snap_m) / speed)
            with self.subTest(origin=origin):
                self.assertGreater(o.snap_m, 1, "the fixture no longer puts the origin off its node")
                self.assertAlmostEqual(self.access.loc[origin, "best_time_s"], min(times), places=6,
                                       msg="the walking time leaves out the walk between a point and its node")

    def test_a_mid_block_origin_gets_the_hand_computed_walk(self):
        # Simplifying the graph removes 602-606; O5 is then 300 m from every node left and is unsnapped.
        status, seconds, snap_m = self.access.loc[MID_BLOCK, ["status", "best_time_s", "snap_m"]]
        self.assertEqual(status, "covered", f"the mid-block origin {MID_BLOCK} is {status}, snapped at {snap_m} m")
        self.assertAlmostEqual(snap_m, 10, delta=0.1)
        # 812 m at 4 km/h is 730.8 s; edge lengths are great-circle and snaps planar, within a second of it.
        self.assertAlmostEqual(seconds, MID_BLOCK_WALK_M / (4 / 3.6), delta=1.0,
                               msg=f"{MID_BLOCK} gets {seconds} s, not the hand-computed walk of {MID_BLOCK_WALK_M} m")

    def test_a_shared_cycleway_that_is_the_only_link_is_walked(self):
        # highway=cycleway with foot=designated: without it Mill Street is a component of its own.
        G = self.ns["G"]
        self.assertEqual([node for node in SHARED_PATH if node not in G], [],
                         "an end of the shared path is no longer a node: was the graph simplified?")
        edges = G.get_edge_data(*SHARED_PATH)
        self.assertIsNotNone(edges, "the walk filter dropped the shared path (highway=cycleway, foot=designated)")
        self.assertEqual({data["highway"] for data in edges.values()}, {"cycleway"})
        self.assertEqual(self.access.loc[MID_BLOCK, "status"], "covered",
                         f"{MID_BLOCK}, which reaches the grid only by the shared path, is not covered")

    def test_a_tie_between_two_nodes_snaps_once(self):
        # Two nodes 2 m apart and a point midway: sjoin_nearest gives one row per tied node.
        import geopandas as gpd
        from shapely.geometry import Point

        ns = self.ns
        crs = ns["METRIC_CRS"]
        nodes = gpd.GeoDataFrame({"node": [1, 2]}, geometry=[Point(650000, 6470000), Point(650002, 6470000)],
                                 crs=crs)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "tie.gpkg"
            gpd.GeoDataFrame({"id": ["T1"]}, geometry=[Point(650001, 6470000)], crs=crs).to_file(path)
            saved = ns["nodes"]
            ns["nodes"] = nodes
            try:
                snapped = ns["snap"](str(path))
            finally:
                ns["nodes"] = saved
        self.assertEqual(list(snapped["id"]), ["T1"], "a point tied between two nodes snaps twice")
        self.assertIn(int(snapped["node"].iloc[0]), {1, 2})
        self.assertAlmostEqual(snapped["snap_m"].iloc[0], 1.0)

    def test_a_repeated_id_stops_the_run_before_any_output(self):
        # The results are kept by id: two origins that share an id would both get the shorter of their two walks,
        # and two destinations that share one would lose one destination's walks (#338 review, item 8).
        for source in (ORIGINS, DESTINATIONS):
            with self.subTest(file=source.name), tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                collection = json.loads(source.read_text(encoding="utf-8"))
                first, second = collection["features"][:2]
                second["properties"]["id"] = first["properties"]["id"]
                (base / source.name).write_text(json.dumps(collection), encoding="utf-8")
                out = base / "walk-access"
                repeated = re.escape(f"each id must be unique, repeated: [{first['properties']['id']!r}]")
                with self.assertRaisesRegex(ValueError, repeated):
                    run_shipped_snippets(out)
                self.assertEqual(sorted(path.name for path in out.iterdir()), ["cache"], "a result was written")

    def test_origin_statuses(self):
        self.assertEqual(self.access["status"].to_dict(),
                         {"O1": "covered", "O2": "covered", "O3": "unsnapped", "O4": "unreachable", "O5": "covered"})
        self.assertEqual(self.access.loc["O1", "reachable_destinations"], 1)

    def test_coverage_counts(self):
        counts = {key: self.record[key] for key in ("origins", "snapped", "unsnapped", "covered")}
        self.assertEqual(counts, {"origins": 5, "snapped": 4, "unsnapped": 1, "covered": 3})
        self.assertAlmostEqual(self.record["reachable_fraction"], 3 / 4)

    def test_provenance_record(self):
        record = self.record
        self.assertEqual(set(record), PROVENANCE_KEYS)
        self.assertEqual(record["extract_sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
        self.assertEqual({key: record[key] for key in SOURCE_PIN}, SOURCE_PIN)
        self.assertEqual(record["origins_file"], f"../{ORIGINS.name}")
        self.assertEqual(record["origins_sha256"], hashlib.sha256(ORIGINS.read_bytes()).hexdigest())
        self.assertEqual(record["destinations_file"], f"../{DESTINATIONS.name}")
        self.assertEqual(record["destinations_sha256"], hashlib.sha256(DESTINATIONS.read_bytes()).hexdigest())
        self.assertEqual((record["walk_filter"]["keep_when_foot"], record["walk_filter"]["foot_overrides"]),
                         (["yes", "designated", "permissive"], ["access", "highway=cycleway"]))
        ns = self.ns
        self.assertEqual(
            (record["preset"], record["profile"], record["walking_speed_kmh"], record["time_limit_min"],
             record["snap_max_m"], record["metric_crs"]),
            (ns["PRESET"], ns["PROFILE"], ns["WALK_KMH"], ns["TIME_LIMIT_MIN"], ns["SNAP_MAX_M"], ns["METRIC_CRS"]))
        import geopandas as gpd
        self.assertEqual((record["osmnx_version"], record["networkx_version"], record["geopandas_version"]),
                         (ox.__version__, nx.__version__, gpd.__version__))
        self.assertEqual(record["router"], {"name": "networkx", "version": nx.__version__})
        # The counts agree with the written outputs.
        statuses = self.access["status"].value_counts().to_dict()
        self.assertEqual(record["origins"], len(self.access))
        self.assertEqual(record["unsnapped"], statuses.get("unsnapped", 0))
        self.assertEqual(record["snapped"], len(self.access) - statuses.get("unsnapped", 0))
        self.assertEqual(record["covered"], statuses.get("covered", 0))
        self.assertEqual(record["reachable_fraction"], record["covered"] / record["snapped"])

    def test_the_handed_over_provenance_record_is_copied_whole(self):
        handed_over = json.loads(DESTINATIONS_PROVENANCE.read_text(encoding="utf-8"))
        self.assertEqual(self.record.get("destinations_provenance"), handed_over,
                         "the destinations' provenance record is not copied whole")

    def test_destinations_without_a_provenance_record(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "walk-access"
            run_shipped_snippets(out, substitutions={**DEFAULT_SUBSTITUTIONS,
                                                     '"<destinations provenance file>"': "None"})
            record = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
        self.assertIn("destinations_provenance", record)
        self.assertIsNone(record["destinations_provenance"])

    def test_a_handed_over_destination_keeps_its_merged_count(self):
        handed_over = {feature["properties"]["id"]: feature["properties"]["merged_count"]
                       for feature in json.loads(DESTINATIONS.read_text(encoding="utf-8"))["features"]}
        self.assertIn("merged_count", self.destinations.columns,
                      "the destinations output drops merged_count, the raw features each destination stands for")
        self.assertEqual(self.destinations["merged_count"].to_dict(), handed_over)

    def test_destinations_without_a_merged_count(self):
        # A destinations file the user made, not an OSM extraction, has no merged_count; none is invented.
        import geopandas as gpd

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "walk-access"
            plain = Path(temp) / "plain-destinations.geojson"
            gpd.read_file(DESTINATIONS).drop(columns="merged_count").to_file(plain, driver="GeoJSON")
            run_shipped_snippets(out, substitutions={**DEFAULT_SUBSTITUTIONS,
                                                     '"<destinations file>"': f'"../{plain.name}"'})
            written = gpd.read_file(out / "destinations-access.geojson")
        self.assertEqual(list(written.columns), ["id", "status", "best_time_s", "snap_m", "geometry"])

    def test_output_carries_extract_date_and_attribution(self):
        self.assertEqual(self.record["extract_date"], EXTRACT_DATE)
        self.assertEqual((self.record["license"], self.record["attribution"]), ("ODbL-1.0", ATTRIBUTION))
        # The same licence and credit links as the OSM extraction writes (osm-features.md).
        self.assertEqual((self.record["license_url"], self.record["attribution_url"]),
                         ("https://opendatacommons.org/licenses/odbl/1-0/", "https://www.openstreetmap.org/copyright"))

    def test_outputs_stay_in_the_output_directory(self):
        self.assertEqual(sorted(path.name for path in self.out.iterdir()),
                         ["access.geojson", "cache", "destinations-access.geojson", "provenance.json"])
        # The inputs are read where they are and left unchanged.
        for source in INPUTS:
            with self.subTest(input=source.name):
                self.assertEqual((self.out.parent / source.name).read_bytes(), source.read_bytes())
        # A time with no walking path is written as null, never as a number.
        for frame in (self.access, self.destinations):
            finite = frame["best_time_s"].dropna()
            self.assertTrue((finite < float("inf")).all())
        self.assertTrue(self.access.loc[["O3", "O4"], "best_time_s"].isna().all())


try:
    import pandana
except ImportError:  # the core test environment has no pandana
    pandana = None

NEEDS_PANDANA = "osmnx or pandana is not installed: run in the OSM network venv (osm-network-tools.yml)"
NO_PATH = 4294967.295  # pandana 0.8.1's length for a pair with no path
# pandana cuts each edge's time down to a whole 0.001 s; the fixture's longest walk has fewer than 40 edges.
PANDANA_TOLERANCE_S = 0.05


def write_street(base: Path, spacings_m: list[float], origins: dict, destinations: dict) -> None:
    """Write one footway with nodes ``spacings_m`` apart, and points at (metres east, metres north) of its
    west end, as the inputs run_shipped_snippets reads in ``base``; the street runs along 58.38 N."""
    def lat_lon(x, y):  # about 0.0008989 degrees of latitude and 0.0017132 of longitude per 100 m here
        return 58.38 + y * 0.0008989 / 100, 26.72 + x * 0.0017132 / 100

    xs = [0.0]
    for spacing in spacings_m:
        xs.append(xs[-1] + spacing)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6" generator="test">']
    lines += [f'  <node id="{k + 1}" version="1" lat="{lat:.7f}" lon="{lon:.7f}"/>'
              for k, (lat, lon) in enumerate(lat_lon(x, 0) for x in xs)]
    lines += ['  <way id="1" version="1">', *(f'    <nd ref="{k + 1}"/>' for k in range(len(xs))),
              '    <tag k="highway" v="footway"/>', '  </way>', '</osm>']
    (base / FIXTURE.name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, points in ((ORIGINS.name, origins), (DESTINATIONS.name, destinations)):
        features = [{"type": "Feature", "properties": {"id": point},
                     "geometry": {"type": "Point", "coordinates": list(reversed(lat_lon(*where)))}}
                    for point, where in points.items()]
        (base / name).write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")


# Eight destinations 100 m apart along a 900 m footway, and two origins: more destinations than the check samples.
SAMPLE_DESTINATIONS = {f"S{k}": (100 * k, -3) for k in range(1, 9)}


def run_sample_street(base: Path) -> tuple[dict, dict]:
    """Run the pandana blocks on the sample street in ``base``; the namespace and the provenance record."""
    base.mkdir(parents=True, exist_ok=True)
    write_street(base, [10.0] * 90, {"WEST": (0, 3), "EAST": (900, 3)}, SAMPLE_DESTINATIONS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ns = run_shipped_snippets(base / "walk-access", headings=PANDANA_SNIPPET_HEADINGS)
    return ns, json.loads((base / "walk-access" / "provenance.json").read_text(encoding="utf-8"))


def written(out: Path) -> tuple:
    """The two GeoJSON outputs as {id: properties} and the provenance record, read from ``out``."""
    def features(name):
        return {feature["properties"]["id"]: feature["properties"]
                for feature in json.loads((out / name).read_text(encoding="utf-8"))["features"]}

    return (features("access.geojson"), features("destinations-access.geojson"),
            json.loads((out / "provenance.json").read_text(encoding="utf-8")))


@unittest.skipUnless(ox and pandana, NEEDS_PANDANA)
class PandanaSnippetTests(unittest.TestCase):
    """The pandana block, run in the place of the networkx block, gives the networkx result (#338 review, blocker 2).

    Both runs read the same fixture; per origin and per destination the statuses, counts and unsnapped set
    are equal and the times agree within PANDANA_TOLERANCE_S, the pair with no path (O1 to D2, across the
    river) and the origin with no path (O4) included.
    """

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        try:
            cls.nx_ns = run_shipped_snippets(base / "networkx" / "walk-access")
            cls.ns = run_shipped_snippets(base / "pandana" / "walk-access", headings=PANDANA_SNIPPET_HEADINGS)
            cls.nx_out, cls.out = base / "networkx" / "walk-access", base / "pandana" / "walk-access"
            cls.nx_access, cls.nx_destinations, cls.nx_record = written(cls.nx_out)
            cls.access, cls.destinations, cls.record = written(cls.out)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def assert_same_points(self, got: dict, expected: dict, fields: tuple[str, ...]):
        self.assertEqual(sorted(got), sorted(expected))
        for point, properties in expected.items():
            with self.subTest(point=point):
                for field in fields:
                    self.assertEqual(got[point][field], properties[field], f"{point} {field}")
                if properties["best_time_s"] is None:
                    self.assertIsNone(got[point]["best_time_s"], f"{point} has a time but no walking path")
                else:
                    self.assertAlmostEqual(got[point]["best_time_s"], properties["best_time_s"],
                                           delta=PANDANA_TOLERANCE_S, msg=f"{point} best_time_s")

    def test_every_origin_agrees_with_networkx(self):
        self.assert_same_points(self.access, self.nx_access, ("status", "reachable_destinations", "snap_m"))
        self.assertEqual(self.nx_access["O4"]["status"], "unreachable", "the fixture lost its origin with no path")

    def test_every_destination_agrees_with_networkx(self):
        self.assert_same_points(self.destinations, self.nx_destinations, ("status", "snap_m"))
        self.assertEqual(self.nx_destinations["D2"]["status"], "unreachable")

    def test_a_handed_over_destination_keeps_its_merged_count(self):
        # The pandana run writes the same destinations output as the networkx run, merged_count included.
        handed_over = {feature["properties"]["id"]: feature["properties"]["merged_count"]
                       for feature in json.loads(DESTINATIONS.read_text(encoding="utf-8"))["features"]}
        self.assertEqual({point: properties.get("merged_count") for point, properties in self.destinations.items()},
                         handed_over, "the pandana run's destinations output drops or changes merged_count")

    def test_the_counts_and_the_unsnapped_points_agree(self):
        keys = ("origins", "snapped", "unsnapped", "covered", "reachable_fraction")
        self.assertEqual({key: self.record[key] for key in keys}, {key: self.nx_record[key] for key in keys})
        unsnapped = {point for point, properties in self.access.items() if properties["status"] == "unsnapped"}
        self.assertEqual(unsnapped, {"O3"})

    def test_the_pair_with_no_path_is_no_path(self):
        # O1 and D2 are 55 m apart across the river: pandana's length is its no-path value, the block's is inf.
        ns = self.ns
        origins, destinations = ns["origins"].set_index("id"), ns["destinations"].set_index("id")
        o1, d2 = int(origins.loc["O1", "node"]), int(destinations.loc["D2", "node"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.assertEqual(ns["net"].shortest_path_lengths([o1], [d2]), [NO_PATH])
            self.assertEqual(list(ns["lengths"]([o1], [d2])), [float("inf")])
        self.assertIsNone(self.access["O4"]["best_time_s"])

    def test_the_record_names_pandana_and_its_check(self):
        self.assertEqual(set(self.record), PROVENANCE_KEYS)
        # D4 is unsnapped: the three snapped destinations are routed, and all three are checked.
        self.assertEqual(self.record["router"],
                         {"name": "pandana", "version": pandana.__version__, "tolerance_s": self.ns["TOLERANCE_S"],
                          "seed": self.ns["CHECK_SEED"], "destinations": 3,
                          "checked_destinations": ["D1", "D2", "D3"]})
        self.assertEqual(sorted(path.name for path in self.out.iterdir()),
                         ["access.geojson", "cache", "destinations-access.geojson", "provenance.json"])

    def test_a_disagreement_with_networkx_stops_the_run(self):
        # pandana's lengths 5 s too long: the check must stop the block before any output is written.
        real = pandana.Network.shortest_path_lengths

        def five_seconds_more(net, nodes_a, nodes_b, imp_name=None):
            return [length + 5 for length in real(net, nodes_a, nodes_b, imp_name)]

        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(pandana.Network, "shortest_path_lengths", five_seconds_more):
            out = Path(temp) / "walk-access"
            with self.assertRaisesRegex(RuntimeError, "pandana and networkx disagree .*do not report this result"):
                run_shipped_snippets(out, headings=PANDANA_SNIPPET_HEADINGS)
            self.assertEqual(sorted(path.name for path in out.iterdir()), ["cache"], "a result was written")

    def test_a_wrong_time_within_the_limit_stops_the_run(self):
        # nearest_pois's times 20 s too long: they become the best times of covered origins and reached
        # destinations, and shortest_path_lengths never recomputes them (#338 review, F1).
        real = pandana.Network.nearest_pois

        def twenty_seconds_more(net, *args, **kwargs):
            near = real(net, *args, **kwargs)
            ranks = [column for column in near.columns if not str(column).startswith("poi")]
            near[ranks] += 20
            return near

        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(pandana.Network, "nearest_pois", twenty_seconds_more):
            out = Path(temp) / "walk-access"
            with self.assertRaisesRegex(RuntimeError, "pandana and networkx disagree .*do not report this result"):
                run_shipped_snippets(out, headings=PANDANA_SNIPPET_HEADINGS)
            self.assertEqual(sorted(path.name for path in out.iterdir()), ["cache"], "a result was written")

    def test_a_long_walk_is_checked_on_pandana_s_own_edge_times(self):
        # One footway of 3,000 edges, nodes 5-15 m apart: pandana cuts each edge's time down to a whole 0.001 s,
        # so its walk along the whole street runs about 1.5 s short of networkx's on the exact times, more than
        # any fixed tolerance of a second. Every origin is covered, so the block reaches its check, which
        # compares that walk too (#338 review, F2).
        import random

        rng = random.Random(1)
        spacings = [rng.uniform(5, 15) for _ in range(3000)]
        east = sum(spacings)
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            write_street(base, spacings, {"WEST": (0, 3), "EAST": (east, 3)}, {"W": (0, -3), "E": (east, -3)})
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # pandana warns for each lost pair; there is none here
                ns = run_shipped_snippets(base / "walk-access", headings=PANDANA_SNIPPET_HEADINGS)
            origins, destinations = ns["origins"].set_index("id"), ns["destinations"].set_index("id")
            west, east_node = int(origins.loc["WEST", "node"]), int(destinations.loc["E", "node"])
            exact = nx.shortest_path_length(ns["G"], west, east_node, weight="travel_time")
            cut = ns["lengths"]([west], [east_node])[0]
            self.assertGreater(exact - cut, 1.0, "the street no longer makes pandana's cut times differ by a second")
            self.assertEqual(ns["ROUTER"]["checked_destinations"], ["E", "W"])
            self.assertEqual(sorted(path.name for path in (base / "walk-access").iterdir()),
                             ["access.geojson", "cache", "destinations-access.geojson", "provenance.json"])

    def test_the_record_states_the_checked_share(self):
        # Eight destinations along one street, more than the sample: the record states the five checked out of
        # the eight routed, which the response format's router check reports (#338 delta review, item 1).
        with tempfile.TemporaryDirectory() as temp:
            ns, record = run_sample_street(Path(temp))
        router = record["router"]
        self.assertEqual(router["destinations"], len(SAMPLE_DESTINATIONS))
        self.assertEqual(len(router["checked_destinations"]), ns["CHECK_DESTINATIONS"])
        self.assertLess(len(router["checked_destinations"]), router["destinations"],
                        "the street no longer has more destinations than the sample")
        self.assertLessEqual(set(router["checked_destinations"]), set(SAMPLE_DESTINATIONS))
        self.assertEqual((router["seed"], router["tolerance_s"]), (ns["CHECK_SEED"], ns["TOLERANCE_S"]))

    def test_a_fault_outside_the_sample_is_not_caught(self):
        # The limit SKILL.md and walking-access.md state: nearest_pois's times to one unchecked destination
        # 20 s too long pass the check, and that destination's best time is 20 s wrong in the written output.
        with tempfile.TemporaryDirectory() as temp:
            ns, _ = run_sample_street(Path(temp) / "clean")
            clean = written(Path(temp) / "clean" / "walk-access")[1]
            checked = set(ns["ROUTER"]["checked_destinations"])
            unchecked = next((point for point in SAMPLE_DESTINATIONS if point not in checked), None)
            self.assertIsNotNone(unchecked, "the check covers every destination: reword the limit the text states")
            j = list(ns["targets"]["id"]).index(unchecked)
            real = pandana.Network.nearest_pois

            def twenty_seconds_more_to_one(net, *args, **kwargs):
                near = real(net, *args, **kwargs)
                for rank in [column for column in near.columns if not str(column).startswith("poi")]:
                    near.loc[near[f"poi{rank}"] == j, rank] += 20
                return near

            with mock.patch.object(pandana.Network, "nearest_pois", twenty_seconds_more_to_one):
                run_sample_street(Path(temp) / "faulty")  # no refusal
            faulty = written(Path(temp) / "faulty" / "walk-access")[1]
        self.assertAlmostEqual(faulty[unchecked]["best_time_s"] - clean[unchecked]["best_time_s"], 20, delta=0.01)
        for point in checked:
            self.assertAlmostEqual(faulty[point]["best_time_s"], clean[point]["best_time_s"], delta=0.001)

    def test_an_origin_on_a_node_that_reaches_nothing_is_not_covered(self):
        # Origin and destination exactly on nodes, so no walk to or from a node is added: nearest_pois gives
        # the field-path node exactly the time limit, and t <= LIMIT_S on that value would count it covered.
        # Each point takes its node's coordinates from the extract, so both are projected alike.
        import xml.etree.ElementTree as ElementTree

        lon_lat = {int(node.get("id")): [float(node.get("lon")), float(node.get("lat"))]
                   for node in ElementTree.parse(FIXTURE).getroot().iter("node")}
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for name, point_id, node in (("origins.geojson", "ON_FIELD", min(FIELD_PATH)),
                                         ("destinations.geojson", "AT_D1", ONEWAY_ENDS[1])):
                feature = {"type": "Feature", "properties": {"id": point_id},
                           "geometry": {"type": "Point", "coordinates": lon_lat[node]}}
                (base / name).write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}),
                                         encoding="utf-8")
            ns = run_shipped_snippets(base / "walk-access", headings=PANDANA_SNIPPET_HEADINGS)
            near = ns["net"].nearest_pois(ns["LIMIT_S"], "destinations", num_pois=1, include_poi_ids=True)
            origin = ns["origins"].set_index("id").loc["ON_FIELD"]
            destination = ns["destinations"].set_index("id").loc["AT_D1"]
        self.assertEqual((origin["snap_m"], destination["snap_m"]), (0.0, 0.0), "a point is not on its node")
        self.assertEqual((near.loc[min(FIELD_PATH), 1], pd_isna(near.loc[min(FIELD_PATH), "poi1"])),
                         (ns["LIMIT_S"], True), "pandana no longer fills with the search distance")
        self.assertEqual(origin["status"], "unreachable",
                         f"an origin with no path is {origin['status']}: the fill value was read as a walk")


@unittest.skipUnless(ox and pandana, NEEDS_PANDANA)
class PandanaTrapTests(unittest.TestCase):
    """What the pandana warnings state, checked with pandana itself on the fixture's walk network."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        try:
            cls.ns = run_shipped_snippets(Path(cls.temp.name) / "walk-access", headings=PANDANA_SNIPPET_HEADINGS)
        except BaseException:
            cls.temp.cleanup()
            raise
        cls.net = cls.ns["net"]
        cls.origins = cls.ns["origins"].set_index("id")
        cls.destinations = cls.ns["destinations"].set_index("id")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_a_pair_with_no_path_gets_a_number_and_a_warning(self):
        o1, d2 = int(self.origins.loc["O1", "node"]), int(self.destinations.loc["D2", "node"])
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            length = self.net.shortest_path_length(o1, d2)
        self.assertEqual(length, NO_PATH)
        self.assertTrue(caught, "no warning for a pair with no path")

    def test_nearest_pois_fills_a_node_that_finds_nothing_with_the_search_distance(self):
        o4 = int(self.origins.loc["O4", "node"])  # the field path: no destination at any distance
        near = self.net.nearest_pois(self.ns["LIMIT_S"], "destinations", num_pois=1, include_poi_ids=True)
        self.assertEqual(near.loc[o4, 1], self.ns["LIMIT_S"])
        self.assertTrue(pd_isna(near.loc[o4, "poi1"]))

    def test_pandana_snaps_at_any_distance_and_drops_without_a_mark(self):
        import geopandas as gpd

        points = gpd.read_file(ORIGINS).to_crs(self.ns["METRIC_CRS"]).set_index("id")
        anywhere = self.net.get_node_ids(points.geometry.x, points.geometry.y)
        far = points.geometry["O3"].distance(self.ns["nodes"].set_index("node").geometry[anywhere["O3"]])
        self.assertGreater(far, self.ns["SNAP_MAX_M"], "O3 is no longer beyond the snap limit")
        capped = self.net.get_node_ids(points.geometry.x, points.geometry.y, mapping_distance=self.ns["SNAP_MAX_M"])
        self.assertEqual(sorted(set(points.index) - set(capped.index)), ["O3"])
        self.assertEqual(self.origins.loc["O3", "status"], "unsnapped", "the block lost the unsnapped origin")


if __name__ == "__main__":
    unittest.main()
