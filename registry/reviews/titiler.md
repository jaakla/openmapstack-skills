# TiTiler review

Reviewed 2026-12-12. Verdict: `recommended`. The shipped guidance is in
[web-delivery.md](../../skills/open-map-stack/references/web-delivery.md); its
TiTiler snippet was corrected by #158, and this review lands in the same pull
request because guidance about a tool and its registry entry go in the same
change.

## What was run

`ghcr.io/developmentseed/titiler:2.5.1` (the latest release, 2026-12-04;
digest `sha256:c71447aad4d9fe3ad3917863c840f619cf70ca0fc9df9307a59e1989807fa576`),
reporting rasterio 1.5.1 and GDAL 3.12.4. `tests/test_titiler_review.py` reads
the image, the `docker run` flags and both tile URLs from the shipped snippet
and runs them against an 8-band uint16 COG and a 3-band uint8 COG near Tartu,
written inside the same image. `.github/workflows/raster-tools-review.yml` runs
it. Against the snippet shipped before #158 the same test fails: the container published as
`-p 8000:8000` without `PORT` never answers.

## Results

| Request | Result |
|---|---|
| `/healthz` | 200, `titiler` 2.5.1 |
| shipped command without `-e PORT=8000` | connection reset; the image sets `PORT=80` |
| `/cog/tiles/WebMercatorQuad/12/2352/1225.png?url=…rgb.tif` | 200 PNG |
| the same without `WebMercatorQuad` | 404 |
| plain PNG tile of the 8-band COG | 400, "Could not encode array of shape (8,256,256)" |
| the same with `bidx=4&bidx=3&bidx=2&rescale=0,10000` | 200 PNG |
| `expression=%28b8-b4%29%2F%28b8%2Bb4%29&rescale=-1,1` | 200 PNG |
| `expression=(b8-b4)/(b8+b4)` | 400, "Invalid expression syntax" |
| `/cog/point/26.73,58.38` with the encoded expression | 0.5 (b4 = 1000, b8 = 3000) |

## Traps

- The image listens on `$PORT`, default 80. Publish the port you set.
- Tile URLs carry the tile matrix set:
  `/cog/tiles/{tileMatrixSetId}/{z}/{x}/{y}[.{format}]`
  ([endpoint documentation](https://developmentseed.org/titiler/endpoints/cog/)).
- Query parameters are form-encoded: a `+` in an expression becomes a space.
- PNG holds at most four bands; pick bands with `bidx` or an expression for
  multi-band COGs, and rescale integer reflectance for display.
- Pin a release tag; `latest` moves with every release.
