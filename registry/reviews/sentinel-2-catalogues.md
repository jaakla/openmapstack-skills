# Sentinel-2 L2A catalogue observations

Observed 2026-12-16 on live Sentinel-2 L2A items, for #191. Moved here from the
shipped guidance for #328. The shipped text keeps each rule and tells the agent
to read these details from a live item, because catalogues change them with
reprocessing. This note is evidence for the `pystac-client` and `odc-stac`
registry entries. The catalogue roots are in `registry/watch.yaml`.

`tests/test_raster_reference_snippets.py` builds its synthetic items from these
observations and checks the flag below against this file.

## Asset keys and properties

- The red band was `red` in Earth Search, `B04` in Planetary Computer (with no
  declared scale) and `B04_10m` in the Copernicus Data Space Ecosystem (CDSE).
- CDSE's baseline property is `processing:version`.
- The scene classification (SCL) key is `scl` in Earth Search.
- Earth Search needs no account and no URL signing. Planetary Computer signs
  asset URLs.

## Offset already applied

- Earth Search `sentinel-2-l2a` sets `earthsearch:boa_offset_applied: true` on
  scenes of baseline 04.00 and later. It has already subtracted the 1000 from
  the pixels, yet still declares offset −0.1 in `raster:bands`. Applying that
  offset again lowers every reflectance by 0.1.

## Clipping and reprocessing

- Earth Search `sentinel-2-l2a` had clipped negative reflectance to 0.0001 in
  the scenes checked. A sign test cannot find those pixels there.
- In Earth Search `sentinel-2-c1-l2a` (ESA's Collection 1), scenes before 2022
  were reprocessed at baseline 05.00, and every item sampled declared the same
  offset. It keeps negative reflectance: one live pixel had red −0.0366 under
  near-infrared 0.35.
