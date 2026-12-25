"""Terrain slope per municipality, south of Tartu: a worked raster project.

One Copernicus DEM GLO-30 tile is reprojected onto a declared 30 m grid in
EPSG:3301, slope is measured there, and three municipalities are summarised.
Every number below comes from `project.yaml`; this file holds no thresholds
of its own.

STEP 1  Fetch the DEM tile and check both sources against their pinned hashes.
        Source: Copernicus DEM GLO-30 (ESA), public open-data bucket.
        Rationale: open, global, one small tile covers the three zones.
STEP 2  Reproject elevation onto the declared grid (bilinear).
        The tile is geographic: a degree of longitude is about half as long as
        a degree of latitude here, so slope measured on it would be wrong in
        both directions, by different factors.
STEP 3  Slope in degrees (Horn, 3 x 3 window) on the metric grid.
STEP 4  Burn the municipalities onto the same grid; outside them is nodata.
STEP 5  Zonal statistics from valid pixels only; write the table.
STEP 6  Write the slope raster as a cloud-optimized GeoTIFF, last.
STEP 7  Render the views, findings, delivery evidence and the run record.
"""

from __future__ import annotations

import base64
import csv
import datetime
import hashlib
import html
import http.client
import json
import os
import platform
import time
import urllib.error
import urllib.request
import warnings
import zipfile
from pathlib import Path
from urllib.parse import quote

import numpy as np
import rasterio
import rasterio.errors
import yaml
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds, transform_geom

from openmapstack.checks.delivery import evidence_matches
from openmapstack.credits import credit_payload, html_credits, qgis_credits
from openmapstack.delivery import metadata_json, targets, write_evidence
from openmapstack.findings import read_findings, write_findings
from openmapstack.integrity import (
    canonical_file_set_hash, declared_input_paths, declared_output_paths, file_inventory,
)

ROOT = Path(__file__).resolve().parent
NODATA = -9999.0
# Sequential ramp, light to dark; one colour per slope class in project.yaml.
RAMP = ["#ffffcc", "#c7e9b4", "#7fcdbb", "#41b6c4", "#2c7fb8", "#253494"]
# Stated in the findings so no reader takes the example for more than it is.
NOT_SHOWN = [
    "No hydrology: flow direction, accumulation, streams and watersheds are not derived.",
    "One area and one tile: nothing here shows that the figures transfer to steeper, coastal or urban terrain elsewhere.",
    "Slope only: aspect, curvature and slope length are not computed.",
    "No comparison with a bare-earth terrain model, so the share of slope that buildings and trees add is not measured.",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def download(url: str, path: Path, attempts: int = 4, wait_s: float = 5.0) -> None:
    """Fetch one file, trying again only when the connection fails.

    A connection that fails, times out or ends before the announced length is
    tried again. An answer from the server that is an error (404, 403, 500)
    is never retried: it says the source moved, was withdrawn or is broken,
    and this run should say so. A partial file is never left at `path`.
    """
    partial = path.with_suffix(path.suffix + ".part")
    try:
        for attempt in range(1, attempts + 1):
            try:
                with urllib.request.urlopen(url, timeout=300) as response, partial.open("wb") as out:
                    expected = response.headers.get("Content-Length") if response.headers else None
                    received = 0
                    while chunk := response.read(1024 * 1024):
                        out.write(chunk)
                        received += len(chunk)
                if expected is not None and received != int(expected):
                    # A connection closed early reads as a clean, short body.
                    raise ConnectionError(f"received {received} of {expected} bytes")
                partial.replace(path)
                return
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
                if attempt == attempts:
                    raise SystemExit(f"could not download {url} after {attempts} attempts: {error}") from error
                time.sleep(wait_s * attempt)
    finally:
        partial.unlink(missing_ok=True)


def pinned_source(project: dict, key: str) -> Path:
    """STEP 1 -- return a source file whose bytes match its pin, or stop.

    A source that is missing and has a URL is downloaded once. A hash that
    differs is never repaired: the publisher changed the data, and the result
    would no longer be the one this project describes.
    """
    source = project["sources"][key]
    pin = source["pin"]
    path = ROOT / pin["path"]
    if not path.is_file():
        if source["access"]["method"] != "https":
            raise SystemExit(f"{pin['path']} is missing and is not downloadable; restore it from the repository")
        path.parent.mkdir(parents=True, exist_ok=True)
        download(source["source_url"], path)
    actual = sha256(path)
    if actual != pin["sha256"]:
        raise SystemExit(
            f"source {key!r} changed: {pin['path']} is {actual}, pinned {pin['sha256']}. "
            "Review the new data and update the pin deliberately; do not rerun over it."
        )
    return path


def horn_slope_degrees(elevation: np.ndarray, pixel: float) -> np.ndarray:
    """STEP 3 -- Horn's slope from the eight neighbours; the outer ring is NaN."""
    z = elevation.astype("float64")
    slope = np.full(z.shape, np.nan)
    a, b, c = z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:]
    d, f = z[1:-1, :-2], z[1:-1, 2:]
    g, h, i = z[2:, :-2], z[2:, 1:-1], z[2:, 2:]
    dz_dx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8 * pixel)
    dz_dy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8 * pixel)
    slope[1:-1, 1:-1] = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    return slope


