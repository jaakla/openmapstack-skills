"""Execute the shipped processing.md raster totals snippets against synthetic rasters.

Opt in with OPENMAPSTACK_RASTER_TESTS=1 after installing
examples/raster-access/requirements.txt. Missing dependencies then fail, never
skip. Every test extracts and executes the shipped Python snippets directly
from skills/open-map-stack/references/processing.md against independently
computed oracles and verifies that the documented wrong methods fail.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "skills/open-map-stack/references/processing.md"
ANALYTICS = ROOT / "skills/open-map-stack/references/analytics.md"

COUNTS_SECTION = "Regridding counts"
CLASS_AREA_SECTION = "Class area"


def python_block(heading, text=None):
    """Return the only python block in the level-4 section with this heading."""
    return located_block(heading, text)[1]


def located_block(heading, text=None):
    """Return (heading line number, the only python block) of a level-4 section.

    Fenced lines are never headings: a "# comment" inside a block stays code.
    """
    text = GUIDE.read_text(encoding="utf-8") if text is None else text
    section, in_fence, found, position = [], False, False, None
    for number, line in enumerate(text.splitlines()):
        if not in_fence and re.match(r"#{1,4} ", line):
            if found:
                break
            found = line == f"#### {heading}"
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


def run_counts_snippet(
    src_counts,
    src_transform,
    src_crs,
    src_nodata,
    dst_shape,
    dst_transform,
    dst_crs,
    code=None,
):
    """Execute the shipped Regridding counts block in a fresh namespace."""
    snippet = python_block(COUNTS_SECTION) if code is None else code
    namespace = {
        "__name__": "__processing_counts_reference__",
        "src_counts": src_counts,
        "src_transform": src_transform,
        "src_crs": src_crs,
        "src_nodata": src_nodata,
        "dst_shape": dst_shape,
        "dst_transform": dst_transform,
        "dst_crs": dst_crs,
    }
    exec(compile(snippet, f"{GUIDE}:{COUNTS_SECTION}", "exec"), namespace)
    return namespace


def load_class_area_snippet(code=None):
    """Execute the shipped Class area block and return its namespace."""
    snippet = python_block(CLASS_AREA_SECTION) if code is None else code
    namespace = {"__name__": "__processing_class_area_reference__"}
    exec(compile(snippet, f"{GUIDE}:{CLASS_AREA_SECTION}", "exec"), namespace)
    return namespace


def expected_overlap_counts(src, src_transform, src_nodata, dst_shape, dst_transform):
    """Independent axis-aligned area-overlap oracle for count regridding."""
    import numpy as np

    src_h, src_w = src.shape
    dst_h, dst_w = dst_shape
    src_x = src_transform.c + np.arange(src_w + 1) * src_transform.a
    src_y = src_transform.f + np.arange(src_h + 1) * src_transform.e
    dst_x = dst_transform.c + np.arange(dst_w + 1) * dst_transform.a
    dst_y = dst_transform.f + np.arange(dst_h + 1) * dst_transform.e
    src_cell_area = abs(src_transform.a * src_transform.e)

    if src_nodata is None:
        valid = np.ones(src.shape, dtype=bool)
    elif np.isnan(src_nodata):
        valid = np.isfinite(src)
    else:
        valid = src != src_nodata

    out = np.full(dst_shape, np.nan, dtype=np.float64)
    for dr in range(dst_h):
        dy_lo, dy_hi = min(dst_y[dr], dst_y[dr + 1]), max(dst_y[dr], dst_y[dr + 1])
        for dc in range(dst_w):
            dx_lo, dx_hi = min(dst_x[dc], dst_x[dc + 1]), max(dst_x[dc], dst_x[dc + 1])
            total, covered = 0.0, False
            for sr in range(src_h):
                sy_lo, sy_hi = min(src_y[sr], src_y[sr + 1]), max(src_y[sr], src_y[sr + 1])
                oy = max(0.0, min(dy_hi, sy_hi) - max(dy_lo, sy_lo))
                if oy <= 0.0:
                    continue
                for sc in range(src_w):
                    if not valid[sr, sc]:
                        continue
                    sx_lo, sx_hi = min(src_x[sc], src_x[sc + 1]), max(src_x[sc], src_x[sc + 1])
                    ox = max(0.0, min(dx_hi, sx_hi) - max(dx_lo, sx_lo))
                    if ox > 0.0:
                        total += float(src[sr, sc]) * (ox * oy / src_cell_area)
                        covered = True
            if covered:
                out[dr, dc] = total
    return out


def assert_counts_match_oracle(result, expected_grid, expected_src_total):
    """Independent oracle check for total preservation and cell-by-cell sums."""
    import numpy as np
    from numpy.testing import assert_allclose

    expected_dst_total = float(np.nansum(expected_grid))
    assert_allclose(result["src_total"], expected_src_total, rtol=1e-12, atol=1e-12)
    assert_allclose(result["dst_total"], expected_dst_total, rtol=1e-12, atol=1e-12,
                    err_msg="regridded count total does not match oracle")
    assert_allclose(result["diff"], expected_dst_total - expected_src_total, atol=1e-9,
                    err_msg="reported difference does not match oracle")

    dst = result["dst_counts"]
    assert np.array_equal(np.isnan(dst), np.isnan(expected_grid)), "nodata mask mismatch"
    valid = ~np.isnan(expected_grid)
    assert_allclose(dst[valid], expected_grid[valid], rtol=1e-12, atol=1e-12,
                    err_msg="cell-level count sums do not match exact overlap")


def analytical_wgs84_row_areas(lat_edges_deg, dlon_deg):
    """Independent WGS84 cell areas via 64-point Gauss-Legendre integration.

    Integrates dA = a^2 (1 - e^2) cos(phi) / (1 - e^2 sin^2(phi))^2 dphi dlon
    directly, independent of the snippet's closed-form antiderivative.
    """
    import numpy as np

    a = 6_378_137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)
    nodes, weights = np.polynomial.legendre.leggauss(64)
    dlon_rad = np.deg2rad(abs(dlon_deg))

    areas = np.empty(len(lat_edges_deg) - 1, dtype=np.float64)
    for idx in range(len(areas)):
        p0 = np.deg2rad(min(lat_edges_deg[idx], lat_edges_deg[idx + 1]))
        p1 = np.deg2rad(max(lat_edges_deg[idx], lat_edges_deg[idx + 1]))
        phi = 0.5 * (p1 - p0) * nodes + 0.5 * (p1 + p0)
        w = 0.5 * (p1 - p0) * weights
        integrand = a**2 * (1.0 - e2) * np.cos(phi) / (1.0 - e2 * np.sin(phi) ** 2) ** 2
        areas[idx] = dlon_rad * float(np.sum(w * integrand))
    return areas


def geod_wgs84_row_areas(lat_edges_deg, dlon_deg, segments=200):
    """Second independent oracle via pyproj.Geod on densified parallels."""
    import numpy as np
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    areas = np.empty(len(lat_edges_deg) - 1, dtype=np.float64)
    for idx in range(len(areas)):
        lat_s = min(lat_edges_deg[idx], lat_edges_deg[idx + 1])
        lat_n = max(lat_edges_deg[idx], lat_edges_deg[idx + 1])
        lons = np.concatenate([np.linspace(0.0, abs(dlon_deg), segments),
                               np.linspace(abs(dlon_deg), 0.0, segments)])
        lats = np.concatenate([np.full(segments, lat_n), np.full(segments, lat_s)])
        area, _ = geod.polygon_area_perimeter(lons, lats)
        areas[idx] = abs(area)
    return areas


def class_shares(areas):
    total = sum(areas.values())
    return {cls: area / total for cls, area in areas.items()}


def assert_geographic_shares_match_oracle(computed_areas, expected_areas, *, rtol=1e-12, share_atol=1e-12):
    from numpy.testing import assert_allclose

    assert set(computed_areas) == set(expected_areas), (
        f"class keys drifted: {sorted(computed_areas)} != {sorted(expected_areas)}"
    )
    computed_shares = class_shares(computed_areas)
    expected_shares = class_shares(expected_areas)
    for cls in sorted(expected_areas):
        assert_allclose(computed_shares[cls], expected_shares[cls], atol=share_atol,
                        err_msg=f"class {cls} share disagrees with analytical cell areas")
        if rtol is not None:
            assert_allclose(computed_areas[cls], expected_areas[cls], rtol=rtol,
                            err_msg=f"class {cls} area disagrees with analytical cell areas")


def assert_valid_classes(regridded, allowed_classes, nodata=0):
    import numpy as np

    observed = set(int(c) for c in np.unique(regridded[regridded != nodata]))
    invented = observed - set(allowed_classes)
    assert not invented, f"categorical resampling invented class codes: {sorted(invented)}"
    assert observed, "expected at least one valid class pixel"


def synthetic_geographic_classes():
    """30x6 geographic grid spanning 40N..70N (1 deg cells) with 3 classes and nodata."""
    import numpy as np
    from rasterio.transform import from_origin

    classes = np.empty((30, 6), dtype=np.uint8)
    classes[:10, :] = 10   # 60N..70N (smaller ground cells)
    classes[10:20, :] = 20  # 50N..60N
    classes[20:, :] = 30   # 40N..50N (larger ground cells)
    classes[0, 0] = 0      # nodata in north
    classes[29, 5] = 0     # nodata in south
    transform = from_origin(10.0, 70.0, 1.0, 1.0)
    lat_edges = 70.0 - np.arange(31, dtype=np.float64)
    return classes, transform, lat_edges, 1.0


@unittest.skipUnless(
    os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
    "optional raster runtime; set OPENMAPSTACK_RASTER_TESTS=1",
)
class RasterTotalsSnippetTests(unittest.TestCase):
    def _sample_counts(self, nodata):
        import numpy as np
        from rasterio.transform import from_origin

        src = np.array(
            [
                [10.0, nodata, 20.0, 30.0],
                [nodata, nodata, 40.0, 50.0],
                [100.0, 200.0, nodata, nodata],
                [300.0, 400.0, nodata, nodata],
            ],
            dtype=np.float64,
        )
        return src, from_origin(0.0, 40.0, 10.0, 10.0), 1150.0

    def test_counts_preserved_on_coarser_aligned_grid_with_nodata(self):
        import numpy as np
        from rasterio.transform import from_origin

        dst_transform = from_origin(0.0, 40.0, 20.0, 20.0)
        for label, nodata in (("nan", np.nan), ("sentinel", -9999.0)):
            with self.subTest(nodata=label):
                src, src_transform, expected_total = self._sample_counts(nodata)
                result = run_counts_snippet(
                    src, src_transform, "EPSG:3035", nodata, (2, 2), dst_transform, "EPSG:3035",
                )
                expected = expected_overlap_counts(src, src_transform, nodata, (2, 2), dst_transform)
                assert_counts_match_oracle(result, expected, expected_total)
                self.assertEqual(result["diff"], 0.0)

    def test_counts_preserved_on_shifted_covering_grid_with_nodata(self):
        import numpy as np
        from rasterio.transform import from_origin

        src, src_transform, expected_total = self._sample_counts(np.nan)
        cases = {
            "same_res_shifted_3m_7m": ((5, 5), from_origin(-3.0, 47.0, 10.0, 10.0)),
            "coarser_20m_shifted_5m_5m": ((3, 3), from_origin(-5.0, 45.0, 20.0, 20.0)),
        }
        for name, (dst_shape, dst_transform) in cases.items():
            with self.subTest(grid=name):
                result = run_counts_snippet(
                    src, src_transform, "EPSG:3035", np.nan, dst_shape, dst_transform, "EPSG:3035",
                )
                expected = expected_overlap_counts(src, src_transform, np.nan, dst_shape, dst_transform)
                assert_counts_match_oracle(result, expected, expected_total)

    def test_counts_preserved_across_crs_when_destination_covers_source(self):
        import numpy as np
        from numpy.testing import assert_allclose
        from rasterio.transform import Affine, from_origin
        from rasterio.warp import calculate_default_transform

        src = np.arange(1.0, 101.0, dtype=np.float64).reshape(10, 10)
        src[2, 3] = np.nan
        expected_total = float(np.nansum(src))
        src_transform = from_origin(26.0, 59.0, 0.1, 0.1)
        dt, width, height = calculate_default_transform(
            "EPSG:4326", "EPSG:3035", 10, 10, 26.0, 58.0, 27.0, 59.0,
        )
        padded = run_counts_snippet(
            src, src_transform, "EPSG:4326", np.nan,
            (height + 2, width + 2), dt @ Affine.translation(-1, -1), "EPSG:3035",
        )
        assert_allclose(padded["dst_total"], expected_total, rtol=1e-12)
        assert_allclose(padded["diff"], 0.0, atol=1e-9)

        # Unpadded calculate_default_transform rounds slightly short and loses edge counts.
        unpadded = run_counts_snippet(
            src, src_transform, "EPSG:4326", np.nan, (height, width), dt, "EPSG:3035",
        )
        self.assertLess(unpadded["diff"], -1.0)

    def test_documented_resampling_sum_limits(self):
        import numpy as np
        from rasterio.errors import ResamplingAlgorithmError
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
        from rasterio.warp import Resampling

        # 1. Warp-only: DatasetReader.read rejects Resampling.sum.
        arr = np.arange(1.0, 17.0, dtype=np.float64).reshape(4, 4)
        with MemoryFile() as mf:
            with mf.open(
                driver="GTiff", height=4, width=4, count=1, dtype="float64",
                crs="EPSG:3035", transform=from_origin(0.0, 40.0, 10.0, 10.0),
            ) as ds:
                ds.write(arr, 1)
            with mf.open() as ds:
                with self.assertRaises(ResamplingAlgorithmError):
                    ds.read(1, out_shape=(2, 2), resampling=Resampling.sum)

        # 2. Integer destination rounds partial overlaps and drifts totals.
        block = python_block(COUNTS_SECTION)
        self.assertEqual(block.count('dtype="float64"'), 1)
        int_block = block.replace('np.full(dst_shape, np.nan, dtype="float64")',
                                  'np.zeros(dst_shape, dtype="int32")').replace("dst_nodata=np.nan", "dst_nodata=0")
        src_int = np.arange(1, 17, dtype=np.int32).reshape(4, 4)
        res_int = run_counts_snippet(
            src_int, from_origin(0.0, 40.0, 10.0, 10.0), "EPSG:3035", None,
            (5, 5), from_origin(-5.0, 45.0, 10.0, 10.0), "EPSG:3035", code=int_block,
        )
        self.assertNotEqual(res_int["diff"], 0.0)

        # 3. Clipping destination loses edge counts, matching the partial-coverage oracle.
        src_t = from_origin(0.0, 40.0, 10.0, 10.0)
        clip_t = from_origin(5.0, 35.0, 15.0, 15.0)  # covers [5, 35] x [5, 35]
        res_clip = run_counts_snippet(arr, src_t, "EPSG:3035", None, (2, 2), clip_t, "EPSG:3035")
        expected_clip = expected_overlap_counts(arr, src_t, None, (2, 2), clip_t)
        assert_counts_match_oracle(res_clip, expected_clip, float(arr.sum()))
        self.assertLess(res_clip["diff"], 0.0)

        # 4. Omitting src_nodata on sentinel values sums the sentinels into the total.
        src_sent, src_t, expected_total = self._sample_counts(-9999.0)
        res_omitted = run_counts_snippet(
            src_sent, src_t, "EPSG:3035", None, (2, 2), from_origin(0.0, 40.0, 20.0, 20.0), "EPSG:3035",
        )
        self.assertLess(res_omitted["dst_total"], 0.0)
        self.assertNotAlmostEqual(res_omitted["dst_total"], expected_total)

    def test_geographic_class_areas_and_shares_match_analytical_oracle(self):
        import numpy as np

        classes, transform, lat_edges, dlon = synthetic_geographic_classes()
        ns = load_class_area_snippet()
        computed = ns["class_area_m2"](classes, transform, "EPSG:4326", nodata=0)

        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected_quad = {
            c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)
        }
        assert_geographic_shares_match_oracle(computed, expected_quad, rtol=1e-12, share_atol=1e-12)

        geod_rows = geod_wgs84_row_areas(lat_edges, dlon)
        expected_geod = {
            c: float((classes == c).sum(axis=1) @ geod_rows) for c in (10, 20, 30)
        }
        assert_geographic_shares_match_oracle(computed, expected_geod, rtol=1e-7, share_atol=1e-7)

    def test_equal_area_class_areas_and_nearest_or_mode_regridding(self):
        import numpy as np
        from rasterio.transform import from_origin
        from rasterio.warp import calculate_default_transform

        ns = load_class_area_snippet()
        # Direct equal-area CRS pixel area check (250m x 250m cells in EPSG:3035).
        ea_classes = np.array([[10, 10, 0], [20, 30, 30]], dtype=np.uint8)
        ea_t = from_origin(5_000_000.0, 4_000_000.0, 250.0, 250.0)
        ea_areas = ns["class_area_m2"](ea_classes, ea_t, "EPSG:3035", nodata=0)
        self.assertEqual(ea_areas, {10: 2 * 62_500.0, 20: 1 * 62_500.0, 30: 2 * 62_500.0})

        # Regrid geographic classes to equal-area EPSG:3035 with shipped Resampling.nearest.
        classes, src_t, lat_edges, dlon = synthetic_geographic_classes()
        dt, w, h = calculate_default_transform(
            "EPSG:4326", "EPSG:3035", classes.shape[1], classes.shape[0],
            10.0, 40.0, 16.0, 70.0, resolution=10_000.0,
        )
        warped = ns["regrid_classes"](classes, src_t, "EPSG:4326", (h, w), dt, "EPSG:3035", nodata=0)
        assert_valid_classes(warped, allowed_classes={10, 20, 30}, nodata=0)

        warped_areas = ns["class_area_m2"](warped, dt, "EPSG:3035", nodata=0)
        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected = {c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)}
        assert_geographic_shares_match_oracle(warped_areas, expected, rtol=None, share_atol=5e-3)

        # Resampling.mode is also valid for categorical grids.
        mode_block = python_block(CLASS_AREA_SECTION).replace("Resampling.nearest", "Resampling.mode")
        mode_warped = load_class_area_snippet(mode_block)["regrid_classes"](
            classes, src_t, "EPSG:4326", (h, w), dt, "EPSG:3035", nodata=0,
        )
        assert_valid_classes(mode_warped, allowed_classes={10, 20, 30}, nodata=0)

    def test_mutation_average_instead_of_sum_fails_counts_oracle(self):
        import numpy as np
        from rasterio.transform import from_origin

        block = python_block(COUNTS_SECTION)
        self.assertEqual(block.count("Resampling.sum"), 1, "mutation target drifted")
        mutated = block.replace("Resampling.sum", "Resampling.average")

        src, src_t, expected_total = self._sample_counts(np.nan)
        grids = {
            "coarser_aligned": ((2, 2), from_origin(0.0, 40.0, 20.0, 20.0)),
            "same_res_shifted_covering": ((5, 5), from_origin(-3.0, 47.0, 10.0, 10.0)),
            "shifted_coarser_covering": ((3, 3), from_origin(-5.0, 45.0, 20.0, 20.0)),
        }
        for name, (dst_shape, dst_t) in grids.items():
            with self.subTest(grid=name):
                result = run_counts_snippet(
                    src, src_t, "EPSG:3035", np.nan, dst_shape, dst_t, "EPSG:3035", code=mutated,
                )
                expected = expected_overlap_counts(src, src_t, np.nan, dst_shape, dst_t)
                with self.assertRaises(AssertionError):
                    assert_counts_match_oracle(result, expected, expected_total)

    def test_mutation_bilinear_for_classes_fails_categorical_oracle(self):
        import numpy as np
        from rasterio.transform import from_origin
        from rasterio.warp import calculate_default_transform

        block = python_block(CLASS_AREA_SECTION)
        self.assertEqual(block.count("Resampling.nearest"), 1, "mutation target drifted")
        mutated = block.replace("Resampling.nearest", "Resampling.bilinear")
        ns = load_class_area_snippet(mutated)

        # Case 1: shifted same-CRS grid with non-adjacent classes {10, 30}.
        src = np.array([[10, 10, 30, 30]] * 4, dtype=np.uint8)
        shifted = ns["regrid_classes"](
            src, from_origin(0.0, 40.0, 10.0, 10.0), "EPSG:3035",
            (5, 5), from_origin(-5.0, 45.0, 10.0, 10.0), "EPSG:3035", nodata=0,
        )
        with self.assertRaisesRegex(AssertionError, "invented class codes"):
            assert_valid_classes(shifted, allowed_classes={10, 30}, nodata=0)

        # Case 2: cross-CRS EPSG:4326 -> EPSG:3035 on geographic classes {10, 20, 30}.
        classes, src_t, _, _ = synthetic_geographic_classes()
        dt, w, h = calculate_default_transform(
            "EPSG:4326", "EPSG:3035", classes.shape[1], classes.shape[0],
            10.0, 40.0, 16.0, 70.0, resolution=25_000.0,
        )
        warped = ns["regrid_classes"](classes, src_t, "EPSG:4326", (h, w), dt, "EPSG:3035", nodata=0)
        with self.assertRaisesRegex(AssertionError, "invented class codes"):
            assert_valid_classes(warped, allowed_classes={10, 20, 30}, nodata=0)

    def test_mutation_plain_pixel_counts_on_geographic_grid_fails_area_oracle(self):
        classes, transform, lat_edges, dlon = synthetic_geographic_classes()
        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected = {c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)}

        # Mutation 1: disable geographic branch in shipped snippet (uniform cell area = pixel count shares).
        block = python_block(CLASS_AREA_SECTION)
        target = "if CRS.from_user_input(crs).is_geographic:"
        self.assertEqual(block.count(target), 1, "mutation target drifted")
        mutated = block.replace(target, "if False:")
        uniform_areas = load_class_area_snippet(mutated)["class_area_m2"](
            classes, transform, "EPSG:4326", nodata=0,
        )
        with self.assertRaises(AssertionError):
            assert_geographic_shares_match_oracle(uniform_areas, expected, rtol=None, share_atol=1e-2)

        # Mutation 2: plain pixel counts directly as area proxy.
        plain_counts = {c: float((classes == c).sum()) for c in (10, 20, 30)}
        with self.assertRaises(AssertionError):
            assert_geographic_shares_match_oracle(plain_counts, expected, rtol=None, share_atol=1e-2)


class TotalsSnippetStructureTests(unittest.TestCase):
    """Run without raster dependencies: verify snippet extraction and guidance links."""

    def test_missing_section_and_ambiguous_blocks_fail(self):
        with self.assertRaisesRegex(AssertionError, "no section"):
            python_block("Absent", "#### Present\n```python\nx = 1\n```\n")
        two = "#### Twice\n```python\na = 1\n```\n```python\nb = 2\n```\n#### Next\n"
        with self.assertRaisesRegex(AssertionError, "found 2"):
            python_block("Twice", two)

    def test_section_stops_at_next_heading_but_not_at_code_comments(self):
        text = ("#### One\n```python\n# not a heading\na = 1\n```\n"
                "### Two\n```python\nb = 2\n```\n")
        self.assertEqual(python_block("One", text), "# not a heading\na = 1")

    def test_shipped_references_have_counts_row_snippets_and_pointer(self):
        processing = GUIDE.read_text(encoding="utf-8")
        analytics = ANALYTICS.read_text(encoding="utf-8")
        self.assertIn("| Counts per cell", processing)
        counts_at, counts_code = located_block(COUNTS_SECTION, processing)
        area_at, area_code = located_block(CLASS_AREA_SECTION, processing)
        self.assertLess(counts_at, area_at)
        self.assertIn("Resampling.sum", counts_code)
        self.assertIn("Resampling.nearest", area_code)
        self.assertIn("is_geographic", area_code)
        self.assertIn("processing.md#regridding-counts", analytics)


if __name__ == "__main__":
    unittest.main()
