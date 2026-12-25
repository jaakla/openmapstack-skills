---
schema: openmapstack-findings/v1
project_id: terrain-slope-tartu-south
question: How steep is the terrain surface in Kambja, Nõo and Tartu municipalities,
  and which of the three is the steepest?
run_id: run-20261223-211522
scope: the three municipalities Kambja, Nõo and Tartu, as bounded on 2026-11-01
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
  - id: no_zone_pixel_without_slope
    status: passed
validation_report: validation/latest-report.json
context_sha256: sha256:8b1f2b5d3da33adedc25449ba5cc97cf8f4c928a2b024d1c464fe471efebebd0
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
  rationale: The source tile is geographic, with heights in metres. A gradient taken
    on that grid would be wrong in both directions, and by different factors, because
    at 58° north a degree of longitude is about half as long as a degree of latitude.
- id: A3
  statement: A pixel belongs to the municipality that holds its centre. Pixels outside
    the three municipalities are nodata and enter no statistic.
  rationale: Every pixel is counted once, and the zone totals add up to the raster.
- id: A4
  statement: '"Steep" means steeper than 5 degrees.'
  rationale: A plain threshold for this lowland region; it is a declared parameter,
    not a standard.
- id: A5
  statement: Elevation is resampled onto the 30 m grid with bilinear interpolation.
  rationale: It does not overshoot and smooths the least of the methods that do not
    copy pixels. The choice matters for the level of the result; the warnings give
    the size.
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
- id: resampling_sensitivity
  severity: medium
  layer: slope
  issue: method_dependent_level
  statement: The level of the result depends on how elevation is resampled onto the
    grid. Cubic convolution gives mean slopes 6 to 7 % higher than the bilinear method
    used here, and nearest neighbour 8 to 10 % higher. The order of the three municipalities
    is the same with all three.
  mitigation: Compare municipalities with each other, not with slope figures made
    by another method.
- id: flattened_water
  severity: low
  layer: slope
  issue: source_editing
  statement: The elevation source flattens lakes and rivers. They count as 0° slope
    in the statistics; exactly flat pixels are under 0.1 % of each municipality.
  mitigation: Mask water bodies first where they would matter.
findings:
- id: steepest_zone
  statement: 'Kambja vald has the steepest terrain surface of the three: a mean slope
    of 3.27°, with 21.41% of its area steeper than 5°. Tartu linn is the flattest
    at 2.35°. Data notices: “produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014
    and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the
    European Union and ESA; all rights reserved.” “Administrative and settlement units,
    Estonian Land and Spatial Development Board 01.11.2026.”'
  evidence:
  - zone_slope
  - slope
  limitations:
  - The elevation source is a surface model. Buildings and forest edges add slope
    that the bare ground does not have.
  - Slope is measured over 30 m pixels. Banks, ditches and other features narrower
    than that are smoothed out.
  - The level of the result depends on how elevation is resampled onto the grid. Cubic
    convolution gives mean slopes 6 to 7 % higher than the bilinear method used here,
    and nearest neighbour 8 to 10 % higher. The order of the three municipalities
    is the same with all three.
  - The elevation source flattens lakes and rivers. They count as 0° slope in the
    statistics; exactly flat pixels are under 0.1 % of each municipality.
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
      sha256: sha256:d9db8948b7986efbf60f64006484fc4b08d1f24b22da601a5209cf592a9f77fb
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
          - 641430
          - 6482850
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
      sha256: sha256:a82ec0373268d3a088982b725dae96ae588870a4dddcb56596c9ce3d3ddb3a82
---
# Findings

How steep is the terrain surface in Kambja, Nõo and Tartu municipalities, and which of the three is the steepest?

Scope: the three municipalities Kambja, Nõo and Tartu, as bounded on 2026-11-01. Run: `run-20261223-211522`. Validation: **passed**.

## steepest_zone

Kambja vald has the steepest terrain surface of the three: a mean slope of 3.27°, with 21.41% of its area steeper than 5°. Tartu linn is the flattest at 2.35°. Data notices: “produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.” “Administrative and settlement units, Estonian Land and Spatial Development Board 01.11.2026.”

Evidence:

- [zone_slope](data/derived/zone-slope.csv)
- [slope](data/derived/slope.tif)

Limitation: The elevation source is a surface model. Buildings and forest edges add slope that the bare ground does not have.

Limitation: Slope is measured over 30 m pixels. Banks, ditches and other features narrower than that are smoothed out.

Limitation: The level of the result depends on how elevation is resampled onto the grid. Cubic convolution gives mean slopes 6 to 7 % higher than the bilinear method used here, and nearest neighbour 8 to 10 % higher. The order of the three municipalities is the same with all three.

Limitation: The elevation source flattens lakes and rivers. They count as 0° slope in the statistics; exactly flat pixels are under 0.1 % of each municipality.

Limitation: No hydrology: flow direction, accumulation, streams and watersheds are not derived.

Limitation: One area and one tile: nothing here shows that the figures transfer to steeper, coastal or urban terrain elsewhere.

Limitation: Slope only: aspect, curvature and slope length are not computed.

Limitation: No comparison with a bare-earth terrain model, so the share of slope that buildings and trees add is not measured.

## Assumptions and limitations

- Slope is the steepest gradient of the elevation surface at a pixel, in degrees from horizontal, computed with Horn's method from the eight neighbours on a 30 m grid. Horn's method is the common default for rough terrain and is stated so the figure can be compared with other tools.
- Slope is measured in EPSG:3301 (L-EST97), where one grid unit is one metre in both directions and elevation is in metres. The source tile is geographic, with heights in metres. A gradient taken on that grid would be wrong in both directions, and by different factors, because at 58° north a degree of longitude is about half as long as a degree of latitude.
- A pixel belongs to the municipality that holds its centre. Pixels outside the three municipalities are nodata and enter no statistic. Every pixel is counted once, and the zone totals add up to the raster.
- "Steep" means steeper than 5 degrees. A plain threshold for this lowland region; it is a declared parameter, not a standard.
- Elevation is resampled onto the 30 m grid with bilinear interpolation. It does not overshoot and smooths the least of the methods that do not copy pixels. The choice matters for the level of the result; the warnings give the size.
- The elevation source is a surface model. Buildings and forest edges add slope that the bare ground does not have.
- Slope is measured over 30 m pixels. Banks, ditches and other features narrower than that are smoothed out.
- The level of the result depends on how elevation is resampled onto the grid. Cubic convolution gives mean slopes 6 to 7 % higher than the bilinear method used here, and nearest neighbour 8 to 10 % higher. The order of the three municipalities is the same with all three.
- The elevation source flattens lakes and rivers. They count as 0° slope in the statistics; exactly flat pixels are under 0.1 % of each municipality.

[Project, sources and definitions](project.yaml)
 · [Validation report](validation/latest-report.json)
