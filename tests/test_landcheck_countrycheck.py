"""Opt-in LandCheck & CountryCheck QA; runs when installed, otherwise skips.

Encodes the key empirical findings from registry/reviews/landcheck-countrycheck.md:
interior land/ocean/country lookups, antimeridian and polar handling, input range
validation, coastal/border confidence flags, inland-lake semantics, and non-ISO X*
entries in CountryCheck's bundled L10 dataset.
"""
from __future__ import annotations

import unittest

try:
    from countrycheck import CountryCheck
    from landcheck import LandCheck
except ImportError:  # pragma: no cover - exercised only without the tools
    LandCheck = None
    CountryCheck = None


@unittest.skipIf(LandCheck is None or CountryCheck is None, "landcheck/countrycheck are not installed")
class LandCheckCountryCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.lc = LandCheck()
        cls.cc = CountryCheck()

    def test_interior_land_and_ocean_lookups(self) -> None:
        tallinn_land = self.lc.check(lon=24.7536, lat=59.4370)
        self.assertTrue(tallinn_land.land)
        self.assertEqual(tallinn_land.kind, "land")
        self.assertEqual(tallinn_land.confidence, 1.0)

        tallinn_country = self.cc.check(lon=24.7536, lat=59.4370)
        self.assertEqual(tallinn_country.country, "EST")
        self.assertEqual(tallinn_country.iso2, "EE")
        self.assertEqual(tallinn_country.kind, "country")

        ocean_land = self.lc.check(lon=-30.0, lat=30.0)
        self.assertFalse(ocean_land.land)
        self.assertEqual(ocean_land.kind, "sea")
        self.assertIsNone(self.cc.country(lon=-30.0, lat=30.0))

    def test_antimeridian_and_poles(self) -> None:
        self.assertEqual(self.cc.country(lon=179.9, lat=-16.8), "FJI")
        self.assertEqual(self.cc.country(lon=-179.9, lat=-16.8), "FJI")
        self.assertFalse(self.lc.is_land(lon=0.0, lat=90.0))
        self.assertIsNone(self.cc.country(lon=0.0, lat=90.0))
        self.assertTrue(self.lc.is_land(lon=0.0, lat=-90.0))
        self.assertEqual(self.cc.country(lon=0.0, lat=-90.0), "ATA")

    def test_coastal_and_border_uncertainty_flags_surface(self) -> None:
        # Nearshore Baltic point ~2 km north of Tallinn sits in a mixed coastal cell
        coast = self.lc.check(lon=24.7536, lat=59.4700)
        self.assertEqual(coast.kind, "coast")
        self.assertLess(coast.confidence, 1.0)

        # Offshore ~15 km north of Tallinn is sea in LandCheck but still Estonian coastal waters in CountryCheck
        self.assertFalse(self.lc.is_land(lon=24.7536, lat=59.5800))
        self.assertEqual(self.cc.country(lon=24.7536, lat=59.5800), "EST")

        # Microstate below L10 resolution reports kind='border' rather than interior certainty
        vatican = self.cc.check(lon=12.4534, lat=41.9029)
        self.assertEqual(vatican.kind, "border")
        self.assertLess(vatican.confidence, 1.0)

    def test_inland_lakes_and_non_iso_entries(self) -> None:
        # LandCheck masks ocean/sea, not inland freshwater lakes
        self.assertTrue(self.lc.is_land(lon=-87.5, lat=47.7))  # Lake Superior
        # Caspian Sea is sea in LandCheck and custom code XCA in CountryCheck
        self.assertFalse(self.lc.is_land(lon=51.0, lat=42.0))
        caspian = self.cc.check(lon=51.0, lat=42.0)
        self.assertEqual(caspian.country, "XCA")

        # Kosovo uses non-ISO XKO; document current behavior
        kosovo = self.cc.check(lon=21.1655, lat=42.6629)
        self.assertEqual(kosovo.country, "XKO")

    def test_invalid_coordinates_raise_value_error(self) -> None:
        for lon, lat in ((24.75, 95.0), (200.0, 10.0), (float("nan"), 59.4)):
            with self.subTest(lon=lon, lat=lat):
                with self.assertRaises(ValueError):
                    self.lc.check(lon, lat)
                with self.assertRaises(ValueError):
                    self.cc.check(lon, lat)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