def require_zones_inside_grid(zones: list[dict], bounds: tuple[float, float, float, float], pixel: float) -> None:
    """Stop when a zone reaches the outer ring of the grid or beyond it.

    Horn has no slope in the outer ring, and a zone part outside the grid is
    not burned at all, so either would drop zone area from the statistics
    without a trace. `bounds` is left, bottom, right, top of the grid.
    """
    left, bottom, right, top = bounds
    for feature in zones:
        rings = feature["geometry"]["coordinates"]
        if feature["geometry"]["type"] == "MultiPolygon":
            rings = [ring for polygon in rings for ring in polygon]
        xs = [x for ring in rings for x, _ in ring]
        ys = [y for ring in rings for _, y in ring]
        if min(xs) < left + pixel or max(xs) > right - pixel or min(ys) < bottom + pixel or max(ys) > top - pixel:
            name = feature["properties"].get("ONIMI", "?")
            raise SystemExit(
                f"zone {name!r} is not at least one pixel inside the declared grid: "
                "enlarge the grid in project.yaml (origin and grid_size)")


def require_slope_for_zone_pixels(burned: np.ndarray, slope: np.ndarray) -> None:
    """Stop when a pixel that belongs to a zone has no slope."""
    lost = int(np.count_nonzero((burned > 0) & np.isnan(slope)))
    if lost:
        raise SystemExit(f"{lost} zone pixel(s) have no slope: the declared grid needs a margin around the zones")


def hex_rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def class_labels(breaks: list[float]) -> list[str]:
    labels = [f"{low:g}–{high:g}°" for low, high in zip(breaks, breaks[1:])]
    return [*labels, f"over {breaks[-1]:g}°"]


def slope_classes(slope: np.ndarray, breaks: list[float]) -> np.ndarray:
    """Class 1..n per pixel, 0 for nodata. A value on a break belongs to the
    class below it, as in a QGIS discrete colour ramp, so both views agree."""
    missing = (slope == NODATA) | np.isnan(slope)
    return np.where(missing, 0, np.digitize(slope, breaks[1:], right=True) + 1).astype("uint8")


