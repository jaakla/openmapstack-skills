# OSMPythonTools review

Verdict: `not_recommended`. No shipped guidance names the tool. The traps are
pinned offline by `tests/test_osmpythontools.py`.

## What was reviewed

OSMPythonTools 0.3.6 from PyPI on Python 3.12 (Linux x86_64), on 2026-12-04,
with Shapely 2.2.0 as the independent geometry check and overpy 0.7 read for
comparison. Upstream: not archived, GPL-3.0, last push and release 2025-07-05;
the release before that was 0.3.5 in June 2022. Installing it pulls
matplotlib, pandas, xarray, numpy, lxml and BeautifulSoup, although importing
the Overpass module loads only the last two.

The job compared is the one `data-sources.md` gives to a raw Overpass query:
a small bounding-box fetch whose source snapshot can be recorded.

## Read from the source and confirmed by running

- **Cache.** One JSON file per query in `./cache`, relative to the working
  directory. The key is a SHA-1 of the query and settings without the timeout
  and without the endpoint. There is no expiry; only deleting the file
  refetches. A query answered by a mirror was then served unchanged to an
  object pointed at the main instance (upstream issue 80 reports the same).
  The stored record holds the full response, so `timestamp_osm_base` survives,
  plus a local fetch time without a time zone.
- **Date pinning.** `query(..., date=...)` adds `[date:"..."]` and works: the
  test box had 468 building ways at 2020-01-01 and 452 now. The date is
  written into a shared default dictionary, so every later query in the same
  process, on any `Overpass` object, silently carries that date until
  `settings={}` is passed. A date-pinned response still reports the server's
  current `timestamp_osm_base`.
- **Endpoints and identification.** Defaults are `http://overpass-api.de/api/`
  and `http://www.openstreetmap.org/api/0.6/` (plain HTTP) and
  `https://nominatim.openstreetmap.org/`. The User-Agent is the package name,
  version and URL, with an optional caller prefix.
- **Rate limits.** Before each download it reads `<endpoint>status` and sleeps
  until a slot is free. Any failure there, including the HTTP 502 the main
  instance returned while at capacity, raises a bare
  `Exception('could not fetch or interpret status of the endpoint')`, and the
  query is never sent. There is no retry. `urlopen` is called without a
  timeout, so a stalled connection waits indefinitely.
- **Server timeout.** A country-wide count with `timeout=1` returned the
  Overpass `runtime error: Query timed out` remark; the library raised a bare
  `Exception('[overpass] error in result ...')` and did not cache it. Wall
  time was 64 s on a loaded server.
- **Geometry.** `Element.geometry()` returns `geojson` objects. For ways it
  uses the geometry in the response. For relations it ignores the member
  geometry that `out geom` already delivered and downloads every member way
  from the OSM editing API (14 extra requests for 4 relations; upstream
  issue 82). The polygon therefore reflects the current database, not the
  queried snapshot, date or mirror. Relations that are not polygons, and
  relations inside relations, raise.

## Numbers

| Check | Result |
|---|---|
| First fetch, 452 ways and 7 relations with geometry (389 kB) | 85 s on the loaded main instance, 26 s on a mirror |
| Replay from cache | 0.01 s, no requests, 40 MB peak RSS |
| Mirror data age (`timestamp_osm_base`) | about four months behind the main instance, with no warning |
| 452 closed building ways against the response coordinates | all valid; 427 differ from the source, all 452 equal it after rounding to 6 decimals (up to 5e-7 degrees) |
| 4 multipolygon relations (one with 7 outer rings, each with 1 hole) against Shapely polygonization of the same response | all valid and equal to the independent result after the same rounding |
| Ring order | exterior clockwise in 440 of 452 ways and 5 of 7 parts of the multi-part relation; holes mixed |

The six-decimal rounding comes from the `geojson` package default. Every
closed way becomes a `Polygon` whatever its tags.

## Against what the skills already recommend

A raw Overpass query (overpy or plain HTTP) with the query text, endpoint and
`timestamp_osm_base` recorded gives the same data without a hidden cache or
shared state. A local extract with osmium remains the pinned, repeatable
route, and it assembles multipolygons from one snapshot. overpy 0.7 (MIT,
released December 2023) is no more actively maintained, also defaults to
plain HTTP and does not retry by default, but it holds no state between
queries and no cache.

## Limits

One host, one release, one small urban box, one day on which the main public
instance was intermittently refusing requests. Nominatim, the element-history
API and the `data` module (pandas/xarray time series) were not run. Relation
geometry was compared for four building multipolygons only; the snapshot
mismatch is shown by the request log and the offline test, not by finding a
relation that changed. Timing reflects server load, not the library.
