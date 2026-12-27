"""Checks that a raster output is what `outputs.<name>.raster` declares.

`rerun.rasters_semantically_equal` shows that a raster is reproduced; these
checks show that it is the raster the project describes: its CRS, grid,
nodata value, data type, value range, class codes, extent and, where
declared, its cloud-optimized layout.

Every check takes the output's key and reads the declaration from
`project.yaml`. Every check needs `rasterio` (`openmapstack[raster]`) and is
`not_testable` without it, never `passed`.
"""

from __future__ import annotations

import math
import re
import struct
from pathlib import Path
from typing import Any

from . import AssertionResult, failed, get_in, load_project_yaml, not_testable, passed, project_root, warning

RASTER_SUFFIXES = (".tif", ".tiff")
RASTER_DTYPES = (
    "uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64",
    "float32", "float64",
)
RASTER_FIELDS = ("crs", "grid", "nodata", "dtype", "units", "value_range", "classes", "cog")
GRID_FIELDS = ("origin", "resolution")
FLOAT32_MAX = 3.4028234663852886e38
_EPSG = re.compile(r"\bEPSG:\s*(\d{4,6})\b", re.IGNORECASE)
# Default growth of the AOI on each side, as in geodata.layer_extent_within_aoi.
AOI_MARGIN = 0.5
# A COG larger than this on either side must be tiled and should hold overviews.
COG_UNTILED_LIMIT = 512

_READER_MISSING = (
    "rasterio could not be imported; install openmapstack[raster] (needs Python 3.12 or newer) "
    "to check raster outputs"
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_nodata(value: Any) -> float | None:
    """The declared nodata value as a float, or None when it is not one.

    YAML reads `.nan` as a float; the word `nan` is accepted too, spelled as
    the schema spells it."""
    if _is_number(value):
        return float(value)
    if value == "nan":
        return math.nan
    return None


def dtype_range(dtype: str) -> tuple[float, float] | None:
    """The finite values a dtype can store, or None for float64 and unknown names."""
    match = re.fullmatch(r"(u?)int(8|16|32|64)", dtype)
    if match:
        bits = int(match.group(2))
        return (0.0, float(2**bits - 1)) if match.group(1) else (float(-(2 ** (bits - 1))), float(2 ** (bits - 1) - 1))
    if dtype == "float32":
        return (-FLOAT32_MAX, FLOAT32_MAX)
    return None


def _unstorable(value: float, dtype: str) -> str | None:
    """Why a dtype cannot store a declared value, or None when it can."""
    integer = dtype.startswith(("int", "uint"))
    if math.isnan(value) or math.isinf(value):
        return "is not a number an integer type can store" if integer else None
    if integer and value != math.floor(value):
        return "is not a whole number"
    limits = dtype_range(dtype)
    # A float32 limit is often written with fewer digits than the stored value.
    slack = FLOAT32_MAX * 1e-7 if dtype == "float32" else 0.0
    if limits is not None and not limits[0] - slack <= value <= limits[1] + slack:
        return f"lies outside {dtype}"
    return None


def declaration_errors(key: str, output: dict[str, Any]) -> list[str]:
    """Rules for `outputs.<key>.raster` that both `validate` and the checks apply."""
    errors: list[str] = []
    block = output.get("raster")
    if output.get("kind") != "raster":
        if block is not None:
            errors.append(f"{key}.raster is only defined for kind: raster outputs")
        return errors
    path = output.get("path")
    if isinstance(path, str) and Path(path).suffix.lower() not in RASTER_SUFFIXES:
        errors.append(f"{key}.path must be a GeoTIFF ({' or '.join(RASTER_SUFFIXES)}) for kind: raster")
    if not isinstance(block, dict):
        errors.append(f"{key}.raster must declare crs, grid, nodata, dtype and units")
        return errors
    unknown = sorted(str(name) for name in block if name not in RASTER_FIELDS)
    if unknown:
        # A misspelt optional field would otherwise drop its check without a word.
        errors.append(f"{key}.raster has unknown field(s) {unknown}; known fields are {list(RASTER_FIELDS)}")
    crs = block.get("crs")
    if not isinstance(crs, str) or not crs.strip():
        errors.append(f"{key}.raster.crs must name the CRS of the file")
    else:
        stated, declared_code = _EPSG.search(str(output.get("format", ""))), _EPSG.fullmatch(crs.strip())
        if stated and declared_code and stated.group(1) != declared_code.group(1):
            errors.append(
                f"{key}.format names EPSG:{stated.group(1)} but {key}.raster.crs is EPSG:{declared_code.group(1)}")
    grid = block.get("grid")
    if isinstance(grid, dict):
        unknown_grid = sorted(str(name) for name in grid if name not in GRID_FIELDS)
        if unknown_grid:
            errors.append(f"{key}.raster.grid has unknown field(s) {unknown_grid}; known fields are {list(GRID_FIELDS)}")
    for name in ("origin", "resolution"):
        pair = grid.get(name) if isinstance(grid, dict) else None
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(_is_number(v) and math.isfinite(v) for v in pair)):
            errors.append(f"{key}.raster.grid.{name} must be two finite numbers")
        elif name == "resolution" and not all(v > 0 for v in pair):
            errors.append(f"{key}.raster.grid.resolution must be positive")
    nodata = parse_nodata(block.get("nodata"))
    if nodata is None:
        errors.append(f"{key}.raster.nodata must be a number or nan")
    dtype = block.get("dtype")
    if dtype not in RASTER_DTYPES:
        errors.append(f"{key}.raster.dtype must be one of {list(RASTER_DTYPES)}")
        dtype = None
    if nodata is not None and dtype is not None:
        reason = _unstorable(nodata, dtype)
        if reason:
            errors.append(f"{key}.raster.nodata {block.get('nodata')!r} {reason}, the declared dtype is {dtype}")
    units = block.get("units")
    if not isinstance(units, str) or not units.strip():
        errors.append(f"{key}.raster.units must name the unit of the pixel values")
    if "value_range" in block:
        value_range = block["value_range"]
        if (not isinstance(value_range, list) or len(value_range) != 2
                or not all(_is_number(v) and math.isfinite(v) for v in value_range)
                or value_range[0] > value_range[1]):
            errors.append(f"{key}.raster.value_range must be [min, max] with min <= max")
        elif dtype is not None:
            limits = dtype_range(dtype)
            if limits is not None and (value_range[0] < limits[0] or value_range[1] > limits[1]):
                errors.append(f"{key}.raster.value_range {value_range} reaches beyond what {dtype} can store")
    if "classes" in block:
        classes = block["classes"]
        if (not isinstance(classes, list) or not classes
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in classes)
                or len(set(classes)) != len(classes)):
            errors.append(f"{key}.raster.classes must list distinct integer class codes")
        elif not str(block.get("dtype", "")).startswith(("uint", "int")):
            errors.append(f"{key}.raster.classes needs an integer raster.dtype")
        else:
            limits = dtype_range(dtype) if dtype is not None else None
            if limits is not None:
                beyond = [v for v in classes if not limits[0] <= v <= limits[1]]
                if beyond:
                    errors.append(f"{key}.raster.classes {beyond} cannot be stored as {dtype}")
            value_range = block.get("value_range")
            if (isinstance(value_range, list) and len(value_range) == 2
                    and all(_is_number(v) and math.isfinite(v) for v in value_range)):
                outside = [v for v in classes if not value_range[0] <= v <= value_range[1]]
                if outside:
                    errors.append(f"{key}.raster.classes {outside} lie outside raster.value_range {value_range}")
            if nodata is not None and any(v == nodata for v in classes):
                errors.append(f"{key}.raster.classes must not list the nodata value {block.get('nodata')!r}")
    if "cog" in block and not isinstance(block["cog"], bool):
        errors.append(f"{key}.raster.cog must be true or false")
    return errors