def write_preview(path: Path, slope: np.ndarray, transform, crs: str, breaks: list[float]) -> list[list[float]]:
    """A picture of the slope classes for the web map: Web Mercator, RGBA,
    transparent where the raster is nodata. Returns its corner coordinates."""
    left, bottom, right, top = rasterio.transform.array_bounds(*slope.shape, transform)
    west, south, east, north = transform_bounds(crs, "EPSG:3857", left, bottom, right, top, densify_pts=21)
    width = slope.shape[1] // 2
    height = max(1, round(width * (north - south) / (east - west)))
    mercator = from_origin(west, north, (east - west) / width, (north - south) / height)
    classes = slope_classes(slope, breaks)
    warped = np.zeros((height, width), dtype="uint8")
    reproject(classes, warped, src_transform=transform, src_crs=crs, src_nodata=0,
              dst_transform=mercator, dst_crs="EPSG:3857", dst_nodata=0, resampling=Resampling.nearest)
    rgba = np.zeros((4, height, width), dtype="uint8")
    for index, colour in enumerate(RAMP[:len(breaks)], start=1):
        hit = warped == index
        for band, value in enumerate(hex_rgb(colour)):
            rgba[band][hit] = value
        rgba[3][hit] = 255
    with warnings.catch_warnings():
        # A PNG carries no georeferencing; the corners are returned instead.
        warnings.simplefilter("ignore", rasterio.errors.NotGeoreferencedWarning)
        with rasterio.open(path, "w", driver="PNG", width=width, height=height, count=4, dtype="uint8") as dst:
            dst.write(rgba)
    path.with_suffix(".png.aux.xml").unlink(missing_ok=True)
    w, s, e, n = transform_bounds("EPSG:3857", "EPSG:4326", west, south, east, north)
    return [[w, n], [e, n], [e, s], [w, s]]


def data_notices(project: dict) -> list[str]:
    """The notice each source's terms require wherever its data is shown."""
    return [" ".join(source["license"]["attribution"].split()) for source in project["sources"].values()]


def quoted_notices(project: dict) -> str:
    """The notices as separate quoted sentences: one of them holds a semicolon."""
    return " ".join(f"“{notice}.”" for notice in data_notices(project))


