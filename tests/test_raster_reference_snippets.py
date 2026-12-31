"""Execute the shipped sentinel-2-imagery.md raster snippets against synthetic items.

Opt in with OPENMAPSTACK_RASTER_TESTS=1 after installing
examples/raster-access/requirements.txt. Missing dependencies then fail, never
skip. The snippets' odc.stac.load call is replaced by one that builds a
Sentinel-2-like Dataset from synthetic STAC items, so no STAC catalogue,
network service or model account is required.

The items copy how four catalogs encoded Sentinel-2 L2A on live items checked
on 2026-12-16 (#191): where scale and offset are declared, which property holds
the processing baseline, and what the pixels really hold. CDSE's data needs an
account, so its pixel encoding is inferred from its metadata, not read. Each
item is keyed by its catalog's asset keys, and the snippets get them as their
ASSET_KEYS input (#328). registry/reviews/sentinel-2-catalogues.md records
these observations; the shipped text keeps only the rules.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest

from tests import markdown_blocks
from tests.test_specialist_tasks import task


REFERENCES = Path(__file__).resolve().parents[1] / "skills/open-map-stack/references"
GUIDE = REFERENCES / "sentinel-2-imagery.md"
REMOTE_SENSING = REFERENCES / "remote-sensing-and-change.md"
PROCESSING = REFERENCES / "processing.md"
CATALOGUE_NOTE = Path(__file__).resolve().parents[1] / "registry/reviews/sentinel-2-catalogues.md"
NDVI_START, NDVI_PER_YEAR = 0.30, 0.02
CLOUD = (3, 0, 0)  # (scene, y, x): one bright cloud, flagged SCL=9
NODATA = (2, 2, 2)  # (scene, y, x): red is NoData (DN 0) under a clear SCL class
SCENES = 5
MIN_OBSERVATIONS = 3  # clear scenes a pixel needs for a trend (Codex round 3 on #196)


REFLECTANCE = "Sentinel-2 reflectance from item metadata"
MASKING, INDICES = "Cloud masking for Sentinel-2", "Vegetation indices and band math"
REDUCTIONS = "Time-series reductions"
HANDOFF = "Handoff outputs"
BANDS = ("green", "red", "nir", "swir16")
ROLES = BANDS + ("scl",)
SURFACE = {"green": 0.08, "red": 0.10, "swir16": 0.20}  # nir follows the NDVI trend


def python_block(heading, text=None):
    """Return the only python block in the level-3 section with this heading."""
    return located_block(heading, text)[1]


def located_block(heading, text=None, guide=GUIDE):
    """Return (heading line number, the only python block) of a level-3 section.

    The guide defaults to sentinel-2-imagery.md; tests/markdown_blocks.py reads it.
    """
    return markdown_blocks.located_block(heading, text, guide)


# How each catalog encoded the same reflectance, before and after processing
# baseline 04.00 (25 January 2022). "declared" is where the item puts scale and
# offset ("raster:bands" for STAC 1.0, "asset" for STAC 1.1, None for nowhere);
# "pixels" is the (scale, offset) the uint16 digital numbers really hold.
CATALOGS = {
    # S2A_35VME_20210730_0_L2A / S2A_35VME_20230730_0_L2A: the 2023 pixels are exactly
    # 1000 below Collection 1's for the same product, yet raster:bands says -0.1.
    "earth-search sentinel-2-l2a": (
        dict(declared="raster:bands", scale=1e-4, offset=0.0, pixels=(1e-4, 0.0),
             properties={"s2:processing_baseline": "03.01", "earthsearch:boa_offset_applied": False}),
        dict(declared="raster:bands", scale=1e-4, offset=-0.1, pixels=(1e-4, 0.0),
             properties={"s2:processing_baseline": "05.09", "earthsearch:boa_offset_applied": True}),
    ),
    "earth-search sentinel-2-c1-l2a": (
        dict(declared="raster:bands", scale=1e-4, offset=-0.1, pixels=(1e-4, -0.1),
             properties={"s2:processing_baseline": "05.00"}),
        dict(declared="raster:bands", scale=1e-4, offset=-0.1, pixels=(1e-4, -0.1),
             properties={"s2:processing_baseline": "05.09"}),
    ),
    "planetary-computer sentinel-2-l2a": (
        dict(declared=None, pixels=(1e-4, 0.0), properties={"s2:processing_baseline": "03.00"}),
        dict(declared=None, pixels=(1e-4, -0.1), properties={"s2:processing_baseline": "05.10"}),
    ),
    # The same catalog for a scene processed at exactly baseline 04.00 (as
    # Earth Search's S2B_35VME_20220730_0_L2A was).
    "planetary-computer at baseline 04.00": (
        dict(declared=None, pixels=(1e-4, 0.0), properties={"s2:processing_baseline": "03.00"}),
        dict(declared=None, pixels=(1e-4, -0.1), properties={"s2:processing_baseline": "04.00"}),
    ),
    # Metadata only: CDSE's data needs an account, so "pixels" here is inferred from
    # the declared scale and offset, not read.
    "cdse sentinel-2-l2a": (
        dict(declared="asset", scale=1e-4, offset=-0.1, pixels=(1e-4, -0.1),
             properties={"processing:version": "05.00"}),
        dict(declared="asset", scale=1e-4, offset=-0.1, pixels=(1e-4, -0.1),
             properties={"processing:version": "05.10"}),
    ),
    # Hypothetical: a catalog that declares another scale and another offset. A
    # scale or an offset written into the snippet instead of read from the item
    # gets it wrong. Every real catalog above that declares coefficients declares
    # 0.0001 and -0.1 or 0; Planetary Computer declares none.
    "a catalog declaring another scale and offset": (
        dict(declared="raster:bands", scale=2e-5, offset=-0.05, pixels=(2e-5, -0.05),
             properties={"s2:processing_baseline": "05.00"}),
        dict(declared="raster:bands", scale=2e-5, offset=-0.05, pixels=(2e-5, -0.05),
             properties={"s2:processing_baseline": "05.10"}),
    ),
}
# Each catalog's asset key per band role. The red keys are the ones the registry note
# records; the others follow the same pattern. Keys that differ from the roles make a
# snippet that loads by role, or forgets to rename back to roles, fail.
EARTH_SEARCH_KEYS = dict(zip(ROLES, ROLES))
PLANETARY_KEYS = dict(zip(ROLES, ("B03", "B04", "B08", "B11", "SCL")))
CDSE_KEYS = dict(zip(ROLES, ("B03_10m", "B04_10m", "B08_10m", "B11_20m", "SCL_20m")))
ASSET_KEYS = {
    "earth-search sentinel-2-l2a": EARTH_SEARCH_KEYS,
    "earth-search sentinel-2-c1-l2a": EARTH_SEARCH_KEYS,
    "planetary-computer sentinel-2-l2a": PLANETARY_KEYS,
    "planetary-computer at baseline 04.00": PLANETARY_KEYS,
    "cdse sentinel-2-l2a": CDSE_KEYS,
    "a catalog declaring another scale and offset": dict(zip(ROLES, ("b3", "b4", "b8", "b11", "classes"))),
}
# The property Earth Search sets once it has subtracted the offset. The shipped tuple is
# empty, to be filled from a live item; run_snippets fills it with this flag, and
# SnippetExtractionTests checks that the registry note records it.
OFFSET_FLAG = "earthsearch:boa_offset_applied"
OFFSET_TUPLE = "OFFSET_ALREADY_APPLIED = ()  # fill from a live item's properties"
GUARD = "if unread:"
OTHER_TUPLE = "OTHER_OFFSET_PROPERTIES = ()"
BASELINE_04 = (2022, 1, 25)
WITH_OFFSET, WITHOUT_OFFSET = "earth-search sentinel-2-c1-l2a", "earth-search sentinel-2-l2a"
# Masking uint16 digital numbers gives float32, as odc.stac.load's output does in
# practice: compare to float32 precision. The smallest effect a mutation has is a few
# 1e-9 (scaling before shifting, at reflectance 0: about 7e-9 with the real catalogs'
# encoding, 4e-9 with the other one tested), well below it, so the tests that
# catch that mutation compare exactly.
F32 = 1e-6


def encode(reflectance, scale, offset):
    """Digital numbers as a uint16 band stores them; NaN reflectance is NoData (0)."""
    import numpy as np

    reflectance = np.asarray(reflectance, float)
    digital = np.rint((reflectance - offset) / scale)
    valid = ~np.isnan(reflectance)
    if valid.any():
        assert 1 <= digital[valid].min() and digital[valid].max() <= 65535, "outside uint16"
    return np.where(valid, digital, 0).astype("uint16")


def synthetic_item(name, when, encoding, surface, scl, keys=EARTH_SEARCH_KEYS):
    """A STAC-item stand-in: id, datetime, properties, assets[key].extra_fields, plus
    the uint16 digital numbers the fake loader serves, both by the catalog's asset keys."""
    import numpy as np

    if encoding["declared"] == "raster:bands":
        extra = {"raster:bands": [{"nodata": 0, "data_type": "uint16",
                                   "scale": encoding["scale"], "offset": encoding["offset"]}]}
    elif encoding["declared"] == "asset":
        extra = {"nodata": 0, "data_type": "uint16",
                 "raster:scale": encoding["scale"], "raster:offset": encoding["offset"]}
    else:
        extra = {}
    digital = {keys[band]: encode(surface[band], *encoding["pixels"]) for band in BANDS}
    scl = np.asarray(scl)
    digital[keys["scl"]] = scl if scl.dtype.kind == "f" else scl.astype("uint8")  # float: NaN is missing
    assets = {keys[band]: SimpleNamespace(extra_fields=dict(extra)) for band in BANDS}
    assets[keys["scl"]] = SimpleNamespace(extra_fields={})
    return SimpleNamespace(id=name, datetime=when, properties=dict(encoding["properties"]),
                           assets=assets, digital=digital, asset_keys=dict(keys))


def pixels(item, role):
    """The digital numbers of one band role, whatever the catalog calls it."""
    return item.digital[item.asset_keys[role]]