class _Target:
    """A declared raster output, resolved, with rasterio loaded."""

    def __init__(self, project: dict[str, Any], output: str, spec: dict[str, Any], path: Path,
                 rasterio: Any, np: Any) -> None:
        self.project = project
        self.output = output
        self.spec = spec
        self.block: dict[str, Any] = spec["raster"]
        self.path = path
        self.rasterio = rasterio
        self.np = np


def _target(workspace: Path, output: str, project_dir: str) -> _Target | AssertionResult:
    project = load_project_yaml(workspace, project_dir)
    if project is None:
        return failed("project.yaml missing", code="manifest_missing")
    spec = get_in(project, "outputs", {}).get(output) if isinstance(get_in(project, "outputs"), dict) else None
    if not isinstance(spec, dict):
        return failed(f"outputs.{output} is not declared", code="output_undeclared")
    if spec.get("kind") != "raster":
        return failed(f"outputs.{output} is not declared kind: raster", code="raster_undeclared")
    errors = declaration_errors(output, spec)
    if errors:
        return failed("; ".join(errors), code="raster_declaration_invalid", errors=errors)
    root = project_root(workspace, project_dir).resolve()
    path = (root / spec["path"]).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return failed(f"outputs.{output}.path leaves the project", code="path_unsafe")
    if not path.is_file():
        return failed(f"{spec['path']} does not exist", code="file_missing")
    try:
        # rasterio first: a failed import must not leave numpy half-registered
        # for a caller that swaps sys.modules (numpy loads once per process).
        import rasterio
        import numpy as np
    except ImportError as exc:
        # A broken install (a missing shared library) is not "not installed": keep its message.
        return not_testable(f"{_READER_MISSING} ({exc})", code="raster_reader_missing")
    target = _Target(project, output, spec, path, rasterio, np)
    try:
        with rasterio.open(path) as src:
            driver = src.driver
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    if driver != "GTiff":
        # The suffix is a name; a PNG called slope.tif is not the declared output.
        return failed(f"{spec['path']} is a {driver} file, not a GeoTIFF", code="not_geotiff", driver=driver)
    return target


