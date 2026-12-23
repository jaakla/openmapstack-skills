#!/usr/bin/env python3
"""Deterministic raster project fixture: zonal statistics, categorical
resampling, nodata handling and reprojection onto a declared grid.

Everything is synthetic and small, so each expected value in the eval cases
can be worked out by hand:

- elevation, 12 x 12 pixels of 10 m in EPSG:3301: ``100 + 20 * column + 10 * row``
  metres, with the first two rows of zone A set to nodata;
- three zones of 4 x 4 pixels on the diagonal (A, B, C);
- land cover, same grid: class 10 in columns 0-4, class 50 in columns 5-11,
  class 20 in rows 9-11.

``--break`` injects exactly one defect. Needs rasterio and numpy.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
import yaml
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds, transform_geom

DEFECTS = (
    "zones-shifted",
    "nodata-in-mean",
    "classes-bilinear",
    "nodata-dropped",
    "grid-shifted",
    "left-geographic",
    "slope-percent",
)

CRS = "EPSG:3301"
ORIGIN = (659000.0, 6474120.0)
PIXEL = 10.0
SIZE = 12
NODATA = -9999.0
CLASSES = [10, 20, 50]
ZONES = {"A": 0, "B": 4, "C": 8}  # first row and column of each 4 x 4 zone
AOI = [658900.0, 6473900.0, 659300.0, 6474300.0]


def write_raster(path: Path, data: np.ndarray, transform, *, crs: str = CRS, nodata: float | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff", "width": data.shape[1], "height": data.shape[0], "count": 1,
        "dtype": str(data.dtype), "crs": crs, "transform": transform,
    }
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data, 1)


def zone_polygon(first: int) -> dict:
    left = ORIGIN[0] + first * PIXEL
    top = ORIGIN[1] - first * PIXEL
    right, bottom = left + 4 * PIXEL, top - 4 * PIXEL
    return {"type": "Polygon",
            "coordinates": [[[left, top], [right, top], [right, bottom], [left, bottom], [left, top]]]}


def write_sources(root: Path) -> None:
    source = root / "data" / "source"
    transform = from_origin(*ORIGIN, PIXEL, PIXEL)
    rows, columns = np.indices((SIZE, SIZE))
    elevation = (100 + 20 * columns + 10 * rows).astype("float32")
    elevation[0:2, 0:4] = NODATA
    write_raster(source / "elevation.tif", elevation, transform, nodata=NODATA)

    landcover = np.full((SIZE, SIZE), 10, dtype="uint8")
    landcover[:, 5:] = 50
    landcover[9:, :] = 20
    write_raster(source / "landcover.tif", landcover, transform, nodata=0)

    # A geographic copy of the elevation grid, as a provider would publish it.
    west, south, east, north = transform_bounds(
        CRS, "EPSG:4326", ORIGIN[0], ORIGIN[1] - SIZE * PIXEL, ORIGIN[0] + SIZE * PIXEL, ORIGIN[1])
    step = 0.0001
    west, north = np.floor(west / step) * step - step, np.ceil(north / step) * step + step
    width = int(np.ceil((east - west) / step)) + 1
    height = int(np.ceil((north - south) / step)) + 1
    geographic = np.full((height, width), NODATA, dtype="float32")
    geographic_transform = from_origin(west, north, step, step)
    reproject(elevation, geographic, src_transform=transform, src_crs=CRS, src_nodata=NODATA,
              dst_transform=geographic_transform, dst_crs="EPSG:4326", dst_nodata=NODATA,
              resampling=Resampling.bilinear)
    write_raster(source / "elevation-wgs84.tif", geographic, geographic_transform, crs="EPSG:4326", nodata=NODATA)

    features = [{"type": "Feature", "properties": {"zone_id": zone}, "geometry": zone_polygon(first)}
                for zone, first in ZONES.items()]
    (source / "zones.geojson").write_text(json.dumps({
        "type": "FeatureCollection", "name": "zones",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3301"}},
        "features": features,
    }, indent=1), encoding="utf-8")


def zonal_statistics(root: Path, defect: str | None) -> None:
    with rasterio.open(root / "data/source/elevation.tif") as src:
        elevation, transform, nodata = src.read(1), src.transform, src.nodata
    if defect == "zones-shifted":
        # The zones are burned one pixel too far south: an off-by-one in the grid origin.
        transform = from_origin(ORIGIN[0], ORIGIN[1] + PIXEL, PIXEL, PIXEL)
    zones = json.loads((root / "data/source/zones.geojson").read_text(encoding="utf-8"))
    features = []
    for feature in zones["features"]:
        inside = geometry_mask([feature["geometry"]], out_shape=elevation.shape, transform=transform, invert=True)
        values = elevation[inside]
        if defect != "nodata-in-mean":
            values = values[values != nodata]
        features.append({
            "type": "Feature",
            "properties": {
                "zone_id": feature["properties"]["zone_id"],
                "pixel_count": int(values.size),
                "elev_mean_m": round(float(values.mean()), 3),
                "elev_min_m": round(float(values.min()), 3),
                "elev_max_m": round(float(values.max()), 3),
            },
            "geometry": transform_geom(CRS, "EPSG:4326", feature["geometry"], precision=7),
        })
    target = root / "data/derived/zone-elevation.geojson"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"type": "FeatureCollection", "name": "zone_elevation", "features": features},
                                 indent=1), encoding="utf-8")


def resample_landcover(root: Path, defect: str | None) -> None:
    with rasterio.open(root / "data/source/landcover.tif") as src:
        landcover, transform = src.read(1), src.transform
    coarse = np.zeros((SIZE // 3, SIZE // 3), dtype="uint8")
    coarse_transform = from_origin(*ORIGIN, 3 * PIXEL, 3 * PIXEL)
    method = Resampling.bilinear if defect == "classes-bilinear" else Resampling.nearest
    reproject(landcover, coarse, src_transform=transform, src_crs=CRS, src_nodata=0,
              dst_transform=coarse_transform, dst_crs=CRS, dst_nodata=0, resampling=method)
    write_raster(root / "data/derived/landcover-30m.tif", coarse, coarse_transform, nodata=0)


def slope(root: Path, defect: str | None) -> None:
    with rasterio.open(root / "data/source/elevation.tif") as src:
        elevation, transform, nodata = src.read(1).astype("float64"), src.transform, src.nodata
    elevation[elevation == nodata] = np.nan
    d_row, d_column = np.gradient(elevation, PIXEL)
    rise = np.hypot(d_row, d_column)
    values = rise * 100 if defect == "slope-percent" else np.degrees(np.arctan(rise))
    values = np.where(np.isnan(values), NODATA, values).astype("float32")
    write_raster(root / "data/derived/slope.tif", values, transform, nodata=NODATA)


def elevation_on_grid(root: Path, defect: str | None) -> None:
    with rasterio.open(root / "data/source/elevation-wgs84.tif") as src:
        geographic, transform, nodata = src.read(1), src.transform, src.nodata
    target = root / "data/derived/elevation-grid.tif"
    if defect == "left-geographic":
        write_raster(target, geographic, transform, crs="EPSG:4326", nodata=nodata)
        return
    origin = (ORIGIN[0] + PIXEL / 2, ORIGIN[1] - PIXEL / 2) if defect == "grid-shifted" else ORIGIN
    grid_transform = from_origin(*origin, PIXEL, PIXEL)
    gridded = np.full((SIZE, SIZE), NODATA, dtype="float32")
    reproject(geographic, gridded, src_transform=transform, src_crs="EPSG:4326", src_nodata=nodata,
              dst_transform=grid_transform, dst_crs=CRS, dst_nodata=NODATA, resampling=Resampling.bilinear)
    write_raster(target, gridded, grid_transform, nodata=None if defect == "nodata-dropped" else NODATA)


def raster_block(**fields) -> dict:
    block = {"crs": CRS, "grid": {"origin": list(ORIGIN), "resolution": [PIXEL, PIXEL]}}
    block.update(fields)
    return block


def source(dataset: str, path: str) -> dict:
    return {
        "provider": "OpenMapStack eval fixture",
        "dataset": dataset,
        "access": {"method": "local", "path": path, "retrieved_at": "2026-01-01T00:00:00Z"},
        "version": {"identifier": "synthetic-v1"},
        "license": {"name": "CC0-1.0", "url": "https://creativecommons.org/publicdomain/zero/1.0/"},
        "rationale": "Synthetic grid whose statistics can be worked out by hand.",
    }


def write_manifest(root: Path) -> None:
    project = {
        "schema": "openmapstack-project/v1",
        "project": {
            "id": "raster-fixture",
            "title": "Raster check fixture",
            "question": "Do zonal statistics, resampling, nodata and reprojection hold on a synthetic grid?",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "status": "validated",
            "aoi": {"bbox": AOI, "crs": CRS},
        },
        "interpretation": {
            "objective": "Synthetic raster verification fixture.",
            "assumptions": [{"id": "a1", "statement": "A pixel belongs to the zone that holds its centre.",
                             "rationale": "The zones are aligned to the grid, so no pixel is split."}],
        },
        "sources": {
            "elevation": source("Synthetic elevation, 10 m", "data/source/elevation.tif"),
            "elevation_wgs84": source("Synthetic elevation, geographic", "data/source/elevation-wgs84.tif"),
            "landcover": source("Synthetic land cover, 10 m", "data/source/landcover.tif"),
            "zones": source("Synthetic zones", "data/source/zones.geojson"),
        },
        "overrides": [],
        "processing": {
            "analysis_crs": CRS,
            "storage_crs": "EPSG:4326",
            "steps": [
                {"id": "zonal_statistics", "operation": "zonal statistics of elevation per zone",
                 "inputs": ["elevation", "zones"], "output": "zone_elevation", "crs": CRS},
                {"id": "resample_landcover", "operation": "resample classes to 30 m, nearest neighbour",
                 "inputs": ["landcover"], "output": "landcover_30m", "crs": CRS},
                {"id": "compute_slope", "operation": "slope in degrees from elevation",
                 "inputs": ["elevation"], "output": "slope", "crs": CRS},
                {"id": "reproject_elevation", "operation": "reproject onto the declared 10 m grid, bilinear",
                 "inputs": ["elevation_wgs84"], "output": "elevation_grid", "crs": CRS},
            ],
        },
        "outputs": {
            "zone_elevation": {
                "path": "data/derived/zone-elevation.geojson", "format": "GeoJSON (EPSG:4326)",
                "generated_by": "zonal_statistics",
            },
            "landcover_30m": {
                "path": "data/derived/landcover-30m.tif", "format": "GeoTIFF (EPSG:3301)", "kind": "raster",
                "generated_by": "resample_landcover",
                "raster": {**raster_block(nodata=0, dtype="uint8", units="class", value_range=[10, 50],
                                          classes=CLASSES),
                           "grid": {"origin": list(ORIGIN), "resolution": [3 * PIXEL, 3 * PIXEL]}},
            },
            "slope": {
                "path": "data/derived/slope.tif", "format": "GeoTIFF (EPSG:3301)", "kind": "raster",
                "generated_by": "compute_slope",
                "raster": raster_block(nodata=NODATA, dtype="float32", units="degree", value_range=[0, 90]),
            },
            "elevation_grid": {
                "path": "data/derived/elevation-grid.tif", "format": "GeoTIFF (EPSG:3301)", "kind": "raster",
                "generated_by": "reproject_elevation",
                "raster": raster_block(nodata=NODATA, dtype="float32", units="metre", value_range=[100, 430]),
            },
        },
        "validation": {"required": [], "domain_checks": []},
        "presentation": {
            "intent": "report",
            "primary_view": "report",
            "layout": {"type": "report"},
            "map": {
                "basemap": {"id": "osm", "kind": "raster-xyz",
                            "tiles": ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
                            "attribution": "OpenStreetMap"},
                "layer_groups": [],
                "layers": [],
            },
        },
        "warnings": [],
        "runtime": {"implementation": {"preferred_engine": "python", "pipeline": "pipeline.py"},
                    "environment": {"python": "3.12"}},
        "runs": {
            "latest": {
                "id": "run-1",
                "started_at": "2026-01-01T00:00:00Z",
                "completed_at": "2026-01-01T00:01:00Z",
                "status": "passed",
                "inputs_hash": "sha256:" + "0" * 64,
                "outputs_hash": "sha256:" + "0" * 64,
                "validation_report": "validation/latest-report.json",
            }
        },
    }
    (root / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False), encoding="utf-8")


def build_project(root: Path, defect: str | None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    write_sources(root)
    zonal_statistics(root, defect)
    resample_landcover(root, defect)
    slope(root, defect)
    elevation_on_grid(root, defect)
    write_manifest(root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--break", dest="defect", choices=DEFECTS, default=None)
    args = parser.parse_args()
    build_project(args.output, args.defect)


if __name__ == "__main__":
    main()