def series(catalog, time_unit="ns"):
    """SCENES yearly scenes from 2020; clear-sky NDVI rises about NDVI_PER_YEAR a year.

    Scenes before 25 January 2022 use the catalog's old encoding, later ones the
    new. Reflectance is on the 0.0001 grid, so every encoding stores it exactly.
    Returns (items, surface reflectance per band as (time, y, x) arrays, NaN where
    the band is NoData).
    """
    import datetime as dt
    import numpy as np

    start = dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)
    ndvi = NDVI_START + NDVI_PER_YEAR * np.arange(SCENES, dtype=float)
    truth = {band: np.full((SCENES, 3, 3), value) for band, value in SURFACE.items()}
    truth["nir"] = np.round(truth["red"] * ((1 + ndvi) / (1 - ndvi))[:, None, None], 4)
    scl = np.full((SCENES, 3, 3), 4, "uint8")  # 4 = vegetation
    for band in BANDS:
        truth[band][CLOUD] = 0.8  # bright, flat cloud: NDVI 0
    scl[CLOUD] = 9  # cloud, high probability
    truth["red"][NODATA] = np.nan  # NoData in one band, SCL still says vegetation
    items = []
    for scene in range(SCENES):
        when = start + dt.timedelta(days=365.25 * scene)
        encoding = CATALOGS[catalog][when >= dt.datetime(*BASELINE_04, tzinfo=dt.timezone.utc)]
        surface = {band: truth[band][scene] for band in BANDS}
        items.append(synthetic_item(f"{catalog}-{scene}", when, encoding, surface, scl[scene],
                                    ASSET_KEYS[catalog]))
    for band in BANDS:
        truth[band][CLOUD] = np.nan  # what the snippets must leave there
    return items, truth


def declared_nodata(item, key):
    """The NoData an item's asset declares, at asset level or in raster:bands; None if neither."""
    extra = item.assets[key].extra_fields
    return extra.get("nodata", (extra.get("raster:bands") or [{}])[0].get("nodata"))


def fake_load(time_unit, calls):
    def load(items, bands, chunks, groupby="time", nodata=None, **grid):
        import datetime as dt
        import itertools
        import numpy as np
        import xarray as xr

        calls.append({"bands": tuple(bands), "grid": grid, "groupby": groupby, "nodata": nodata,
                      "ids": [item.id for item in items]})
        ordered = sorted(items, key=lambda item: (item.datetime, item.id))
        if groupby == "solar_day":  # the date at the area's mean solar time
            longitude = (grid["bbox"][0] + grid["bbox"][2]) / 2
            day = lambda item: (item.datetime + dt.timedelta(hours=longitude / 15)).date()  # noqa: E731
            groups = [list(group) for _, group in itertools.groupby(ordered, day)]
        elif groupby == "time":
            groups = [list(group) for _, group in itertools.groupby(ordered, lambda item: item.datetime)]
        else:
            raise AssertionError(f"groupby={groupby!r} is not emulated")

        def fused(group, band):
            """odc-stac's fuser: the first item's valid pixel, then the next item's. A pixel is
            missing where it equals the load's nodata or, without one, the NoData the asset
            declares. With neither, a tile's 0 counts as valid and the next tile fills nothing,
            as test_raster_stack_review shows for a Planetary Computer item whose file
            declares no NoData; odc-stac loads such an item as float32. (An integer load
            fills on 0 even then; no stand-in here declares a data_type without a nodata.)
            These stand-ins have no file, so only the item declares."""
            missing_value = nodata if nodata is not None else declared_nodata(group[0], band)
            out = np.array(group[0].digital[band])
            for item in group[1:]:
                missing = np.isnan(out) if out.dtype.kind == "f" else out == missing_value
                out = np.where(missing, item.digital[band], out)
            return out

        # odc-stac labels a group with its first item's time (see test_raster_stack_review).
        times = np.array([np.datetime64(group[0].datetime.replace(tzinfo=None), time_unit)
                          for group in groups])
        dims = ("time", "y", "x")
        # odc-stac sets each band's declared NoData as an attribute (see test_raster_stack_review).
        data = {band: (dims, np.stack([fused(group, band) for group in groups]), {"nodata": 0})
                for band in bands}
        return xr.Dataset(data, coords={"time": times,
                                        "y": [6470020.0, 6470010.0, 6470000.0],
                                        "x": [650000.0, 650010.0, 650020.0]}).chunk({"time": 1})
    return load


WRITE = 'ndvi_max.rio.to_raster("ndvi_max.tif", driver="COG")'
BAND_NODATA = ('clear[band] = clear[band].rio.write_nodata(float("nan"), encoded=False)'
               '.assign_attrs(nodata=float("nan"))')
NAN_NODATA = object()  # the file must declare NaN as NoData
ODC_NODATA = '.assign_attrs(nodata=float("nan"))'
INDEX_NODATA = 'ndvi_max = ndvi_max.rio.write_nodata(float("nan"), encoded=False)'
SECTIONS = (REFLECTANCE, MASKING, INDICES, REDUCTIONS)
SHARE_FILTER = "clean = clean.isel(time=(clear_share >= MIN_CLEAR_SHARE).values)"
ALL_BELOW = "if not (clear_share >= MIN_CLEAR_SHARE).any():"
# The per-pixel minimum tests cloud four of nine pixels in later scenes, which leaves
# those scenes below the minimum clear-pixel share: they keep every scene.
KEEP_EVERY_SCENE = {MASKING: ("MIN_CLEAR_SHARE = 0.6", "MIN_CLEAR_SHARE = 0.0")}


def run_snippets(items, time_unit="ns", replace=None, text=None, sections=SECTIONS, write=False,
                 asset_keys=None, offset_flags=(OFFSET_FLAG,)):
    """Run the named blocks in one namespace, in document order.

    A reader copies the blocks top to bottom, so the harness does too: a
    composite placed before the mask fails here exactly as it would for them.
    replace maps a section to (old, new) applied to its block, a list of such pairs, or new code.
    The index block runs without its file write. The free inputs are items,
    bbox and ASSET_KEYS (by default the first item's catalog keys), and
    OFFSET_ALREADY_APPLIED is filled with offset_flags, as a reader fills both
    from a live item.
    """
    calls = []
    namespace = {
        "__name__": "__analytics_reference__",
        "items": items,
        "bbox": [26.70, 58.36, 26.75, 58.39],
        "ASSET_KEYS": asset_keys or (items[0].asset_keys if items else EARTH_SEARCH_KEYS),
        "odc": SimpleNamespace(stac=SimpleNamespace(load=fake_load(time_unit, calls))),
    }
    blocks = {name: located_block(name, text) for name in sections}
    if REFLECTANCE in blocks:
        position, code = blocks[REFLECTANCE]
        if code.count(OFFSET_TUPLE) != 1:
            raise AssertionError(f"{OFFSET_TUPLE!r} drifted in {REFLECTANCE!r}")
        blocks[REFLECTANCE] = (position, code.replace(OFFSET_TUPLE, f"OFFSET_ALREADY_APPLIED = {tuple(offset_flags)!r}"))
    if INDICES in blocks and not write:
        position, code = blocks[INDICES]
        if code.count(WRITE) != 1:
            raise AssertionError(f"{WRITE!r} drifted in {INDICES!r}")
        blocks[INDICES] = (position, code.replace(WRITE, ""))
    for name, change in (replace or {}).items():
        position, code = blocks[name]
        if isinstance(change, str):
            code = change
        for old, new in [change] if isinstance(change, tuple) else [] if isinstance(change, str) else change:
            if code.count(old) != 1:
                raise AssertionError(f"mutation target {old!r} drifted in {name!r}")
            code = code.replace(old, new)
        blocks[name] = (position, code)
    for name, (_position, code) in sorted(blocks.items(), key=lambda entry: entry[1][0]):
        exec(compile(code, f"{GUIDE}:{name}", "exec"), namespace)
    namespace["load_calls"] = calls
    return namespace


def assert_reflectance(clean, truth):
    """The masked cube holds the surface reflectance; cloud and NoData are gone."""
    import numpy as np
    from numpy.testing import assert_allclose

    clean = clean.compute()
    assert set(clean.data_vars) == set(BANDS), sorted(clean.data_vars)
    for band in BANDS:
        values = clean[band].values
        assert bool(np.isnan(values[CLOUD])), f"{band}: the cloud must be masked"
        assert_allclose(values, truth[band], rtol=F32, atol=F32 / 10, equal_nan=True,
                        err_msg=f"{band}: masked reflectance")
    assert bool(np.isnan(clean.red.values[NODATA])), "red NoData must not become reflectance"


def normalized(a, b):
    import numpy as np

    with np.errstate(invalid="ignore", divide="ignore"):
        return (a - b) / (a + b)


def assert_indices(result, truth):
    """Every index from the surface, computed here independently."""
    from numpy.testing import assert_allclose

    expected = {
        "ndvi": normalized(truth["nir"], truth["red"]),
        "ndwi": normalized(truth["green"], truth["nir"]),
        "mndwi": normalized(truth["green"], truth["swir16"]),
        "ndmi": normalized(truth["nir"], truth["swir16"]),
        "ndbi": normalized(truth["swir16"], truth["nir"]),
    }
    for name, values in expected.items():
        assert_allclose(result[name].compute().values, values, rtol=F32, atol=F32 / 10,
                        equal_nan=True, err_msg=name)


def assert_reductions(result, truth):
    """Independent oracle; raises AssertionError on any wrong value."""
    import numpy as np
    from numpy.testing import assert_allclose

    scene, y, x = CLOUD
    nir = truth["nir"]
    median = result["median"].compute()
    assert "scl" not in median, "class codes must not be composited"
    clear = np.delete(nir[:, y, x], scene)
    assert_allclose(float(median.nir[y, x]), np.median(clear), rtol=F32,
                    err_msg="composite must exclude the masked cloud")
    assert_allclose(median.nir[1:, 1:].values, np.median(nir[:, 1, 1]), rtol=F32)

    anomaly = result["anomaly"].compute()
    assert bool(np.isnan(anomaly.red[scene, y, x])), "masked scene must stay masked"
    assert_allclose(anomaly.red[:, 1, 1].values, 0.0, atol=F32)

    # numpy's own fit of the surface NDVI against years: no xarray, no nanoseconds.
    trend = result["ndvi_trend_per_year"].compute()
    assert trend.dims == ("y", "x"), trend.dims
    times = result["clean"].time.values.astype("datetime64[s]").astype(float) / (365.25 * 86400)
    ndvi = normalized(truth["nir"], truth["red"])
    for (row, col), slope in np.ndenumerate(trend.values):
        keep = ~np.isnan(ndvi[:, row, col])
        if keep.sum() < MIN_OBSERVATIONS:
            assert np.isnan(slope), f"slope at {row, col} from {keep.sum()} observations"
            continue
        expected = np.polyfit(times[keep], ndvi[keep, row, col], 1)[0]
        assert_allclose(slope, expected, rtol=F32, atol=F32,
                        err_msg=f"slope at {row, col}: per year, fitted on masked reflectance")


