# momepy review

Reviewed 2026-12-04. Verdict: `situational`. The measurements are correct and
the project is maintained, but it serves one kind of question (urban form),
its API broke between 0.x and 1.0, and tessellation and street graphs need
input checks that the library does not enforce.

## What was run

momepy 1.0.0 (PyPI, released 2026-07-02) in a Python 3.12 venv with GeoPandas
1.2.1, Shapely 2.2.0 (GEOS 3.14.1), libpysal 4.15.1 and NetworkX 3.7, without
numba. Upstream `pysal/momepy` is BSD-3-Clause, not archived, last commit
2026-11-27. Data: a 2 km square district of Tartu cut from an Estonia OSM
extract dated 2026-12-01 with GDAL's OSM driver, projected to EPSG:3301: 3,319
building polygons and 1,316 street ways (91 km). One 8-core x86_64 host.

### Building form

| Check | Result |
|---|---|
| `elongation`, `orientation`, `rectangularity`, `equivalent_rectangular_index` against a brute-force minimum-area rectangle (NumPy, every hull edge), coordinates moved to a local origin | all 3,319 match a minimal rectangle: elongation within 1.2e-10, orientation within 4.2e-9 degrees |
| the same in EPSG:3301 coordinates as delivered | rectangle area off by up to 7.2e-4 (relative), elongation by up to 9e-4, orientation by up to 0.037 degrees; hull vertices lie up to 2.5 mm outside the rectangle |
| footprints with two differently shaped rectangles of equal minimum area | 195 (5.9%); for these the value depends on which rectangle GEOS returns, and moved by up to 1.4e-3 (elongation) and 2.4 degrees (orientation) between the two coordinate frames |
| `longest_axis_length`, `circular_compactness`, `shape_index` against `shapely.minimum_bounding_radius`; `convexity`, `courtyard_area`, `fractal_dimension`, `square_compactness` against their formulas | identical |
| `shared_walls` against summed boundary intersections | 3,313 identical; 6 differ, 4 of them overlapping footprints, which upstream documents as unsupported |
| all of the above, wall time and peak memory | 1.6 s of measurement, 0.25 GB for the process |
| geometry in EPSG:4326 | no warning from `elongation`, `orientation` or `longest_axis_length`; elongation differs from the projected value by up to 0.61 |
| a MultiPolygon | `corners` raises a clear error; `elongation`, `orientation` and `longest_axis_length` measure the parts as one shape |

The comparison with `minimum_bounding_radius` uses the same GEOS primitive as
momepy, so it checks the formula, not the circle. The longest axis was also
between 1.0 and 1.06 times the largest hull vertex distance, as it must be.

### Tessellation

| Run | Time | Peak memory | Result |
|---|---:|---:|---|
| `CheckTessellationInput` | 2.8 s total | 0.24 GB | 0 collapsing, 0 splitting, 4 overlapping |
| `morphological_tessellation`, all 3,319, adaptive `buffered_limit` | 6.9 s | 0.69 GB | one cell per building, but one overlapping cell pair (827 m2) and cell areas summing to 1% more than the limit; `verify_tessellation` reports 5 multipart cells and not the overlap |
| the same after dropping the 4 overlapping footprints | 8.0 s | 0.65 GB | 3,315 cells, no overlap above 1e-6 m2, areas sum to the limit area, every building at least 98.4% inside its own cell |
| 800 / 1,600 / 3,315 buildings, fixed 100 m limit | 1.2 / 2.1 / 4.4 s | 0.35 / 0.45 / 0.68 GB | memory grows with building count |
| `enclosures` from the streets, then `enclosed_tessellation` (2 workers) | 6.3 s | 0.30 GB | 3,510 cells: 187 for empty enclosures (negative index), 8 buildings with two cells each; no overlaps |
| `generate_blocks` | 1.7 s | | 155 blocks |

Two failures appeared only on the synthetic fixtures written for the test:

