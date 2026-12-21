# Spatial SQL

Use this reference when writing or reviewing spatial SQL for DuckDB Spatial, PostGIS, BigQuery GIS, Snowflake geospatial, Sedona, or similar engines. Keep the workflow tool-neutral: discover the schema, bound the query, validate in SQL, then use a rendered map only after the data checks pass.

## Required workflow

1. **Discover schema before writing SQL.** Inspect available databases/schemas/tables, geometry columns, data types, geometry type, SRID/CRS, row counts, and candidate tables. When multiple tables could answer the question, sample each candidate and prefer the source with richer, cleaner attributes.
2. **Resolve the target area.** For named places, query the actual boundary source first: Overture `division_area`, an admin-boundary table, a user-supplied polygon, or another authoritative boundary. Return candidate rows and choose by subtype/class/admin level, not memory. Preserve bbox constants at full precision.
3. **Draft a bounded query.** Select only needed columns, add attribute/date filters early, add `LIMIT` for exploration, and alias map output geometry as lowercase `geometry` when the consuming map stack expects that convention.
4. **Use bbox overlap plus an exact predicate.** Bbox is a scan gate, not the geography. Use overlap logic so features crossing the target boundary are included, then apply `ST_Intersects`, `ST_Within`, `ST_Covers`, or the exact predicate the analysis requires.
5. **Validate before presenting.** Run cost/dry-run checks where available, row-count checks, geometry validity checks, area/length sanity checks, and query-plan checks for expensive queries.
6. **Review the map only after SQL validation.** Render a map or snapshot when visual output is part of the task, inspect it, then claim visual findings. Do not describe map-visible patterns from table rows alone.

## Bbox pattern

Prefer overlap, not containment:

```sql
-- Correct: feature bbox overlaps the area bbox.
AND feature_xmax >= area_xmin
AND feature_xmin <= area_xmax
AND feature_ymax >= area_ymin
AND feature_ymin <= area_ymax

-- Then apply exact geography.
AND ST_Intersects(feature_geometry, area_geometry)
```

Avoid containment gates for area queries:

```sql
-- Wrong for features that can cross the area edge.
AND feature_xmin >= area_xmin
AND feature_xmax <= area_xmax
```

Containment is only appropriate when the question explicitly asks for features fully inside the bbox, and even then prefer an exact predicate such as `ST_Within` against the real boundary.

## Validation gates

Run the checks that fit the engine and task:

* **Cost / dry run:** BigQuery dry-run bytes, Snowflake warehouse expectations, or cloud engine explain/cost tools. If over budget, tighten bbox, filters, date ranges, columns, or aggregation resolution before executing.
* **Row count:** Run `COUNT(*)` on the filtered result. Zero rows require debugging before presenting: check bbox direction, CRS, target-area match, exact predicate, attribute filters, and column names.
* **Geometry validity:** Use `ST_IsValid`, `ST_IsValidReason`, or engine equivalents after imports, transforms, overlays, dissolves, or simplification.
* **Area / length magnitude:** For polygon outputs, compute total area. For line outputs, compute total length. Report units honestly: geography functions return meters in many engines; planar geometry returns CRS units.
* **Query plan:** Use `EXPLAIN` / `EXPLAIN ANALYZE` for recurring or slow queries. Confirm spatial indexes, bbox pruning, partition pruning, or file pruning are active.
* **Preview rows:** Inspect a small bounded sample for IDs, names, geometry presence, nulls, and surprising categories before exporting or mapping.

## Engine notes

### PostGIS

Discover spatial tables and SRIDs before querying:

```sql
SELECT f_table_schema, f_table_name, f_geometry_column, type, srid
FROM geometry_columns
ORDER BY f_table_schema, f_table_name;
```

Use `&&` as the index-backed bbox gate, then the exact predicate:

```sql
WITH area AS (
  SELECT geom
  FROM admin_boundaries
  WHERE name ILIKE '%Berlin%'
  LIMIT 1
)
SELECT s.id, s.geom AS geometry
FROM segments s
CROSS JOIN area a
WHERE s.geom && a.geom
  AND ST_Intersects(s.geom, a.geom);
```