def same_surface_pair(catalog, red=0.10, nir=0.30):
    """One scene before and one after the offset change, of the same surface."""
    import datetime as dt
    import numpy as np

    surface = {band: np.full((3, 3), SURFACE.get(band, nir)) for band in BANDS}
    surface["red"] = np.full((3, 3), red)
    scl = np.full((3, 3), 4, "uint8")
    old, new = CATALOGS[catalog]
    keys = ASSET_KEYS[catalog]
    return [synthetic_item(f"{catalog}-2021", dt.datetime(2021, 7, 30, 9, 30, tzinfo=dt.timezone.utc),
                           old, surface, scl, keys),
            synthetic_item(f"{catalog}-2023", dt.datetime(2023, 7, 30, 9, 30, tzinfo=dt.timezone.utc),
                           new, surface, scl, keys)]


def assert_same_ndvi(result):
    from numpy.testing import assert_allclose

    clean = result["clean"].compute()
    ndvi = ((clean.nir - clean.red) / (clean.nir + clean.red)).values
    expected = (0.30 - 0.10) / (0.30 + 0.10)
    assert_allclose(ndvi, expected, rtol=F32, err_msg="NDVI before and after 2022")
    assert_allclose(clean.red.values, 0.10, rtol=F32, err_msg="red reflectance")


MUTATIONS = {
    # (section, old, new): which catalogs' pairs must then fail.
    "offset skipped": (MASKING, "(valid + offset / scale) * scale", "valid * scale",
                       {"earth-search sentinel-2-c1-l2a", "planetary-computer sentinel-2-l2a",
                        "planetary-computer at baseline 04.00", "cdse sentinel-2-l2a",
                        "a catalog declaring another scale and offset"}),
    "offset applied twice where already applied": (
        REFLECTANCE,
        "offset = 0.0  # the pixels are already shifted: never apply the offset twice",
        "pass", {"earth-search sentinel-2-l2a"}),
    "hard-coded scale replaces the metadata": (
        REFLECTANCE, 'scale = asset.get("raster:scale", band.get("scale"))', "scale = 1e-4",
        {"planetary-computer sentinel-2-l2a", "planetary-computer at baseline 04.00",
         "a catalog declaring another scale and offset"}),
    "every nonzero declared offset taken as -0.1": (
        REFLECTANCE, 'offset = asset.get("raster:offset", band.get("offset"))',
        'offset = -0.1 if asset.get("raster:offset", band.get("offset")) else None',
        {"a catalog declaring another scale and offset"}),
    "baseline 04.00 counted as old (> for >=)": (
        REFLECTANCE, "baseline >= (4, 0)", "baseline > (4, 0)",
        {"planetary-computer at baseline 04.00"}),
}


def raster_tests(cls):
    return unittest.skipUnless(
        os.environ.get("OPENMAPSTACK_RASTER_TESTS") == "1",
        "optional raster runtime; set OPENMAPSTACK_RASTER_TESTS=1",
    )(cls)


@raster_tests
class Sentinel2ReflectanceSnippetTests(unittest.TestCase):
    def test_coefficients_follow_each_catalogs_metadata(self):
        coefficients = run_snippets([], sections=(REFLECTANCE,))["reflectance_coefficients"]
        expected = {
            "earth-search sentinel-2-l2a": ((1e-4, 0.0), (1e-4, 0.0)),
            "earth-search sentinel-2-c1-l2a": ((1e-4, -0.1), (1e-4, -0.1)),
            "planetary-computer sentinel-2-l2a": ((1e-4, 0.0), (1e-4, -0.1)),
            "planetary-computer at baseline 04.00": ((1e-4, 0.0), (1e-4, -0.1)),
            "cdse sentinel-2-l2a": ((1e-4, -0.1), (1e-4, -0.1)),
            "a catalog declaring another scale and offset": ((2e-5, -0.05), (2e-5, -0.05)),
        }
        self.assertEqual(set(expected), set(CATALOGS))
        self.assertEqual(set(ASSET_KEYS), set(CATALOGS))
        for catalog, pair in expected.items():
            with self.subTest(catalog=catalog):
                items = same_surface_pair(catalog)
                self.assertEqual(tuple(coefficients(item, ASSET_KEYS[catalog]["red"]) for item in items), pair)

    def test_an_unread_offset_property_is_refused(self):
        """#328: the shipped tuple is empty, to be filled from a live item. An Earth Search
        item whose offset flag nobody listed must stop the run, not be converted."""
        items = same_surface_pair(WITHOUT_OFFSET)
        coefficients = run_snippets([], sections=(REFLECTANCE,), offset_flags=())["reflectance_coefficients"]
        refused = re.escape(f"{OFFSET_FLAG} is not read: is the offset already applied?")
        for item in items:  # flag false before 2022, true after: both are refused unread
            with self.subTest(item=item.id):
                with self.assertRaisesRegex(ValueError, refused):
                    coefficients(item, item.asset_keys["red"])
        with self.assertRaisesRegex(ValueError, refused):
            run_snippets(items, sections=(REFLECTANCE, MASKING), offset_flags=())
        # Listed, the flag is read and the pair gives the same NDVI.
        assert_same_ndvi(run_snippets(items, sections=(REFLECTANCE, MASKING)))
        # Without the guard the unread flag is ignored and the offset is applied twice.
        unguarded = run_snippets(items, sections=(REFLECTANCE, MASKING), offset_flags=(),
                                 replace={REFLECTANCE: (GUARD, "if False:")})
        with self.assertRaisesRegex(AssertionError, "NDVI before and after 2022"):
            assert_same_ndvi(unguarded)

    def test_the_offset_flag_is_read_by_its_value(self):
        """#328: only a real true says the offset is applied; a value that is not true or
        false is refused, and an item without the flag gets the offset it declares."""
        coefficients = run_snippets([], sections=(REFLECTANCE,))["reflectance_coefficients"]
        declared = (1e-4, -0.1)  # what the 2023 Earth Search item declares in raster:bands
        cases = {"true": (True, (1e-4, 0.0)), "false": (False, declared), "missing": (None, declared)}
        for name, (value, expected) in cases.items():
            item = same_surface_pair(WITHOUT_OFFSET)[1]
            if name == "missing":
                del item.properties[OFFSET_FLAG]
            else:
                item.properties[OFFSET_FLAG] = value
            with self.subTest(flag=name):
                self.assertEqual(coefficients(item, item.asset_keys["red"]), expected)
        for value in ("false", "true", "False", 0, 1, None):
            item = same_surface_pair(WITHOUT_OFFSET)[1]
            item.properties[OFFSET_FLAG] = value
            with self.subTest(flag=repr(value)):
                with self.assertRaisesRegex(ValueError, re.escape(f"{OFFSET_FLAG} is {value!r}, not true or false")):
                    coefficients(item, item.asset_keys["red"])

    def test_another_offset_property_is_read_not_taken_as_the_flag(self):
        """An offset property that is not the flag: refused until listed, refused as a flag,
        and read as listed in OTHER_OFFSET_PROPERTIES."""
        other = "s2:boa_add_offset"  # hypothetical: a property that describes the encoding

        def coefficients_of(replace=None, offset_flags=(OFFSET_FLAG,)):
            item = same_surface_pair(WITH_OFFSET)[1]
            item.properties[other] = -1000
            run = run_snippets([], sections=(REFLECTANCE,), replace=replace,
                               offset_flags=offset_flags)["reflectance_coefficients"]
            return run(item, item.asset_keys["red"])

        with self.assertRaisesRegex(ValueError, re.escape(f"{other} is not read")):
            coefficients_of()
        with self.assertRaisesRegex(ValueError, re.escape(f"{other} is -1000, not true or false")):
            coefficients_of(offset_flags=(OFFSET_FLAG, other))
        listed = {REFLECTANCE: (OTHER_TUPLE, f"OTHER_OFFSET_PROPERTIES = {(other,)!r}")}
        self.assertEqual(coefficients_of(listed), (1e-4, -0.1))

    def test_the_flag_read_as_truthy_fails(self):
        """The rule before #328's round: any truthy value zeroed the offset, the text "false" too."""
        truthy = ("    for name, value in flags.items():\n"
                  "        if not isinstance(value, bool):  # the text \"false\" is not False\n"
                  "            raise ValueError(f\"{item.id}: {name} is {value!r}, not true or false\")\n")
        coefficients = run_snippets([], sections=(REFLECTANCE,),
                                    replace={REFLECTANCE: (truthy, "")})["reflectance_coefficients"]
        item = same_surface_pair(WITHOUT_OFFSET)[1]
        item.properties[OFFSET_FLAG] = "false"
        self.assertEqual(coefficients(item, item.asset_keys["red"]), (1e-4, 0.0),
                         "without the check the text 'false' zeroes the declared offset")

    def test_no_metadata_at_all_is_an_error_not_a_guess(self):
        coefficients = run_snippets([], sections=(REFLECTANCE,))["reflectance_coefficients"]
        bare = same_surface_pair("planetary-computer sentinel-2-l2a")[1]
        bare.properties = {}
        with self.assertRaisesRegex(ValueError, "no scale, offset or processing baseline"):
            coefficients(bare, bare.asset_keys["red"])

    def test_an_offset_without_a_scale_is_an_error(self):
        coefficients = run_snippets([], sections=(REFLECTANCE,))["reflectance_coefficients"]
        declared = {"raster:bands": {"raster:bands": [{"nodata": 0, "offset": -0.1}]},
                    "asset": {"nodata": 0, "raster:offset": -0.1}}
        for where, extra in declared.items():
            item = same_surface_pair("cdse sentinel-2-l2a")[1]  # has a processing baseline
            item.assets[item.asset_keys["red"]].extra_fields = extra
            with self.subTest(declared=where):
                with self.assertRaisesRegex(ValueError, "declares an offset but no scale"):
                    coefficients(item, item.asset_keys["red"])

    def test_zero_reflectance_and_the_threshold_sum_in_every_encoding(self):
        """Float32 must not move a pixel across a guard. DN * scale + offset made the
        offset encoding of reflectance 0 into -7.45e-9 and of a sum of 0.01 into
        0.00999999 (Codex round 3 on #196)."""
        import datetime as dt
        import numpy as np

        when = dt.datetime(2023, 7, 30, 9, 30, tzinfo=dt.timezone.utc)
        old_order = ("(valid + offset / scale) * scale", "valid * scale + offset")
        items, with_offset = {}, set()
        for catalog, encodings in CATALOGS.items():
            for era, encoding in zip(("before 2022", "from 2022"), encodings):
                surface = {band: np.full((3, 3), SURFACE.get(band, 0.30)) for band in BANDS}
                surface["red"][0, 1], surface["nir"][0, 1] = 0.004, 0.006  # sum: MIN_BAND_SUM
                if encoding["pixels"][1] < 0:  # without an offset, DN 0 is NoData: no zero
                    with_offset.add((catalog, era))
                    surface["red"][0, 0] = 0.0
                items[catalog, era] = synthetic_item(f"{catalog} {era}", when, encoding, surface,
                                                     np.full((3, 3), 4), ASSET_KEYS[catalog])

        def check(key, replace=None):
            result = run_snippets([items[key]], sections=(REFLECTANCE, MASKING, INDICES), replace=replace)
            red = result["clean"].red.compute().values[0]
            ndvi = result["ndvi"].compute().values[0]
            np.testing.assert_allclose(ndvi[0, 1], 0.2, rtol=1e-5,
                                       err_msg="a sum of exactly MIN_BAND_SUM is kept")
            if key in with_offset:
                self.assertEqual(float(red[0, 0]), 0.0, "reflectance 0 stays exactly 0")
                self.assertEqual(float(ndvi[0, 0]), 1.0, "and is not masked as negative")

        # The shipped order in every encoding first, so a change there fails on the numbers.
        for key in items:
            with self.subTest(order="shipped", catalog=key[0], era=key[1]):
                check(key)
        moved = set()
        for key in items:
            try:
                check(key, {MASKING: old_order})
            except AssertionError as error:
                self.assertNotIn("drifted", str(error))
                moved.add(key)
        self.assertEqual(moved, with_offset, "scaling first fails exactly where pixels hold an offset")

    def test_same_surface_gives_the_same_ndvi_before_and_after_the_offset_change(self):
        for catalog in CATALOGS:
            with self.subTest(catalog=catalog):
                items = same_surface_pair(catalog)
                self.assertEqual({pixels(item, "red").dtype.name for item in items}, {"uint16"})
                result = run_snippets(items, sections=(REFLECTANCE, MASKING))
                assert_same_ndvi(result)

    def test_each_mutation_fails_the_catalogs_it_breaks(self):
        for name, (section, old, new, breaks) in MUTATIONS.items():
            with self.subTest(mutation=name):
                failed = set()
                for catalog in CATALOGS:
                    result = run_snippets(same_surface_pair(catalog), sections=(REFLECTANCE, MASKING),
                                          replace={section: (old, new)})
                    try:
                        assert_same_ndvi(result)
                    except AssertionError:
                        failed.add(catalog)
                self.assertEqual(failed, breaks)

    def test_band_nodata_is_masked_under_a_clear_scl_class(self):
        """With and without an offset, DN 0 must not become reflectance (0 or -0.1)."""
        unmasked = ("valid = clear[band].where(ds[band] != 0)", "valid = clear[band]")
        for catalog in (WITH_OFFSET, WITHOUT_OFFSET):
            items, truth = series(catalog)
            with self.subTest(catalog=catalog):
                assert_reflectance(run_snippets(items)["clean"], truth)
            with self.subTest(catalog=catalog, mutation="band NoData not masked"):
                with self.assertRaisesRegex(AssertionError, "red"):
                    assert_reflectance(run_snippets(items, replace={MASKING: unmasked})["clean"], truth)

    def test_each_load_has_one_set_of_coefficients_and_one_grid(self):
        items, _ = series("planetary-computer sentinel-2-l2a")
        calls = run_snippets(items)["load_calls"]
        self.assertEqual(sorted(len(call["ids"]) for call in calls), [2, 3], "before and after 04.00")
        # Loaded by the catalog's asset keys, then renamed back to the roles.
        self.assertEqual({call["bands"] for call in calls}, {tuple(PLANETARY_KEYS[role] for role in ROLES)})
        grids = [call["grid"] for call in calls]
        self.assertEqual(grids[0], grids[1])
        self.assertEqual(set(grids[0]), {"bbox", "crs", "resolution"})
        self.assertEqual({call["groupby"] for call in calls}, {"solar_day"}, "the tiles of one day are one scene")
        self.assertEqual({call["nodata"] for call in calls}, {0}, "DN 0 is a gap for the next tile of the day")


