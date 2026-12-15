"""Execute the shipped analytics.md raster snippets against a synthetic cube.

Opt in with OPENMAPSTACK_RASTER_TESTS=1 after installing
examples/raster-access/requirements.txt. Missing dependencies then fail, never
skip. The snippet's odc.stac.load call is replaced by a synthetic Sentinel-2-like
Dataset, so no STAC catalogue, network service or model account is required.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest


GUIDE = (
    Path(__file__).resolve().parents[1]
    / "skills/open-map-stack/references/analytics.md"
)
NDVI_START, NDVI_PER_YEAR = 0.30, 0.02
CLOUD = (3, 0, 0)  # (scene, y, x): one bright cloud, flagged SCL=9
SCENES = 5


MASKING, REDUCTIONS = "Cloud masking for Sentinel-2", "Time-series reductions"


def python_block(heading, text=None):
    """Return the only python block in the level-3 section with this heading."""
    return located_block(heading, text)[1]


def located_block(heading, text=None):
    """Return (heading line number, the only python block) of a level-3 section.

    Fenced lines are never headings: a "# comment" inside a block stays code.
    """
    text = GUIDE.read_text(encoding="utf-8") if text is None else text
    section, in_fence, found, position = [], False, False, None
    for number, line in enumerate(text.splitlines()):
        if not in_fence and re.match(r"#{1,3} ", line):
            if found:
                break
            found = line == f"### {heading}"
            position = number if found else position
            continue
        if line.startswith("```"):
            in_fence = not in_fence
        if found:
            section.append(line)
    if not found:
        raise AssertionError(f"{GUIDE.name} has no section {heading!r}")
    blocks = re.findall(r"^```python\n(.*?)\n```$", "\n".join(section), re.M | re.S)
    if len(blocks) != 1:
        raise AssertionError(f"Expected one python block under {heading!r}, found {len(blocks)}")
    return position, blocks[0]


def synthetic_scenes(time_unit):
    """Clear-sky NDVI rises exactly NDVI_PER_YEAR per 365.25-day year."""
    import numpy as np
    import xarray as xr

    step = np.timedelta64(int(365.25 * 86400), "s")
    times = (np.datetime64("2020-01-01T00:00:00", "s") + np.arange(SCENES) * step)
    ndvi = NDVI_START + NDVI_PER_YEAR * np.arange(SCENES, dtype=float)
    red = np.full((SCENES, 3, 3), 1000.0)
    nir = red * ((1 + ndvi) / (1 - ndvi))[:, None, None]
    scl = np.full((SCENES, 3, 3), 4, dtype="uint8")  # 4 = vegetation
    red[CLOUD] = nir[CLOUD] = 8000.0  # bright, flat cloud: NDVI 0
    scl[CLOUD] = 9  # cloud, high probability
    dims = ("time", "y", "x")
    scenes = xr.Dataset(
        {"B04": (dims, red), "B08": (dims, nir), "SCL": (dims, scl)},
        coords={"time": times.astype(f"datetime64[{time_unit}]"),
                "y": [6470020.0, 6470010.0, 6470000.0],
                "x": [650000.0, 650010.0, 650020.0]},
    )
    return scenes.chunk({"time": 1}), nir


def run_snippets(scenes, reductions=None, text=None):
    """Run the masking and reduction blocks in one namespace, in document order.

    A reader copies the blocks top to bottom, so the harness does too: a
    composite placed before the mask fails here exactly as it would for them.
    """
    requested = []

    def load(items, bands, chunks):
        requested.append(tuple(bands))
        return scenes[list(bands)]

    namespace = {
        "__name__": "__analytics_reference__",
        "items": ["synthetic-item"],
        "odc": SimpleNamespace(stac=SimpleNamespace(load=load)),
    }
    blocks = {name: located_block(name, text) for name in (MASKING, REDUCTIONS)}
    if reductions is not None:
        blocks[REDUCTIONS] = (blocks[REDUCTIONS][0], reductions)
    for name, (_position, code) in sorted(blocks.items(), key=lambda entry: entry[1][0]):
        exec(compile(code, f"{GUIDE}:{name}", "exec"), namespace)
    namespace["requested_bands"] = requested
    return namespace


def assert_reductions(result, nir):
    """Independent oracle; raises AssertionError on any wrong value."""
    import numpy as np
    from numpy.testing import assert_allclose

    scene, y, x = CLOUD
    median = result["median"].compute()
    assert "SCL" not in median, "class codes must not be composited"
    clear = np.delete(nir[:, y, x], scene)
    assert_allclose(float(median.B08[y, x]), np.median(clear), rtol=1e-12,
                    err_msg="composite must exclude the masked cloud")
    assert_allclose(median.B08[1:, 1:].values, np.median(nir[:, 1, 1]), rtol=1e-12)

    anomaly = result["anomaly"].compute()
    assert bool(np.isnan(anomaly.B04[scene, y, x])), "masked scene must stay masked"
    assert_allclose(anomaly.B04[:, 1, 1].values, 0.0, atol=1e-9)

    trend = result["ndvi_trend_per_year"].compute()
    assert trend.dims == ("y", "x"), trend.dims
    assert_allclose(trend.values, NDVI_PER_YEAR, rtol=1e-9,
                    err_msg="slope must be per year and fitted on masked scenes")


@unittest.skipUnless(
    os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
    "optional raster runtime; set OPENMAPSTACK_RASTER_TESTS=1",
)
class AnalyticsTimeSeriesSnippetTests(unittest.TestCase):
    def test_masked_composite_anomaly_and_trend_match_oracle(self):
        for unit in ("ns", "s"):
            with self.subTest(time_resolution=unit):
                scenes, nir = synthetic_scenes(unit)
                result = run_snippets(scenes)
                self.assertEqual(result["requested_bands"], [("B04", "B08", "SCL")])
                assert_reductions(result, nir)

    def test_mutations_fail_the_oracle(self):
        block = python_block("Time-series reductions")
        mutations = {
            "composite before masking": ('clean.drop_vars("SCL")', 'ds.drop_vars("SCL")'),
            "slope left per nanosecond": (".sel(degree=1) * NS_PER_YEAR", ".sel(degree=1)"),
        }
        scenes, nir = synthetic_scenes("ns")
        for name, (old, new) in mutations.items():
            with self.subTest(mutation=name):
                self.assertEqual(block.count(old), 1, f"mutation target {old!r} drifted")
                result = run_snippets(scenes, block.replace(old, new))
                with self.assertRaises(AssertionError):
                    assert_reductions(result, nir)

    def test_reductions_placed_before_the_mask_fail(self):
        """The order shipped before #158: reductions first, masking further down."""
        text = GUIDE.read_text(encoding="utf-8")
        start, middle = text.index(f"### {MASKING}\n"), text.index(f"### {REDUCTIONS}\n")
        end = text.index("\n### ", middle + 1) + 1
        swapped = text[:start] + text[middle:end] + text[start:middle] + text[end:]
        self.assertGreater(located_block(MASKING, swapped)[0], located_block(REDUCTIONS, swapped)[0])
        scenes, _ = synthetic_scenes("ns")
        with self.assertRaisesRegex(NameError, "clean"):
            run_snippets(scenes, text=swapped)

    def test_v060_dataset_trend_line_fails(self):
        block = python_block("Time-series reductions")
        fit_lines = re.search(r"^fit = .*\nndvi_trend_per_year = .*$", block, re.M)
        self.assertIsNotNone(fit_lines)
        v060 = block.replace(
            fit_lines.group(0),
            'ndvi_trend_per_year = ndvi.polyfit(dim="time", deg=1)'
            ".polyfit_coefficients.sel(degree=1)",
        )
        scenes, _ = synthetic_scenes("ns")
        with self.assertRaisesRegex(AttributeError, "polyfit_coefficients"):
            run_snippets(scenes, v060)


class SnippetExtractionTests(unittest.TestCase):
    """Run without raster dependencies: the extractor must not guess."""

    def test_missing_section_and_ambiguous_blocks_fail(self):
        with self.assertRaisesRegex(AssertionError, "no section"):
            python_block("Absent", "### Present\n```python\nx = 1\n```\n")
        two = "### Twice\n```python\na = 1\n```\n```python\nb = 2\n```\n### Next\n"
        with self.assertRaisesRegex(AssertionError, "found 2"):
            python_block("Twice", two)

    def test_section_stops_at_next_heading_but_not_at_code_comments(self):
        text = ("### One\n```python\n# not a heading\na = 1\n```\n"
                "## Two\n```python\nb = 2\n```\n")
        self.assertEqual(python_block("One", text), "# not a heading\na = 1")

    def test_shipped_reference_has_both_blocks_mask_first(self):
        masking_at, masking = located_block(MASKING)
        reductions_at, reductions = located_block(REDUCTIONS)
        self.assertIn("clean = ds.where(mask)", masking)
        self.assertIn("_polyfit_coefficients", reductions)
        self.assertLess(masking_at, reductions_at, "mask, then composite")


if __name__ == "__main__":
    unittest.main()
