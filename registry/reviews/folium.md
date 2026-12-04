# folium review

Question: does folium, mostly reached through `GeoDataFrame.explore()`, earn a
place as a quick-look option beside kepler.gl and lonboard in
[web-delivery guidance](../../skills/open-map-stack/references/web-delivery.md#folium-and-geodataframeexplore)?
The delivered-dashboard contract (MapLibre) was not in question.

Verdict: **situational**. It is the shortest path from a small GeoDataFrame to
a classed, legended, tooltipped map and it reprojects a frame that has a CRS.
It embeds all data as GeoJSON text, depends on public CDNs, and its output is
not reproducible, so it is limited to small exploratory views.

## What was run

2026-12-04, Linux x86_64, Python 3.12. folium 1.0.0 (released 2026-11-15, MIT,
repository active, not archived), branca 0.8.2, GeoPandas 1.2.1, xyzservices
2026.9.1; lonboard 0.17.0 with pyarrow 26.0.1 for comparison. Pages were opened
from `file://` in headless Chromium through Playwright 1.63.0 at 1280x800.

Data: synthetic points and 5-vertex rectangles around Tartu in EPSG:4326 with
three attribute columns (`id`, `value`, `name`).

### Size and load

HTML size (MB) written by `gdf.explore(column="value")`, by
`folium.GeoJson(gdf)` and by lonboard `viz(gdf).to_html()`:

| Features | explore points | explore polygons | GeoJson points | GeoJson polygons | lonboard points | lonboard polygons |
|---|---|---|---|---|---|---|
| 1,000 | 0.37 | 0.54 | 0.28 | 0.45 | 4.7 | 4.7 |
| 10,000 | 3.2 | 4.9 | 2.7 | 4.4 | 5.0 | 5.3 |
| 100,000 | 31.5 | 48.4 | 27.1 | 44.0 | 7.8 | 10.7 |

folium output grows by about 270-480 bytes per feature; lonboard starts from a
4.7 MB bundle and adds about 30-60 bytes per feature. Writing the 100k page
took 6-9 s and 0.55-0.74 GB peak memory with `explore()`, against under 1 s and
0.3-0.43 GB for lonboard.

Time to the browser `load` event (features are added synchronously before it)
and browser process-tree memory for `explore()` pages; an empty-ish page on
this host is about 0.68 GB:

| Features | points load | polygons load | polygons memory | drag 30 steps (polygons) |
|---|---|---|---|---|
| 1,000 | 0.3 s | 0.3 s | 0.68 GB | 0.6 s |
| 10,000 | 1.7 s | 1.6 s | 0.85 GB | 0.8 s |
| 30,000 | - | 7.1 s | 1.15 GB | 2.2 s |
| 100,000 | 145 s | 96 s | 1.44 GB | 9.4 s |

`prefer_canvas=True` did not help loading: 10k loaded in 1.2-1.6 s, 100k in
86 s (polygons) and 149 s (points); dropping tooltips, highlight and two
columns gave 73 s. Dragging on canvas stayed at 0.6-0.8 s. The host was
swapping during the 100k runs, so those load times are upper bounds for this
machine rather than clean measurements; the 30k figure was not affected.

`folium.GeoJson` with 10k points draws 10k icon markers (20k DOM nodes): load
4.1 s, the same drag 18 s, against 1.2 s for `explore()`'s circle markers.

The lonboard exports rendered all sizes including 100k polygons (checked by
screenshot). Headless Chromium used software WebGL, so lonboard interaction
speed was not comparable and is not reported.

### Assets, offline, reproducibility

A default page references nine scripts and stylesheets on `cdn.jsdelivr.net`,
`cdnjs.cloudflare.com` and `code.jquery.com` (Leaflet 1.9.4, jQuery 3.7.1,
Bootstrap 5.2.2, Font Awesome 6.2.0, Leaflet.awesome-markers 2.0.2), plus d3
3.5.5 when `explore()` adds a legend. Eight are version-pinned; one stylesheet
is served from the folium repository's default branch with no version. With
all HTTP requests blocked, the page raised `L is not defined` and showed
nothing. The lonboard export is not offline either: it fetches a widget
loader, a WASM module and the basemap style from CDNs.

Two renders of the same map differ, because every element gets a random
32-hex ID; after replacing those IDs the two files were identical.

### Basemap and attribution

The default basemap is `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with
"© OpenStreetMap contributors" set as attribution; it was visible in the
rendered page next to the Leaflet credit.

### CRS

| Input | Result |
|---|---|
| GeoDataFrame in EPSG:3301, `explore()` or `folium.GeoJson` | reprojected to EPSG:4326 |
| GeoJSON dict from the same frame (has a `crs` member) | coordinates embedded unchanged as lon/lat, no warning |
| GeoDataFrame with no CRS, `explore()` | map switches to `L.CRS.Simple`, no tile layer, no warning |
| GeoDataFrame with no CRS, `folium.GeoJson` | `ValueError` |
| `folium.Marker` with swapped or projected coordinates | accepted |

The map itself is Web Mercator (`L.CRS.EPSG3857`) by default.

### Vector tiles

No PMTiles source. `folium.plugins.VectorGridProtobuf` takes an MVT URL
template and loads `leaflet.vectorgrid@latest` from unpkg, an unpinned URL.
It was inspected, not rendered.

## Test

`tests/test_folium.py` renders small maps to strings and asserts the
properties above that the guidance relies on: remote script, style and tile
references; one embedded GeoJSON feature per input feature and size that
follows the count; random IDs with otherwise identical content; reprojection
of a frame with a CRS; unchanged projected coordinates from raw GeoJSON with
no warning; and the CRS-less behaviour. Negative controls show the asset
oracle accepts a self-contained page, the normalized comparison still detects
changed data, and the lon/lat oracle rejects the raw-GeoJSON result. It skips
unless folium and GeoPandas are importable and uses no network or browser.

## Limits

One host, one release of each library, synthetic simple geometries, one
browser engine in headless mode. Not covered: Jupyter display (the notebook
path embeds the same page in an iframe), real GPU rendering, mobile browsers,
complex polygons, choropleth and plugin classes beyond those named, and
whether the unpinned stylesheet has ever changed in practice.
