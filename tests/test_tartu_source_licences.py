"""Licence terms declared for the Tartu worked example's sources."""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = REPO_ROOT / "examples" / "tartu-development"


class LandBoardLicenceTests(unittest.TestCase):
    """The two Land Board sources quote their publisher's own terms.

    They used to declare "Estonian open data (CC BY 4.0)" with the portal's
    front page as the licence URL; neither the dataset pages nor the open data
    licence document say CC BY.
    """

    def setUp(self) -> None:
        self.sources = yaml.safe_load((EXAMPLE / "project.yaml").read_text(encoding="utf-8"))["sources"]

    def test_no_land_board_source_claims_creative_commons(self) -> None:
        for key in ("cadastral_parcels", "roads"):
            with self.subTest(source=key):
                licence = self.sources[key]["license"]
                self.assertNotIn("CC BY", licence["name"])
                self.assertNotIn("Creative Commons", licence["name"])
                self.assertNotEqual(licence["url"].rstrip("/"), "https://geoportaal.maaruum.ee/eng")

    def test_cadastre_points_at_its_dataset_page_and_quotes_it(self) -> None:
        licence = self.sources["cadastral_parcels"]["license"]
        self.assertEqual(licence["url"], self.sources["cadastral_parcels"]["portal_page"])
        self.assertIn("Please refer to the Land and Spatial Development Board and date when using the data",
                      " ".join(licence["terms"].split()))

    def test_roads_point_at_the_open_data_licence_and_quote_it(self) -> None:
        licence = self.sources["roads"]["license"]
        self.assertEqual(licence["url"], "https://geoportaal.maaruum.ee/opendata-licence")
        terms = " ".join(licence["terms"].split())
        self.assertIn("refer to the origin of data when publishing and redistributing data", terms)
        self.assertIn("the name of the licensor, the title of the data and the age of the data", terms)

    def test_generated_views_carry_the_new_terms_and_not_the_old_claim(self) -> None:
        for name in ("dashboard.html", "findings.md"):
            with self.subTest(file=name):
                self.assertNotIn("CC BY", (EXAMPLE / name).read_text(encoding="utf-8"))
        dashboard = (EXAMPLE / "dashboard.html").read_text(encoding="utf-8")
        for key in ("cadastral_parcels", "roads"):
            self.assertIn(" ".join(self.sources[key]["license"]["name"].split()), dashboard)

    def test_dashboard_embeds_each_licence_address_beside_the_data(self) -> None:
        # The open data licence asks for the licence or its address beside
        # redistributed data, and the dashboard embeds the road geometries.
        dashboard = (EXAMPLE / "dashboard.html").read_text(encoding="utf-8")
        for key in ("cadastral_parcels", "roads"):
            with self.subTest(source=key):
                self.assertIn(f'"license_url":"{self.sources[key]["license"]["url"]}"', dashboard)

    def test_dashboard_shows_the_licence_address_as_a_link_on_the_source_card(self) -> None:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        from tests.test_tartu_dashboard_sources import route_basemap

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(headless=True)
            except Error as error:
                self.skipTest(f"Chromium unavailable: {error}")
            with browser:
                page = browser.new_page(viewport={"width": 1440, "height": 960}, offline=True)
                # Serves the vendored map library and a test basemap; refuses every other remote request.
                provider = route_basemap(page)
                page.goto((EXAMPLE / "dashboard.html").as_uri(), wait_until="load")
                provider.library.assert_library_ran(self, page)
                page.click("#tab-provenance")
                links = page.evaluate(
                    """() => Object.fromEntries([...document.querySelectorAll('#panel-provenance .card')]
                        .filter((card) => card.querySelector('.card-head .t'))
                        .map((card) => [card.querySelector('.card-head .t').textContent,
                                        (card.querySelector('a[data-license-url]') || {}).href || null]))"""
                )
                for key in ("cadastral_parcels", "roads"):
                    with self.subTest(source=key):
                        self.assertEqual(links.get(key), self.sources[key]["license"]["url"])
                        self.assertTrue(page.locator(f'#panel-provenance a[href="{links[key]}"][data-license-url]').first.is_visible())
                provider.library.assert_refused_only(self)

    def test_source_text_carries_no_parcel_count_that_can_disagree_with_row_count(self) -> None:
        # The text said "79,082 parcels" beside row_count 79313.
        text = " ".join(str(self.sources["cadastral_parcels"]).split())
        self.assertNotRegex(text, r"\d{2},\d{3}\s+parcels")

    def test_installed_copies_match(self) -> None:
        canonical = (EXAMPLE / "project.yaml").read_bytes()
        for skill in ("open-map-stack", "reproducible-gis-project"):
            copy = REPO_ROOT / "skills" / skill / "examples" / "tartu-development" / "project.yaml"
            self.assertEqual(copy.read_bytes(), canonical, skill)


if __name__ == "__main__":
    unittest.main()