def _unreadable(target: _Target, exc: Exception) -> AssertionResult:
    return not_testable(
        f"could not read {target.spec['path']}: {type(exc).__name__}: {exc}", code="raster_unreadable"
    )


def _crs_label(crs: Any) -> str | None:
    if crs is None:
        return None
    return crs.to_string() or crs.to_wkt()


def _same_crs(left: Any, right: Any) -> bool:
    """Equal CRSs, also when one is WKT without authority codes."""
    if left == right:
        return True
    try:
        code = left.to_epsg()
        return code is not None and code == right.to_epsg()
    except Exception:  # noqa: BLE001
        return False


def crs_matches_declared(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """The raster file carries the CRS that `outputs.<output>.raster.crs` declares.

    Where the step that generates the output declares its own `crs` (the
    explicit CRS of a metric step), the file must be in that CRS as well, so a
    surface measured in one CRS cannot be delivered on the grid of another.
    A geographic file whose step declares no `crs` is a warning: its pixels are
    not a fixed length on the ground, and nothing says that is intended.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    declared = target.block["crs"].strip()
    CRS = target.rasterio.crs.CRS
    try:
        declared_crs = CRS.from_user_input(declared)
    except Exception as exc:  # noqa: BLE001 - rasterio raises its own CRSError
        return failed(f"raster.crs {declared!r} is not a recognized CRS: {exc}", code="raster_declaration_invalid")
    try:
        with target.rasterio.open(target.path) as src:
            actual = src.crs
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    if actual is None:
        return failed(f"{target.spec['path']} has no CRS; {declared} is declared", code="crs_missing",
                      declared=declared)
    if not _same_crs(declared_crs, actual):
        return failed(
            f"{target.spec['path']} is in {_crs_label(actual)}, not the declared {declared}",
            code="crs_mismatch", declared=declared, actual=_crs_label(actual),
        )
    step_id = target.spec.get("generated_by")
    steps = get_in(target.project, "processing.steps", []) or []
    step = next((s for s in steps if isinstance(s, dict) and s.get("id") == step_id), None)
    step_crs = step.get("crs") if isinstance(step, dict) else None
    if isinstance(step_crs, str) and step_crs.strip():
        try:
            same = _same_crs(CRS.from_user_input(step_crs.strip()), actual)
        except Exception as exc:  # noqa: BLE001
            return failed(f"step {step_id!r} declares crs {step_crs!r}, which is not a recognized CRS: {exc}",
                          code="raster_declaration_invalid")
        if not same:
            return failed(
                f"{target.spec['path']} is in {_crs_label(actual)}, but its step {step_id!r} "
                f"declares crs {step_crs.strip()}",
                code="crs_differs_from_step", step=step_id, step_crs=step_crs.strip(), actual=_crs_label(actual),
            )
    elif actual.is_geographic:
        return warning(
            f"{target.spec['path']} is in the declared {declared}, a geographic CRS, and its step "
            f"{step_id!r} declares no crs; declare the step's crs if a grid in degrees is intended",
            code="crs_geographic_step_undeclared", declared=declared, step=step_id,
        )
    return passed(f"{target.spec['path']} is in the declared {declared}")


def _close(actual: float, expected: float, tolerance: float) -> bool:
    return abs(actual - expected) <= tolerance


def grid_matches_declared(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """The raster's upper-left corner and pixel size are those of `raster.grid`.

    `origin` is the x and y of the upper-left corner of the upper-left pixel,
    and `resolution` the pixel width and height, all in CRS units. Both are
    compared within a millionth of a pixel. A rotated or sheared grid fails,
    and so does one stored south-up or mirrored: its first pixel is not the
    upper-left one, so the same numbers would describe another place.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    grid = target.block["grid"]
    origin = [float(v) for v in grid["origin"]]
    resolution = [float(v) for v in grid["resolution"]]
    try:
        with target.rasterio.open(target.path) as src:
            transform = src.transform
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    values = [transform.a, transform.b, transform.c, transform.d, transform.e, transform.f]
    if not all(math.isfinite(v) for v in values):
        return failed(f"{target.spec['path']} has a non-finite affine transform", code="grid_invalid",
                      transform=[str(v) for v in values])
    if transform.b != 0 or transform.d != 0:
        return failed(f"{target.spec['path']} has a rotated or sheared grid", code="grid_rotated",
                      transform=values)
    if transform.a <= 0 or transform.e >= 0:
        return failed(
            f"{target.spec['path']} is not stored north-up: pixel width {transform.a}, pixel height {transform.e} "
            "(x must grow and y must fall from the first pixel)",
            code="grid_not_north_up", transform=values,
        )
    actual_resolution = [transform.a, -transform.e]
    actual_origin = [transform.c, transform.f]
    evidence = {
        "declared": {"origin": origin, "resolution": resolution},
        "actual": {"origin": actual_origin, "resolution": actual_resolution},
    }
    if not all(_close(a, d, d * 1e-6) for a, d in zip(actual_resolution, resolution, strict=True)):
        return failed(
            f"{target.spec['path']} has resolution {actual_resolution}, not the declared {resolution}",
            code="grid_resolution_mismatch", **evidence,
        )
    if not all(_close(a, d, r * 1e-6) for a, d, r in zip(actual_origin, origin, resolution, strict=True)):
        return failed(
            f"{target.spec['path']} has origin {actual_origin}, not the declared {origin}",
            code="grid_origin_mismatch", **evidence,
        )
    return passed(f"{target.spec['path']} lies on the declared grid", **evidence)


def _nodata_label(value: float | None) -> Any:
    if value is None:
        return None
    return "nan" if math.isnan(value) else value


def nodata_matches_declared(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """Every band stores the nodata value that `raster.nodata` declares.

    A band without a nodata value fails: its missing cells cannot be told
    from measured ones. `nan` equals `nan`.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    declared = parse_nodata(target.block["nodata"])
    assert declared is not None  # declaration_errors has checked it
    try:
        with target.rasterio.open(target.path) as src:
            actual = list(src.nodatavals)
            dtypes = list(src.dtypes)
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    labels = [_nodata_label(v) for v in actual]
    missing = [index + 1 for index, value in enumerate(actual) if value is None]
    if missing:
        return failed(
            f"{target.spec['path']} has no nodata value in band(s) {missing}; {_nodata_label(declared)} is declared",
            code="nodata_missing", declared=_nodata_label(declared), actual=labels, bands=missing,
        )
    def same(value: float, dtype: str) -> bool:
        if math.isnan(value) or math.isnan(declared):
            return math.isnan(value) and math.isnan(declared)
        if value == declared:
            return True
        # A float32 file stores the nearest float32 to the number an author writes.
        if dtype == "float32" and abs(declared) <= FLOAT32_MAX * (1 + 1e-7):
            with target.np.errstate(over="ignore"):
                return bool(target.np.float32(value) == target.np.float32(declared))
        return False

    wrong = [index + 1 for index, value in enumerate(actual) if not same(value, dtypes[index])]
    if wrong:
        return failed(
            f"{target.spec['path']} has nodata {labels}, not the declared {_nodata_label(declared)}",
            code="nodata_mismatch", declared=_nodata_label(declared), actual=labels, bands=wrong,
        )
    return passed(f"{target.spec['path']} stores the declared nodata {_nodata_label(declared)}")


def dtype_matches_declared(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """Every band has the data type that `raster.dtype` declares."""
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    declared = target.block["dtype"]
    try:
        with target.rasterio.open(target.path) as src:
            actual = list(src.dtypes)
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    wrong = [index + 1 for index, value in enumerate(actual) if value != declared]
    if wrong:
        return failed(
            f"{target.spec['path']} has dtype {actual}, not the declared {declared}",
            code="dtype_mismatch", declared=declared, actual=actual, bands=wrong,
        )
    return passed(f"{target.spec['path']} has the declared dtype {declared}")


def values_within_declared_range(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """Every valid pixel lies in `raster.value_range`, both ends included.

    Pixels the file marks invalid (nodata or mask) are left out. A valid pixel
    that is NaN or infinite fails. A raster with no valid pixel is a warning:
    nothing is out of range, and nothing was measured either.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    if "value_range" not in target.block:
        return not_testable(f"outputs.{output}.raster.value_range is not declared", code="value_range_undeclared")
    low, high = (float(v) for v in target.block["value_range"])
    np = target.np
    valid_count = non_finite = outside = 0
    seen_min: float | None = None
    seen_max: float | None = None
    try:
        with target.rasterio.open(target.path) as src:
            for band in range(1, src.count + 1):
                for _, window in src.block_windows(band):
                    mask = src.read_masks(band, window=window) != 0
                    values = src.read(band, window=window)[mask]
                    if values.size == 0:
                        continue
                    valid_count += int(values.size)
                    if np.issubdtype(values.dtype, np.floating):
                        finite = np.isfinite(values)
                        non_finite += int(values.size - np.count_nonzero(finite))
                        values = values[finite]
                        if values.size == 0:
                            continue
                    outside += int(np.count_nonzero((values < low) | (values > high)))
                    block_min, block_max = float(values.min()), float(values.max())
                    seen_min = block_min if seen_min is None else min(seen_min, block_min)
                    seen_max = block_max if seen_max is None else max(seen_max, block_max)
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    evidence = {"declared": [low, high], "min": seen_min, "max": seen_max, "valid_pixels": valid_count}
    if valid_count == 0:
        return warning(f"{target.spec['path']} has no valid pixel", code="no_valid_pixels", **evidence)
    if non_finite:
        return failed(
            f"{target.spec['path']} has {non_finite} valid pixel(s) that are NaN or infinite",
            code="non_finite_values", non_finite_pixels=non_finite, **evidence,
        )
    if outside:
        return failed(
            f"{target.spec['path']} has {outside} pixel(s) outside the declared range [{low}, {high}] "
            f"(values span {seen_min} to {seen_max})",
            code="value_out_of_range", pixels_outside=outside, **evidence,
        )
    return passed(f"{target.spec['path']} values span {seen_min} to {seen_max}, inside [{low}, {high}]", **evidence)


def values_are_declared_classes(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """Every valid pixel of a categorical raster holds a code from `raster.classes`.

    A class raster resampled or reprojected with an averaging method holds
    codes that are no class at all, and they stay inside the value range.
    Pixels the file marks invalid are left out. The check does not show that
    each class is in the right place, nor that every declared class occurs.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    if "classes" not in target.block:
        return not_testable(f"outputs.{output}.raster.classes is not declared", code="classes_undeclared")
    declared = sorted(target.block["classes"])
    np = target.np
    counts: dict[int, int] = {}
    non_integer = 0
    try:
        with target.rasterio.open(target.path) as src:
            for band in range(1, src.count + 1):
                for _, window in src.block_windows(band):
                    mask = src.read_masks(band, window=window) != 0
                    values = src.read(band, window=window)[mask]
                    if values.size == 0:
                        continue
                    if not np.issubdtype(values.dtype, np.integer):
                        whole = np.isfinite(values) & (values == np.floor(values))
                        non_integer += int(values.size - np.count_nonzero(whole))
                        values = values[whole].astype("int64")
                    codes, code_counts = np.unique(values, return_counts=True)
                    for code, count in zip(codes.tolist(), code_counts.tolist(), strict=True):
                        counts[int(code)] = counts.get(int(code), 0) + int(count)
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    found = {str(code): counts[code] for code in sorted(counts)}
    evidence = {"declared": declared, "pixel_counts": found}
    if not counts and not non_integer:
        return warning(f"{target.spec['path']} has no valid pixel", code="no_valid_pixels", **evidence)
    undeclared = {str(code): counts[code] for code in sorted(counts) if code not in set(declared)}
    if undeclared or non_integer:
        parts = []
        if undeclared:
            parts.append(f"codes that are not declared classes: {sorted(int(c) for c in undeclared)}")
        if non_integer:
            parts.append(f"{non_integer} pixel(s) that are not whole numbers")
        return failed(
            f"{target.spec['path']} holds " + " and ".join(parts) + f"; declared classes are {declared}",
            code="undeclared_class_values", undeclared=undeclared, non_integer_pixels=non_integer, **evidence,
        )
    return passed(f"{target.spec['path']} holds only declared classes {sorted(counts)}", **evidence)


def extent_within_aoi(
    workspace: Path,
    output: str,
    margin: float = AOI_MARGIN,
    project_dir: str = ".",
) -> AssertionResult:
    """The raster's bounds lie inside the project's area of interest.

    `project.aoi` is grown by `margin` times its width and height on each side
    and transformed into the raster's CRS, so the raster's own coordinates are
    never pushed through a projection. The file's bounds are compared, not the
    extent of its valid pixels.
    """
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not math.isfinite(margin) or margin < 0:
        raise ValueError("margin must be a finite non-negative number")
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    from .geodata import aoi_bbox_errors

    aoi = get_in(target.project, "project.aoi")
    if not isinstance(aoi, dict):
        return not_testable("project.aoi is not declared", code="aoi_undeclared")
    bbox, aoi_crs = aoi.get("bbox"), aoi.get("crs")
    if aoi_bbox_errors(bbox) or not isinstance(aoi_crs, str) or not aoi_crs.strip():
        return failed("AOI needs bbox [minx, miny, maxx, maxy] with min < max and a crs",
                      code="aoi_invalid", aoi_bbox=bbox, aoi_crs=aoi_crs)
    minx, miny, maxx, maxy = (float(v) for v in bbox)
    grow_x, grow_y = (maxx - minx) * margin, (maxy - miny) * margin
    grown = (minx - grow_x, miny - grow_y, maxx + grow_x, maxy + grow_y)
    CRS = target.rasterio.crs.CRS
    try:
        source_crs = CRS.from_user_input(aoi_crs.strip())
    except Exception:  # noqa: BLE001
        return failed(f"AOI CRS is not recognized: {aoi_crs}", code="aoi_invalid", aoi_bbox=bbox, aoi_crs=aoi_crs)
    try:
        with target.rasterio.open(target.path) as src:
            raster_crs = src.crs
            bounds = src.bounds
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    if raster_crs is None:
        return not_testable(f"{target.spec['path']} has no CRS, so it cannot be placed", code="crs_missing")
    if source_crs.is_geographic:
        grown = (max(grown[0], -180.0), max(grown[1], -90.0), min(grown[2], 180.0), min(grown[3], 90.0))
    try:
        from rasterio.warp import transform_bounds

        allowed = transform_bounds(source_crs, raster_crs, *grown, densify_pts=21)
    except Exception as exc:  # noqa: BLE001
        return not_testable(f"could not transform the AOI into {_crs_label(raster_crs)}: {exc}",
                            code="aoi_transform_failed")
    if not all(math.isfinite(v) for v in allowed):
        return not_testable(f"the AOI has no finite bounds in {_crs_label(raster_crs)}", code="aoi_transform_failed")
    actual = [min(bounds.left, bounds.right), min(bounds.bottom, bounds.top),
              max(bounds.left, bounds.right), max(bounds.bottom, bounds.top)]
    evidence = {"raster_bounds": actual, "allowed_bounds": list(allowed), "crs": _crs_label(raster_crs),
                "margin": margin}
    disjoint = (actual[2] < allowed[0] or actual[0] > allowed[2] or actual[3] < allowed[1] or actual[1] > allowed[3])
    if disjoint:
        return failed(f"{target.spec['path']} lies wholly outside the area of interest",
                      code="outside_aoi", **evidence)
    inside = (actual[0] >= allowed[0] and actual[1] >= allowed[1]
              and actual[2] <= allowed[2] and actual[3] <= allowed[3])
    if not inside:
        return failed(f"{target.spec['path']} extends beyond the area of interest",
                      code="extent_exceeds_aoi", **evidence)
    return passed(f"{target.spec['path']} lies inside the area of interest", **evidence)


def value_at(
    workspace: Path,
    output: str,
    x: float,
    y: float,
    equals: Any,
    tolerance: float = 0.0,
    band: int = 1,
    project_dir: str = ".",
) -> AssertionResult:
    """The pixel that holds a map position stores a known value, or is nodata.

    `x` and `y` are in the raster's own CRS, so a raster whose values sit in
    the wrong place (not reprojected, shifted, flipped) fails although its
    header is right. `equals` is a number, compared within `tolerance`, or the
    word `nodata` for a pixel the file marks invalid. A known-answer check: it
    needs an independent source for the value.
    """
    def number(value: Any) -> bool:
        return _is_number(value) and math.isfinite(value)

    if not number(x) or not number(y):
        raise ValueError("x and y must be finite numbers")
    if not (equals == "nodata" or number(equals)):
        raise ValueError("equals must be a finite number or the word 'nodata'")
    if not number(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be a finite non-negative number")
    if isinstance(band, bool) or not isinstance(band, int) or band < 1:
        raise ValueError("band must be a positive integer")
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    try:
        with target.rasterio.open(target.path) as src:
            if band > src.count:
                return failed(f"{target.spec['path']} has {src.count} band(s), not band {band}",
                              code="band_missing", bands=src.count)
            # Pixel position in floating point first: a point far outside (metres
            # asked of a grid in degrees) overflows an integer index and could
            # wrap back into the raster.
            position_x, position_y = ~src.transform * (float(x), float(y))
            if not (math.isfinite(position_x) and math.isfinite(position_y)
                    and 0 <= position_x < src.width and 0 <= position_y < src.height):
                return failed(
                    f"({x}, {y}) lies outside {target.spec['path']}",
                    code="point_outside_raster", bounds=list(src.bounds),
                )
            row, column = int(math.floor(position_y)), int(math.floor(position_x))
            window = ((row, row + 1), (column, column + 1))
            valid = bool(src.read_masks(band, window=window)[0, 0])
            stored = src.read(band, window=window)[0, 0].item()
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    actual: Any = stored if valid else "nodata"
    if isinstance(actual, float) and not math.isfinite(actual):
        actual = str(actual)
    evidence = {"x": x, "y": y, "row": int(row), "column": int(column), "band": band,
                "expected": equals, "actual": actual, "tolerance": tolerance}
    if equals == "nodata" or actual == "nodata" or isinstance(actual, str):
        matches = equals == actual
    elif isinstance(actual, int) and isinstance(equals, int) and tolerance == 0:
        matches = actual == equals  # exact: 64-bit integers do not survive a float
    else:
        matches = abs(float(actual) - float(equals)) <= tolerance
    if not matches:
        margin = f" within {tolerance}" if tolerance and equals != "nodata" else ""
        return failed(
            f"{target.spec['path']} holds {actual} at ({x}, {y}), row {row} column {column}; expected {equals}{margin}",
            code="pixel_value_mismatch", **evidence,
        )
    return passed(f"{target.spec['path']} holds {actual} at ({x}, {y})", **evidence)


# -- cloud-optimized GeoTIFF layout -------------------------------------------

_TIFF_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4,
                    16: 8, 17: 8, 18: 8}
_TIFF_TYPE_FORMATS = {1: "B", 3: "H", 4: "I", 16: "Q", 18: "Q", 13: "I"}
_TAG_NEW_SUBFILE_TYPE, _TAG_WIDTH, _TAG_HEIGHT = 254, 256, 257
_TAG_STRIP_OFFSETS, _TAG_TILE_WIDTH, _TAG_TILE_OFFSETS = 273, 322, 324
_MAX_IFDS = 256


class _TiffError(ValueError):
    pass


def _read_ifds(path: Path) -> list[dict[str, Any]]:
    """The image file directories of a TIFF or BigTIFF, in file order.

    Each entry gives the directory's offset and end, its width and height,
    whether it is tiled, whether it is a mask, and the offset of its first
    data block that has one.
    """
    ifds: list[dict[str, Any]] = []
    with path.open("rb") as fh:
        head = fh.read(16)
        if len(head) < 8 or head[:2] not in (b"II", b"MM"):
            raise _TiffError("not a TIFF file")
        order = "<" if head[:2] == b"II" else ">"
        magic = struct.unpack(order + "H", head[2:4])[0]
        if magic == 42:
            big = False
            offset = struct.unpack(order + "I", head[4:8])[0]
        elif magic == 43 and len(head) == 16:
            big = True
            offset = struct.unpack(order + "Q", head[8:16])[0]
        else:
            raise _TiffError("not a TIFF file")
        count_format, count_size = ("Q", 8) if big else ("H", 2)
        entry_size, inline_size = (20, 8) if big else (12, 4)
        next_format, next_size = ("Q", 8) if big else ("I", 4)
        seen: set[int] = set()
        while offset:
            if offset in seen or len(ifds) >= _MAX_IFDS:
                raise _TiffError("the directory chain loops or is too long")
            seen.add(offset)
            fh.seek(offset)
            raw = fh.read(count_size)
            if len(raw) != count_size:
                raise _TiffError("a directory lies beyond the end of the file")
            entries = struct.unpack(order + count_format, raw)[0]
            body = fh.read(entries * entry_size + next_size)
            if len(body) != entries * entry_size + next_size:
                raise _TiffError("a directory lies beyond the end of the file")
            tags: dict[int, tuple[int, int, bytes]] = {}
            for index in range(entries):
                entry = body[index * entry_size:(index + 1) * entry_size]
                tag, kind = struct.unpack(order + "HH", entry[:4])
                count = struct.unpack(order + ("Q" if big else "I"), entry[4:4 + (8 if big else 4)])[0]
                tags[tag] = (kind, count, entry[-inline_size:])

            def first_values(tag: int, limit: int | None = None) -> list[int]:
                if tag not in tags:
                    return []
                kind, count, inline = tags[tag]
                if kind not in _TIFF_TYPE_FORMATS:
                    return []
                size = _TIFF_TYPE_SIZES[kind]
                wanted = count if limit is None else min(count, limit)
                if count * size <= inline_size:
                    data = inline[:wanted * size]
                else:
                    position = struct.unpack(order + ("Q" if big else "I"), inline)[0]
                    fh.seek(position)
                    data = fh.read(wanted * size)
                    if len(data) != wanted * size:
                        raise _TiffError("a tag's values lie beyond the end of the file")
                return list(struct.unpack(order + _TIFF_TYPE_FORMATS[kind] * wanted, data))

            width = (first_values(_TAG_WIDTH, 1) or [0])[0]
            height = (first_values(_TAG_HEIGHT, 1) or [0])[0]
            tiled = _TAG_TILE_WIDTH in tags
            block_offsets = first_values(_TAG_TILE_OFFSETS if tiled else _TAG_STRIP_OFFSETS)
            data_offsets = [value for value in block_offsets if value]
            subfile = (first_values(_TAG_NEW_SUBFILE_TYPE, 1) or [0])[0]
            ifds.append({
                "offset": offset,
                "end": offset + count_size + len(body),
                "width": width,
                "height": height,
                "tiled": tiled,
                "mask": bool(subfile & 4),
                "first_data": min(data_offsets) if data_offsets else None,
            })
            offset = struct.unpack(order + next_format, body[-next_size:])[0]
    if not ifds:
        raise _TiffError("the file holds no image directory")
    return ifds


def cog_valid(workspace: Path, output: str, project_dir: str = ".") -> AssertionResult:
    """A raster declared `raster.cog: true` is laid out as a cloud-optimized GeoTIFF.

    The file's directories are read directly. It fails when an image larger
    than 512 pixels on a side is not tiled, when an overview or mask directory
    lies after image data, when overviews are not ordered from large to small,
    or when the data of a smaller overview lies after the data of a larger
    level. A large image without overviews is a warning. Block leaders,
    trailers and the tile order inside one level are not inspected.
    """
    target = _target(workspace, output, project_dir)
    if isinstance(target, AssertionResult):
        return target
    if target.block.get("cog") is not True:
        return not_testable(f"outputs.{output}.raster.cog is not declared true", code="cog_undeclared")
    try:
        with target.rasterio.open(target.path) as src:
            driver = src.driver
            sidecars = [name for name in src.files[1:] if name.lower().endswith(".ovr")]
    except Exception as exc:  # noqa: BLE001
        return _unreadable(target, exc)
    if driver != "GTiff":
        return failed(f"{target.spec['path']} is a {driver} file, not a GeoTIFF", code="cog_invalid",
                      problems=[f"driver is {driver}"])
    try:
        ifds = _read_ifds(target.path)
    except (_TiffError, OSError, struct.error) as exc:
        return not_testable(f"could not read the TIFF directories of {target.spec['path']}: {exc}",
                            code="raster_unreadable")
    problems: list[str] = []
    main = ifds[0]
    images = [ifd for ifd in ifds if not ifd["mask"]]
    overviews = images[1:]
    large = main["width"] > COG_UNTILED_LIMIT or main["height"] > COG_UNTILED_LIMIT
    if main["mask"]:
        problems.append("the first directory is a mask, not the full-resolution image")
    if large and not main["tiled"]:
        problems.append(f"the image is {main['width']}x{main['height']} and is not tiled")
    if sidecars:
        problems.append("overviews are in a separate .ovr file")
    data_starts = [ifd["first_data"] for ifd in ifds if ifd["first_data"] is not None]
    first_data = min(data_starts) if data_starts else None
    if first_data is not None:
        late = [index for index, ifd in enumerate(ifds) if ifd["end"] > first_data]
        if late:
            problems.append(f"directory {late[0]} lies after the start of the image data")
    previous = main
    for index, overview in enumerate(overviews, start=1):
        if overview["width"] > previous["width"] or overview["height"] > previous["height"]:
            problems.append(f"overview {index} is larger than the level before it")
        if (overview["width"] > COG_UNTILED_LIMIT or overview["height"] > COG_UNTILED_LIMIT) and not overview["tiled"]:
            problems.append(f"overview {index} is not tiled")
        previous = overview
    # Data order: the smallest overview first, the full-resolution image last.
    levels = [ifd for ifd in images if ifd["first_data"] is not None]
    for larger, smaller in zip(levels, levels[1:]):
        if smaller["first_data"] > larger["first_data"]:
            problems.append(
                f"the data of the {smaller['width']}x{smaller['height']} level lies after "
                f"the data of the {larger['width']}x{larger['height']} level"
            )
    evidence = {
        "width": main["width"], "height": main["height"], "tiled": main["tiled"],
        "overviews": [[ifd["width"], ifd["height"]] for ifd in overviews],
    }
    if problems:
        return failed(f"{target.spec['path']} is not a valid COG: " + "; ".join(problems),
                      code="cog_invalid", problems=problems, **evidence)
    if large and not overviews:
        return warning(
            f"{target.spec['path']} is {main['width']}x{main['height']} and holds no overviews",
            code="cog_no_overviews", **evidence,
        )
    return passed(f"{target.spec['path']} is laid out as a COG", **evidence)
