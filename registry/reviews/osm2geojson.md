# osm2geojson review

Reviewed 2026-12-04 for the Overpass section of
[data-sources.md](../../skills/open-map-stack/references/data-sources.md).
Verdict: `situational`. It is a convenient in-process converter for small
Overpass responses, and it agreed with two independent converters on almost
all real features, but its multipolygon ring assembly fails silently on
patterns that occur in real data.

## What was run

- osm2geojson 0.3.2 (the default install, released 2026-03-04) and 1.0.0rc2
  (pre-release, 2026-09-21), each in its own Python 3.12.14 environment with
  Shapely 2.2.0.
- References: libosmium area assembly through pyosmium 4.3.2 (`area` handler
  with `WKBFactory.create_multipolygon`) and the GDAL 3.12.2 OSM driver
  (`multipolygons` layer). The `osmium export` command itself was not
  installed and was not run.
- Synthetic fixtures: hand-written elements emitted as both Overpass JSON and
  OSM XML, with expected geometry built from the same coordinates in Shapely.
- Real data: one Overpass XML response for a 1.1 km by 1.3 km box in central
  Tartu (all ways and multipolygon relations with full recursion, 8.8 MB,
  35,794 nodes, 5,557 ways, 99 relations) and the same selection as JSON with
  `out geom` (5.0 MB). The same JSON with geometry stripped stood in for
  `out body` without recursion.

## Synthetic results

Identical for both versions and for the JSON and XML paths unless noted.

| Case | osm2geojson | libosmium | GDAL |
|---|---|---|---|
| Outer ring split over two ways, one hole | correct | correct | correct |
| Two outers, hole in the second; members outer, outer, inner | correct | correct | correct |
| Same; members outer, inner, outer | hole lost (area 116, expected 112) | correct | correct |
| Island inside a hole, any member order | island lost (300, expected 304) | correct | correct |
| Members with empty roles | relation dropped | correct | correct |
| Unclosed outer ring | closed and returned as a valid polygon | no geometry | no geometry |
| Self-intersecting outer ring | relation dropped | no geometry | invalid geometry |
| Two holes sharing an edge | correct, valid | correct | invalid geometry |
| Hole touching the outer ring at a node | correct | correct | correct |
| `type=boundary` relation with an `admin_centre` node | correct MultiPolygon | correct | correct |
| `type=route` relation of two ways | merged LineString | n/a | n/a |

None of the wrong results raised with `raise_on_failure=True`; the dropped
relations are reported only as log messages.

Closed ways: `building`, `landuse`, `leisure=park`, `natural=water`,
`amenity`, `area=yes` and similar became polygons; closed `highway`,
`junction=roundabout`, `barrier=wall`, `natural=coastline`, `area=no` and
untagged ways stayed lines. An unclosed `building` way stayed a line. A
self-intersecting `building` way was repaired with a zero buffer and lost
half its area.

Missing members: with one of two outer ways absent the relation came back as
a valid polygon of half the area; with the inner way absent, without the
hole; with all ways or all nodes absent, no feature and no exception. Each
case raised with `raise_on_failure=True`.

Default `filter_used_refs=True` in 0.3.2 dropped a tagged node that a way
uses, dropped tagged ways that are relation members, and dropped a building
way whose id equalled the id of a node used by another way. 1.0.0rc2 kept all
three. 0.3.2 also mutates the input dictionary and sets its logger level on
every call; 1.0.0rc2 does neither and makes the options keyword-only.

## Real-data results

| | 0.3.2 | 1.0.0rc2 |
|---|---|---|
| Multipolygon relations equal to libosmium and GDAL (XML path) | 98 of 99 | 98 of 99 |
| The remaining relation, XML path | dropped | dropped |
| The remaining relation, `out geom` JSON path | dropped | returned with 2.02 times the area |
| Closed-way polygons | 2,117 | 2,125 |
| ... differing from libosmium geometry | 0 | 0 |
| Tagged member ways that GDAL keeps and the default filter dropped | 7 | 0 |
| Tagged nodes in default output | 0 | 668 |
| Invalid or empty output geometries | 0 | 0 |
| `out body` without recursion, 5,193 elements | 0 features, no error | 0 features, no error |
| CLI on the 8.8 MB XML, wall time / peak RSS | 3.4 s / 200 MB | 2.8 s / 208 MB |

The failing relation is a park whose member list is outer, inner, then seven
more outer ways forming one ring. Both references assembled it. For
comparison, `ogr2ogr` converted the multipolygons layer in 1.2 s at 191 MB,
and the pyosmium area pass took 0.5 s.

osm2geojson made polygons of 42 (0.3.2) and 43 (1.0.0rc2) closed ways that GDAL's default
configuration leaves out of its multipolygons layer (`power=generator`,
`building:part`, `indoor`, `man_made=bridge`); that is a difference in tag
rules, not in geometry.

GDAL returned no multipolygons and "Non increasing node id" errors for the
Overpass XML as downloaded from two `out` statements; it needed the file
sorted nodes, ways, relations by id. GDAL does not read Overpass JSON.

## Maintenance

MIT. The repository moved from `aspectumapp/osm2geojson` to
`rapkin/osm2geojson`; not archived, last push 2026-09-21, two open issues,
one author with most commits. Releases 0.3.0 to 0.3.2 between 2025-10 and
2026-03, then two 1.0.0 release candidates.

## Limits of this review

- One real area, with one failing relation; the failure rate elsewhere is
  unknown.
- No input larger than 8.8 MB was tried. The tool parses the whole response
  in memory and does not read PBF.
- Real route and boundary relations were not fetched; those cases rest on the
  synthetic fixtures.
- `overpass_call`, custom `area_keys` and `polygon_features`, and nested
  relations were not tested.
- `tests/test_osm2geojson.py` pins the supported cases and the silent
  failures on synthetic fixtures; it does not rerun the comparison with
  libosmium or GDAL, and CI does not install the tool, so it skips there.
