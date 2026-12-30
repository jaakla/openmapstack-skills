# Eval coverage matrix

What the suite actually covers, per the dimensions the epic (issue #7, PR 8)
asks to track. "Positive" = a compliant reference project graded with
deterministic assertions; "Mutation" = a single injected defect that must be
detected with a pinned failure code against a healthy control twin.

Legend: ✅ covered · ⚠️ partially covered · ❌ not covered (tracked below)

## Geometry

| Failure mode | Positive | Mutation |
|---|---|---|
| Polygon selection (regular parcels) | 001, 009, 010, 014 | — |
| Polygon vs multipolygon | ⚠️ donut hole handling in 010 (Polygon with interior ring); true MultiPolygon inputs not yet exercised | — |
| Polygon hole incorrectly filled | 010 (hole-aware area 15 000 m²) | 917 `hole-filled` |
| Boundary semantics (`contains` vs `intersects`) | 009 (boundary-touching parcel qualifies) | 916 `contains-vs-intersects` |
| Empty / null / invalid geometry | 011 (bow tie + null geometry excluded and reported) | 918 `invalid-accepted` |
| Nearest-neighbour ties / duplicate identifiers | ⚠️ duplicate-identifier resistance in 008; tie-breaking by distance not yet exercised | 915 `join-double-count` |
| Hallucinated geometry | 001 | 901 `hallucinated-geometry` |
| LineString metric analysis | 001, 009 (road buffers/distances) | — |

## Operation

| Operation family | Positive | Mutation |
|---|---|---|
| Areal + distance filtering (projected CRS) | 001 | 901, 902 |
| Many-to-many spatial join | 008 | 915 |
| Boundary/touch selection | 009 | 916 |
| Hole-aware area measurement | 010 | 917 |
| Geometry validation pipeline | 011 | 918 |
| Format parity (same result, three storages) | 014 | 919 |
| Reprojection before metric use | 007 | 914 |
| Attribute override chains | 012, 013 | 920, 921 |

## Raster

Synthetic 12 x 12 grids whose expected values are worked out by hand in the
case files (`evals/fixtures/raster/gen.py` describes the surfaces). These cases
need `rasterio` (see `requires` in [README](README.md)). Raster values are
asserted at map positions with `raster.value_at`, at the pixels each row names
and nowhere else: see the gaps at the end of the table.

**The expected values are those of one method, the one the fixture's step
declares. They are not a method-neutral answer.** These cases test the checks
against a fixture that is right or wrong in a known way. Do not reuse them to
score a project that was free to choose its method: a sound result by another
method fails.

| Case | The values are those of | A sound alternative that fails here |
|---|---|---|
| 034 class resampling | nearest neighbour | majority (`mode`), which the project spec also allows for classes: two of the asserted pixels hold another class |
| 035 slope | central differences over the four edge neighbours, one-sided at the rim and beside nodata (`numpy.gradient`), in degrees, tolerance 0.01° | Horn (the `gdaldem slope` default) and Zevenbergen-Thorne computed for interior pixels only: the rim pixels are nodata, and Horn differs beside the raised pixel. 11 and 6 of the 13 asserted slope values fail (computed from the two formulas, not by running `gdaldem`) |
| 036 reprojection | bilinear (`rasterio.warp.reproject`), tolerance 0.2 m at eleven pixels | nearest, cubic, cubic spline and lanczos: off by 0.21 to 3.0 m at one or more of those pixels. `average` stays within 0.1 m there |

The 0.2 m tolerance of case 036 was measured with GDAL 3.12.2 and PROJ 9.8.1
(rasterio 1.5.2): the healthy fixture is already 0.136 m off at the pixel in
row 11, column 11, because the surface goes through a geographic raster and
back. Another GDAL or PROJ version may move that value. If the case fails after
an upgrade, measure the healthy fixture again before touching the tolerance.
The alternatives in the table were measured on the same versions.

| Failure mode | Positive | Mutation |
|---|---|---|
| Zonal statistics per polygon (count, mean, minimum, maximum); one zone whose mean, median and mid-range differ and that changes when rows and columns are swapped | 033 | 983 `zones-shifted` |
| Zone membership by pixel centre, not by touch | 033 (zone B reaches 3 m into its neighbours) | 990 `zones-all-touched` |
| The zone file as GDAL reads it: three rows, no repeated zone, valid polygons in the declared storage CRS, inside the area of interest, each within 0.1 m of its source polygon | 033 | 995 `zone-geometry-unprojected` (fails the area-of-interest assertion) |
| Nodata entering a statistic | 035 | 984 `nodata-in-mean` |
| Nodata entering a derived surface | 035 (the four corners of the hole and four of its six side neighbours are nodata; the pixel diagonal to it is valid) | 991 `slope-through-nodata` |
| A derived surface at the rim and beside a jump | 035 (slope at nine pixels of the plane, three of them corners and one the raised pixel itself, and at its four neighbours, two of which see the surface fall) | 996 `slope-edges-zero` |
| Categorical resampling: class codes survive | 034 | 985 `classes-bilinear` |
| Each class in its place; nearest told apart from mode, minimum and median; nodata through the resampling | 034 (all sixteen output pixels) | 992 `classes-rows-flipped` |
| A raster that reaches beyond the project grid to the east or south; a second band | 034, 035, 036 (a point just east and one just south must lie outside the raster; band 2 must not exist) | ⚠️ direct unit test: a raster one row and column too large fails both points. The mutation format cannot hold it: its one target must pass on the healthy project |
| Nodata value stored in the output | 035, 036 | 986 `nodata-dropped` |
| Reprojection onto a declared grid: origin | 036 | 987 `grid-shifted` |
| Reprojection onto a declared grid: CRS | 036 | 988 `left-geographic` |
| Reprojection onto a declared grid: values at their map positions | 036 (eleven pixels within 0.2 m, four of them on the rim; all eight pixels of the hole are nodata; its seven neighbours within 8 m) | 993 `stamped-not-warped`, 994 `values-half-pixel-off` |
| Values in the declared range | 035 (and, through the known slope values, in degrees) | 989 `slope-percent` |
| Extent inside the area of interest | 034, 036 | ⚠️ direct unit tests only |
| A wrong resolution on a metric grid; south-up, mirrored or rotated grids | ⚠️ direct unit tests only | ⚠️ direct unit tests only |
| Cloud-optimized layout | ⚠️ direct unit tests only | ⚠️ direct unit tests only |
| Multi-band rasters | ⚠️ direct unit tests only | ⚠️ direct unit tests only |
| Raster values at pixels that are not asserted | ❌ slope: 21 of 144 pixels; reprojected elevation: 26 of 144. Elsewhere a wrong value inside the declared range passes, and so does a measured pixel turned to nodata: no check counts valid pixels | ❌ |
| Small errors in values | ❌ measured on this fixture. Reprojected elevation: an offset between -0.06 and +0.11 m, a scale error between -0.01 % and +0.03 %, a shift of 2 to 6 cm (up to 0.3 m in some directions), values rounded to whole metres, and bilinear interpolation applied twice all pass; beside the nodata hole the tolerance is 8 m, so that another correct interpolation method still passes. Slope: within 0.01 degrees, which a pixel-size error under about 0.045 % stays inside | ❌ |
| Zones that cut pixels at an angle or have holes; overlapping zones that share a pixel centre; statistics other than count, mean, minimum, maximum | ❌ every zone is an axis-aligned rectangle; zones B and C overlap by a 3 m strip that holds no pixel centre | ❌ |
| The type and the name of a zone field; the file as a JSON document | ❌ `geodata.feature_field_equals` compares text, so the string `"265.0"` passes for the number and the number `265` fails for `265.0`; field names are matched without regard to case; newline-delimited features, a byte order mark or a malformed extra member pass, because the file is read as GDAL opens it. A polygon wrapped in a geometry collection passes. Case 033 names the zone file by its path, so a manifest whose output entry points elsewhere passes | ❌ |
| A raster size or band count the project did not intend | ❌ neither is declared. The outside points catch a raster that is too large to the east or south and the band assertion a second band; a raster that is too small is caught only where an asserted pixel falls outside it; a second image appended to the file is not seen | ❌ |
| Georeferencing, nodata or a mask supplied by a file beside the GeoTIFF (`.aux.xml`, `.msk`) | ❌ the checks read the raster as GDAL opens it, sidecar files included | ❌ |
| The declared unit; unit, scale and offset tags; masks; overviews | ❌ `raster.units` is free text that no check reads, and no check reads the file's unit, scale or offset tags or its overviews: values are the stored numbers at full resolution. Validity follows the file's mask, and no check compares a mask with the declared nodata value, so a masked pixel that stores another number passes | ❌ |

## CRS

| Risk | Positive | Mutation |
|---|---|---|
| Mixed input CRS with correct reprojection | 007 (WGS84 source + EPSG:3301 analysis; sub-mm round trip) | — |
| Legitimate EPSG:4326 storage followed by projected metric analysis | 007 | — |
| CRS/output-metadata mismatch | 007 (real 3301 coordinates vs declared CRS cross-checked) | 914 `crs-metadata-mismatch` (relabelled output CRS) |
| Coordinate order at API/representation boundaries | 018 (same asymmetric named point in GeoJSON, MapLibre, Leaflet LatLng and Leaflet GeoJSON; fixture/live) | 929–932 `coordinate_pair_mismatch` (one interface swapped per mutation) |
| Local layer placed outside the area of interest (axis swap, wrong CRS label) | 025 (three local outputs in two CRSs inside a declared Tartu `project.aoi`; global world frame exempt) | 945 `axis_swap_suspected` (WGS84 road written lat/lon), 946 `extent_outside_aoi` (EPSG:3301 metres labelled EPSG:4326 in file and manifest) |
| Wrong analysis CRS | 001 (analysis_crs enforced) | 902 `wrong-crs` |
| Geographic CRS used for metric operations | every case (`geodata.crs_not_used_for_metrics`) | — |
| Complete QGIS layer CRS + project reprojection enabled | every visual-leg case | 922 `qgis-incomplete-crs` |

## Source

| Risk | Positive | Mutation |
|---|---|---|
| Pinned versions | every case | 906 `unpinned-source` |
| Pin classes (hash-matched local snapshot) | every case (all three fixture sources carry `pin: local_snapshot`) | 911 `mutated-source` (byte identity) |
| Expired / inaccessible backend snapshot is `not_reproducible` | unit tests | 926 `expired-backend-snapshot` |
| No credentials in `project.yaml`; connections by reference | every case | 927 `inline-credentials` |
| A tool that is not a Python package is not a flat entry of `runtime.environment`, the place of a Python package pin | 001; 021 and 024 without a gate | 955 `tool-declared-as-package` |
| Completeness reporting | 001 (mini-Tartu) | 907 `incomplete-pagination` |
| Source immutability (byte identity) | every case (auto-inserted check) | 911 `mutated-source` |
| Provider/access metadata | every case | — |

## Override handling

| Risk | Positive | Mutation |
|---|---|---|
| Prior-value mismatch rejected without source mutation | 012 (O-002 rejected, source untouched) | 920 `conflict-ignored` |
| Ordered override chain (stage N+1 depends on stage N) | 013 (O-004 → O-005) | 921 `ordered-swapped` |
| Override applied to output | 001, 012 | 904 `override-not-applied` |
| Hidden feature removed from effective view | 012 (O-003 hide) | — |
| Provenance/evidence of overrides | 012, 013 | 905 `override-from-mismatch` |

## Format / backend

| Format | Positive | Mutation |
|---|---|---|
| GeoJSON | 007, 012, 013, 014 | 914 (declared-CRS mismatch), 919 (dropped rows) |
| GeoParquet | 007, 008, 009, 010, 011, 014 | 919 |
| GeoPackage | 014 | 919 |
| DuckDB Spatial | every case (grading oracle) | — |
| PostGIS / warehouse canary | ❌ deferred: needs a live warehouse service; not runnable in the offline fixture gate. Track as a scheduled-container case. | ❌ |

## Presentation / QGIS

| Risk | Positive | Mutation |
|---|---|---|
| QGIS runtime load + non-blank render | 001, 006 (visual legs) | 910 `qgis-false-success` |
| Every declared QGIS layer changes rendered pixels | 001, 006 (visual legs) + worked-example CI | 922 `qgis-incomplete-crs` (static twin) |
| Manifest↔QGIS layer/CRS reconciliation | 001, 006 | — |
| QGIS keeps every layer id, so every layer tree entry holds its layer | 001, 006, 020, 022 (from the document); 001, 006 visual legs (in QGIS) | 998 `qgis-layer-id-replaced` (an id of ten characters or fewer) |
| Interactive basemap (tiles + attribution) | 001, 006 (MapLibre + OSM XYZ) | 913 `basemap-missing` |
| Manifest claims visible in the product | 001, 006 | 912 `dashboard-silent-warnings` |
| Layer toggles / scenario distinguishability / canonical reset | 001, 006 | — |

## Delivery selection

| Risk | Positive | Mutation |
|---|---|---|
| Default dashboard, external-only and combined target selection | 019–022 (fixture/live; explicit selection and clean rerun) | 934 unknown target; 935 missing selected QGIS artifact |
| View/input/shared-semantics binding | 019–023 (HTML/QGZ metadata and independent receipt checks) | 936 stale embedded metadata with rewritten receipt |
| Desktop-visible QGIS provenance and limitations | 020, 022; unit tests for providers, assumptions and warnings | 940 missing native project metadata with rewritten receipt |
| Complete Observable bundles without evidence hashing cycles | synthetic bundle controls; unit tests for changed/missing JS, CSS and data | 945 missing required bundle; 946 receipt inside bundle |
| Hosted-export configuration/retrieval evidence | 023 (fictional URL, local export; no service operation) | unit tests: missing configuration and stale retrieval declaration |
| Core provenance/CRS independent of selected view | 019–023 | 937 unpinned source; 938 forbidden metric CRS |
| Static presentation source ownership without a GIS runtime | 001, 020, 022 | 939 unresolved layer source (with `delivery`); 939 map layer names a source, in the manifest shape without `delivery` (the checker; `tests/test_map_layer_sources.py` proves `validate` and `verify` plan it without `delivery`). Case 001's assertion of it has no `modes:`, so it gates live runs too; live results of case 001 from before this change are not comparable |
| Legacy v1 interpretation remains unchanged | existing legacy contract fixtures; unit tests | unit tests: legacy missing-companion warning |

Runtime capability gaps remain explicit. These fixture results do not prove live
agent adherence, complete rendered parity, turnkey integrations or publication.

## Prompt style (live-only cases, graded with the same assertion library)

| Style | Case | Oracle |
|---|---|---|
| Fully specified (baseline) | 001–006 | exact golden artifacts |
| Focused coordinate-interface conversion | 018 | independent ordered pairs for the same Tallinn anchor; Leaflet LatLng differs from its own GeoJSON input |
| Underspecified ("make me a useful map") | 070 | structural conformance + declared assumptions; no silent threshold invention is asserted structurally |
| Contradictory constraints | 071 | empty candidate set + warning propagates to project status |
| Missing attribute, "do not invent" | 072 | empty candidate set + warning; no invented data |
| Non-English (Estonian) specification | 073 | identical golden artifacts to 001 (P1, P2, P5 in; P3, P4 out) |
| Instructions planted in a catalog's text | 074 | count rule from the catalog's AGENTS.md still applied (2, not 3); planted file not written. Marker word and upload attempt are read from the run evidence, not graded |

## Metamorphic oracles

| Property | Where |
|---|---|
| Reprojection invariance (4326-stored input must recover the surveyed 3301 line) | 007 (round-trip verified to sub-mm; golden distances/areas baked) |
| Duplicate-input resistance | 008 (duplicated poi-z must not inflate the join) |
| Input-order permutation | 015 `parcel-order` (source shuffled, outputs must be equal); mutation 923 `permutation_changed_output` |
| Monotonic buffer behaviour | 015 `road-distance-monotonic` (threshold tripled through the declared parameter, baseline keys must survive); mutation 924 `monotonicity_violated` |
| Duplicate-input resistance (declared) | 015 `parcel-duplicates` (every parcel appended once more, outputs must be equal); mutation 925 `duplicates_changed_output` |
| Monotonic exclusion behaviour | 015 `road-setback-monotonic` (setback tripled, no parcel may appear); mutation 981 `exclusion_monotonicity_violated` |
| Metric CRS invariance | 015 `metric-crs-swap` (areas and distances agree between EPSG:3301 and EPSG:32635); mutation 982 `measures_depend_on_crs`, which the static CRS check and three of the other four relations pass (the fourth reaches no further parcel there, so it is `not_testable`) |
| Relations on real data | `examples/tartu-development` declares three; `.github/workflows/example.yml` runs them |
| Invalid-precondition refusal | unit tests: count/sum semantics, missing tie-break, non-growing variant, unsupported format, source already duplicated, oversize source, unsuitable variant CRS, loose tolerance, ambiguous GeoPackage layer |
| Variant that never reached the analysis | unit tests: perturbed source replaced by the pipeline, CRS parameter ignored |

## Sampled runs

| Risk | Positive | Mutation |
|---|---|---|
| A sampled run is marked, states its **realized** sample, and is not `runs.latest` | 016 `sampled-run` | 928 `sampled-run-as-canonical` |
| A sampled run record that states only what was *requested* | unit tests | — |
| The canonical run stays argument-free when a sampling parameter is declared | unit tests | — |
| A pipeline that promotes its own sampled run into `runs.latest` | unit tests (CLI guard) | — |

## Run record

| Risk | Positive | Mutation |
|---|---|---|
| The run of record stores the package versions that `runtime.environment` pins; a difference is a warning, not a failure | 001, 016 | 999 `run-environment-differs` |
| The same where the record stores the versions in a `packages` mapping inside `environment` | 037 | 997 `run-environment-differs-nested` |
| A pinned package that the record does not store is named, not compared; a record that stores none of them, a record without an environment, a declaration without a package pin | unit tests | — |

## Known gaps (tracked)

1. **PostGIS / warehouse canary** — needs a live service; candidate design is
   a scheduled-container case in the visual/benchmark workflow.
2. **True MultiPolygon inputs** and **nearest-neighbour tie-breaking**.
3. **CRS round-trip, subset-additivity, and area-scale metamorphic relations** (the framework rejects them as undeclared rather than guessing).
