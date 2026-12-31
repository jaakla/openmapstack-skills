"""The walking-access reference (walking-access.md).

The OSM walk-network section moved from analytics.md stays whole and linked, and
it names only tools with registry entries: engine-scale routing and scheduled
transit stay in analytics.md. walking-access.md and mobility-analysis.md read as
standalone files for a skill that installs them without the rest of the product.
"""
from __future__ import annotations

from pathlib import Path
import re
import unittest

from tests.test_osm_features import github_slug, section_body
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


if __name__ == "__main__":
    unittest.main()
