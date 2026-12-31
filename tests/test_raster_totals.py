"""Execute the shipped raster-grids-and-zonal.md raster totals snippets against synthetic rasters.

Opt in with OPENMAPSTACK_RASTER_TESTS=1 after installing
examples/raster-access/requirements.txt. Missing dependencies then fail, never
skip. Two kinds of test live here. Guidance regressions execute the snippets, or
check the rules, shipped in skills/open-map-stack/references/raster-grids-and-zonal.md
and fail when that text is wrong. Library demonstrations (for example averaged
overviews) run GDAL or rasterio directly, to show that a documented trap is real;
they do not depend on the shipped text.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import unittest
import warnings

from tests.test_specialist_tasks import task


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "skills/open-map-stack/references/raster-grids-and-zonal.md"
PROCESSING = ROOT / "skills/open-map-stack/references/processing.md"
ANALYTICS = ROOT / "skills/open-map-stack/references/analytics.md"

RESAMPLING_SECTION = "Resampling method selection"
COUNTS_SECTION = "Regridding counts"
CLASS_AREA_SECTION = "Class area"
MOBILITY_SECTION = "Mobility / accessibility analysis"
# The tested prompt's expected totals (evals/specialist-tasks/raster-analysis.yaml).
REGRID = task("raster-analysis", "raster-regrid-keeps-total")["expected"]


def section_lines(heading, level, text=None, *, stop_at_deeper=False):
    """Return (heading line number, lines) for a markdown section of this level.

    Fenced lines are never headings: a "# comment" inside a block stays code.
    When stop_at_deeper is True, stops at any heading (including deeper levels),
    returning only the section's own intro before subsections.
    """
    text = GUIDE.read_text(encoding="utf-8") if text is None else text
    prefix = "#" * level + " "
    stop_pattern = r"#{1,6} " if stop_at_deeper else rf"#{{1,{level}}} "
    section, in_fence, found, position = [], False, False, None
    for number, line in enumerate(text.splitlines()):
        if not in_fence and re.match(stop_pattern, line):
            if found:
                break
            found = line == f"{prefix}{heading}"
            position = number if found else position
            continue
        if line.startswith("```"):
            in_fence = not in_fence
        if found:
            section.append(line)
    if not found:
        raise AssertionError(f"No level-{level} section {heading!r}")
    return position, section


def section_prose(heading, level, text=None, *, stop_at_deeper=False):
    """Return prose lines (excluding fenced code blocks) of a section."""
    _, lines = section_lines(heading, level, text, stop_at_deeper=stop_at_deeper)
    prose, in_fence = [], False
    for line in lines:
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            prose.append(line)
    return "\n".join(prose)


def python_block(heading, text=None):
    """Return the only python block in the level-4 section with this heading."""
    return located_block(heading, text)[1]


def located_block(heading, text=None):
    """Return (heading line number, the only python block) of a level-4 section.

    Fenced lines are never headings: a "# comment" inside a block stays code.
    """
    position, section = section_lines(heading, 4, text)
    blocks = re.findall(r"^```python\n(.*?)\n```$", "\n".join(section), re.M | re.S)
    if len(blocks) != 1:
        raise AssertionError(f"Expected one python block under {heading!r}, found {len(blocks)}")
    return position, blocks[0]


def write_test_geotiff(path, data, transform, crs, nodata=None, mask=None, scale=None, offset=None):
    """Write a small synthetic GeoTIFF, optionally with an internal mask and scale/offset."""
    import rasterio

    env_opts = {"GDAL_TIFF_INTERNAL_MASK": True} if mask is not None else {}
    with rasterio.Env(**env_opts):
        with rasterio.open(
            path, "w", driver="GTiff",
            height=data.shape[0], width=data.shape[1], count=1,
            dtype=str(data.dtype), crs=crs, transform=transform, nodata=nodata,
        ) as ds:
            ds.write(data, 1)
            if mask is not None:
                ds.write_mask(mask)
            if scale is not None:
                ds.scales = (scale,)
            if offset is not None:
                ds.offsets = (offset,)
    return path


def run_counts_snippet(
    src_counts,
    src_transform,
    src_crs,
    src_nodata,
    dst_shape,
    dst_transform,
    dst_crs,
    code=None,
    *,
    mask=None,
    scale=None,
    offset=None,
):
    """Write a synthetic GeoTIFF and execute the shipped Regridding counts block."""
    snippet = python_block(COUNTS_SECTION) if code is None else code
    with tempfile.TemporaryDirectory() as tmp:
        src_path = write_test_geotiff(
            Path(tmp) / "src.tif", src_counts, src_transform, src_crs,
            nodata=src_nodata, mask=mask, scale=scale, offset=offset,
        )
        namespace = {
            "__name__": "__processing_counts_reference__",
            "src_path": str(src_path),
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

    if src_nodata is None or np.isnan(src_nodata):
        valid = np.isfinite(src)
    else:
        valid = np.isfinite(src) & (src != src_nodata)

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


def assert_class_areas_match_oracle(computed_areas, expected_areas, *, rtol=1e-12, share_atol=1e-12):
    """Check absolute class areas, total classified area, and class shares."""
    from numpy.testing import assert_allclose

    assert set(computed_areas) == set(expected_areas), (
        f"class keys drifted: {sorted(computed_areas)} != {sorted(expected_areas)}"
    )
    computed_shares = class_shares(computed_areas)
    expected_shares = class_shares(expected_areas)
    assert_allclose(sum(computed_areas.values()), sum(expected_areas.values()), rtol=rtol,
                    err_msg="total classified area disagrees with analytical oracle")
    for cls in sorted(expected_areas):
        assert_allclose(computed_shares[cls], expected_shares[cls], atol=share_atol,
                        err_msg=f"class {cls} share disagrees with analytical cell areas")
        assert_allclose(computed_areas[cls], expected_areas[cls], rtol=rtol,
                        err_msg=f"class {cls} absolute area disagrees with analytical cell areas")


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
        return src, from_origin(0.0, 40.0, 10.0, 10.0), REGRID["source_total"]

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
                # The tested prompt's answer: both totals, their difference and the cells.
                self.assertEqual(result["src_total"], REGRID["source_total"])
                self.assertEqual(result["dst_total"], REGRID["regridded_total"])
                self.assertEqual(result["diff"], REGRID["difference"])
                np.testing.assert_allclose(result["dst_counts"], np.array(REGRID["cells"], dtype=float),
                                           rtol=1e-12, err_msg="regridded cells of the tested prompt")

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

    def test_mask_only_geotiff_without_nodata_preserves_counts_and_class_area(self):
        """A GeoTIFF with an internal validity mask and no nodata must give 20 (not 40) and 200 m^2 (not 400)."""
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        src_t = from_origin(0.0, 20.0, 10.0, 10.0)
        dst_t = from_origin(0.0, 20.0, 20.0, 20.0)
        mask = np.array([[255, 255], [0, 0]], dtype=np.uint8)

        # 1. Population counts: 4 pixels of 10, 2 valid -> 20 (not 40).
        pop = np.full((2, 2), 10, dtype=np.uint16)
        res = run_counts_snippet(pop, src_t, "EPSG:3035", None, (1, 1), dst_t, "EPSG:3035", mask=mask)
        self.assertEqual(res["src_total"], 20.0)
        self.assertEqual(res["dst_total"], 20.0)
        self.assertEqual(res["diff"], 0.0)

        # Mutation control: reading without masked=True silently gives 40 with diff == 0.
        block = python_block(COUNTS_SECTION)
        self.assertEqual(block.count("read(1, masked=True)"), 1, "masked read target drifted")
        unmasked_code = block.replace("read(1, masked=True)", "read(1)")
        wrong = run_counts_snippet(
            pop, src_t, "EPSG:3035", None, (1, 1), dst_t, "EPSG:3035", code=unmasked_code, mask=mask,
        )
        self.assertEqual(wrong["src_total"], 40.0)
        self.assertEqual(wrong["dst_total"], 40.0)
        self.assertEqual(wrong["diff"], 0.0)

        # 2. Class area on a mask-only GeoTIFF: 4 cells of 100 m^2, 2 valid -> 200 m^2 (not 400 m^2).
        ns = load_class_area_snippet()
        cls = np.full((2, 2), 1, dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_test_geotiff(Path(tmp) / "cls.tif", cls, src_t, "EPSG:3035", nodata=None, mask=mask)
            with rasterio.open(path) as ds:
                self.assertIsNone(ds.nodata)
                masked_arr = ds.read(1, masked=True)
                self.assertEqual(
                    ns["class_area_m2"](masked_arr, ds.transform, ds.crs, equal_area=True),
                    {1: 200.0},
                )
                filled_nan = np.ma.filled(masked_arr.astype("float64"), np.nan)
                self.assertEqual(
                    ns["class_area_m2"](filled_nan, ds.transform, ds.crs, equal_area=True),
                    {1: 200.0},
                )
                # Raw read(1) without mask inflates area to 400 m^2.
                self.assertEqual(
                    ns["class_area_m2"](ds.read(1), ds.transform, ds.crs, equal_area=True),
                    {1: 400.0},
                )

        # 3. MaskedArray where class 0 and class 1 appear in both valid and masked pixels.
        mixed_ma = np.ma.array(
            np.array([[0, 1], [0, 1]], dtype=np.uint8),
            mask=np.array([[False, False], [True, True]]),
        )
        self.assertEqual(
            ns["class_area_m2"](mixed_ma, src_t, "EPSG:3035", equal_area=True),
            {0: 100.0, 1: 100.0},
        )

    def test_counts_apply_band_scale_and_offset_after_masking(self):
        """Raw 100 with scale 0.1 and offset 1 must total 44 (not 400), keeping nodata masked."""
        import numpy as np
        from numpy.testing import assert_allclose
        from rasterio.transform import from_origin

        src_t = from_origin(0.0, 20.0, 10.0, 10.0)
        dst_t = from_origin(0.0, 20.0, 20.0, 20.0)

        # All 4 valid pixels of raw 100 -> each is 100 * 0.1 + 1 = 11 -> total 44.
        raw_all = np.full((2, 2), 100, dtype=np.int16)
        res = run_counts_snippet(
            raw_all, src_t, "EPSG:3035", -9999, (1, 1), dst_t, "EPSG:3035", scale=0.1, offset=1.0,
        )
        assert_allclose(res["src_total"], 44.0, rtol=1e-12)
        assert_allclose(res["dst_total"], 44.0, rtol=1e-12)
        assert_allclose(res["diff"], 0.0, atol=1e-12)

        # 2 valid pixels of raw 100 + 2 nodata (-9999) -> nodata must stay NaN, total 22.
        raw_half = np.array([[100, 100], [-9999, -9999]], dtype=np.int16)
        res_half = run_counts_snippet(
            raw_half, src_t, "EPSG:3035", -9999, (1, 1), dst_t, "EPSG:3035", scale=0.1, offset=1.0,
        )
        assert_allclose(res_half["src_total"], 22.0, rtol=1e-12)
        assert_allclose(res_half["dst_total"], 22.0, rtol=1e-12)
        assert_allclose(res_half["diff"], 0.0, atol=1e-12)

        # Mutation control: ignoring scale/offset silently totals 400 with diff == 0.
        block = python_block(COUNTS_SECTION)
        target = " * src.scales[0] + src.offsets[0]"
        self.assertEqual(block.count(target), 1, "scale/offset target drifted")
        unscaled = run_counts_snippet(
            raw_all, src_t, "EPSG:3035", -9999, (1, 1), dst_t, "EPSG:3035",
            code=block.replace(target, ""), scale=0.1, offset=1.0,
        )
        self.assertEqual(unscaled["src_total"], 400.0)
        self.assertEqual(unscaled["dst_total"], 400.0)
        self.assertEqual(unscaled["diff"], 0.0)

    def test_scaled_value_equal_to_nodata_is_still_counted(self):
        """51 x scale 5 = 255, the raw nodata value: a valid cell that must not be dropped."""
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        transform = from_origin(500_000, 6_500_000, 10, 10)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scaled.tif"
            with rasterio.open(path, "w", driver="GTiff", height=2, width=2, count=1, dtype="uint8",
                               crs="EPSG:3301", transform=transform, nodata=255) as dst:
                dst.write(np.array([[51, 1], [255, 255]], dtype="uint8"), 1)
                dst.scales = (5.0,)
            namespace = {
                "src_path": path, "dst_shape": (1, 1), "dst_crs": "EPSG:3301",
                "dst_transform": from_origin(500_000, 6_500_000, 20, 20),
            }
            exec(python_block(COUNTS_SECTION, GUIDE.read_text(encoding="utf-8")), namespace)
        self.assertEqual(namespace["src_total"], 260.0)
        self.assertEqual(namespace["dst_total"], 260.0)

    def test_alpha_band_is_refused_not_ignored(self):
        """rasterio reads an Int16 alpha raster as fully valid, so the snippet must stop."""
        import numpy as np
        import rasterio
        from rasterio.enums import ColorInterp
        from rasterio.transform import from_origin

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "alpha.tif"
            with rasterio.open(path, "w", driver="GTiff", height=2, width=2, count=2, dtype="int16",
                               crs="EPSG:3301", transform=from_origin(500_000, 6_500_000, 10, 10)) as dst:
                dst.write(np.array([[1, 1], [1, 1]], dtype="int16"), 1)
                dst.write(np.array([[32767, 32767], [0, 0]], dtype="int16"), 2)
                dst.colorinterp = (ColorInterp.gray, ColorInterp.alpha)
            with rasterio.open(path) as src:
                self.assertEqual(int(src.read(1, masked=True).count()), 4, "the trap: alpha is ignored")
            namespace = {
                "src_path": path, "dst_shape": (1, 1), "dst_crs": "EPSG:3301",
                "dst_transform": from_origin(500_000, 6_500_000, 20, 20),
            }
            with self.assertRaisesRegex(ValueError, "alpha band"):
                exec(python_block(COUNTS_SECTION, GUIDE.read_text(encoding="utf-8")), namespace)

    def test_empty_source_raises_while_valid_all_zero_gives_zero(self):
        """A fully masked or all-nodata source raises ValueError; valid all-zero totals 0."""
        import numpy as np
        from rasterio.transform import from_origin

        src_t = from_origin(0.0, 20.0, 10.0, 10.0)
        dst_t = from_origin(0.0, 20.0, 20.0, 20.0)

        # 1. Fully masked GeoTIFF (internal mask all 0, no nodata value).
        with self.subTest(case="all_masked"):
            with self.assertRaisesRegex(ValueError, "no valid cells"):
                run_counts_snippet(
                    np.full((2, 2), 10, dtype=np.uint16), src_t, "EPSG:3035", None,
                    (1, 1), dst_t, "EPSG:3035", mask=np.zeros((2, 2), dtype=np.uint8),
                )

        # 2. All-nodata GeoTIFF.
        with self.subTest(case="all_nodata"):
            with self.assertRaisesRegex(ValueError, "no valid cells"):
                run_counts_snippet(
                    np.full((2, 2), -9999.0, dtype=np.float64), src_t, "EPSG:3035", -9999.0,
                    (1, 1), dst_t, "EPSG:3035",
                )

        # 3. Valid all-zero raster still reports 0 with diff == 0.
        with self.subTest(case="valid_all_zero"):
            res_zero = run_counts_snippet(
                np.zeros((2, 2), dtype=np.float64), src_t, "EPSG:3035", -9999.0,
                (1, 1), dst_t, "EPSG:3035",
            )
            self.assertEqual(res_zero["src_total"], 0.0)
            self.assertEqual(res_zero["dst_total"], 0.0)
            self.assertEqual(res_zero["diff"], 0.0)

    def test_same_crs_aligned_geographic_grid_loses_counts_and_diff_exposes_it(self):
        """Aligned EPSG:4326 100x100->10x10 drops half-pixels (9,984 vs 10,000), exposed by diff."""
        import numpy as np
        from rasterio.transform import Affine, from_origin

        src = np.ones((100, 100), dtype=np.float64)

        # 1. Exact case reported in review: EPSG:4326 (24, 59) 0.01 -> 0.1 gives 9,984 instead of 10,000.
        res_geo = run_counts_snippet(
            src, from_origin(24.0, 59.0, 0.01, 0.01), "EPSG:4326", None,
            (10, 10), from_origin(24.0, 59.0, 0.1, 0.1), "EPSG:4326",
        )
        self.assertEqual(res_geo["src_total"], 10_000.0)
        self.assertEqual(res_geo["dst_total"], 9_984.0)
        self.assertEqual(res_geo["diff"], -16.0)

        # 2. Still drops half-pixels even with exact binary steps (0.125 -> 1.25) in EPSG:4326,
        # while the identical transform in projected EPSG:3035 stays exact.
        res_bin_geo = run_counts_snippet(
            src, from_origin(0.0, 60.0, 0.125, 0.125), "EPSG:4326", None,
            (10, 10), from_origin(0.0, 60.0, 1.25, 1.25), "EPSG:4326",
        )
        self.assertEqual(res_bin_geo["dst_total"], 9_980.0)
        self.assertEqual(res_bin_geo["diff"], -20.0)

        res_bin_proj = run_counts_snippet(
            src, from_origin(0.0, 60.0, 0.125, 0.125), "EPSG:3035", None,
            (10, 10), from_origin(0.0, 60.0, 1.25, 1.25), "EPSG:3035",
        )
        self.assertEqual(res_bin_proj["dst_total"], 10_000.0)
        self.assertEqual(res_bin_proj["diff"], 0.0)

        # 3. Unpadded projected extent with decimal steps at large coordinates spills a small sliver;
        # padding by 1 cell recovers it.
        x0, y0 = 4_616_819.8312003175, 4_728_116.508941611
        dt_proj = from_origin(x0, y0, 0.1, 0.1)
        unpadded_proj = run_counts_snippet(
            src, from_origin(x0, y0, 0.01, 0.01), "EPSG:3035", None, (10, 10), dt_proj, "EPSG:3035",
        )
        self.assertLess(unpadded_proj["diff"], 0.0)
        padded_proj = run_counts_snippet(
            src, from_origin(x0, y0, 0.01, 0.01), "EPSG:3035", None,
            (12, 12), dt_proj @ Affine.translation(-1, -1), "EPSG:3035",
        )
        self.assertAlmostEqual(padded_proj["diff"], 0.0, places=9)

    def test_padded_cross_crs_warp_is_approximate_and_diff_exposes_loss(self):
        """Even a padded cross-CRS warp with an all-NaN border can lose counts."""
        import numpy as np
        from numpy.testing import assert_allclose
        from rasterio.transform import Affine, from_origin
        from rasterio.warp import calculate_default_transform, transform_bounds

        src = np.full((10, 10), 10.0, dtype=np.float64)
        # Case 1: EPSG:4326 -> EPSG:3857 padded by 2 cells; border is all NaN yet counts drop.
        src_t = from_origin(-20.0, 80.0, 6.0, 5.0)
        dt, width, height = calculate_default_transform(
            "EPSG:4326", "EPSG:3857", 10, 10, -20.0, 30.0, 40.0, 80.0,
        )
        res_merc = run_counts_snippet(
            src, src_t, "EPSG:4326", None,
            (height + 4, width + 4), dt @ Affine.translation(-2, -2), "EPSG:3857",
        )
        dst = res_merc["dst_counts"]
        self.assertTrue(np.all(np.isnan(dst[0, :])) and np.all(np.isnan(dst[-1, :])))
        self.assertTrue(np.all(np.isnan(dst[:, 0])) and np.all(np.isnan(dst[:, -1])))
        self.assertLess(res_merc["dst_total"], 1000.0 - 1.0)
        assert_allclose(res_merc["diff"], res_merc["dst_total"] - 1000.0, atol=1e-12)
        self.assertLess(res_merc["diff"], -1.0)

        # Case 2: EPSG:4326 -> equal-area EPSG:6933 padded by 2 cells around transform_bounds.
        src_t2 = from_origin(0.0, 80.0, 6.0, 6.0)
        minx, miny, maxx, maxy = transform_bounds("EPSG:4326", "EPSG:6933", 0.0, 20.0, 60.0, 80.0, densify_pts=64)
        res_m = 200_000.0
        pad = 2
        dw = int(np.ceil((maxx - minx) / res_m)) + 2 * pad
        dh = int(np.ceil((maxy - miny) / res_m)) + 2 * pad
        res_ea = run_counts_snippet(
            src, src_t2, "EPSG:4326", None,
            (dh, dw), from_origin(minx - pad * res_m, maxy + pad * res_m, res_m, res_m), "EPSG:6933",
        )
        dst_ea = res_ea["dst_counts"]
        self.assertTrue(np.all(np.isnan(dst_ea[0, :])) and np.all(np.isnan(dst_ea[-1, :])))
        self.assertTrue(np.all(np.isnan(dst_ea[:, 0])) and np.all(np.isnan(dst_ea[:, -1])))
        self.assertLess(res_ea["diff"], -0.1)
        assert_allclose(res_ea["diff"], res_ea["dst_total"] - 1000.0, atol=1e-12)

        # Unpadded calculate_default_transform also loses edge counts.
        src_small = np.arange(1.0, 101.0, dtype=np.float64).reshape(10, 10)
        dt_s, ws, hs = calculate_default_transform("EPSG:4326", "EPSG:3035", 10, 10, 26.0, 58.0, 27.0, 59.0)
        unpadded = run_counts_snippet(
            src_small, from_origin(26.0, 59.0, 0.1, 0.1), "EPSG:4326", None, (hs, ws), dt_s, "EPSG:3035",
        )
        self.assertLess(unpadded["diff"], -1.0)

    def test_float32_source_summed_in_float64_exposes_real_loss(self):
        """A float32 total hides a 2-unit loss at 2**25; float64 summation exposes it."""
        import numpy as np
        from rasterio.transform import from_origin

        src_f32 = np.zeros((4, 4), dtype=np.float32)
        src_f32[0, 0] = np.float32(2**25)  # 33,554,432.0 (float32 ULP = 4.0)
        src_f32[3, 3] = np.float32(2.0)    # true sum = 33,554,434.0
        src_t = from_origin(0.0, 40.0, 10.0, 10.0)
        # Clip bottom row so the 2.0 count is genuinely lost.
        result = run_counts_snippet(
            src_f32, src_t, "EPSG:3035", None, (3, 4), src_t, "EPSG:3035",
        )
        self.assertEqual(result["src_total"], 33_554_434.0)
        self.assertEqual(result["dst_total"], 33_554_432.0)
        self.assertEqual(result["diff"], -2.0)

        # Mutation control: keeping float32 hides the loss (diff == 0.0).
        block = python_block(COUNTS_SECTION)
        self.assertEqual(block.count('.astype("float64")'), 1, "float64 cast target drifted")
        self.assertEqual(block.count('np.nansum(src_counts, dtype="float64")'), 1, "float64 sum target drifted")
        mutated = (
            block.replace('.astype("float64")', '.astype("float32")')
            .replace('np.nansum(src_counts, dtype="float64")', "np.nansum(src_counts)")
        )
        hidden = run_counts_snippet(
            src_f32, src_t, "EPSG:3035", None, (3, 4), src_t, "EPSG:3035", code=mutated,
        )
        self.assertEqual(hidden["diff"], 0.0)

    def test_averaged_overviews_drop_counts_without_ovr_none(self):
        """Reading a 4x averaged overview drops 4,096 counts to 256; OVERVIEW_LEVEL=NONE keeps 4,096."""
        import numpy as np
        import rasterio
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
        from rasterio.warp import Resampling, reproject

        arr = np.ones((64, 64), dtype=np.float64)
        src_t = from_origin(0.0, 640.0, 10.0, 10.0)
        dst_t = from_origin(0.0, 640.0, 40.0, 40.0)
        with MemoryFile() as mf:
            with mf.open(
                driver="GTiff", height=64, width=64, count=1, dtype="float64",
                crs="EPSG:3035", transform=src_t,
            ) as ds:
                ds.write(arr, 1)
                ds.build_overviews([2, 4, 8], Resampling.average)
            with mf.open(overview_level=1) as ds_ovr:
                dst_ovr = np.full((16, 16), np.nan, dtype=np.float64)
                reproject(
                    rasterio.band(ds_ovr, 1), dst_ovr, dst_transform=dst_t, dst_crs="EPSG:3035",
                    dst_nodata=np.nan, resampling=Resampling.sum,
                )
                self.assertEqual(float(np.nansum(dst_ovr)), 256.0)
            with mf.open(OVERVIEW_LEVEL="NONE") as ds_full:
                dst_full = np.full((16, 16), np.nan, dtype=np.float64)
                reproject(
                    rasterio.band(ds_full, 1), dst_full, dst_transform=dst_t, dst_crs="EPSG:3035",
                    dst_nodata=np.nan, resampling=Resampling.sum,
                )
                self.assertEqual(float(np.nansum(dst_full)), 4096.0)

    def test_averaged_overviews_invent_class_codes_without_ovr_none(self):
        """With averaged overviews, near/mode can emit class 20 from {10, 30}; OVERVIEW_LEVEL=NONE avoids it."""
        import numpy as np
        import rasterio
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
        from rasterio.warp import Resampling, reproject

        cls = np.full((64, 64), 10, dtype=np.uint8)
        cls[:, 30:] = 30  # seam splits a 4x4 overview block into equal 10 and 30 -> average 20
        src_t = from_origin(0.0, 640.0, 10.0, 10.0)
        dst_t = from_origin(0.0, 640.0, 40.0, 40.0)
        with MemoryFile() as mf:
            with mf.open(
                driver="GTiff", height=64, width=64, count=1, dtype="uint8",
                crs="EPSG:3035", transform=src_t,
            ) as ds:
                ds.write(cls, 1)
                ds.build_overviews([2, 4, 8], Resampling.average)
            for method in (Resampling.nearest, Resampling.mode):
                with self.subTest(method=method.name):
                    with mf.open(overview_level=1) as ds_ovr:
                        dst_ovr = np.zeros((16, 16), dtype=np.uint8)
                        reproject(
                            rasterio.band(ds_ovr, 1), dst_ovr, dst_transform=dst_t,
                            dst_crs="EPSG:3035", resampling=method,
                        )
                        with self.assertRaisesRegex(AssertionError, "invented class codes"):
                            assert_valid_classes(dst_ovr, allowed_classes={10, 30}, nodata=0)
                    with mf.open(OVERVIEW_LEVEL="NONE") as ds_full:
                        dst_full = np.zeros((16, 16), dtype=np.uint8)
                        reproject(
                            rasterio.band(ds_full, 1), dst_full, dst_transform=dst_t,
                            dst_crs="EPSG:3035", resampling=method,
                        )
                        assert_valid_classes(dst_full, allowed_classes={10, 30}, nodata=0)

    def test_documented_resampling_sum_limits(self):
        import numpy as np
        from rasterio.errors import ResamplingAlgorithmError
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
        from rasterio.vrt import WarpedVRT
        from rasterio.warp import Resampling

        # 1. Warp-only: DatasetReader.read and build_overviews reject Resampling.sum; WarpedVRT supports it.
        arr = np.arange(1.0, 17.0, dtype=np.float64).reshape(4, 4)
        with MemoryFile() as mf:
            with mf.open(
                driver="GTiff", height=4, width=4, count=1, dtype="float64",
                crs="EPSG:3035", transform=from_origin(0.0, 40.0, 10.0, 10.0),
            ) as ds:
                ds.write(arr, 1)
                with self.assertRaises(ValueError):
                    ds.build_overviews([2], Resampling.sum)
            with mf.open() as ds:
                with self.assertRaises(ResamplingAlgorithmError):
                    ds.read(1, out_shape=(2, 2), resampling=Resampling.sum)
                with WarpedVRT(
                    ds, crs="EPSG:3035", transform=from_origin(0.0, 40.0, 20.0, 20.0),
                    width=2, height=2, resampling=Resampling.sum,
                ) as vrt:
                    self.assertEqual(float(vrt.read(1).sum()), float(arr.sum()))

        # 2. Integer destination rounds partial overlaps and drifts totals.
        block = python_block(COUNTS_SECTION)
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
        clip_t = from_origin(5.0, 35.0, 15.0, 15.0)
        res_clip = run_counts_snippet(arr, src_t, "EPSG:3035", None, (2, 2), clip_t, "EPSG:3035")
        expected_clip = expected_overlap_counts(arr, src_t, None, (2, 2), clip_t)
        assert_counts_match_oracle(res_clip, expected_clip, float(arr.sum()))
        self.assertLess(res_clip["diff"], 0.0)

        # 4. Omitting src_nodata propagates NaN; reading sentinel nodata without masked=True sums sentinels.
        src_nan, src_t, expected_total = self._sample_counts(np.nan)
        no_src_nd = block.replace("src_nodata=np.nan", "src_nodata=None")
        res_nan_omitted = run_counts_snippet(
            src_nan, src_t, "EPSG:3035", np.nan, (2, 2), from_origin(0.0, 40.0, 20.0, 20.0),
            "EPSG:3035", code=no_src_nd,
        )
        self.assertLess(res_nan_omitted["dst_total"], expected_total)

        src_sent, src_t, expected_total = self._sample_counts(-9999.0)
        unmasked_code = block.replace("read(1, masked=True)", "read(1)")
        res_sent_omitted = run_counts_snippet(
            src_sent, src_t, "EPSG:3035", -9999.0, (2, 2), from_origin(0.0, 40.0, 20.0, 20.0),
            "EPSG:3035", code=unmasked_code,
        )
        self.assertLess(res_sent_omitted["dst_total"], 0.0)
        self.assertNotAlmostEqual(res_sent_omitted["dst_total"], expected_total)

    def test_geographic_class_areas_and_shares_match_analytical_oracle(self):
        classes, transform, lat_edges, dlon = synthetic_geographic_classes()
        ns = load_class_area_snippet()
        computed = ns["class_area_m2"](classes, transform, "EPSG:4326", nodata=0)

        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected_quad = {
            c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)
        }
        assert_class_areas_match_oracle(computed, expected_quad, rtol=1e-12, share_atol=1e-12)

        geod_rows = geod_wgs84_row_areas(lat_edges, dlon)
        expected_geod = {
            c: float((classes == c).sum(axis=1) @ geod_rows) for c in (10, 20, 30)
        }
        assert_class_areas_match_oracle(computed, expected_geod, rtol=1e-7, share_atol=1e-7)

    def test_class_area_accepts_nan_nodata_and_counts_valid_class_zero(self):
        import numpy as np
        from rasterio.transform import from_origin

        ns = load_class_area_snippet()
        transform = from_origin(10.0, 62.0, 1.0, 1.0)
        lat_edges = np.array([62.0, 61.0, 60.0])
        quad_rows = analytical_wgs84_row_areas(lat_edges, 1.0)

        # Float raster with valid class 0 and NaN nodata.
        f_classes = np.array([[0.0, 1.0], [np.nan, 0.0]], dtype=np.float32)
        computed_nan = ns["class_area_m2"](f_classes, transform, "EPSG:4326", nodata=np.nan)
        expected_nan = {0: float(quad_rows[0] + quad_rows[1]), 1: float(quad_rows[0])}
        assert_class_areas_match_oracle(computed_nan, expected_nan, rtol=1e-12, share_atol=1e-12)

        # Integer raster with valid class 0 and sentinel nodata=255.
        i_classes = np.array([[0, 1], [255, 0]], dtype=np.uint8)
        computed_255 = ns["class_area_m2"](i_classes, transform, "EPSG:4326", nodata=255)
        assert_class_areas_match_oracle(computed_255, expected_nan, rtol=1e-12, share_atol=1e-12)

        # Integer raster with valid class 0 and nodata=None (all 4 cells valid).
        i_all = np.array([[0, 1], [2, 0]], dtype=np.uint8)
        computed_none = ns["class_area_m2"](i_all, transform, "EPSG:4326", nodata=None)
        expected_none = {0: float(quad_rows[0] + quad_rows[1]), 1: float(quad_rows[0]), 2: float(quad_rows[1])}
        assert_class_areas_match_oracle(computed_none, expected_none, rtol=1e-12, share_atol=1e-12)

    def test_large_64_bit_class_codes_stay_distinct_in_the_masked_integer_array(self):
        """#198: the shipped snippet keeps int64 codes above 2^53 apart; float64 and GDAL's warper merge them."""
        import numpy as np
        from rasterio.transform import from_origin
        from rasterio.warp import Resampling, reproject

        codes = np.ma.masked_array(
            np.array([[2**53 + 1, 2**53 + 2, 7], [2**53 + 3, 2**53 + 4, 7]], dtype="int64"),
            mask=[[False, False, True], [False, False, False]],
        )
        transform = from_origin(4_000_000.0, 3_000_000.0, 10.0, 10.0)
        expected = {2**53 + 1: 100.0, 2**53 + 2: 100.0, 2**53 + 3: 100.0, 2**53 + 4: 100.0, 7: 100.0}

        # Guidance regression: the shipped snippet, given the masked integer array.
        ns = load_class_area_snippet()
        self.assertEqual(ns["class_area_m2"](codes, transform, "EPSG:3035", equal_area=True), expected)

        # rasterio reports an int64 file's NoData as a float. A file whose NoData is 2^53 + 5 (on no
        # valid cell) reports 2^53 + 4, a valid code here; compared in float64 it drops valid
        # codes, so the snippet refuses it.
        float_nodata = float(2**53 + 5)
        self.assertEqual(float_nodata, 2**53 + 4)
        with self.assertRaisesRegex(ValueError, "pass nodata=None and use the mask"):
            ns["class_area_m2"](codes, transform, "EPSG:3035", float_nodata, equal_area=True)
        self.assertEqual(ns["class_area_m2"](codes, transform, "EPSG:3035", 7.0, equal_area=True),
                         {c: a for c, a in expected.items() if c != 7})
        # An exact integer NoData, Python or NumPy, is compared exactly: only that code goes.
        without = {c: a for c, a in expected.items() if c != 2**53 + 4}
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # no overflow warning for -2**63
            for exact in (2**53 + 4, np.int64(2**53 + 4)):
                with self.subTest(nodata=repr(exact)):
                    self.assertEqual(ns["class_area_m2"](codes, transform, "EPSG:3035", exact, equal_area=True), without)
            for absent in (2**53 + 5, np.int64(2**53 + 5), -(2**63), np.int64(-(2**63))):
                with self.subTest(nodata=repr(absent)):
                    self.assertEqual(ns["class_area_m2"](codes, transform, "EPSG:3035", absent, equal_area=True), expected)
            # NumPy compares integer types exactly, also uint64 codes above 2^63 against an int64 NoData.
            unsigned = np.ma.masked_array(np.array([[2**63 + 1, 2**63 - 1]], dtype="uint64"))
            for nodata in (2**63 - 1, np.int64(2**63 - 1)):
                with self.subTest(nodata=repr(nodata), dtype="uint64"):
                    self.assertEqual(ns["class_area_m2"](unsigned, transform, "EPSG:3035", nodata, equal_area=True),
                                     {2**63 + 1: 100.0})
            # A float class array keeps the float comparison: a NumPy integer NoData next to a
            # code above 2^24 does not remove that code.
            float_codes = np.ma.masked_array(np.array([[16777216.0, 3.0]], dtype="float32"))
            self.assertEqual(ns["class_area_m2"](float_codes, transform, "EPSG:3035", np.int64(16777217),
                                                 equal_area=True), {16777216: 100.0, 3: 100.0})
        block = python_block(CLASS_AREA_SECTION)
        branch = ('    if data.dtype.kind in "iu" and isinstance(nodata, (int, np.integer)):\n'
                  "        valid &= data != nodata  # integers compare exactly, also 64-bit codes\n"
                  "    elif nodata is not None and not np.isnan(nodata):\n")
        self.assertEqual(block.count(branch), 1)
        no_branch = {"__name__": "class_area_float_only"}
        exec(block.replace(branch, "    if nodata is not None and not np.isnan(nodata):\n"), no_branch)
        with self.assertRaisesRegex(ValueError, "pass nodata=None"):  # the mutation refuses an exact integer
            no_branch["class_area_m2"](codes, transform, "EPSG:3035", 2**53 + 5, equal_area=True)
        any_dtype = {"__name__": "class_area_integer_branch_for_floats"}
        exec(block.replace(branch, branch.replace('data.dtype.kind in "iu" and isinstance', "isinstance")
                           .replace("data != nodata  #", "data != int(nodata)  #")), any_dtype)
        self.assertEqual(any_dtype["class_area_m2"](float_codes, transform, "EPSG:3035", np.int64(16777217),
                                                    equal_area=True), {3: 100.0})  # the mutation drops the code
        guard = ('        if data.dtype.kind in "iu" and abs(nodata) >= 2**53:\n'
                 '            raise ValueError("float nodata cannot hold 64-bit codes exactly: pass nodata=None and use the mask")\n')
        self.assertEqual(block.count(guard), 1)
        unguarded = {"__name__": "class_area_unguarded"}
        exec(block.replace(guard, ""), unguarded)
        dropped = unguarded["class_area_m2"](codes, transform, "EPSG:3035", float_nodata, equal_area=True)
        self.assertNotIn(2**53 + 4, dropped, "the float64 comparison kept the valid code it rounds onto")
        self.assertNotIn(2**53 + 3, dropped, "the float64 comparison kept a valid code that rounds onto it")

        # Mutation: the snippet converts the array to float64 for NaN, and the codes merge.
        old = "data = np.ma.getdata(classes)"
        self.assertEqual(block.count(old), 1)
        mutated = {"__name__": "class_area_float64"}
        exec(block.replace(old, 'data = np.ma.filled(classes.astype("float64"), np.nan)'), mutated)
        merged = mutated["class_area_m2"](codes, transform, "EPSG:3035", equal_area=True)
        self.assertNotEqual(merged, expected)
        self.assertLess(len(merged), len(expected))

        # Library demonstrations: float64 merges codes above 2^53, and GDAL's warper,
        # nearest or mode, rounds codes of magnitude 2^52 or more but not smaller ones.
        self.assertEqual(len(np.unique(codes.data[:, :2].astype("float64"))), 3)
        self.assertEqual(len(np.unique((-codes.data[:, :2]).astype("float64"))), 3)
        grid = from_origin(4_000_000.0, 3_000_000.0, 10.0, 10.0)
        for base, should_change in ((2**52, True), (-(2**52) - 4, True), (2**51, False)):
            src = np.array([[base + 0, base + 1], [base + 2, base + 3]], dtype="int64")
            for resampling in (Resampling.nearest, Resampling.mode):
                dst = np.zeros_like(src)
                reproject(src, dst, src_transform=grid, src_crs="EPSG:3035", dst_transform=grid,
                          dst_crs="EPSG:3035", resampling=resampling)
                with self.subTest(base=base, resampling=resampling.name):
                    self.assertEqual(bool((dst != src).any()), should_change, dst.tolist())

    def test_class_area_rejects_unconfirmed_projected_crs_and_rotated_geographic_grid(self):
        import numpy as np
        from rasterio.transform import Affine, from_origin

        ns = load_class_area_snippet()
        classes = np.array([[10, 20], [20, 30]], dtype=np.uint8)
        proj_t = from_origin(5_000_000.0, 4_000_000.0, 250.0, 250.0)

        # Non-geographic CRSs must not be accepted silently.
        for crs in ("EPSG:3857", "EPSG:3301", "EPSG:3035"):
            with self.subTest(crs=crs):
                with self.assertRaises(ValueError):
                    ns["class_area_m2"](classes, proj_t, crs)

        # Rotated geographic grid must raise ValueError.
        rot_t = from_origin(10.0, 60.0, 1.0, 1.0) @ Affine.rotation(15.0)
        with self.subTest(case="rotated_geographic"):
            with self.assertRaises(ValueError):
                ns["class_area_m2"](classes, rot_t, "EPSG:4326")

        # Explicit equal_area=True succeeds on an equal-area CRS.
        ea_areas = ns["class_area_m2"](classes, proj_t, "EPSG:3035", equal_area=True)
        self.assertEqual(ea_areas, {10: 62_500.0, 20: 125_000.0, 30: 62_500.0})

        # Out-of-range geographic latitudes (e.g. projected metres mistagged as EPSG:4326) must raise.
        with self.subTest(case="out_of_range_geographic_lat"):
            with self.assertRaises(ValueError):
                ns["class_area_m2"](classes, proj_t, "EPSG:4326")

        # Equal-area projected CRS in kilometres converts cell area to m^2 via linear_units_factor.
        with self.subTest(case="non_metre_equal_area_units"):
            km_crs = "+proj=aea +lat_1=29.5 +lat_2=45.5 +units=km"
            km_areas = ns["class_area_m2"](
                classes, from_origin(0.0, 2.0, 1.0, 1.0), km_crs, equal_area=True,
            )
            self.assertEqual(km_areas, {10: 1_000_000.0, 20: 2_000_000.0, 30: 1_000_000.0})

    def test_class_area_rejects_non_integer_class_values(self):
        """Fractional class values must raise ValueError rather than truncating and merging."""
        import numpy as np
        from rasterio.transform import from_origin

        ns = load_class_area_snippet()
        t = from_origin(0.0, 20.0, 10.0, 10.0)

        for label, arr in (
            ("would_merge_into_same_int", np.array([[1.2, 1.8], [2.0, 2.0]], dtype=np.float64)),
            ("fractional_with_nan", np.array([[1.5, 2.0], [2.0, np.nan]], dtype=np.float32)),
        ):
            with self.subTest(case=label):
                with self.assertRaisesRegex(ValueError, "whole numbers"):
                    ns["class_area_m2"](arr, t, "EPSG:3035", nodata=np.nan, equal_area=True)

        # Whole-number floats remain valid.
        whole = np.array([[0.0, 1.0], [2.0, np.nan]], dtype=np.float32)
        self.assertEqual(
            ns["class_area_m2"](whole, t, "EPSG:3035", nodata=np.nan, equal_area=True),
            {0: 100.0, 1: 100.0, 2: 100.0},
        )

    def test_equal_area_class_areas_and_nearest_or_mode_regridding(self):
        import numpy as np
        from rasterio.transform import from_origin
        from rasterio.warp import Resampling, calculate_default_transform, reproject

        ns = load_class_area_snippet()
        # Direct native equal-area CRS pixel area check (250m x 250m cells in EPSG:3035).
        ea_classes = np.array([[10, 10, 0], [20, 30, 30]], dtype=np.uint8)
        ea_t = from_origin(5_000_000.0, 4_000_000.0, 250.0, 250.0)
        ea_areas = ns["class_area_m2"](ea_classes, ea_t, "EPSG:3035", nodata=0, equal_area=True)
        self.assertEqual(ea_areas, {10: 2 * 62_500.0, 20: 1 * 62_500.0, 30: 2 * 62_500.0})

        # Resampling geographic classes to EPSG:3035 with nearest or mode keeps codes valid
        # while changing class areas relative to the native geographic grid.
        classes, src_t, lat_edges, dlon = synthetic_geographic_classes()
        dt, w, h = calculate_default_transform(
            "EPSG:4326", "EPSG:3035", classes.shape[1], classes.shape[0],
            10.0, 40.0, 16.0, 70.0, resolution=10_000.0,
        )
        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected = {c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)}
        for method in (Resampling.nearest, Resampling.mode):
            with self.subTest(method=method.name):
                warped = np.full((h, w), 0, dtype=classes.dtype)
                reproject(
                    classes, warped, src_transform=src_t, src_crs="EPSG:4326", src_nodata=0,
                    dst_transform=dt, dst_crs="EPSG:3035", dst_nodata=0, resampling=method,
                )
                assert_valid_classes(warped, allowed_classes={10, 20, 30}, nodata=0)
                warped_areas = ns["class_area_m2"](warped, dt, "EPSG:3035", nodata=0, equal_area=True)
                self.assertNotEqual(warped_areas, expected)
                if method is Resampling.nearest:
                    assert_class_areas_match_oracle(warped_areas, expected, rtol=1e-2, share_atol=5e-3)
                else:
                    # Mode expands valid classes into boundary nodata, shifting absolute classified area.
                    rel_total_shift = abs(sum(warped_areas.values()) - sum(expected.values())) / sum(expected.values())
                    self.assertGreater(rel_total_shift, 0.01)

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
        from rasterio.warp import Resampling, calculate_default_transform, reproject

        # Case 1: shifted same-CRS grid with non-adjacent classes {10, 30}.
        src = np.array([[10, 10, 30, 30]] * 4, dtype=np.uint8)
        shifted = np.full((5, 5), 0, dtype=src.dtype)
        reproject(
            src, shifted, src_transform=from_origin(0.0, 40.0, 10.0, 10.0), src_crs="EPSG:3035", src_nodata=0,
            dst_transform=from_origin(-5.0, 45.0, 10.0, 10.0), dst_crs="EPSG:3035", dst_nodata=0,
            resampling=Resampling.bilinear,
        )
        with self.assertRaisesRegex(AssertionError, "invented class codes"):
            assert_valid_classes(shifted, allowed_classes={10, 30}, nodata=0)

        # Case 2: cross-CRS EPSG:4326 -> EPSG:3035 on geographic classes {10, 20, 30}.
        classes, src_t, _, _ = synthetic_geographic_classes()
        dt, w, h = calculate_default_transform(
            "EPSG:4326", "EPSG:3035", classes.shape[1], classes.shape[0],
            10.0, 40.0, 16.0, 70.0, resolution=25_000.0,
        )
        warped = np.full((h, w), 0, dtype=classes.dtype)
        reproject(
            classes, warped, src_transform=src_t, src_crs="EPSG:4326", src_nodata=0,
            dst_transform=dt, dst_crs="EPSG:3035", dst_nodata=0, resampling=Resampling.bilinear,
        )
        with self.assertRaisesRegex(AssertionError, "invented class codes"):
            assert_valid_classes(warped, allowed_classes={10, 20, 30}, nodata=0)

    def test_mutation_plain_pixel_counts_on_geographic_grid_fails_area_oracle(self):
        classes, transform, lat_edges, dlon = synthetic_geographic_classes()
        quad_rows = analytical_wgs84_row_areas(lat_edges, dlon)
        expected = {c: float((classes == c).sum(axis=1) @ quad_rows) for c in (10, 20, 30)}

        # Mutation 1: replace geographic row area with uniform 1.0 weight (plain pixel counts) in shipped snippet.
        block = python_block(CLASS_AREA_SECTION)
        target = "row_area = 0.5 * a**2 * (1 - e2) * np.deg2rad(abs(transform.a)) * np.abs(np.diff(q))"
        self.assertEqual(block.count(target), 1, "mutation target drifted")
        mutated = block.replace(target, "row_area = np.ones(classes.shape[0])")
        uniform_areas = load_class_area_snippet(mutated)["class_area_m2"](
            classes, transform, "EPSG:4326", nodata=0,
        )
        with self.assertRaises(AssertionError):
            assert_class_areas_match_oracle(uniform_areas, expected, rtol=1e-2, share_atol=1e-2)

        # Mutation 2: plain pixel counts directly as area proxy.
        plain_counts = {c: float((classes == c).sum()) for c in (10, 20, 30)}
        with self.assertRaises(AssertionError):
            assert_class_areas_match_oracle(plain_counts, expected, rtol=1e-2, share_atol=1e-2)


