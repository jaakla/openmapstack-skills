"""The OSM features reference: the section moved from analytics.md stays whole and linked."""
from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "skills/open-map-stack/references/osm-features.md"
ANALYTICS = ROOT / "skills/open-map-stack/references/analytics.md"
DEDUP_HEADING = "### OSM POIs need spatial dedup before counting"
DEDUP_ANCHOR = "osm-pois-need-spatial-dedup-before-counting"
GRID_ROWS = (
    "| schools | 100 m (campus-sized) |",
    "| kindergartens | 80 m |",
    "| pharmacies | 30 m |",
    "| groceries | 30 m |",
    "| healthcare | 50 m |",
    "| public-transport stops | 30 m |",
)


def github_slug(heading: str) -> str:
    """GitHub's anchor for a Markdown heading line."""
    text = heading.lstrip("#").strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def section_body(text: str, heading: str) -> list[str]:
    """Lines after ``heading`` up to the next heading of any level."""
    lines = text.splitlines()
    start = lines.index(heading) + 1
    body = []
    for line in lines[start:]:
        if line.startswith("#"):
            break
        body.append(line)
    return body


class MovedSectionTests(unittest.TestCase):
    def test_every_shipped_copy_holds_the_moved_section(self):
        copies = sorted(ROOT.glob("skills/*/references/osm-features.md"))
        self.assertIn(CANONICAL, copies)
        for path in copies:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertTrue(DEDUP_HEADING in text.splitlines(), f"heading line missing: {DEDUP_HEADING}")
                for row in GRID_ROWS:
                    self.assertIn(row, text)
                self.assertIn("ST_Union_Agg", text)

    def test_analytics_keeps_a_short_stub_that_links_to_the_section(self):
        text = ANALYTICS.read_text(encoding="utf-8")
        self.assertIn(DEDUP_HEADING, text.splitlines())
        body = [line for line in section_body(text, DEDUP_HEADING) if line.strip()]
        self.assertLessEqual(len(body), 3, body)
        self.assertIn(f"osm-features.md#{DEDUP_ANCHOR}", "\n".join(body))

    def test_stub_anchor_matches_the_heading_slug(self):
        text = ANALYTICS.read_text(encoding="utf-8")
        body = "\n".join(section_body(text, DEDUP_HEADING))
        links = re.findall(r"\]\(([^)#]+)#([^)]+)\)", body)
        self.assertTrue(links, body)
        for target, anchor in links:
            path = ANALYTICS.parent / target
            self.assertTrue(path.is_file(), target)
            slugs = {
                github_slug(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if re.match(r"#{1,6} ", line)
            }
            self.assertIn(anchor, slugs, f"{target}#{anchor} names no heading")


if __name__ == "__main__":
    unittest.main()