For meter distances on lon/lat data in PostGIS, default to `geography`. `ST_DWithin` and `ST_Distance` on `geography` compute on the spheroid by default, so they are correct at any location and extent. Use a projected CRS instead only when the data's extent is known and lies within that CRS's area of use, for example EPSG:3301 for data confined to Estonia. Do not pick a UTM zone or national grid for an unknown or multi-zone extent. This default covers distance tests only: `ST_Buffer` on `geography` is not geodesic. It buffers in a planar projection PostGIS chooses for the input's extent, and may misbehave when the input is much larger than a UTM zone or crosses the dateline ([PostGIS `ST_Buffer`](https://postgis.net/docs/ST_Buffer.html), checked 2026-09-25). Create GIST indexes on the exact expression the predicate uses, not merely on the stored geometry column (see below), and verify with `EXPLAIN ANALYZE`.

An index serves only the expression it was built on. A GIST index on `geom` is **not** used by `ST_DWithin(p.geom::geography, s.geom::geography, 500)`: the cast is a different expression. Without a matching index the planner may scan many rows; inspect the actual plan. Choose one consistent option:

```sql
-- Option 1: index the geography expression the predicate uses (example: both columns are lon/lat EPSG:4326)
CREATE INDEX parcels_geog_gix ON parcels USING GIST ((geom::geography));
SELECT DISTINCT p.id
FROM stops s
JOIN parcels p ON ST_DWithin(p.geom::geography, s.geom::geography, 500);

-- Option 2: a metric projected CRS, indexed on the same expression. Only when the data's extent is
-- known and lies within the CRS's area of use (e.g. EPSG:3301 for Estonia-only data).
-- Requires a known source CRS and a supported transform.
CREATE INDEX parcels_3301_gix ON parcels USING GIST (ST_Transform(geom, 3301));
SELECT DISTINCT p.id
FROM stops s
JOIN parcels p ON ST_DWithin(ST_Transform(p.geom, 3301), ST_Transform(s.geom, 3301), 500);

-- Option 3: the schema cannot change and only a GIST index on the stored geom exists (both columns
-- lon/lat EPSG:4326, example data up to 59°N). A bounding box in degrees, served by the geom index,
-- comes first; the exact geography test then decides. Choose the box width as described below.
SELECT DISTINCT p.id
FROM stops s
JOIN parcels p
  ON p.geom && ST_Expand(s.geom, 500 / (111319 * cos(radians(59.1))), 500 / 110574.0)
 AND ST_DWithin(p.geom::geography, s.geom::geography, 500);
```

Option 3 returns the right rows only if the box covers the whole distance, because the exact test sees only the rows the box lets through; a box that is too narrow loses matches without any error. For a distance `d` in metres, take `φmax`: the largest absolute latitude in the data plus the search distance, rounded up (59.1° in the example). A degree of latitude is never shorter than 110,574 m, so `d / 110574` degrees covers `d` north–south. A degree of longitude is at least `111319 · cos φ` metres, so `d / (111319 · cos φmax)` degrees covers `d` east–west everywhere up to `φmax`. Do not use one width for both axes: away from the equator a degree of longitude is much shorter than a degree of latitude. The box does not work near the poles or across the antimeridian; use Option 1 or 2 there. Check the plan: the GIST index on `geom` must appear with `&&` in its `Index Cond`.

`geom::geography` requires a supported longitude/latitude CRS. PostGIS 2.2+ supports geodetic CRSs beyond EPSG:4326; projected coordinates must first be transformed to a supported geodetic CRS, for example `ST_Transform(geom, 4326)::geography`. Index that exact expression when using it in the predicate. A suitable local projected CRS with metre units is another option, not the only option for non-4326 inputs. Establish the real source CRS; do not relabel projected or unknown coordinates as 4326.

A functional `ST_Transform` index depends on CRS definitions and PROJ behavior. After changes affecting the transformation, rebuild the index and recompute any stored transformed coordinates as needed; a stored column does not maintain itself when those definitions change.

Confirm whether the plan uses the intended index and its `Index Cond`. A `Join Filter` alone does not demonstrate index use. A sequential scan can be reasonable for small tables; assess the full plan rather than promising a particular join strategy. SQL that was not run remains unexecuted.