class TotalsSnippetStructureTests(unittest.TestCase):
    """Run without raster dependencies: verify snippet extraction and section-scoped rules."""

    def test_missing_section_and_ambiguous_blocks_fail(self):
        with self.assertRaisesRegex(AssertionError, "No level-4 section"):
            python_block("Absent", "#### Present\n```python\nx = 1\n```\n")
        two = "#### Twice\n```python\na = 1\n```\n```python\nb = 2\n```\n#### Next\n"
        with self.assertRaisesRegex(AssertionError, "found 2"):
            python_block("Twice", two)

    def test_section_stops_at_next_heading_but_not_at_code_comments(self):
        text = ("#### One\n```python\n# not a heading\na = 1\n```\n"
                "### Two\n```python\nb = 2\n```\n")
        self.assertEqual(python_block("One", text), "# not a heading\na = 1")

    def _assert_table_row_contract(self, text):
        table_section = section_prose(RESAMPLING_SECTION, 3, text, stop_at_deeper=True)
        cat_rows = [line for line in table_section.splitlines() if line.startswith("| Categorical")]
        self.assertEqual(len(cat_rows), 1, "expected exactly one Categorical row in resampling table")
        self.assertIn("`near`", cat_rows[0])
        self.assertIn("`mode`", cat_rows[0])
        self.assertIn("-ovr NONE", cat_rows[0])
        self.assertIn("-dstnodata <unused code>", cat_rows[0])
        self.assertNotIn("bilinear", cat_rows[0].lower())
        self.assertIn("Never use `bilinear` on categorical data", table_section)

        counts_rows = [line for line in table_section.splitlines() if line.startswith("| Counts per cell")]
        self.assertEqual(len(counts_rows), 1, "expected exactly one Counts per cell row in resampling table")
        self.assertIn("Resampling.sum", counts_rows[0])
        self.assertIn("gdalwarp -ovr NONE -ot Float64 -dstnodata nan -r sum", counts_rows[0])

    def _assert_counts_section_contract(self, text):
        prose = section_prose(COUNTS_SECTION, 4, text)
        code = python_block(COUNTS_SECTION, text)

        # Mask-first + scale/offset guidance and density conversion order (for totals on source grid; rate only for rate outputs).
        self.assertRegex(prose, r"read\(1,\s*masked=True\).*NaN.*scales.*offsets")
        self.assertRegex(
            prose,
            r"for totals, mask invalid cells to `NaN` and multiply by source cell area in the density's own unit on the source grid before regridding.*only for rate outputs",
        )
        # Overview flag warning inside Regridding counts prose.
        self.assertIn("gdalwarp -ovr NONE -ot Float64 -dstnodata nan -r sum", prose)
        self.assertIn("-ovr NONE", prose)
        # Compare and report the totals, then stop and explain a material difference.
        self.assertIn("Compare the `float64` valid total before and after, report the difference", prose)
        self.assertIn("do not use the result until any material difference is explained", prose)
        # Qualified conservation claim: cross-CRS and geographic same-CRS caveats.
        self.assertNotIn("exact on axis-aligned grids in the same CRS", prose)
        self.assertIn("not guaranteed exact", prose)
        self.assertIn("across CRSs", prose)
        self.assertIn("geographic CRS", prose)
        self.assertIn("degrees, not ground area", prose)
        self.assertIn("A masked read hides only what the file itself marks invalid: a sentinel the file does not declare, or"
                      " one its own mask marks as valid, is summed as data while `diff` stays 0, so check the file's"
                      " NoData against the source's documentation", prose)
        self.assertIn("rasterio can ignore an alpha band", prose)
        self.assertIn("set cells invalid in any mask to `NaN`, and continue with the snippet", prose)
        self.assertIn("`gdalwarp` ignores an internal mask when a nodata value is also set", prose)
        self.assertIn("without `-dstnodata`, areas masked only by an internal mask become real zeros", prose)
        # gdalwarp ignores scale/offset, and unscaling to a file can collide with nodata.
        self.assertIn("sums raw values, so use the snippet below for a band with a scale or offset", prose)
        self.assertNotIn("-unscale", prose)

        # Code block invariants.
        self.assertIn("read(1, masked=True)", code)
        self.assertIn("np.ma.filled", code)
        self.assertIn("src.scales[0]", code)
        self.assertIn("src.offsets[0]", code)
        self.assertIn("no valid cells", code)
        self.assertIn("Resampling.sum", code)
        self.assertIn('dtype="float64"', code)
        for total in ('src_total = float(np.nansum(src_counts, dtype="float64"))',
                      'dst_total = float(np.nansum(dst_counts, dtype="float64"))',
                      "diff = dst_total - src_total"):
            self.assertIn(total, code)

    def _assert_class_area_section_contract(self, text):
        counts_at, _ = located_block(COUNTS_SECTION, text)
        area_at, area_code = located_block(CLASS_AREA_SECTION, text)
        self.assertLess(counts_at, area_at)

        prose = section_prose(CLASS_AREA_SECTION, 4, text)
        self.assertIn("native grid", prose)
        self.assertIn("read(1, masked=True)", prose)
        self.assertIn("-ovr NONE", prose)
        self.assertRegex(prose, r"`near` or `mode`.*-ovr NONE.*keeps the codes valid.*changes the class areas")
        self.assertIn("`-dstnodata` with an unused code that fits the output data type (widen it with `-ot` if none is free) so cells hidden by an internal mask do not become class 0", prose)
        self.assertIn("ignoring an internal mask or alpha band counts invalid cells as area", prose)
        self.assertIn("Keep 64-bit class codes in the masked integer array and pass `nodata=None`, so the mask alone"
                      " marks NoData", prose)
        self.assertIn("converting them to `float64` for `NaN` merges codes of magnitude above 2^53", prose)
        self.assertIn("rasterio reports a file's NoData as a float that cannot hold such a code exactly", prose)
        self.assertIn("GDAL's warper (`gdalwarp -r near` or `mode`, rasterio `reproject`) rounds codes of magnitude 2^52"
                      " or more, so remap such codes to small integers before you regrid them", prose)
        self.assertIn("float nodata cannot hold 64-bit codes exactly", area_code)
        self.assertIn('if data.dtype.kind in "iu" and isinstance(nodata, (int, np.integer)):\n        valid &= data != nodata',
                      area_code)
        self.assertIn("The geographic branch assumes the WGS84 ellipsoid: on a sphere its areas are off by up to about 1%",
                      prose)

        self.assertNotIn("regrid_classes", area_code)
        self.assertIn("equal_area=False", area_code)
        self.assertIn("is_geographic", area_code)
        self.assertIn("np.ma.getmaskarray", area_code)
        self.assertIn("np.ma.getdata", area_code)
        self.assertIn("whole numbers", area_code)

    def test_resampling_table_counts_row_includes_overview_and_dtype_flags(self):
        self._assert_table_row_contract(GUIDE.read_text(encoding="utf-8"))

    def test_regridding_counts_section_has_mask_density_order_caveat_and_diff_warning(self):
        self._assert_counts_section_contract(GUIDE.read_text(encoding="utf-8"))

    def test_section_rule_mutations_fail(self):
        """Removing key table/prose rules must fail their own section contract."""
        guide = GUIDE.read_text(encoding="utf-8")

        # 1. Remove -ovr NONE -ot Float64 from the counts table row only (leaving it in Regridding counts prose).
        table_old = "| Counts per cell (population, events, volume) | `sum` (`Resampling.sum` / `gdalwarp -ovr NONE -ot Float64 -dstnodata nan -r sum`) |"
        table_new = "| Counts per cell (population, events, volume) | `sum` (`Resampling.sum` / `gdalwarp -r sum`) |"
        self.assertEqual(guide.count(table_old), 1)
        with self.assertRaises(AssertionError):
            self._assert_table_row_contract(guide.replace(table_old, table_new, 1))

        # 2. Change the shipped categorical table row to bilinear or drop -ovr NONE from it.
        cat_old = "| Categorical (land cover classes, masks) | `near` or `mode` (`gdalwarp -ovr NONE -dstnodata <unused code> -r near` or `mode`) |"
        self.assertEqual(guide.count(cat_old), 1)
        with self.assertRaises(AssertionError):
            self._assert_table_row_contract(
                guide.replace(cat_old, "| Categorical (land cover classes, masks) | `bilinear` |", 1),
            )
        with self.assertRaises(AssertionError):
            self._assert_table_row_contract(
                guide.replace(cat_old, "| Categorical (land cover classes, masks) | `near` or `mode` |", 1),
            )

        # 3. Remove the instruction to compare and report the totals, from the prose or the snippet.
        for rule, replacement in (
            ("Compare the `float64` valid total before and after, report the difference, and ", ""),
            (", report the difference", ""),
            ("diff = dst_total - src_total", ""),
            ('dst_total = float(np.nansum(dst_counts, dtype="float64"))', ""),
        ):
            self.assertEqual(guide.count(rule), 1)
            with self.subTest(rule=rule), self.assertRaises(AssertionError):
                self._assert_counts_section_contract(guide.replace(rule, replacement))

        # Remove the warning about material differences or cross-CRS losses.
        diff_warn = "do not use the result until any material difference is explained"
        self.assertEqual(guide.count(diff_warn), 1)
        with self.assertRaises(AssertionError):
            self._assert_counts_section_contract(guide.replace(diff_warn, "report the result"))
        self.assertEqual(guide.count("across CRSs (even on padded grids), "), 1)
        with self.assertRaises(AssertionError):
            self._assert_counts_section_contract(guide.replace("across CRSs (even on padded grids), ", ""))

        for rule in (
            "; it also sums raw values, so use the snippet below for a band with a scale or offset",
            " (in a geographic CRS that is degrees, not ground area)",
        ):
            self.assertEqual(guide.count(rule), 1)
            with self.assertRaises(AssertionError):
                self._assert_counts_section_contract(guide.replace(rule, ""))

        # 4. Break density conversion order or drop the rate-outputs-only clause.
        with self.assertRaises(AssertionError):
            self._assert_counts_section_contract(guide.replace("before regridding", "after regridding"))
        with self.assertRaises(AssertionError):
            self._assert_counts_section_contract(guide.replace("mask invalid cells to `NaN` and ", ""))
        with self.assertRaises(AssertionError):
            self._assert_counts_section_contract(guide.replace("only for rate outputs", "as an alternative"))

        # 5. Drop the large-class-code rule, or one of its two traps, from the Class area prose.
        for rule in (
            " " + guide[guide.index("Keep 64-bit class codes"):].split("\n", 1)[0],
            " and pass `nodata=None`, so the mask alone marks NoData",
            "converting them to `float64` for `NaN` merges codes of magnitude above 2^53, ",
            "rasterio reports a file's NoData as a float that cannot hold such a code exactly, and ",
            ", so remap such codes to small integers before you regrid them",
        ):
            self.assertEqual(guide.count(rule), 1)
            with self.subTest(rule=rule), self.assertRaises(AssertionError):
                self._assert_class_area_section_contract(guide.replace(rule, ""))

        # Drop either accepted limit warning (#198), or its consequence.
        for rule, check in (
            (" A masked read hides only what the file itself marks invalid: a sentinel the file does not declare, or one its"
             " own mask marks as valid, is summed as data while `diff` stays 0, so check the file's NoData against the"
             " source's documentation.", self._assert_counts_section_contract),
            (", or one its own mask marks as valid", self._assert_counts_section_contract),
            (", so check the file's NoData against the source's documentation", self._assert_counts_section_contract),
            (" The geographic branch assumes the WGS84 ellipsoid: on a sphere its areas are off by up to about 1%.",
             self._assert_class_area_section_contract),
            (": on a sphere its areas are off by up to about 1%", self._assert_class_area_section_contract),
        ):
            self.assertEqual(guide.count(rule), 1)
            with self.subTest(rule=rule), self.assertRaises(AssertionError):
                check(guide.replace(rule, ""))

        # Drop -ovr NONE from the Class area prose.
        with self.assertRaises(AssertionError):
            self._assert_class_area_section_contract(
                guide.replace("pass `-ovr NONE` to `gdalwarp` so it skips averaged overviews, and ", ""),
            )

        # 6. Drop -dstnodata from the table rows or from either section's prose.
        for rule, replacement, check in (
            (" -dstnodata <unused code>", "", self._assert_table_row_contract),
            (" -dstnodata nan", "", self._assert_table_row_contract),
            ("without `-dstnodata`, areas masked only by an internal mask become real zeros; ", "",
             self._assert_counts_section_contract),
            (", and `-dstnodata` with an unused code that fits the output data type (widen it with `-ot` if none is"
             " free) so cells hidden by an internal mask do not become class 0", "",
             self._assert_class_area_section_contract),
            (" that fits the output data type (widen it with `-ot` if none is free)", "",
             self._assert_class_area_section_contract),
            (" or alpha band counts invalid", " counts invalid", self._assert_class_area_section_contract),
            (" For such files, read the array, set cells invalid in any mask to `NaN`, and continue with the snippet.", "",
             self._assert_counts_section_contract),
        ):
            self.assertIn(rule, guide)
            with self.subTest(rule=rule), self.assertRaises(AssertionError):
                check(guide.replace(rule, replacement))

    def test_class_area_section_has_native_grid_mask_and_resampling_tradeoff(self):
        self._assert_class_area_section_contract(GUIDE.read_text(encoding="utf-8"))

    def test_analytics_mobility_section_points_to_counts_rule(self):
        analytics = ANALYTICS.read_text(encoding="utf-8")
        mobility = section_prose(MOBILITY_SECTION, 2, analytics)
        # 0012: the shared routing PR points this link at the method text, not at the processing.md stub.
        self.assertIn("(raster-grids-and-zonal.md#regridding-counts)", mobility)
        self.assertNotIn("processing.md#regridding-counts", mobility)
        self.assertIn("Always load the population raster by the mask and scale/offset rules", mobility)
        self.assertIn("also when you do not regrid", mobility)
        self.assertIn("Sum population on its native grid", mobility)
        self.assertIn("compare the inside and outside totals too", mobility)

    def test_processing_keeps_the_regridding_counts_anchor(self):
        """#324: processing.md#regridding-counts still resolves and links to the one method text."""
        processing = PROCESSING.read_text(encoding="utf-8")
        stub = section_prose(COUNTS_SECTION, 4, processing)
        self.assertIn("(raster-grids-and-zonal.md#regridding-counts)", stub,
                      "processing.md's Regridding counts stub must link the moved section")
        guide = GUIDE.read_text(encoding="utf-8")
        self.assertTrue(f"\n#### {COUNTS_SECTION}\n" in guide, f"{GUIDE.name} has no #### {COUNTS_SECTION}")
        self.assertIn("Resampling.sum", python_block(COUNTS_SECTION, guide))
        for code in ("def class_area_m2", "Resampling.sum"):
            self.assertFalse(code in processing, f"processing.md still holds {code!r}: two sources of the method")


if __name__ == "__main__":
    unittest.main()