@raster_tests
class AnalyticsIndexSnippetTests(unittest.TestCase):
    def test_every_index_matches_the_surface(self):
        for catalog in CATALOGS:
            with self.subTest(catalog=catalog):
                items, truth = series(catalog)
                assert_indices(run_snippets(items, sections=(REFLECTANCE, MASKING, INDICES)), truth)

    def test_index_mutations_fail(self):
        mutations = {
            "NDWI's bands swapped": ("normalized_difference(clean.green, clean.nir)",
                                     "normalized_difference(clean.nir, clean.green)", "ndwi"),
            "subtraction replaced by addition": ("((a - b) / total)", "((a + b) / total)", "ndvi"),
        }
        items, truth = series("cdse sentinel-2-l2a")
        for name, (old, new, index) in mutations.items():
            with self.subTest(mutation=name):
                result = run_snippets(items, sections=(REFLECTANCE, MASKING, INDICES),
                                      replace={INDICES: (old, new)})
                with self.assertRaisesRegex(AssertionError, index):
                    assert_indices(result, truth)

    GUARD = "((a - b) / total).where((a >= 0) & (b >= 0) & (total >= MIN_BAND_SUM))"

    def dark_scene_against_ndvi_half(self, red, nir, guard=None):
        import numpy as np

        dark = same_surface_pair(WITH_OFFSET, red=red, nir=nir)[1]
        bright = same_surface_pair(WITH_OFFSET)[0]  # NDVI 0.5
        replace = {INDICES: (self.GUARD, guard)} if guard else None
        result = run_snippets([bright, dark], sections=(REFLECTANCE, MASKING, INDICES), replace=replace)
        return result["ndvi"].compute().values[1], result["ndvi_max"].compute().values

    def test_a_negative_band_cannot_win_the_maximum(self):
        """The live Collection 1 pixel: red -0.0366 under NIR 0.35 gives NDVI 1.236."""
        import numpy as np

        dark, best = self.dark_scene_against_ndvi_half(-0.0366, 0.35)
        self.assertTrue(bool(np.isnan(dark).all()))
        np.testing.assert_allclose(best, 0.5, rtol=F32)
        _, best = self.dark_scene_against_ndvi_half(
            -0.0366, 0.35, "((a - b) / total).where(total >= MIN_BAND_SUM)")
        np.testing.assert_allclose(best, (0.35 + 0.0366) / (0.35 - 0.0366), rtol=F32,
                                   err_msg="without the sign test the live pixel wins")

    def test_a_near_zero_band_sum_is_masked(self):
        import numpy as np

        dark, best = self.dark_scene_against_ndvi_half(0.0030, 0.0040)  # sum 0.007
        self.assertTrue(bool(np.isnan(dark).all()))
        dark, _ = self.dark_scene_against_ndvi_half(
            0.0030, 0.0040, "((a - b) / total).where((a >= 0) & (b >= 0))")
        # float32 cancellation at reflectance 0.003 costs a few 1e-6: this only shows it is kept.
        np.testing.assert_allclose(dark, 0.001 / 0.007, rtol=1e-4, err_msg="kept without the sum test")

    def test_written_index_keeps_zero_as_a_value(self):
        """The bands carry nodata=0; NDVI 0 must survive the file round trip."""
        import datetime as dt
        import math
        import tempfile
        import numpy as np
        import rasterio

        surface = {band: np.full((3, 3), SURFACE.get(band, 0.30)) for band in BANDS}
        surface["nir"][0, 0] = SURFACE["red"]  # NDVI exactly 0
        item = synthetic_item("zero", dt.datetime(2023, 7, 30, 9, 30, tzinfo=dt.timezone.utc),
                              CATALOGS[WITH_OFFSET][1], surface, np.full((3, 3), 4))
        import xarray as xr

        drop_both = {INDICES: (INDEX_NODATA, ""), MASKING: (BAND_NODATA, "")}
        for name, replace in (("shipped", None), ("without either write_nodata", drop_both)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cwd = os.getcwd()
                os.chdir(tmp)
                try:
                    run_snippets([item], sections=(REFLECTANCE, MASKING, INDICES), write=True,
                                 replace=replace)
                    with rasterio.open("ndvi_max.tif") as src:
                        nodata, read = src.nodata, src.read(1, masked=True)
                finally:
                    os.chdir(cwd)
                if replace is None:
                    self.assertTrue(math.isnan(nodata), nodata)
                    self.assertFalse(bool(read.mask[0, 0]), "NDVI 0 read back as NoData")
                    self.assertEqual(float(read[0, 0]), 0.0)
                else:
                    self.assertEqual(nodata, 0.0, "the bands' nodata=0 reaches the file")
                    self.assertTrue(bool(read.mask[0, 0]))
        # Where reductions drop attributes (keep_attrs=False), only the line before the write
        # gives the index its NaN NoData; without it ndvi_max has none.
        with xr.set_options(keep_attrs=False):
            for name, replace, has_nan in (("shipped", None, True),
                                           ("without the index write_nodata", {INDICES: (INDEX_NODATA, "")}, False)):
                with self.subTest(name, keep_attrs=False):
                    ndvi_max = run_snippets([item], sections=(REFLECTANCE, MASKING, INDICES),
                                            replace=replace)["ndvi_max"]
                    nodata = ndvi_max.rio.nodata
                    if has_nan:
                        self.assertTrue(nodata is not None and math.isnan(nodata), nodata)
                    else:
                        self.assertIsNone(nodata)

    def test_a_missing_scene_class_is_not_clear(self):
        import numpy as np

        items, truth = series(WITH_OFFSET)
        scl = pixels(items[1], "scl").astype("float32")
        scl[1, 1] = np.nan  # SCL missing here, the bands are valid
        items[1].digital[items[1].asset_keys["scl"]] = scl
        for band in BANDS:
            truth[band][1, 1, 1] = np.nan
        assert_reflectance(run_snippets(items)["clean"], truth)
        unguarded = run_snippets(items, replace={MASKING: ("ds.scl.notnull() & ~ds.scl.isin", "~ds.scl.isin")})
        with self.assertRaisesRegex(AssertionError, "masked reflectance"):
            assert_reflectance(unguarded["clean"], truth)


@raster_tests
class AnalyticsTimeSeriesSnippetTests(unittest.TestCase):
    def test_masked_composite_anomaly_and_trend_match_oracle(self):
        for catalog in CATALOGS:
            for unit in ("ns", "s"):
                with self.subTest(catalog=catalog, time_resolution=unit):
                    items, truth = series(catalog, unit)
                    result = run_snippets(items, unit)
                    assert_reflectance(result["clean"], truth)
                    assert_reductions(result, truth)

    def test_mutations_fail_the_oracle(self):
        mutations = {
            "composite of unmasked scenes": (MASKING, "ds[BANDS].where(clear_sky)", "ds[BANDS]"),
            "slope left per nanosecond": (REDUCTIONS, ".where(enough) * NS_PER_YEAR", ".where(enough)"),
            "digital numbers, not reflectance": (MASKING, "(valid + offset / scale) * scale", "valid"),
        }
        items, truth = series("planetary-computer sentinel-2-l2a")
        for name, (section, old, new) in mutations.items():
            with self.subTest(mutation=name):
                result = run_snippets(items, replace={section: (old, new)})
                with self.assertRaises(AssertionError):
                    assert_reflectance(result["clean"], truth)
                    assert_reductions(result, truth)

    def test_written_median_keeps_a_true_zero_and_masks_a_cloudy_pixel(self):
        """#197: after conversion 0 is a reflectance and masked pixels are NaN, so the bands'
        NoData must be NaN. With the digital numbers' 0, a written median masks the zero and
        reads the cloudy pixel back as valid."""
        import datetime as dt
        import math
        import tempfile
        import numpy as np
        import rasterio

        items = []
        for day in (10, 20, 30):
            surface = {band: np.full((3, 3), SURFACE.get(band, 0.30)) for band in BANDS}
            surface["red"][0, 0] = 0.0  # a true zero, clear in every scene
            scl = np.full((3, 3), 4)
            scl[1, 1] = 9  # cloudy in every scene
            items.append(synthetic_item(f"day {day}", dt.datetime(2023, 7, day, 9, 30, tzinfo=dt.timezone.utc),
                                        CATALOGS[WITH_OFFSET][1], surface, scl))
        import odc.geo.xr  # noqa: F401  registers .odc, the writer that comes with odc-stac

        def write_rio(red, path):
            red.rio.to_raster(path)

        def write_odc(red, path):
            red.odc.write_cog(path, overwrite=True)

        # (mutation, writer, the NoData the file must declare)
        cases = (
            ("shipped", None, write_rio, NAN_NODATA),
            ("shipped", None, write_odc, NAN_NODATA),
            ("without the bands' NaN NoData", {MASKING: (BAND_NODATA, "")}, write_rio, 0.0),
            ("without the bands' NaN NoData", {MASKING: (BAND_NODATA, "")}, write_odc, 0.0),
            # rioxarray follows "_FillValue"; odc-geo follows the loader's stale "nodata" first.
            ("without the odc-geo attribute", {MASKING: (ODC_NODATA, "")}, write_rio, NAN_NODATA),
            ("without the odc-geo attribute", {MASKING: (ODC_NODATA, "")}, write_odc, 0.0),
        )
        for name, replace, write, expected in cases:
            with self.subTest(name, writer=write.__name__), tempfile.TemporaryDirectory() as tmp:
                median = run_snippets(items, replace=replace)["median"]
                path = os.path.join(tmp, "median_red.tif")
                write(median.red.rio.write_crs("EPSG:3301"), path)
                with rasterio.open(path) as src:
                    nodata, read = src.nodata, src.read(1, masked=True)
                if expected is NAN_NODATA:
                    self.assertTrue(nodata is not None and math.isnan(nodata), nodata)
                    self.assertFalse(bool(read.mask[0, 0]), "the true zero read back as NoData")
                    self.assertEqual(float(read[0, 0]), 0.0)
                    self.assertTrue(bool(read.mask[1, 1]), "the cloudy pixel read back as valid")
                else:
                    self.assertEqual(nodata, 0.0)
                    self.assertTrue(bool(read.mask[0, 0]))
                    self.assertFalse(bool(read.mask[1, 1]))

    def test_a_trend_needs_three_clear_observations(self):
        import numpy as np

        items, truth = series("cdse sentinel-2-l2a")
        clear_scenes = {(0, 0): 0, (0, 1): 1, (0, 2): 2, (1, 0): 3}  # the first n scenes
        for (y, x), count in clear_scenes.items():
            for scene in range(count, SCENES):
                pixels(items[scene], "scl")[y, x] = 9
                for band in BANDS:
                    truth[band][scene, y, x] = np.nan
        result = run_snippets(items, replace=KEEP_EVERY_SCENE)
        trend = result["ndvi_trend_per_year"].compute().values
        times = result["clean"].time.values.astype("datetime64[s]").astype(float) / (365.25 * 86400)
        ndvi = normalized(truth["nir"], truth["red"])
        for (y, x), count in clear_scenes.items():
            slope = trend[y, x]
            with self.subTest(observations=count):
                if count < MIN_OBSERVATIONS:
                    self.assertTrue(bool(np.isnan(slope)), f"{count} observations gave {slope}")
                else:
                    expected = np.polyfit(times[:count], ndvi[:count, y, x], 1)[0]
                    np.testing.assert_allclose(slope, expected, rtol=F32, atol=F32)
        unmasked = run_snippets(items, replace={**KEEP_EVERY_SCENE, REDUCTIONS: (".where(enough)", "")})
        self.assertTrue(bool(np.isfinite(unmasked["ndvi_trend_per_year"].compute().values[0, 2])),
                        "without the minimum, two observations give a slope")

    def test_median_needs_the_minimum_and_exports_the_count(self):
        """#331: below MIN_OBSERVATIONS clear scenes the composite has no value, and the
        per-pixel count of scenes with every band valid is an integer output."""
        import numpy as np

        items, truth = series("cdse sentinel-2-l2a")
        clear_scenes = {(0, 0): 0, (0, 1): 1, (0, 2): 2, (1, 0): 3}  # the first n scenes
        for (y, x), count in clear_scenes.items():
            for scene in range(count, SCENES):
                pixels(items[scene], "scl")[y, x] = 9
                for band in BANDS:
                    truth[band][scene, y, x] = np.nan
        # The oracle: a scene counts where every band holds a reflectance.
        all_valid = np.logical_and.reduce([~np.isnan(truth[band]) for band in BANDS])
        expected_count = all_valid.sum(axis=0)
        self.assertEqual(expected_count[NODATA[1:]], SCENES - 1, "red NoData under a clear SCL is not clear")
        self.assertEqual(expected_count[0, 0], 0)

        def check(result):
            count = result["clear_count"].compute()
            self.assertIn(count.dtype.kind, "iu", "the count is an integer band: 0 is a count")
            np.testing.assert_array_equal(count.values, expected_count, err_msg="clear observations per pixel")
            median = result["median"].compute()
            for band in BANDS:
                for (y, x), value in np.ndenumerate(expected_count):
                    got = float(median[band][y, x])
                    if value < MIN_OBSERVATIONS:
                        self.assertTrue(np.isnan(got), f"{band} median at {y, x} from {value} observations")
                    else:  # each band's median over the scenes where that band is valid
                        np.testing.assert_allclose(got, np.nanmedian(truth[band][:, y, x]), rtol=F32,
                                                   err_msg=f"{band} median at {y, x}")

        check(run_snippets(items, replace=KEEP_EVERY_SCENE))
        unchanged_items, unchanged_truth = series("cdse sentinel-2-l2a")
        assert_reductions(run_snippets(unchanged_items), unchanged_truth)
        mutations = {
            "median without the minimum": (
                '.median("time").where(clear_count >= MIN_OBSERVATIONS)', '.median("time")',
                r"median at \(0, [12]\) from [12] observations"),
            "count from one band, blind to band NoData": (
                'clean.notnull().to_dataarray("band").all("band")', "clean.nir.notnull()",
                "clear observations per pixel"),
        }
        for name, (old, new, message) in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaisesRegex(AssertionError, message):
                    check(run_snippets(items, replace={**KEEP_EVERY_SCENE, REDUCTIONS: (old, new)}))

    def test_reductions_placed_before_the_mask_fail(self):
        """The order shipped before #158: reductions first, masking further down."""
        text = GUIDE.read_text(encoding="utf-8")
        start, middle = text.index(f"### {MASKING}\n"), text.index(f"### {REDUCTIONS}\n")
        end = text.index("\n### ", middle + 1) + 1
        swapped = text[:start] + text[middle:end] + text[start:middle] + text[end:]
        self.assertGreater(located_block(MASKING, swapped)[0], located_block(REDUCTIONS, swapped)[0])
        items, _ = series("cdse sentinel-2-l2a")
        with self.assertRaisesRegex(NameError, "clean"):
            run_snippets(items, text=swapped, sections=(REFLECTANCE, MASKING, REDUCTIONS))

    def test_v060_dataset_trend_line_fails(self):
        block = python_block(REDUCTIONS)
        fit_lines = re.search(r"^fit = .*\nndvi_trend_per_year = .*$", block, re.M)
        self.assertIsNotNone(fit_lines)
        v060 = block.replace(
            fit_lines.group(0),
            'ndvi_trend_per_year = ndvi.polyfit(dim="time", deg=1)'
            ".polyfit_coefficients.sel(degree=1)",
        )
        items, _ = series("cdse sentinel-2-l2a")
        with self.assertRaisesRegex(AttributeError, "polyfit_coefficients"):
            run_snippets(items, replace={REDUCTIONS: v060})


COMPOSITE_NODATA = 'composite = composite.rio.write_nodata(NAN, encoded=False).assign_attrs(nodata=NAN)'
COUNT_WRITE = 'count.rio.to_raster("clear_count.tif", driver="COG")'
EVERY_GROUP = "for group in groups.values() for item in group"


def handoff_items():
    """Five Planetary Computer scenes: two before baseline 04.00, three after, so two
    coefficient groups. Red at (0, 0) is a true 0 in the three later scenes, pixel
    (1, 1) is cloudy in every scene and pixel (2, 2) is clear in two.

    Returns (items, clear observations per pixel)."""
    import datetime as dt
    import numpy as np

    catalog = "planetary-computer sentinel-2-l2a"
    items, counts = [], np.full((3, 3), 5)
    counts[1, 1], counts[2, 2] = 0, 2
    for scene, year in enumerate(range(2020, 2025)):
        when = dt.datetime(year, 7, 10, 9, 30, tzinfo=dt.timezone.utc)
        encoding = CATALOGS[catalog][when >= dt.datetime(*BASELINE_04, tzinfo=dt.timezone.utc)]
        surface = {band: np.full((3, 3), SURFACE.get(band, 0.30)) for band in BANDS}
        if year >= 2022:
            surface["red"][0, 0] = 0.0  # median of 0.1, 0.1, 0, 0, 0: a true 0
        scl = np.full((3, 3), 4)
        scl[1, 1] = 9
        if scene >= 2:
            scl[2, 2] = 9
        items.append(synthetic_item(f"{catalog}-{year}", when, encoding, surface, scl, ASSET_KEYS[catalog]))
    return items, counts


HANDOFF_SHARES = [0.8889, 0.8889, 0.7778, 0.7778, 0.7778]  # 8 and 7 of 9 pixels clear


def run_handoff(items, replace=None):
    """Run every section plus the handoff in a temporary directory; read the files back."""
    import json
    import tempfile
    import rasterio

    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            result = run_snippets(items, sections=SECTIONS + (HANDOFF,), replace=replace)
            files = {}
            for name in ("composite.tif", "clear_count.tif"):
                if not os.path.exists(name):
                    raise AssertionError(f"{name} missing: the handoff writes it")
                with rasterio.open(name) as src:
                    files[name] = dict(crs=src.crs, res=src.res, nodata=src.nodata, count=src.count,
                                       dtype=src.dtypes[0], transform=src.transform,
                                       data=src.read(masked=True))
            with open("scenes.json", encoding="utf-8") as file:
                files["scenes.json"] = json.load(file)
        finally:
            os.chdir(cwd)
    return result, files


@raster_tests
class HandoffOutputSnippetTests(unittest.TestCase):
    """#332: the composite, the clear-observation count and the scene list, read back as files."""

    def check(self, items, counts, files):
        import math
        import numpy as np

        composite = files["composite.tif"]
        self.assertEqual(composite["crs"].to_epsg(), 3301)
        self.assertEqual(composite["res"], (10.0, 10.0))
        self.assertEqual(composite["count"], len(BANDS))
        self.assertTrue(composite["nodata"] is not None and math.isnan(composite["nodata"]),
                        f"composite NoData is {composite['nodata']}, not NaN")
        data = composite["data"]
        red = data[BANDS.index("red")]
        self.assertTrue(bool(data.mask[:, 1, 1].all()), "the pixel cloudy in every scene is NoData")
        self.assertTrue(bool(data.mask[:, 2, 2].all()), "two clear scenes are below the minimum")
        self.assertFalse(bool(red.mask[0, 0]), "the true 0 read back as NoData")
        self.assertEqual(float(red[0, 0]), 0.0)

        count = files["clear_count.tif"]
        self.assertIn(np.dtype(count["dtype"]).kind, "iu", "the count is an integer file")
        self.assertIsNone(count["nodata"], "0 is a count, not NoData")
        self.assertEqual(count["crs"].to_epsg(), 3301)
        self.assertEqual(count["transform"], composite["transform"])
        np.testing.assert_array_equal(np.ma.getdata(count["data"][0]), counts,
                                      err_msg="clear observations per pixel")

        scenes = files["scenes.json"]
        expected = [{"id": item.id, "datetime": item.datetime.isoformat(), "clear_share": share, "used": True}
                    for item, share in zip(items, HANDOFF_SHARES)]
        self.assertEqual(scenes["scenes"], expected, "scenes.json lists every loaded scene")
        self.assertEqual(scenes["min_clear_share"], 0.6)
        self.assertEqual(scenes["grid"]["crs"], "EPSG:3301")
        self.assertEqual(scenes["grid"]["resolution"], 10)
        self.assertEqual(scenes["grid"]["transform"], list(composite["transform"])[:6])
        self.assertEqual(scenes["grid"].get("shape"), list(composite["data"].shape[1:]),
                         "scenes.json records the grid's shape")
        self.assertEqual(scenes["min_observations"], MIN_OBSERVATIONS)

    def test_handoff_files_hold_the_grid_nan_nodata_count_and_scenes(self):
        items, counts = handoff_items()
        result, files = run_handoff(items)
        self.assertEqual(len(result["load_calls"]), 2, "both coefficient groups were loaded")
        self.check(items, counts, files)

    def check_share(self, files):
        """2024 is clear in 2 of 9 pixels: it is listed with its share, and nothing uses it."""
        import numpy as np

        scenes = files["scenes.json"]["scenes"]
        self.assertEqual([scene["clear_share"] for scene in scenes], HANDOFF_SHARES[:4] + [0.2222],
                         "scenes.json records each scene's clear-pixel share")
        self.assertEqual([scene["used"] for scene in scenes], [True] * 4 + [False],
                         "scenes.json says which scenes the composite used")
        # The oracle without 2024: (2, 0) and (2, 1) were clear in it; rows 0 and 1 were not.
        np.testing.assert_array_equal(np.ma.getdata(files["clear_count.tif"]["data"][0]),
                                      [[4, 4, 4], [4, 0, 4], [4, 4, 2]],
                                      err_msg="a scene below the minimum clear-pixel share was used")
        red = files["composite.tif"]["data"][BANDS.index("red")]
        self.assertAlmostEqual(float(red[0, 0]), 0.05, places=6, msg="median of 0.1, 0.1, 0 and 0")

    def test_a_scene_below_the_minimum_clear_share_is_listed_and_left_out(self):
        items, _ = handoff_items()
        pixels(items[4], "scl")[0:2, :] = 9  # 2024: rows 0 and 1 cloudy, and (2, 2) as before
        result, files = run_handoff(items)
        self.assertEqual(len(result["clean"].time), 4, "a scene below the minimum clear-pixel share was used")
        self.check_share(files)
        mutations = {
            "no scene left out": ((MASKING, (SHARE_FILTER, "pass")), "a scene below the minimum clear-pixel share"),
            "no share in scenes.json": ((HANDOFF, ('"clear_share": round(share, 4), ', "")),
                                        "'clear_share'"),
        }
        for name, ((section, change), message) in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaisesRegex((AssertionError, KeyError), message):
                    _, files = run_handoff(items, replace={section: change})
                    self.check_share(files)

    def test_no_scene_above_the_minimum_stops_and_lists_the_shares(self):
        """#331: with every scene below the minimum, the masking block names the cause and
        each scene's share, not a reduction over an empty time axis."""
        items, _ = handoff_items()
        for item in items:
            pixels(item, "scl")[0:2, :] = 9  # rows 0 and 1 cloudy: 3 of 9 clear, then 2 of 9
        shares = "2020-07-10 0.33, 2021-07-10 0.33, 2022-07-10 0.22, 2023-07-10 0.22, 2024-07-10 0.22"
        stopped = re.escape(f"no scene has a clear-pixel share of at least 0.6: {shares}")
        with self.assertRaisesRegex(ValueError, f"^{stopped}$"):
            run_snippets(items)
        with self.subTest(mutation="no stop"):
            with self.assertRaises(ValueError) as caught:
                run_snippets(items, replace={MASKING: (ALL_BELOW, "if False:")})
            self.assertNotRegex(str(caught.exception), "clear-pixel share",
                                "without the stop the cause is not named")

    def test_each_mutation_fails(self):
        mutations = {
            "no NaN NoData on the composite": ((COMPOSITE_NODATA, "pass"), "composite NoData is None, not NaN"),
            "count not written": ((COUNT_WRITE, "pass"), "clear_count.tif missing"),
            "scene list from the last group only": ((EVERY_GROUP, "for item in group"),
                                                    "scenes.json lists every loaded scene"),
        }
        items, counts = handoff_items()
        for name, (change, message) in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaisesRegex(AssertionError, message):
                    _, files = run_handoff(items, replace={HANDOFF: change})
                    self.check(items, counts, files)


SOLAR_DAY = 'groupby="solar_day", '
LOAD_NODATA = "nodata=0, "
SCENE_GAP = "if later - earlier < MIN_SCENE_GAP:"
PAD = 'method="pad",\n                                  tolerance=MIN_SCENE_GAP)'


def tiles_of_one_day():
    """Three days of the Planetary Computer catalog. On the first, the area crosses a tile
    boundary: one tile holds the top-left 2 x 2 pixels (4 of 9), the other the rest (5 of 9),
    30 s later. Outside its tile an item holds NoData (DN 0) and SCL class 0. The other two
    days are one item each covering the area."""
    import datetime as dt
    import numpy as np

    catalog = "planetary-computer sentinel-2-l2a"
    encoding = CATALOGS[catalog][1]
    first = np.zeros((3, 3), bool)
    first[:2, :2] = True
    items = []
    for name, when, inside in (
            ("tile a", dt.datetime(2023, 7, 10, 9, 30, 0, tzinfo=dt.timezone.utc), first),
            ("tile b", dt.datetime(2023, 7, 10, 9, 30, 30, tzinfo=dt.timezone.utc), ~first),
            ("day 2", dt.datetime(2023, 7, 20, 9, 30, tzinfo=dt.timezone.utc), np.ones((3, 3), bool)),
            ("day 3", dt.datetime(2023, 7, 30, 9, 30, tzinfo=dt.timezone.utc), np.ones((3, 3), bool))):
        surface = {band: np.where(inside, SURFACE.get(band, 0.30), np.nan) for band in BANDS}
        scl = np.where(inside, 4, 0)
        items.append(synthetic_item(name, when, encoding, surface, scl, ASSET_KEYS[catalog]))
    return items


@raster_tests
class TilesOfOneDayTests(unittest.TestCase):
    """The clear-pixel share is per time step of the whole grid: the two tiles of one pass
    must be one scene, or each falls below the minimum and the day is lost."""

    def check(self, result, files):
        import numpy as np

        self.assertEqual(len(result["clean"].time), 3, "the two tiles of one day are one scene")
        np.testing.assert_allclose(result["clear_share"].values, [1.0, 1.0, 1.0],
                                   err_msg="clear-pixel share per day")
        scenes = files["scenes.json"]["scenes"]
        self.assertEqual([(scene["id"], scene["clear_share"], scene["used"]) for scene in scenes],
                         [("tile a", 1.0, True), ("tile b", 1.0, True), ("day 2", 1.0, True), ("day 3", 1.0, True)],
                         "each tile is listed with its day's share")
        np.testing.assert_array_equal(np.ma.getdata(files["clear_count.tif"]["data"][0]), np.full((3, 3), 3),
                                      err_msg="clear observations per pixel")

    def test_the_tiles_of_one_day_are_one_scene(self):
        self.check(*run_handoff(tiles_of_one_day()))

    def test_each_mutation_fails(self):
        mutations = {
            # The tiles then are two scenes 30 s apart: the gap check stops the block.
            "one scene per tile": ((MASKING, (SOLAR_DAY, "")), "are one day in two parts"),
            # Planetary Computer items declare no NoData: tile a's DN 0 stays and tile b fills
            # nothing, so the day has 4 of 9 pixels clear and falls below the minimum.
            "no nodata in the load": ((MASKING, (LOAD_NODATA, "")), "the two tiles of one day are one scene"),
            "the tile's own time looked up": ((HANDOFF, (PAD, ")")), "not all values found in index 'time'"),
        }
        for name, ((section, change), message) in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaisesRegex((AssertionError, KeyError, ValueError), message):
                    self.check(*run_handoff(tiles_of_one_day(), replace={section: change}))
        with self.subTest(mutation="one scene per tile, no gap check"):
            with self.assertRaisesRegex(AssertionError, "the two tiles of one day are one scene"):
                self.check(*run_handoff(tiles_of_one_day(), replace={MASKING: [(SOLAR_DAY, ""), (SCENE_GAP, "if False:")]}))

    def test_an_item_without_a_scene_of_its_day_is_not_given_an_earlier_scene(self):
        """scene_entry looks back at most MIN_SCENE_GAP: an item ten days after the last scene
        has no scene, and gets an error, not that scene's share."""
        import datetime as dt

        later = SimpleNamespace(id="no scene", datetime=dt.datetime(2023, 8, 9, 9, 30, tzinfo=dt.timezone.utc))
        result, _ = run_handoff(tiles_of_one_day())
        with self.assertRaisesRegex(KeyError, "not all values found in index 'time'"):
            result["scene_entry"](later)
        with self.subTest(mutation="no tolerance"):
            result, _ = run_handoff(tiles_of_one_day(), replace={HANDOFF: ("tolerance=MIN_SCENE_GAP", "tolerance=None")})
            self.assertEqual(result["scene_entry"](later)["clear_share"], 1.0, "without it, day 3's share")

    def test_the_tiles_of_one_day_with_other_coefficients_stop_the_block(self):
        """Tile a declares baseline 03.00, tile b 05.10: two loads, two partial scenes of one day.
        Each falls below the minimum on its own, so the block stops and names both times."""
        items = tiles_of_one_day()
        items[0].properties["s2:processing_baseline"] = "03.00"  # tile a: no offset, as before 04.00
        for band in BANDS:
            digital = pixels(items[0], band)
            digital[digital > 0] -= 1000
        with self.assertRaisesRegex(ValueError, "scenes at 2023-07-10T09:30:00.* and 2023-07-10T09:30:30.* are one "
                                                "day in two parts: load its tiles together, with one scale and offset"):
            run_snippets(items)
        with self.subTest(mutation="no stop"):
            clean = run_snippets(items, replace={MASKING: (SCENE_GAP, "if False:")})["clean"]
            self.assertEqual(len(clean.time), 2, "without it the day is lost, silently")


@raster_tests
class SpecialistTaskTests(unittest.TestCase):
    """The tested prompts of evals/specialist-tasks/sentinel-2-analysis.yaml, graded on the
    handoff files. Every expected value comes from that file."""

    @classmethod
    def setUpClass(cls):
        cls.items, _ = handoff_items()
        _, cls.files = run_handoff(cls.items)

    def test_s2_masked_median_composite(self):
        import math
        import numpy as np

        expected = task("sentinel-2-analysis", "s2-masked-median-composite")["expected"]
        composite, scenes = self.files["composite.tif"], self.files["scenes.json"]
        self.assertTrue(math.isnan(expected["nodata"]))
        self.assertTrue(composite["nodata"] is not None and math.isnan(composite["nodata"]),
                        f"composite NoData is {composite['nodata']}, not NaN")
        self.assertEqual(composite["crs"].to_string(), expected["grid"]["crs"])
        self.assertEqual(composite["res"], (expected["grid"]["resolution"],) * 2)
        self.assertEqual(scenes["grid"]["crs"], expected["grid"]["crs"])
        self.assertEqual(scenes["grid"]["resolution"], expected["grid"]["resolution"])
        self.assertEqual(scenes["grid"].get("shape"), expected["grid"]["shape"], "the grid's rows and columns")
        self.assertEqual(scenes["min_observations"], expected["min_observations"])
        self.assertEqual(scenes["min_clear_share"], expected["min_clear_share"])
        data = composite["data"]
        for median in expected["median"]:
            row, col = median["pixel"]
            value = data[BANDS.index(median["band"]), row, col]
            with self.subTest(band=median["band"], pixel=median["pixel"]):
                self.assertIsNot(value, np.ma.masked, "a reflectance read back as NoData")
                np.testing.assert_allclose(float(value), median["value"], rtol=F32, atol=F32 / 10,
                                           err_msg=f"median {median['band']} at {row, col}")
        for row, col in expected["no_value_at"]:
            self.assertTrue(bool(data.mask[:, row, col].all()), f"pixel {row, col} has a value")
        np.testing.assert_array_equal(np.ma.getdata(self.files["clear_count.tif"]["data"][0]),
                                      expected["clear_count"], err_msg="clear observations per pixel")
        self.assertEqual(scenes["scenes"], expected["scenes"], "scene ids and acquisition times")

    def test_s2_too_few_clear_observations(self):
        import numpy as np

        expected = task("sentinel-2-analysis", "s2-too-few-clear-observations")["expected"]
        row, col = expected["pixel"]
        count = int(np.ma.getdata(self.files["clear_count.tif"]["data"][0])[row, col])
        self.assertEqual(count, expected["clear_count"])
        self.assertLess(count, expected["min_observations"])
        self.assertEqual(self.files["scenes.json"]["min_observations"], expected["min_observations"],
                         "the minimum is stated with the results")
        self.assertTrue(np.isnan(expected["value"]))
        data = self.files["composite.tif"]["data"]
        self.assertTrue(bool(data.mask[:, row, col].all()),
                        f"pixel {row, col} got a median from {count} clear observations")


# Sentinel-2 L2A Scene Classification Layer classes (ESA's L2A product definition):
# the ones the masking block must treat as not clear, and the ones it must keep.
NOT_CLEAR_CLASSES = {0: "no data", 1: "saturated or defective", 3: "cloud shadow", 8: "cloud, medium probability",
                     9: "cloud, high probability", 10: "thin cirrus"}
CLEAR_CLASSES = {2: "dark area pixels, or topographic shadows: the name depends on the baseline", 4: "vegetation", 5: "not vegetated", 6: "water", 7: "unclassified",
                 11: "snow or ice"}
NOT_CLEAR_LINE = "NOT_CLEAR = [0, 1, 3, 8, 9, 10]"


def scene_class_items():
    """One scene per SCL class 0..11, a day apart: the class at pixel (0, 0), vegetation elsewhere."""
    import datetime as dt
    import numpy as np

    items = []
    for code in range(12):
        surface = {band: np.full((3, 3), SURFACE.get(band, 0.30)) for band in BANDS}
        scl = np.full((3, 3), 4)
        scl[0, 0] = code
        when = dt.datetime(2023, 7, 1 + code, 9, 30, tzinfo=dt.timezone.utc)
        items.append(synthetic_item(f"class {code}", when, CATALOGS[WITH_OFFSET][1], surface, scl))
    return items


@raster_tests
class SceneClassTests(unittest.TestCase):
    """#324: the SCL classes the masking block treats as not clear, one class at a time."""

    def masked_by_class(self, replace=None):
        import numpy as np

        clean = run_snippets(scene_class_items(), sections=(REFLECTANCE, MASKING), replace=replace)["clean"]
        red = clean.red.compute().values[:, 0, 0]
        self.assertEqual(len(red), 12, "every scene is kept: one masked pixel of nine")
        return {code: bool(np.isnan(red[code])) for code in range(12)}

    def check(self, masked):
        for code, name in NOT_CLEAR_CLASSES.items():
            self.assertTrue(masked[code], f"SCL class {code} ({name}) left clear")
        for code, name in CLEAR_CLASSES.items():
            self.assertFalse(masked[code], f"SCL class {code} ({name}) masked")

    def test_each_scene_class_is_masked_or_kept(self):
        self.assertEqual(set(NOT_CLEAR_CLASSES) | set(CLEAR_CLASSES), set(range(12)))
        masked = self.masked_by_class()
        for code in range(12):
            with self.subTest(scl=code):
                self.assertEqual(masked[code], code in NOT_CLEAR_CLASSES)
        self.check(masked)

    def test_each_mutation_of_the_class_list_fails(self):
        mutations = {
            "class 3 dropped": ("[0, 1, 8, 9, 10]", "SCL class 3 \\(cloud shadow\\) left clear"),
            "class 8 dropped": ("[0, 1, 3, 9, 10]", "SCL class 8 \\(cloud, medium probability\\) left clear"),
            "classes 1 and 10 dropped": ("[0, 3, 8, 9]", "SCL class 1 \\(saturated or defective\\) left clear"),
            "class 0 dropped": ("[1, 3, 8, 9, 10]", "SCL class 0 \\(no data\\) left clear"),
            "class 9 dropped": ("[0, 1, 3, 8, 10]", "SCL class 9 \\(cloud, high probability\\) left clear"),
            "class 10 dropped": ("[0, 1, 3, 8, 9]", "SCL class 10 \\(thin cirrus\\) left clear"),
            "class 2 added": ("[0, 1, 2, 3, 8, 9, 10]", "SCL class 2 \\(dark area pixels.*\\) masked"),
            "class 11 added": ("[0, 1, 3, 8, 9, 10, 11]", "SCL class 11 \\(snow or ice\\) masked"),
        }
        for name, (classes, message) in mutations.items():
            with self.subTest(mutation=name):
                masked = self.masked_by_class({MASKING: (NOT_CLEAR_LINE, f"NOT_CLEAR = {classes}")})
                with self.assertRaisesRegex(AssertionError, message):
                    self.check(masked)


@raster_tests
class ProcessingIngestSnippetTests(unittest.TestCase):
    """processing.md's STAC-to-xarray block masks, converts, then composites."""

    def run_block(self, items):
        analytics = run_snippets(same_surface_pair(WITH_OFFSET), sections=(REFLECTANCE, MASKING, INDICES))
        block = located_block("STAC → xarray (the canonical satellite ingest pattern)", guide=PROCESSING)[1]
        self.assertEqual(block.count(WRITE), 1)
        for item in items:  # the block uses Planetary Computer keys
            self.assertEqual(item.asset_keys, PLANETARY_KEYS)
        load = fake_load("ns", [])
        search = SimpleNamespace(item_collection=lambda: items)
        client = SimpleNamespace(search=lambda **query: search)
        modules = {
            "pystac_client": SimpleNamespace(Client=SimpleNamespace(open=lambda *a, **k: client)),
            "planetary_computer": SimpleNamespace(sign_inplace=object()),
            "odc": SimpleNamespace(stac=SimpleNamespace(load=load)),
        }
        modules["odc.stac"] = modules["odc"].stac
        namespace = {"__name__": "__processing_reference__",
                     "reflectance_coefficients": analytics["reflectance_coefficients"],
                     "normalized_difference": analytics["normalized_difference"]}
        # Swap in only the stubbed names: patch.dict would also drop every module
        # that dask or xarray imports lazily inside the block, and the next test
        # would then get a second, inconsistent copy of them.
        saved = {name: sys.modules.get(name) for name in modules}
        sys.modules.update(modules)
        try:
            exec(compile(block.replace(WRITE, ""), f"{PROCESSING}:ingest", "exec"), namespace)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        return namespace

    def test_ndvi_is_computed_on_masked_reflectance(self):
        import numpy as np
        from numpy.testing import assert_allclose

        bright, dark = same_surface_pair("planetary-computer sentinel-2-l2a")[1], \
            same_surface_pair("planetary-computer sentinel-2-l2a", red=0.40, nir=0.30)[1]
        dark.datetime = dark.datetime.replace(day=31)
        pixels(bright, "scl")[...] = 9  # the scene with NDVI 0.5 is all cloud
        pixels(bright, "scl")[0, 0] = 4  # but one pixel
        result = self.run_block([bright, dark])
        expected = np.full((3, 3), (0.30 - 0.40) / (0.30 + 0.40))
        expected[0, 0] = 0.5
        assert_allclose(result["ndvi_max"].values, expected, rtol=F32)

    def test_zero_reflectance_is_not_masked_as_negative(self):
        """DN 1000 at offset -0.1 is reflectance 0; scaling first made it -7.45e-9."""
        import numpy as np

        item = same_surface_pair("planetary-computer sentinel-2-l2a")[1]  # baseline 05.10
        pixels(item, "red")[0, 0] = 1000
        result = self.run_block([item])
        self.assertEqual(float(result["ndvi_max"].values[0, 0]), 1.0)

    def test_items_with_different_offsets_are_refused(self):
        with self.assertRaisesRegex(ValueError, "too many values to unpack"):
            self.run_block(same_surface_pair("planetary-computer sentinel-2-l2a"))

    def test_a_missing_scene_class_is_not_clear(self):
        import numpy as np
        from numpy.testing import assert_allclose

        bright, dark = same_surface_pair("planetary-computer sentinel-2-l2a")[1], \
            same_surface_pair("planetary-computer sentinel-2-l2a", red=0.40, nir=0.30)[1]
        dark.datetime = dark.datetime.replace(day=31)
        scl = np.full((3, 3), np.nan, "float32")  # SCL missing for the NDVI 0.5 scene
        scl[0, 0] = 4
        bright.digital[bright.asset_keys["scl"]] = scl
        result = self.run_block([bright, dark])
        expected = np.full((3, 3), (0.30 - 0.40) / (0.30 + 0.40))
        expected[0, 0] = 0.5
        assert_allclose(result["ndvi_max"].values, expected, rtol=F32)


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

    def test_the_sign_test_rule_ships_and_the_clipping_catalog_is_in_the_registry(self):
        """#328: the rule ships; which catalog clipped, and when, is a dated registry note."""
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("A catalog may clip negative reflectance to a small positive value, and the sign "
                      "test cannot find those pixels there.", text)
        self.assertIn("use a collection that keeps negative values when very dark surfaces matter", text)
        note = " ".join(CATALOGUE_NOTE.read_text(encoding="utf-8").split())
        self.assertIn("Observed 2026-12-16", note)
        self.assertIn("Earth Search `sentinel-2-l2a` had clipped negative reflectance to 0.0001", note)

    def test_the_offset_flag_the_harness_fills_is_the_one_the_registry_note_records(self):
        """run_snippets fills the empty shipped tuple with OFFSET_FLAG: it must be the observed one."""
        note = " ".join(CATALOGUE_NOTE.read_text(encoding="utf-8").split())
        self.assertIn(f"`{OFFSET_FLAG}: true`", note,
                      f"{CATALOGUE_NOTE.name} does not record the flag the tests fill in")
        reflectance = python_block(REFLECTANCE)
        self.assertEqual(reflectance.count(OFFSET_TUPLE), 1, "the shipped tuple is empty, filled from a live item")
        self.assertEqual(reflectance.count(GUARD), 1)
        self.assertNotIn(OFFSET_FLAG, reflectance)
        self.assertEqual(reflectance.count(OTHER_TUPLE), 1, "other offset properties are listed by the reader")
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("`OFFSET_ALREADY_APPLIED` lists each flag: a property that says, true or false, whether the "
                      "pixels are already shifted.", text)
        self.assertIn('refuses an item with an unlisted offset property, and a listed flag whose value is not '
                      'true or false, such as the text "false".', text)

    def test_shipped_reference_masks_then_converts_then_composites(self):
        reflectance_at, reflectance = located_block(REFLECTANCE)
        masking_at, masking = located_block(MASKING)
        indices_at, indices = located_block(INDICES)
        reductions_at, reductions = located_block(REDUCTIONS)
        self.assertIn("def reflectance_coefficients(item, key):", reflectance)
        self.assertLess(masking.index(".where(clear_sky)"),
                        masking.index("+ offset / scale) * scale"), "mask, then convert")
        self.assertLess(masking.index(".where(ds[band] != 0)"),
                        masking.index("+ offset / scale) * scale"), "band NoData, then convert")
        self.assertIn("_polyfit_coefficients", reductions)
        self.assertNotIn("ds.", indices, "indices come from masked reflectance")
        self.assertLess(reflectance_at, masking_at)
        self.assertLess(masking_at, indices_at)
        self.assertLess(indices_at, reductions_at, "mask, convert, then composite")

    def test_the_not_clear_classes_ship_as_one_list(self):
        masking = python_block(MASKING)
        self.assertEqual(masking.count(NOT_CLEAR_LINE), 1, "the SCL classes that are not clear")
        self.assertEqual(masking.count("NOT_CLEAR ="), 1)
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("The list keeps class `2` (dark areas and shadows) as clear; exclude it too when shadow "
                      "matters.", text, "keeping class 2 is a choice the reference states")

    def test_the_tiles_of_one_day_are_loaded_as_one_scene(self):
        masking = python_block(MASKING)
        self.assertEqual(masking.count(SOLAR_DAY), 1)
        self.assertEqual(masking.count(LOAD_NODATA), 1)
        self.assertEqual(masking.count(SCENE_GAP), 1)
        self.assertLess(masking.index(SCENE_GAP), masking.index(ALL_BELOW), "one day in two loads stops first")
        self.assertEqual(python_block(HANDOFF).count(PAD), 1)
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        for needle in ('The block loads with `groupby="solar_day"`, so the tiles of one day are one scene.',
                       "It loads with `nodata=0`, so that another tile of that day fills a tile's NoData even "
                       "where the catalog declares no NoData.",
                       # odc-stac sorts each group by (time, id); test_raster_stack_review checks it.
                       "The loader orders the tiles of a day by time, then by item id, and fills each band, and the "
                       "SCL, on its own. Where the first tile has a band's NoData, or SCL class 0, and a later tile "
                       "has data, the pixel takes that band, or that class, from the later tile and keeps the first "
                       "tile's other values. Where both tiles have data, the first tile gives every band and the "
                       "class. This is sound because the "
                       "tiles of one day are one pass: one measurement, classified in each tile.",
                       "It assumes that one pass covers the whole area",
                       "It also assumes that the tiles of one day declare the same scale and offset: it loads each "
                       "set of coefficients apart, and stops when two scenes lie less than `MIN_SCENE_GAP` apart."):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_the_stop_below_the_minimum_clear_share_ships(self):
        masking = python_block(MASKING)
        self.assertLess(masking.index(ALL_BELOW), masking.index(SHARE_FILTER), "stop before the empty selection")
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("When no scene reaches the minimum, the block stops and lists each scene's share.", text)

    def test_handoff_outputs_follow_the_reductions(self):
        """#332: the handoff writes the composite, the count and the scene list, after the reductions."""
        reductions_at, _ = located_block(REDUCTIONS)
        handoff_at, handoff = located_block(HANDOFF)
        self.assertLess(reductions_at, handoff_at)
        for needle in (COMPOSITE_NODATA, COUNT_WRITE, EVERY_GROUP, '"scenes.json"', 'write_crs(grid["crs"])'):
            with self.subTest(needle=needle):
                self.assertIn(needle, handoff)
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("A later step starts from these files and does not calibrate them again.", text)

    def test_sentinel_sections_live_only_in_sentinel_2_imagery(self):
        """#324: one source of the Sentinel-2 method text; the generalist file links to it."""
        guide = GUIDE.read_text(encoding="utf-8")
        remote_sensing = REMOTE_SENSING.read_text(encoding="utf-8")
        for heading in (REFLECTANCE, MASKING, INDICES, REDUCTIONS):
            with self.subTest(heading=heading):
                self.assertTrue(f"\n### {heading}\n" in guide, f"{GUIDE.name} has no section {heading!r}")
                self.assertFalse(f"### {heading}\n" in remote_sensing,
                                 f"{REMOTE_SENSING.name} still holds the section {heading!r}")
        self.assertFalse("def reflectance_coefficients" in remote_sensing,
                         f"{REMOTE_SENSING.name} still holds a copy of the Sentinel-2 code")


if __name__ == "__main__":
    unittest.main()