- A regular block of exactly axis-parallel squares returned 95 overlapping
  cell pairs and cell areas summing to 2.2 times the extent, with all
  geometries valid and no warning from `verify_tessellation` or
  `CheckTessellationInput`. Turning the block 17 degrees gave an exact
  partition. Random shifts of up to 3 m that kept the squares axis-parallel
  did not help. The raw GEOS Voronoi polygons for this input cannot be
  unioned (TopologyException), so the cause is below momepy.
- The result had no CRS. libpysal's `voronoi_frames` passes the cells through
  `shapely.make_valid` when one is invalid, and that drops the CRS. The
  district run did not take this path and kept EPSG:3301.

### Streets

| Input to `gdf_to_nx` | Nodes | Edges | Components (largest) |
|---|---:|---:|---|
| OSM ways as read | 1,891 | 1,316 | 663 (432) |
| split at shared OSM vertices (own code) | 1,952 | 2,261 | 17 (1,861) |
| then `remove_false_nodes` | 1,745 | 2,054 | 17 (1,658) |
| noded by `union_all` | 1,749 | 2,062 | 17 (1,662) |

The union-noded graph has four more junctions than the vertex-split one:
crossings with no shared OSM node. A graph built from line endpoints
independently had the same node set as momepy's. On the largest component,
global `meshedness`, `gamma`, `cyclomatic`, `edge_node_ratio` and
`mean_node_degree` equalled their formulas, `closeness_centrality` equalled
NetworkX on the shortest-edge simple graph, and `betweenness_centrality`
differed from NetworkX defaults by exactly the `endpoints=True` term (momepy's
default). Closeness took 9 s and betweenness 16-40 s for 1,658 nodes; the
whole script peaked at 0.24 GB. `gdf_to_nx` on EPSG:4326 passes GeoPandas'
length warning through and stores lengths in degrees. A MultiLineString
raises `NotImplementedError`.

### API across versions

The class API of older tutorials (`momepy.Elongation(gdf).series`,
`momepy.Tessellation(gdf, unique_id=..., limit=...).tessellation`) ran on
momepy 0.9.1 with a FutureWarning and raises `AttributeError` on 1.0.0; none
of seven legacy names checked exists there. The 1.0.0 release notes list the
removal. `remove_false_nodes`, `close_gaps`, `extend_lines`,
`roundabout_simplification`, `consolidate_intersections` and `FaceArtifacts`
still work in 1.0.0 but warn that they move to neatnet; `preprocess` points
to geoplanar. With neatnet 0.1.6 installed,
`neatnet.remove_interstitial_nodes` returned 2,056 lines where
`remove_false_nodes` returned 2,054, with the same total length.

## Compared with what the skills already cover

- GeoPandas/Shapely give area, perimeter, hulls and rotated rectangles
  directly. momepy adds the catalogue of named measures over them, the
  tessellation and the neighbourhood aggregation through `libpysal.graph`.
  For one ratio, the direct computation is shorter and has no extra
  dependency.
- libpysal/esda cover spatial statistics; momepy builds on libpysal and does
  not replace them.
- OSMnx downloads and simplifies the network and has its own basic network
  statistics. momepy neither downloads nor splits ways, and its connectivity
  indices are thin wrappers over NetworkX. The two meet at a GeoDataFrame of
  split street segments.
- PR #127 (open, not merged) adds City2Graph, whose morphology graphs call
  tessellation of this kind and whose text already sends plain morphology
  measurement to momepy. This review does not depend on it. The two sections
  should be reconciled if it merges.

## Limits of this review

One district, one host, one release set. Not run: `Streetscape`,
`street_profile`, the diversity and intensity modules, the cellular-automata
tessellation with inner barriers, COINS beyond a smoke run (1,068 strokes in
0.4 s), dask or large inputs, conda-forge builds, other GEOS versions. Memory
for a whole city is not measured. neatnet was only called once and is not
reviewed. The axis-parallel failure and the lost CRS were seen on synthetic
input only and were not reported upstream. `tests/test_momepy.py` covers form
measures on known rectangles, a tessellation partition, the street-splitting
requirement and the removed class API on in-memory fixtures; it skips where
momepy is absent, so CI does not run it unless momepy is installed there.
