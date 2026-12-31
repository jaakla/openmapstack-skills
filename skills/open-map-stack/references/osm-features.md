# OSM features

Use this reference to turn a pinned OSM extract into features, counts or a smaller extract. Access paths and how to pin a dated extract are in [data-sources.md](data-sources.md).

### OSM POIs need spatial dedup before counting

OSM's tagging conventions mean a single real-world POI is frequently encoded as multiple features. A school typically has the campus polygon tagged `amenity=school`, plus each individual building inside it, plus sometimes entrance nodes — every one of which `osmium tags-filter nwr/amenity=school` will return. Naive counts of "schools in Tartu" come back ~5× higher than the real number for this reason. Bus stops are similar (`highway=bus_stop` node + `public_transport=platform` polygon + `public_transport=stop_position` node for the same shelter).

**Rule of thumb: dedup every category by snap-to-grid in a metric CRS before treating it as a POI set.** Grid size depends on category footprint:

| Category | Grid size in metric CRS |
|---|---|
| schools | 100 m (campus-sized) |
| kindergartens | 80 m |
| pharmacies | 30 m |
| groceries | 30 m |
| healthcare | 50 m |
| public-transport stops | 30 m |

DuckDB Spatial pattern (Estonia / EPSG:3301):

```sql
WITH binned AS (
  SELECT *,
    CAST(ST_X(geom_3301) / 80 AS INTEGER) AS gx,
    CAST(ST_Y(geom_3301) / 80 AS INTEGER) AS gy
  FROM raw_pois
)
SELECT
  gx, gy,
  -- prefer a representative with a non-empty name
  FIRST(osm_id ORDER BY (CASE WHEN name = '' THEN 1 ELSE 0 END), length(name) DESC) AS osm_id,
  FIRST(name   ORDER BY (CASE WHEN name = '' THEN 1 ELSE 0 END), length(name) DESC) AS name,
  ST_Centroid(ST_Union_Agg(geom_3301)) AS centroid_3301
FROM binned
GROUP BY gx, gy;
```

Spot-check the output: counts should match local intuition (Tartu has ~25 primary/secondary schools; if the dedup leaves 188, the grid is too tight or the filter is too loose).