def qgis_project(project: dict, target: dict, credits: dict, breaks: list[float], qgz: Path,
                 extent: tuple[float, float, float, float]) -> None:
    """The QGIS view reads the COG itself, with the same classes and colours.

    Layer ids end in `_layer`: QGIS 3.44 replaces a bare one-word id such as
    `slope` with a generated one when it opens the project, and the layer tree,
    which still names the old id, then shows no layers.
    """
    crs = ('<spatialrefsys><authid>EPSG:3301</authid><srid>3301</srid><description>Estonian Coordinate System of 1997</description>'
           '<proj4>+proj=lcc +lat_0=57.5175539305556 +lon_0=24 +lat_1=59.3333333333333 +lat_2=58 +x_0=500000 +y_0=6375000 '
           '+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs</proj4><geographicflag>false</geographicflag></spatialrefsys>')
    wgs84 = ('<spatialrefsys><authid>EPSG:4326</authid><srid>4326</srid><description>WGS 84</description>'
             '<proj4>+proj=longlat +datum=WGS84 +no_defs</proj4><geographicflag>true</geographicflag></spatialrefsys>')
    labels = class_labels(breaks)
    uppers = [*breaks[1:], 90]
    items = "".join(
        f'<item value="{upper:g}" label="{html.escape(label)}" color="{colour}" alpha="255"/>'
        for upper, label, colour in zip(uppers, labels, RAMP)
    )
    outputs = project["outputs"]
    findings_path = ROOT / outputs[project["findings"]["output"]]["path"]
    findings_relative = Path(os.path.relpath(findings_path, qgz.parent)).as_posix()
    providers = "; ".join(f"{s['provider']} ({s['license']['name']})" for s in project["sources"].values())
    limits = " ".join(w["statement"] for w in project.get("warnings") or [])
    assumptions = " ".join(f"{a['statement']} {a['rationale']}" for a in project["interpretation"]["assumptions"])
    notices = data_notices(project)
    abstract = (f"Sources: {providers}. Data notices: {quoted_notices(project)} Assumptions: {assumptions} "
                f"Limits: {limits} Findings: {findings_relative} (relative to this QGIS project).")
    # QGIS keeps rights per layer (Layer Properties, Metadata); the project's
    # own metadata has no such field, so the abstract carries the notices too.
    rights = ("<resourceMetadata>" + "".join(f"<rights>{html.escape(notice)}</rights>" for notice in notices)
              + "</resourceMetadata>")
    opacity = next(l for l in project["presentation"]["map"]["layers"] if l["source"] == "slope")["style"]["opacity"]
    xmin, ymin, xmax, ymax = extent
    groups = {g["id"]: g["title"] for g in project["presentation"]["map"]["layer_groups"]}
    tree = "".join(
        f'<layer-tree-group name="{html.escape(groups[layer["group"]])}" expanded="1" checked="Qt::Checked">'
        f'<layer-tree-layer id="{layer["source"]}_layer" name="{html.escape(layer["title"])}" checked="Qt::Checked" expanded="1"/>'
        '</layer-tree-group>'
        # QGIS paints the first tree entry on top; the manifest lists the
        # result first, so the tree is written in reverse: boundaries over slope.
        for layer in reversed(project["presentation"]["map"]["layers"])
    )
    metadata = metadata_json(ROOT, project, target)
    xml = f'''<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.44.0" projectname="{html.escape(project["project"]["title"])}">
<title>{html.escape(project["project"]["title"])}</title>
<projectCrs>{crs}</projectCrs>
<properties><SpatialRefSys><ProjectionsEnabled type="int">1</ProjectionsEnabled></SpatialRefSys>
<CopyrightLabel><Enabled type="bool">true</Enabled><Label type="QString">{html.escape(" · ".join(notices))}</Label><Placement type="int">2</Placement><MarginH type="int">1</MarginH><MarginV type="int">1</MarginV></CopyrightLabel></properties>
<customproperties><property key="openmapstack.delivery" value="{html.escape(metadata, quote=True)}"/></customproperties>
<projectMetadata><title>{html.escape(project["project"]["title"])}</title><abstract>{html.escape(abstract)}</abstract>
<author>{html.escape(project["project"]["author"]["name"])}</author>
<links><link name="Findings" type="WWW:LINK" url="{html.escape(quote(findings_relative, safe="/.-_"), quote=True)}" description="Pipeline-generated findings, relative to this QGIS project" format="Markdown" mimeType="text/markdown"/></links></projectMetadata>
<layer-tree-group name="">{tree}</layer-tree-group>
<mapcanvas name="theMapCanvas"><units>meters</units><extent><xmin>{xmin:.3f}</xmin><ymin>{ymin:.3f}</ymin><xmax>{xmax:.3f}</xmax><ymax>{ymax:.3f}</ymax></extent><destinationsrs>{crs}</destinationsrs></mapcanvas>
<projectlayers>
<maplayer type="vector" geometry="Polygon"><id>zones_layer</id><layername>{html.escape(next(l["title"] for l in project["presentation"]["map"]["layers"] if l["source"] == "zones"))}</layername>
<datasource>./{outputs["zones"]["path"]}</datasource><provider encoding="UTF-8">ogr</provider><srs>{wgs84}</srs>
<renderer-v2 type="singleSymbol" symbollevels="0" enableorderby="0"><symbols><symbol name="0" type="fill" alpha="1"><layer class="SimpleFill" enabled="1" pass="0"><Option type="Map">
<Option name="style" value="no" type="QString"/><Option name="outline_color" value="22,32,42,255" type="QString"/><Option name="outline_width" value="0.6" type="QString"/><Option name="outline_style" value="solid" type="QString"/>
</Option></layer></symbol></symbols></renderer-v2>
<labeling type="simple"><settings><text-style fieldName="zone_name" fontSize="9" textColor="22,32,42,255"><text-buffer bufferDraw="1" bufferSize="1" bufferColor="255,255,255,255"/></text-style><placement placement="1"/></settings></labeling>
{rights}</maplayer>
<maplayer type="raster"><id>slope_layer</id><layername>{html.escape(next(l["title"] for l in project["presentation"]["map"]["layers"] if l["source"] == "slope"))}</layername>
<datasource>./{outputs["slope"]["path"]}</datasource><provider>gdal</provider><srs>{crs}</srs>
<noData><noDataList bandNo="1" useSrcNoData="1"/></noData>
<pipe><provider><resampling enabled="false" zoomedInResamplingMethod="nearestNeighbour" zoomedOutResamplingMethod="nearestNeighbour" maxOversampling="2"/></provider>
<rasterrenderer type="singlebandpseudocolor" band="1" opacity="{opacity:g}" alphaBand="-1" classificationMin="0" classificationMax="90" nodataColor="">
<rasterTransparency/><rastershader><colorrampshader colorRampType="DISCRETE" classificationMode="1" clip="0" minimumValue="0" maximumValue="90" labelPrecision="0">{items}</colorrampshader></rastershader>
</rasterrenderer><brightnesscontrast brightness="0" contrast="0" gamma="1"/><huesaturation/><rasterresampler maxOversampling="2"/></pipe>
<blendMode>0</blendMode>{rights}</maplayer>
</projectlayers>
</qgis>'''
    xml = qgis_credits(xml, credits)
    with zipfile.ZipFile(qgz, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("project.qgs", date_time=(2026, 12, 23, 0, 0, 0)), xml)