Source: [PostGIS geography documentation](https://postgis.net/docs/using_postgis_dbmanagement.html#PostGIS_Geography), checked 2026-09-23.

### DuckDB Spatial

From DuckDB 1.5.3, `geometry_always_xy` and `ST_SymDifference` are both
available. Older versions can export GeoJSON without a CRS, so check the
version before relying on either.

After loading Spatial, set `geometry_always_xy = true` on **each connection**
before reprojection or GDAL I/O, including `COPY … (FORMAT GDAL, … SRS …)`.
The setting belongs to the connection. Unset, its behaviour depends on the
version: DuckDB 1.5 keeps the authority axis order and warns, 2.0 makes the
affected functions fail, and 2.1 is announced to default to `true`:

```sql
LOAD spatial;
SET geometry_always_xy = true;
```

Normally use `true`: GIS `[x, y]`, or `[longitude, latitude]` for geographic
coordinates. Use `false` only for an intentional, documented authority-axis
workflow with independent coordinate checks. Do not depend on a version's
default, or assume the per-call `always_xy` argument configures GDAL exports.
Keep explicit `always_xy := true` on transforms when it makes the x/y contract
clearer. Verify an asymmetric known point against its source before delivery; a
swapped point must fail that assertion. Reading the SQL cannot prove axis order:
the independent runtime coordinate-order assertion is the guarantee. See
[DuckDB's axis-order migration](https://duckdb.org/2026/03/09/announcing-duckdb-150#breaking-change-flipping-of-axis-order).

> **If OpenMapStack is installed:** it requires `duckdb>=1.5.3` for the reason
> above. `openmapstack.checks.spatial.configure_spatial_axes(connection)` sets
> the axis order on a connection. The static `project.duckdb_axis_order_explicit`
> check warns when sensitive literal SQL has no explicit setup evidence;
> otherwise it returns `not_testable`, never `passed`.

For Overture and other GeoParquet datasets with a `bbox` struct, use bbox overlap for predicate pushdown:

```sql
WHERE bbox.xmax >= 24.5
  AND bbox.xmin <= 25.0
  AND bbox.ymax >= 59.3
  AND bbox.ymin <= 59.5
```

When a real boundary is available, combine the bbox gate with `ST_Intersects`. Keep CRS labels consistent (`EPSG:4326` vs `OGC:CRS84`) before joining geometries.

### BigQuery GIS

Use `INFORMATION_SCHEMA` to confirm table and column names. For Overture public data, resolve named areas through `division_area`, copy the full-precision bbox values into the query, and use both bbox overlap and `ST_INTERSECTS`.

Always dry run and cap bytes before execution:

```bash
bq query --use_legacy_sql=false --dry_run --format=json --maximum_bytes_billed=10737418240 'SELECT ...'
```

If estimated bytes exceed budget, rewrite cheaper before running. Use `ST_AREA` and `ST_LENGTH` for geography magnitude checks.

### Snowflake

Confirm Overture Marketplace shares or the relevant database are installed before writing analysis SQL:

```sql
SHOW DATABASES LIKE 'OVERTURE_MAPS__%';
```

Snowflake Overture bbox fields are usually semi-structured values, so cast explicitly:

```sql
AND s.bbox:xmax::float >= 13.08834457397461
AND s.bbox:xmin::float <= 13.761162757873535
AND s.bbox:ymax::float >= 52.33823776245117
AND s.bbox:ymin::float <= 52.67551040649414
AND ST_INTERSECTS(s.geometry, a.geometry)
```

Validate with `COUNT(*)` and bounded previews before exporting. Keep extraction limits explicit unless the user asks for a full export.

### Sedona / Wherobots-style SQL

Do not rely on PostGIS `&&`; use explicit bbox overlap fields when available, then `ST_Intersects`:

```sql
AND s.bbox.xmax >= area_xmin
AND s.bbox.xmin <= area_xmax
AND s.bbox.ymax >= area_ymin
AND s.bbox.ymin <= area_ymax
AND ST_Intersects(s.geometry, a.geometry)
```

Prefer metadata queries that return rows over UI-only `SHOW` output when running through SQL connectors. Confirm geometry column names and CRS before drafting the final query.

## Map / snapshot review

A map is a validation surface, not a substitute for SQL checks.

* Render a map, screenshot, notebook map, or browser view before making visual claims.
* Check that the output is in the expected area, uses the expected geometry type, and is not blank, shifted, inverted, over-zoomed, or missing obvious coverage.
* Look for duplicates, boundary clipping errors, bbox-only rectangular overshoot, wrong CRS, and swapped latitude/longitude.
* Lock the initial view to the scale where the insight is readable.
* If the rendered view contradicts row counts or area/length checks, debug the SQL first.
