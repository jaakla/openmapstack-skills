# `openmapstack verify` applicability

`verify` builds its check plan from `project.yaml`; users do not select checks
individually. This document defines which checks enter that plan, what each
one establishes, and why an applicable check may report `not_testable`.

The report uses these coverage fields:

- `applicable`: checks added to the plan because the manifest makes their
  predicate relevant;
- `executed`: applicable checks that established `passed`, `warning`, or
  `failed`;
- `not_testable`: applicable checks that could not establish their predicate;
- `execution_rate`: `executed / applicable`, or `null` for an empty plan.

An omitted check is not part of the denominator. A planned check that lacks a
dependency, supported artifact, or required declaration is `not_testable` and
remains in the denominator. A mixture of executed and `not_testable` checks
has aggregate status `warning`, never `passed`.

The report says why its status is what it is: a `WHY` line in text, a
`summary` object in JSON (`reason`, and one `not_testable` entry per such
check with its `cause`). The causes are `static_limit` (the check cannot
establish its predicate by design: `project.duckdb_axis_order_explicit` with
code `axis_order_ambiguous`; a pipeline it could not read is `not_run_here`),
`skipped_fast` and `not_run_here` (a dependency, supported artifact or
declaration is missing; only these get the install advice). A `warning` with
zero warnings and zero failures names its `not_testable` checks. When the
axis-order check is planned, `summary.coordinate_order` keeps its static limit
apart from runtime evidence: it lists only checks in the same result that read
a known coordinate pair back (exactly `geodata.coordinate_pair_equals`, run
directly or as an attested expectation's `check`) and actually executed, each
with its own status, and says so when there is none. It never presents the static check as a runtime assertion.

`--rerun` and `--metamorphic` report progress on stderr while they run; see
the README's `openmapstack verify` section for `--progress-file`, `--quiet`
and the `openmapstack-step: <id>` marker.

## Explicit delivery targets

`delivery.schema: openmapstack-delivery/v1` makes target selection authoritative.
Absent `delivery` retains legacy v1 planning; new templates record the dashboard
explicitly. Core analytical/provenance checks always apply to their declared
artifacts. Target selection cannot opt out of them.

- `delivery.declaration_valid` checks supported target identities and output/input
  bindings. `presentation.layers_reference_outputs` checks persistent map-layer
  lineage without PyQGIS or a browser. It also runs for a project without
  `delivery` that declares map layers.
- `delivery.<id>.evidence_matches` reads the selected view's embedded metadata,
  JSON receipt, and analytical bytes. Missing selected files fail. Changed
  semantics/input/view hashes fail, even if the pipeline rewrites its receipt.
- Selected web targets get `delivery.<id>.web_view_loads`: local browser smoke,
  visible provenance and warnings. Missing Playwright/Chromium is `not_testable`;
  loaded-page errors or missing required visible content fail. The retained
  export is checked; live hosted state is not queried or certified.
- Selected QGIS targets get the existing static/native checks under
  `delivery.<id>.qgis.*`, using the declared archive path, even when the archive
  is missing. Native runtime unavailability remains `not_testable`. A stray
  unselected `project.qgz` does not activate this plan.
- Selected map-primary built-in dashboards also get
  `delivery.<id>.dashboard_loads_in_browser`, using the existing visual checker.
  Its failure and missing-capability semantics remain unchanged. External BI
  views do not inherit dashboard-specific tabs/controls.
  With a declared design language, `visual.dashboard_loads_in_browser` checks
  all declared pages once; absent `views:`, it uses the selected web output paths.
- Table download links are inspected in each selected web view; desktop-only
  delivery does not require a dashboard. Shared table/source/CRS/control
  semantics remain checked.
- Clean reruns require unchanged delivery selection and regenerated target
  artifacts/evidence. Pipeline-generated evidence is consistency evidence, not
  an independent answer key or proof of every rendered pixel.

See [the delivery contract](../skills/open-map-stack/references/project-spec.md#20-selectable-delivery--openmapstack-deliveryv1)
for serialization, hosted evidence and explicit migration.

## Current plan

“Regression evidence” names representative eval cases. Direct unit tests also
exercise positive, negative, and unavailable-dependency paths for every public
checker where applicable.

| Check | Plan condition | Establishes | External dependency / `not_testable` causes | Regression evidence |
|---|---|---|---|---|
| `project.parses` | always | manifest is readable YAML | none; malformed/missing manifest fails | cases 001, 007, 070–073 |
| `project.conforms_to_schema` | always | instance conforms to packaged v1 schema | none | broad contract suite; mutations 901–921 |
| `project.graph_resolves` | always | processing symbols form a resolvable graph | none | 003, 903 |
| `project.duckdb_axis_order_explicit` | Python pipeline with preferred engine `duckdb` or `duckdb-spatial` | warning for literal transforms/GDAL exports with no explicit setup evidence | all other outcomes are `not_testable`, never `passed`: static analysis cannot prove axis order; only a separate runtime coordinate-order assertion can confirm it | 970-duckdb-axis-setting-missing (diagnostic), 971-duckdb-axis-setting-wrong (runtime mutation) |
| `project.one_canonical_pipeline` | always | one executable entrypoint is declared | missing declaration is a failure | 005 |
| `project.assumptions_have_rationale` | always | assumptions are explicit and reasoned | none | 001, 070–073 |
| `project.status_agrees_with_validation_report` | always | project status does not launder report state | missing report is `not_testable` | 004 |
| `project.parameters_match_steps` | `runtime.implementation.parameters` is declared | parameters are well-formed and agree with the processing steps they are bound to | none; malformed or drifting declarations fail | direct parameter-contract tests; case 015 |
| `project.no_tool_declared_as_package` | `runtime.environment` has a flat entry in the place of a Python package pin (not `python`, `packages`, a native tool or the `tools` mapping) | no such entry names a known language runtime or package manager of another ecosystem | a known one is a `warning`, code `tool_declared_as_package`; a name not on the short known list cannot be told apart offline and passes | 001; 021 and 024 without a gate; mutation 955 |
| `project.declared_files_exist` | at least one output path is declared | all declared outputs exist | none; missing output fails | 001, 909 |
| `provenance.every_source_has_provider_and_access` | always | sources identify provider, method, and retrieval time | none | broad contract suite |
| `provenance.every_source_pinned` | always | every source is pinned by version identity, a hash-matched local snapshot, or an unexpired, accessible backend snapshot | none; a mutable alias is `source_unpinned`, a snapshot that cannot deliver its bytes again is `not_reproducible`, a malformed pin is `pin_invalid` | 906, 926; direct pin-class tests |
| `provenance.no_inline_credentials` | always | no source embeds a secret and `access.connection` is a reference | none | 927; direct credential-hygiene tests |
| `provenance.license_present_where_required` | always | every source has declared licence metadata | none | broad contract suite |
| `provenance.rationale_present` | always | source selection rationale is recorded | none | broad contract suite |
| `overrides.every_override_has_provenance` | always | declared overrides carry provenance | none; zero overrides is valid | 002, 003, 012, 013, 920, 921 |
| `overrides.evidence_not_placeholder` | always | override evidence is not a placeholder | none | 002, 003, 012, 920 |
| `validation.required_all_present` | always | required checks appear exactly once | missing report is `not_testable` | 001, 908 |
| `validation.no_implicit_pass` | always | every report check has an explicit four-state result | missing report is `not_testable` | 004, 908 |
| `validation.warning_or_failed_propagates_to_status` | always | report aggregate reflects non-passing checks | missing report is `not_testable` | 004, 071, 072 |
| `validation.run_environment_matches_declared` | `runtime.environment` pins at least one Python package version (`python`, native tools, the `tools` mapping and a flat known tool of another ecosystem are not installed by `run` and do not count) | at least one pinned package is stored in the run record of `runs.latest` (as a key of `environment` or of a `packages` mapping inside it), and every stored one has a version inside its pin; the result names the pinned packages that the record stores no version for | a version outside the pin is a `warning`, not a failure: the contract does not make the declaration binding; a missing record, a record without an environment, or a record that stores none of the pinned packages is `not_testable` | 001, 016, 037; mutations 999, 997; guard in 955 |
| `validation.run_record_matches` | always | report, manifest, inventories, hashes, and files agree | missing report is `not_testable`; missing or false records fail | 001; mutations 901–921 |
| `visual.credits_visible_in_browser` | explicit visual execution only (not ordinary verify) | associated tab opens; computed-visible block and field text match identity/time/links at desktop/mobile sizes | unavailable browser is `not_testable`; hidden or unreachable block/fields fail | 031, 970; optional Chromium tests |
| `credits.declaration_valid` | always | declared author/toolkit and offset-bearing canonical time are complete | neither identity field is an explicit legacy warning; partial or invalid metadata fails | 028–030, 958; direct declaration tests |
| `credits.rendered_matches` | always | selected HTML/QGIS views, declared report pages, or known legacy view paths expose matching author/toolkit links and canonical time | legacy missing fields warn; missing/stale/hidden credits and mismatched links fail; no browser/QGIS runtime needed; hidden panels require valid visible tab associations with visible implicit labels; all fields/email/link text excludes hidden descendants; only simple unique inline declarations are classified; ambiguous CSS is `not_testable` and points to the browser check; translated QGIS headers bind identity/time/links without English labels, including the abstract author line; attribution prose meaning, remote reachability and CSS/JS visibility excluded | 028–030, 959–969; direct HTML/QGIS mutation tests |
| `expectation.<id>` | once per `validation.expectations[]` entry | an independently attested known answer agrees with the produced artifact | unverified, incomplete, changed, or input-stale attestations warn without executing; allowlisted checks need DuckDB Spatial | direct attestation, staleness, path-safety, and checker-failure tests |
| `metamorphic.declarations_valid` | `validation.metamorphic` is declared | every relation parses, names an implemented relation, and addresses declared outputs | none; structural only, nothing executes | direct declaration tests; cases 015, 923–925, 981–982 |
| `metamorphic.<id>` | `--metamorphic` and the relation is declared | the declared invariant holds under the relation's controlled perturbation | executes the canonical entrypoint in an isolated copy; unmet data preconditions, source/output formats other than GeoJSON, Parquet and GeoPackage, DuckDB absent for Parquet, timeouts, oversize sources, a pipeline that replaces the perturbed source, a CRS swap that leaves a listed measure unchanged, and a monotonic variant that selects exactly the baseline features are `not_testable`; a crashing variant or one that mutates the project's inputs fails | 015 (holds); 923 `permutation_changed_output`, 924 `monotonicity_violated`, 925 `duplicates_changed_output`, 981 `exclusion_monotonicity_violated`, 982 `measures_depend_on_crs` |
| `geodata.crs_not_used_for_metrics` | always | manifest does not declare geographic CRS for metric work | none | 001, 007, 902, 914 |
| `geodata.geometry_all_valid` | once per declared geodata output (`kind` undeclared or `geodata`) | every geometry in the artifact is present and valid; WKB is decoded for inspection | DuckDB Spatial; unsupported formats and unreadable artifacts are `not_testable`, missing files fail separately | 001, 011, 918 |
| `geodata.dataset_crs_is` | once per readable geodata output with declared EPSG | artifact CRS agrees with the manifest | DuckDB Spatial; absent declared EPSG/addressing and unreadable metadata are `not_testable`; readable geometry lacking actual CRS metadata fails, including bare WKB Parquet | 001, 007, 914, 919 |
| `raster.crs_matches_declared` | once per `kind: raster` output | the file carries a CRS, it is `raster.crs` (WKT without authority codes is matched by its EPSG code), and it is the `crs` of the generating step where that step declares one; a geographic raster whose step declares no `crs` is a warning (`crs_geographic_step_undeclared`) | `openmapstack[raster]` (`rasterio`, needs Python 3.12 or newer); missing `rasterio` is `not_testable` (`raster_reader_missing`), a file that cannot be opened is `not_testable` (`raster_unreadable`), `--fast` skips the check; a missing file, an invalid declaration (unknown or contradictory fields) or a file that is not a GeoTIFF (`not_geotiff`) fails | direct raster-check tests |
| `raster.grid_matches_declared` | once per `kind: raster` output | the upper-left corner and the pixel size are those of `raster.grid`, within a millionth of a pixel; the grid is north-up (not south-up, mirrored, rotated or sheared) | as `raster.crs_matches_declared` | direct raster-check tests |
| `raster.nodata_matches_declared` | once per `kind: raster` output | every band stores the declared nodata value (`nan` equals `nan`; a float32 band is compared as float32) | as `raster.crs_matches_declared` | direct raster-check tests |
| `raster.dtype_matches_declared` | once per `kind: raster` output | every band has the declared data type | as `raster.crs_matches_declared` | direct raster-check tests |
| `raster.values_within_declared_range` | `kind: raster` output declares `raster.value_range` | every valid pixel of every band is finite and inside the inclusive range; pixels the file marks invalid are left out; reads the file block by block | as `raster.crs_matches_declared`; a raster with no valid pixel is a warning (`no_valid_pixels`) | direct raster-check tests |
| `raster.values_are_declared_classes` | `kind: raster` output declares `raster.classes` | every valid pixel of every band holds a declared class code; pixels the file marks invalid are left out; it does not establish that a class is in the right place or that every class occurs | as `raster.crs_matches_declared`; a raster with no valid pixel is a warning (`no_valid_pixels`) | direct raster-check tests; cases 034, 985, 992 |
| `raster.extent_within_aoi` | `kind: raster` output, `project.aoi` is declared and the output is not `extent: global` | the file's bounds lie inside the AOI grown by half its width and height on each side, compared in the raster's CRS; the bounds are checked, not the extent of valid pixels | as `raster.crs_matches_declared`; a file without a CRS or an AOI that cannot be transformed is `not_testable`; an invalid AOI fails | direct raster-check tests |
| `raster.cog_valid` | `kind: raster` output declares `raster.cog: true` | the TIFF directories are laid out as a COG: an image above 512 pixels on a side is tiled, every directory precedes the image data, overviews run from large to small and their data from small to large, no overview is in a separate `.ovr` file; block leaders, trailers and the tile order inside one level are not inspected | as `raster.crs_matches_declared`; a large image without overviews is a warning (`cog_no_overviews`) | direct raster-check tests |
| `tables.readable` | once per `kind: table` output | the file is a table with a header row and distinct column names | CSV and JSON records always run; XLSX and Parquet need DuckDB (XLSX also its `excel` extension), otherwise `not_testable`; missing or malformed files fail | direct table-check tests |
| `tables.not_empty` | once per `kind: table` output | the table has at least one data row | as `tables.readable` | direct table-check tests |
| `tables.columns_declared` | once per `kind: table` output | declared columns exist and their values match the declared type (plain numbers; ISO dates and date-times that exist on the calendar, a date-time with its time of day) | as `tables.readable`; an output that declares no columns fails | direct table-check tests |
| `tables.key_unique` | `kind: table` output declares `table.key` | key columns are never blank and never repeat | as `tables.readable` | direct table-check tests |
| `tables.downloads_consistent` | `kind: table` output declares `downloads` | every download format exists beside the output and holds the same columns and values | as `tables.readable`; a missing format fails | direct table-check tests |
| `presentation.tables_reference_table_outputs` | `presentation.tables` is declared | every table view shows a `kind: table` output and offers only its declared downloads | none | direct presentation tests |
| `presentation.table_downloads_linked` | `presentation.tables` is declared | the delivered dashboard links every declared download file | no dashboard HTML is `not_testable` | direct presentation tests |
| `presentation.layers_reference_outputs` | `delivery` is declared, or `presentation.map.layers` is not empty | every map layer's `source` names an output, a format variant of one, or an override layer; browser-local draft layers are exempt | none; reads the manifest only, with no PyQGIS or browser | 001, 020, 022; mutations 939 delivery and 939 map layer (the checker); `tests/test_map_layer_sources.py` and the `verify` goldens (planning without `delivery`) |
| `presentation.layers_use_semantic_roles` | always | declared map layers carry semantic roles | no layers produces a warning | 001, 006 |
| `presentation.controls_match_pipeline` | always | top-level and page-specific canonical controls agree with processing expressions and overrides; variant switches open at one of their options and show declared columns | controls without an addressable matching step are currently outside the predicate | 001, 003, 006; direct page-control tests |
| `presentation.edit_targets_reference_real_sources` | always | editing targets resolve to declared sources | none; no targets is valid | 001, 003, 006 |
| `findings.artifact_matches` | `findings` is declared | Markdown/frontmatter agree with the current run, validation, analytical context and cited output definitions; file inventories hash the primary result and every declared table download; see [Findings](../skills/open-map-stack/references/project-spec.md#findings) | core dependencies | findings unit tests; case 027 and mutations 950–952, 956–957 |
| `visual.dashboard_loads_in_browser` | `presentation.design_language` is declared | every page in `views:` (or the dashboard) loads without errors and every declared control, layer group, panel and reset works through the state protocol of `design-language.md` s. 5, on whichever tab it sits, without scrolling the page outside a report; the mobile map keeps half the screen width | Playwright with Chromium (`openmapstack[visual]`); missing Playwright or browser, and remote scripts or styles that cannot be fetched from this machine, are `not_testable`; an unknown language version fails | direct state-protocol browser tests |
| `qgis.static_valid` | `project.qgz` exists | archive, document, and local datasource structure are valid; local datasources are relative paths | none | 001, 910, 913 |
| `qgis.datasources_portable` | `project.qgz` exists | local file datasources use an allowlisted format every QGIS build reads (GeoPackage, GeoJSON, FlatGeobuf, Shapefile, GeoTIFF) | other formats warn (`datasource_format_not_portable`); remote/provider datasources are out of scope; malformed QGIS document fails | 001 |
| `qgis.styles_declared` | `project.qgz` exists | vector layers declare renderers/styles | malformed QGIS document fails | 001, 006, 912 |
| `qgis.groups_match_manifest` | `project.qgz` exists | QGIS layer groups match manifest groups | malformed QGIS document fails | 001, 006 |
| `qgis.every_layer_declares_crs` | `project.qgz` exists | every QGIS layer declares CRS | malformed QGIS document fails | 001, 006 |
| `qgis.layer_crs_matches_data` | `project.qgz` exists | each local GeoJSON/GeoPackage layer declares the CRS its data is in (GeoJSON without `crs` is EPSG:4326) | no comparable layer is `not_testable`; malformed QGIS document fails | 001 |
| `qgis.layer_ids_survive_load` | `project.qgz` exists | read from the document alone, as QGIS 3.44 reads it: QGIS keeps every layer id on load (an id of ten characters or fewer is replaced), no id is used twice, every layer tree entry names a layer id exactly, and the layers have tree entries | none; an embedded layer's id is judged by the same rule, and an embedded group, whose layers are in another project, is a warning (`embedded_group_not_judged`); fails also for an id that is not plain text (`layer_id_not_plain`: stricter than QGIS) and for layers with no tree entry at all (`layer_tree_empty`); one layer outside a tree that has entries is a warning (`layer_not_in_tree`), as is a pre-2.4 `<legend>` project; a document with no layers is `not_testable`; a malformed document fails | 001, 006, 020, 022; mutation 998 `layer_id_too_short` |
| `qgis.layer_tree_resolves` | `project.qgz` exists | in QGIS itself, every layer tree entry of the opened project holds a loaded layer, and loaded layers have tree entries | system PyQGIS; missing PyQGIS is `not_testable`; a project with no layers is `not_testable`; one loaded layer outside a tree that has entries is a warning | 001, 006 (visual leg); direct tests in the QGIS container |
| `qgis.runtime_load` | `project.qgz` exists | QGIS opens the project, creates every layer the document declares (`layers_not_created` names a layer it dropped, or counts it when its id is one QGIS replaces: unknown layer type, embedded layer the other project does not hold, second layer under one id) and reports valid layers | system PyQGIS; missing PyQGIS is `not_testable`, and so is a document QGIS opens and a standard XML parser refuses (`declared_layers_unreadable`) | 001, 006, 020, 022; `layers_not_created` by direct tests in the QGIS container |
| `qgis.layers_match_manifest` | `project.qgz` exists | QGIS layers correspond to declared presentation sources | malformed QGIS document fails | 001, 006 |
| `rerun.no_chat_dependency` | always | declared implementation files do not depend on chat/transcript state | missing canonical dependencies are `not_testable` | 005 |
| `rerun.clean_execution_succeeded` | `--rerun` | canonical pipeline succeeds and post-run validation passes in an empty workspace | unstartable or failed execution fails; absent runner evidence is `not_testable` | 005 |
| `rerun.outputs_semantically_equal` | `--rerun` and at least one readable geodata output | normalized outputs are equivalent across runs (GeoJSON/JSON, Parquet, GeoPackage without its write timestamp; other formats by bytes) | DuckDB Spatial for Parquet; files that are byte-identical across the two runs (except SQLite/GeoPackage files or files with `-wal`/`-journal` sidecars) are equal without normalization; files that differ and cannot be normalized are `not_testable` | 005 |
| `rerun.rasters_semantically_equal` | `--rerun` and at least one `kind: raster` output or declared `.tif` or `.tiff` output (`kind` undeclared or `geodata`) | each GeoTIFF matches across runs on CRS, affine transform, dimensions, band count, per-band dtype, nodata (`NaN` equals `NaN`), band scale, band offset, per-band validity mask, and exact per-band pixel values at valid pixels (`NaN` equals `NaN` for floats, and for the real and imaginary parts of complex pixels; no tolerance; stored values under pixels invalid in both files are ignored); reads whole bands into memory | `openmapstack[raster]` (`rasterio`, needs Python 3.12 or newer); files that are byte-identical across the two runs (without a `.msk` or `.aux.xml` sidecar next to either file) are equal without opening `rasterio`; missing `rasterio` is `not_testable` (`raster_reader_missing`), missing rerun workspace is `not_testable` (`rerun_workspace_missing`), and files that differ and cannot be opened are `not_testable` (`normalize_error`), unless another raster has a confirmed difference (which fails with both mismatch evidence and read errors); missing files fail | direct raster-rerun tests |
| `rerun.tables_semantically_equal` | `--rerun` and at least one `kind: table` output | each table and every declared download holds the same columns and rows across runs, compared by value in any row order | as `tables.readable`; files that are byte-identical across the two runs are equal without normalization; files that differ and cannot be normalized are `not_testable` | direct table-check tests |
| `rerun.validation_report_reproducible` | `--rerun` | validation evidence reproduces after nondeterministic fields are removed | missing report in either run is `not_testable` | 005 |
| `overrides.source_files_byte_identical` | `--rerun` and immutable source/override files exist | clean rerun did not mutate declared inputs | missing files/workspace are `not_testable` | 001, 002, 005, 911 |

## Deliberate exclusions from the automatic plan

The shipped library has additional assertions used by fixture cases. They do
not automatically enter user-project verification until the manifest can
address them without guessing:

- known-answer checks enter the plan only through an independently attested
  `validation.expectations[]` entry; arbitrary checker names are rejected;
- duplicate/null checks require a declared entity key and nullability
  contract;
- API completeness and semantic-predicate checks require a named source and
  backend-specific evidence;
- cross-project presentation consistency requires an explicit comparison
  project;
- browser behaviour runs for projects declaring `presentation.design_language`
  and for the selected map-primary delivery targets above; legacy projects keep
  their previous plan. Additional cartographic predicates remain outside it;
- validation evidence recomputation requires machine-readable declarations
  mapping report fields to artifacts and metrics;
- clean-rerun checks run only when the user supplies `--rerun`, and declared
  metamorphic relations execute only with `--metamorphic`; both rerun the
  pipeline, which the static plan must never do implicitly.

These omissions are reachability gaps, not implicit passes. They should enter
the plan only with a versioned addressing contract and their own mutation
coverage.

Geometry evidence recomputation resolves the actual geometry column rather than assuming `geom`.
An `invalid_geometry_count` declaration may provide `geometry_field` when needed to disambiguate;
null geometries count as invalid. GeoParquet CRS-qualified columns work with nonstandard names,
and typed CRS metadata is checked even for empty datasets. Missing Spatial remains `not_testable`.