def dashboard(project: dict, target: dict, credits: dict, app_data: dict, path: Path) -> None:
    page = (ROOT / "dashboard-template.html").read_text(encoding="utf-8")
    payload = json.dumps(app_data, ensure_ascii=False).replace("</", "<\\/")
    for marker, value in (
        ("__TITLE__", html.escape(project["project"]["title"])),
        ("__CREDITS_HTML__", html_credits(credits)),
        ("__NOTICES_HTML__", "".join(f"<p>{html.escape(notice)}</p>" for notice in data_notices(project))),
        ("__VIEW_METADATA__", metadata_json(ROOT, project, target)),
        ("__TABLE_DOWNLOAD__", html.escape(quote(app_data["table"]["download"], safe="/.-_"), quote=True)),
        ("__APP_DATA_JSON__", payload),
    ):
        page = page.replace(marker, value)
    path.write_text(page, encoding="utf-8")


def main() -> None:
    project = yaml.safe_load((ROOT / "project.yaml").read_text(encoding="utf-8"))
    started = datetime.datetime.now(datetime.timezone.utc)
    steps = {step["id"]: step for step in project["processing"]["steps"]}
    outputs = project["outputs"]
    declared = outputs["slope"]["raster"]
    crs = project["processing"]["analysis_crs"]
    pixel = float(declared["grid"]["resolution"][0])
    left, top = (float(v) for v in declared["grid"]["origin"])
    width, height = steps["reproject_elevation"]["grid_size"]
    grid = from_origin(left, top, pixel, pixel)
    breaks = [float(v) for v in steps["render_views"]["slope_class_breaks_deg"]]
    steep = float(steps["zonal_statistics"]["steep_threshold_deg"])

    # STEP 1
    dem_path = pinned_source(project, "elevation")
    zones_path = pinned_source(project, "municipalities")

    # STEP 2 -- elevation on the declared metric grid.
    elevation = np.full((height, width), np.nan, dtype="float32")
    with rasterio.open(dem_path) as dem:
        reproject(rasterio.band(dem, 1), elevation, dst_transform=grid, dst_crs=crs, dst_nodata=np.nan,
                  resampling=Resampling[steps["reproject_elevation"]["resampling"]])
    if np.isnan(elevation).any():
        raise SystemExit("the declared grid reaches beyond the DEM tile; shrink the grid or add a tile")

    # STEP 3
    slope = horn_slope_degrees(elevation, pixel)

    # STEP 4 -- one integer per zone; a pixel belongs to the zone holding its centre.
    zones = json.loads(zones_path.read_text(encoding="utf-8"))["features"]
    zones.sort(key=lambda feature: feature["properties"]["OKOOD"])
    require_zones_inside_grid(zones, (left, top - height * pixel, left + width * pixel, top), pixel)
    burned = rasterize([(feature["geometry"], index) for index, feature in enumerate(zones, start=1)],
                       out_shape=slope.shape, transform=grid, fill=0, dtype="uint8")
    require_slope_for_zone_pixels(burned, slope)
    slope[burned == 0] = np.nan

    # STEP 5 -- statistics from valid pixels only.
    rows, features = [], []
    for index, feature in enumerate(zones, start=1):
        values = slope[(burned == index) & ~np.isnan(slope)]
        row = {
            "zone_id": feature["properties"]["OKOOD"],
            "zone_name": feature["properties"]["ONIMI"],
            "valid_pixels": int(values.size),
            "area_km2": round(values.size * pixel * pixel / 1e6, 2),
            "slope_mean_deg": round(float(values.mean()), 2),
            "slope_median_deg": round(float(np.median(values)), 2),
            "slope_p90_deg": round(float(np.percentile(values, 90)), 2),
            "steep_share_pct": round(float((values > steep).mean() * 100), 2),
        }
        rows.append(row)
        features.append({"type": "Feature", "properties": row,
                         "geometry": transform_geom(crs, "EPSG:4326", feature["geometry"], precision=6)})
    table = ROOT / outputs["zone_slope"]["path"]
    table.parent.mkdir(parents=True, exist_ok=True)
    with table.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (ROOT / outputs["zones"]["path"]).write_text(
        json.dumps({"type": "FeatureCollection", "name": "zones", "features": features}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    # STEP 6 -- the COG is written once, complete, and never edited afterwards.
    stored = np.where(np.isnan(slope), NODATA, slope).astype(declared["dtype"])
    slope_path = ROOT / outputs["slope"]["path"]
    with rasterio.open(slope_path, "w", driver="COG", width=width, height=height, count=1, dtype=declared["dtype"],
                       crs=crs, transform=grid, nodata=NODATA, compress="DEFLATE", blocksize=512,
                       overview_resampling="average") as dst:
        dst.write(stored, 1)
        dst.set_band_unit(1, declared["units"])
        dst.set_band_description(1, "slope")
        # The raster is the adapted data itself; it keeps its notices when it leaves the project.
        dst.update_tags(TIFFTAG_COPYRIGHT=" | ".join(data_notices(project)))

    # STEP 7 -- views, findings, evidence, run record.
    corners = write_preview(ROOT / outputs["slope_preview"]["path"], stored, grid, crs, breaks)
    valid = stored[stored != NODATA]
    steepest = max(rows, key=lambda row: row["slope_mean_deg"])
    flattest = min(rows, key=lambda row: row["slope_mean_deg"])
    answer = (f"{steepest['zone_name']} has the steepest terrain surface of the three: a mean slope of "
              f"{steepest['slope_mean_deg']}°, with {steepest['steep_share_pct']}% of its area steeper than {steep:g}°. "
              f"{flattest['zone_name']} is the flattest at {flattest['slope_mean_deg']}°.")
    checks = [
        {"id": "sources_match_pins", "status": "passed"},
        {"id": "grid_inside_tile", "status": "passed"},
        {"id": "slope_in_range", "status": "passed" if valid.min() >= 0 and valid.max() <= 90 else "failed"},
        {"id": "every_zone_has_pixels", "status": "passed" if all(r["valid_pixels"] for r in rows) else "failed"},
        {"id": "zone_pixels_sum_to_raster",
         "status": "passed" if sum(r["valid_pixels"] for r in rows) == int(valid.size) else "failed"},
        {"id": "no_zone_pixel_without_slope",
         "status": "passed" if int(valid.size) == int(np.count_nonzero(burned)) else "failed"},
    ]
    run_id = started.strftime("run-%Y%m%d-%H%M%S")
    status = "failed" if any(check["status"] == "failed" for check in checks) else "passed"
    report = {"run_id": run_id, "status": status, "checks": checks}
    limitations = [warning["statement"] for warning in project.get("warnings") or []] + NOT_SHOWN
    write_findings(ROOT, project, report=report,
                   scope="the three municipalities Kambja, Nõo and Tartu, as bounded on "
                         + project["sources"]["municipalities"]["version"]["published_at"],
                   findings=[{"id": "steepest_zone",
                              "statement": answer + " Data notices: " + quoted_notices(project),
                              "evidence": ["zone_slope", "slope"], "limitations": limitations}])
    completed = datetime.datetime.now(datetime.timezone.utc).isoformat()
    credits = credit_payload(project, completed_at=completed)
    labels = class_labels(breaks)
    preview_bytes = (ROOT / outputs["slope_preview"]["path"]).read_bytes()
    layers = {layer["source"]: layer for layer in project["presentation"]["map"]["layers"]}
    west, south, east, north = project["project"]["aoi"]["bbox"]
    view_table = project["presentation"]["tables"][0]
    app_data = {
        "summary": answer,
        "metrics": [{"id": row["zone_id"], "label": f"{row['zone_name']} · mean slope",
                     "value": f"{row['slope_mean_deg']:.2f}°"} for row in rows],
        "basemap": project["presentation"]["map"]["basemap"],
        "bounds": [[west, south], [east, north]],
        "layer_groups": [{**group, "color": {"result": RAMP[3], "zones": "#16202a"}[group["id"]]}
                         for group in project["presentation"]["map"]["layer_groups"]],
        "layers": [
            {"id": "slope", "group": layers["slope"]["group"], "title": layers["slope"]["title"],
             "image": {"url": "data:image/png;base64," + base64.b64encode(preview_bytes).decode("ascii"),
                       "coordinates": corners},
             "opacity": layers["slope"]["style"]["opacity"],
             "legend": [{"label": label, "color": colour} for label, colour in zip(labels, RAMP)],
             "legend_note": "No colour: outside the three municipalities (nodata)."},
            {"id": "zones", "group": layers["zones"]["group"], "title": layers["zones"]["title"], "type": "line",
             "geojson": {"type": "FeatureCollection", "features": features},
             "paint": {"line-color": "#16202a", "line-width": 1.5}},
        ],
        "table": {"title": view_table["title"],
                  "columns": [column for name in steps["render_views"]["table_columns"]
                              for column in outputs["zone_slope"]["table"]["columns"] if column["name"] == name],
                  "rows": [{**row, **{key: f"{row[key]:.2f}" for key in row if isinstance(row[key], float)}}
                           for row in rows],
                  "download": outputs["zone_slope"]["path"]},
        "findings": read_findings(ROOT, project),
    }
    for target in targets(project):
        path = ROOT / outputs[target["output"]]["path"]
        if target["kind"] == "qgis":
            qgis_project(project, target, credits, breaks, path,
                         (left, top - height * pixel, left + width * pixel, top))
        else:
            dashboard(project, target, credits, app_data, path)
    write_evidence(ROOT, project)
    # The views embed the findings, and the findings quote the validation
    # report, so the report is final before either is written. The delivery
    # evidence is therefore checked here as a stop, and again by `verify`.
    for target in targets(project):
        result = evidence_matches(ROOT, target["id"])
        if result.status != "passed":
            raise SystemExit(f"delivery target {target['id']!r}: {result.detail}")

    inputs = declared_input_paths(ROOT, project)
    produced = declared_output_paths(project)
    report.update(inputs_hash=canonical_file_set_hash(ROOT, inputs), outputs_hash=canonical_file_set_hash(ROOT, produced))
    (ROOT / "validation").mkdir(exist_ok=True)
    (ROOT / "validation/latest-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    record = {
        "run_id": run_id, "status": status, "started_at": started.isoformat(), "completed_at": completed,
        "inputs_hash": report["inputs_hash"], "outputs_hash": report["outputs_hash"],
        "inputs": file_inventory(ROOT, inputs), "outputs": file_inventory(ROOT, produced),
        "environment": {"python": platform.python_version(), "rasterio": rasterio.__version__,
                        "gdal": rasterio.__gdal_version__, "numpy": np.__version__},
    }
    (ROOT / "runs").mkdir(exist_ok=True)
    (ROOT / f"runs/{run_id}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    project["project"]["status"] = "failed" if status == "failed" else "validated"
    project["project"]["updated_at"] = completed
    project["runs"]["latest"] = {
        "id": run_id, "status": status, "started_at": started.isoformat(), "completed_at": completed,
        "inputs_hash": report["inputs_hash"], "outputs_hash": report["outputs_hash"],
        "record": {"path": f"runs/{run_id}.json"},
        "validation_report": {"path": "validation/latest-report.json"},
    }
    (ROOT / "project.yaml").write_text(
        yaml.safe_dump(project, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
    print(f"{run_id}: {status}")


if __name__ == "__main__":
    main()
