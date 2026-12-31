"""The walking-access reference (walking-access.md).

The OSM walk-network section moved from analytics.md stays whole and linked, and
it names only tools with registry entries: engine-scale routing and scheduled
transit stay in analytics.md.
"""
from __future__ import annotations

from pathlib import Path
import re
import unittest

from tests.test_osm_features import github_slug, section_body

ROOT = Path(__file__).resolve().parents[1]
REFERENCES = ROOT / "skills/open-map-stack/references"
CANONICAL = REFERENCES / "walking-access.md"
ANALYTICS = REFERENCES / "analytics.md"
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


if __name__ == "__main__":
    unittest.main()
