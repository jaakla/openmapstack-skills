---
schema: openmapstack-findings/v1
project_id: terrain-slope-tartu-south
question: How steep is the terrain surface in Kambja, Nõo and Tartu municipalities,
  and which of the three is the steepest?
run_id: run-20261223-194759
scope: the three municipalities Kambja, Nõo and Tartu, as bounded on 1 December 2024
validation:
  status: passed
  checks:
  - id: sources_match_pins
    status: passed
  - id: grid_inside_tile
    status: passed
  - id: slope_in_range
    status: passed
  - id: every_zone_has_pixels
    status: passed
  - id: zone_pixels_sum_to_raster
    status: passed
validation_report: validation/latest-report.json
context_sha256: sha256:8eef75bc7cb9747431af9570b1007ea1b0a29db7c695d8b39e25fbb53947c908
assumptions:
- id: A1
  statement: Slope is the steepest gradient of the elevation surface at a pixel, in
    degrees from horizontal, computed with Horn's method from the eight neighbours
    on a 30 m grid.
  rationale: Horn's method is the common default for rough terrain and is stated so
    the figure can be compared with other tools.
- id: A2
  statement: Slope is measured in EPSG:3301 (L-EST97), where one grid unit is one
    metre in both directions and elevation is in metres.
  rationale: The source tile is geographic. At 58° north a degree of longitude is
    about half as long as a degree of latitude, so a gradient taken on the geographic
    grid would be wrong in one direction.
- id: A3
  statement: A pixel belongs to the municipality that holds its centre. Pixels outside
    the three municipalities are nodata and enter no statistic.
  rationale: Every pixel is counted once, and the zone totals add up to the raster.
- id: A4
  statement: '"Steep" means steeper than 5 degrees.'
  rationale: A plain threshold for this lowland region; it is a declared parameter,
    not a standard.
warnings:
- id: surface_not_terrain
  severity: medium
  layer: slope
  issue: surface_model_not_bare_earth
  statement: The elevation source is a surface model. Buildings and forest edges add
    slope that the bare ground does not have.
  mitigation: Use a bare-earth terrain model, such as the national lidar terrain model,
    for ground slope.
- id: pixel_size
  severity: low
  layer: slope
  issue: resolution_limit
  statement: Slope is measured over 30 m pixels. Banks, ditches and other features
    narrower than that are smoothed out.
  mitigation: Use a finer elevation model where short slopes matter.
findings:
- id: steepest_zone
  statement: 'Kambja vald has the steepest terrain surface of the three: a mean slope
    of 3.27°, with 21.41% of its area steeper than 5°. Tartu linn is the flattest
    at 2.35°.'
  evidence:
  - zone_slope
  - slope
  limitations:
  - The elevation source is a surface model. Buildings and forest edges add slope
    that the bare ground does not have.
  - Slope is measured over 30 m pixels. Banks, ditches and other features narrower
    than that are smoothed out.
  - 'No hydrology: flow direction, accumulation, streams and watersheds are not derived.'
  - 'One area and one tile: nothing here shows that the figures transfer to steeper,
    coastal or urban terrain elsewhere.'
  - 'Slope only: aspect, curvature and slope length are not computed.'
  - No comparison with a bare-earth terrain model, so the share of slope that buildings
    and trees add is not measured.
evidence:
  zone_slope:
    definition:
      path: data/derived/zone-slope.csv
      format: CSV
      kind: table
      generated_by: zonal_statistics
      table:
        key:
        - zone_id
        columns:
        - name: zone_id
          type: string
          label: Municipality code
        - name: zone_name
          type: string
          label: Municipality
        - name: valid_pixels
          type: integer
          unit: pixels
          label: Pixels
        - name: area_km2
          type: number
          unit: km²
          label: Area
        - name: slope_mean_deg
          type: number
          unit: °
          label: Mean
        - name: slope_median_deg
          type: number
          unit: °
          label: Median
        - name: slope_p90_deg
          type: number
          unit: °
          label: 90th percentile
        - name: steep_share_pct
          type: number
          unit: '%'
          label: Over 5°
      downloads:
      - csv
    files:
    - path: data/derived/zone-slope.csv
      sha256: sha256:6109bb8d2b69235f9d46b5e074d33ada54e73bfab4ac138384dc3f81d3744c8c
  slope:
    definition:
      path: data/derived/slope.tif
      format: Cloud-optimized GeoTIFF (EPSG:3301)
      kind: raster
      generated_by: mask_to_zones
      raster:
        crs: EPSG:3301
        grid:
          origin:
          - 641490
          - 6482790
          resolution:
          - 30
          - 30
        nodata: -9999
        dtype: float32
        units: degree
        value_range:
        - 0
        - 90
        cog: true
    files:
    - path: data/derived/slope.tif
      sha256: sha256:95c2274ae70ded2c1542ce3b1e39118118a6646a07f47cdc36ea25369a4eb9d1
---
# Findings

How steep is the terrain surface in Kambja, Nõo and Tartu municipalities, and which of the three is the steepest?

Scope: the three municipalities Kambja, Nõo and Tartu, as bounded on 1 December 2024. Run: `run-20261223-194759`. Validation: **passed**.

## steepest_zone

Kambja vald has the steepest terrain surface of the three: a mean slope of 3.27°, with 21.41% of its area steeper than 5°. Tartu linn is the flattest at 2.35°.

Evidence:

- [zone_slope](data/derived/zone-slope.csv)
- [slope](data/derived/slope.tif)

Limitation: The elevation source is a surface model. Buildings and forest edges add slope that the bare ground does not have.

Limitation: Slope is measured over 30 m pixels. Banks, ditches and other features narrower than that are smoothed out.

Limitation: No hydrology: flow direction, accumulation, streams and watersheds are not derived.

Limitation: One area and one tile: nothing here shows that the figures transfer to steeper, coastal or urban terrain elsewhere.

Limitation: Slope only: aspect, curvature and slope length are not computed.

Limitation: No comparison with a bare-earth terrain model, so the share of slope that buildings and trees add is not measured.

## Assumptions and limitations

- Slope is the steepest gradient of the elevation surface at a pixel, in degrees from horizontal, computed with Horn's method from the eight neighbours on a 30 m grid. Horn's method is the common default for rough terrain and is stated so the figure can be compared with other tools.
- Slope is measured in EPSG:3301 (L-EST97), where one grid unit is one metre in both directions and elevation is in metres. The source tile is geographic. At 58° north a degree of longitude is about half as long as a degree of latitude, so a gradient taken on the geographic grid would be wrong in one direction.
- A pixel belongs to the municipality that holds its centre. Pixels outside the three municipalities are nodata and enter no statistic. Every pixel is counted once, and the zone totals add up to the raster.
- "Steep" means steeper than 5 degrees. A plain threshold for this lowland region; it is a declared parameter, not a standard.
- The elevation source is a surface model. Buildings and forest edges add slope that the bare ground does not have.
- Slope is measured over 30 m pixels. Banks, ditches and other features narrower than that are smoothed out.

[Project, sources and definitions](project.yaml)
 · [Validation report](validation/latest-report.json)
