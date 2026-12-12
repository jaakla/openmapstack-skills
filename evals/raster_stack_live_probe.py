#!/usr/bin/env python3
"""Live checks behind the raster stack registry review (#159).

Not part of any test run: it queries public STAC APIs and reads a few hundred
kilobytes of Sentinel-2 data. Run it by hand at re-review time with the runtime
from evals/requirements-raster-stack.txt and compare the output with
registry/reviews/raster-stack.md. CDSE rate-limits bursts, so the searches are
spaced and retried with backoff.
"""
from __future__ import annotations

import time
import urllib.parse

import numpy as np
import odc.stac
import planetary_computer
import pystac_client
import rasterio
import requests
from pystac_client.stac_api_io import StacApiIO
from urllib3 import Retry

BBOX = [26.5, 58.3, 26.9, 58.45]          # Tartu
WHEN = "2026-05-01/2026-08-31"
ENDPOINTS = {
    "earth-search": ("https://earth-search.aws.element84.com/v1", "sentinel-2-c1-l2a"),
    "planetary-computer": ("https://planetarycomputer.microsoft.com/api/stac/v1", "sentinel-2-l2a"),
    "cdse": ("https://stac.dataspace.copernicus.eu/v1", "sentinel-2-l2a"),
}
LT_20 = {"op": "<", "args": [{"property": "eo:cloud_cover"}, 20]}
SAME_SCENE = {"earth-search": "S2A_T35VME_20260629T094119_L2A",
              "planetary-computer": "S2A_MSIL2A_20260629T094121_R036_T35VME_20260629T142653"}


def client(url, **kwargs):
    io = StacApiIO(max_retries=Retry(total=5, backoff_factor=2, status_forcelist=[429, 502, 503, 504],
                                     allowed_methods=None))
    return pystac_client.Client.open(url, stac_io=io, **kwargs)


def search_ids(c, collection, **kwargs):
    time.sleep(3)
    return {item.id for item in c.search(collections=[collection], bbox=BBOX, datetime=WHEN, limit=10,
                                         **kwargs).items()}


def stac_endpoints():
    for name, (url, collection) in ENDPOINTS.items():
        c = client(url)
        conforms = c.get_conforms_to()
        has = {key: any(f"item-search#{key}" in x for x in conforms) for key in ("query", "filter")}
        by_query = search_ids(c, collection, query={"eo:cloud_cover": {"lt": 20}})
        by_filter = search_ids(c, collection, filter=LT_20, filter_lang="cql2-json")
        everything = search_ids(c, collection)
        pinned = sorted(by_query)[:2]
        try:
            time.sleep(3)
            bare_ids = sorted(i.id for i in c.search(ids=pinned).items()) == pinned
        except Exception as error:  # the servers that refuse say why
            bare_ids = f"refused: {str(error)[:80]}"
        print(f"{name}: conforms {has}; query {len(by_query)}, filter {len(by_filter)}, "
              f"unfiltered {len(everything)}; filter ignored: {by_filter == everything != by_query}; "
              f"ids without collections: {bare_ids}")


def planetary_computer_reads():
    c = client(ENDPOINTS["planetary-computer"][0])
    item = next(c.search(ids=[SAME_SCENE["planetary-computer"]], collections=["sentinel-2-l2a"]).items())
    href = item.assets["B04"].href
    unsigned = requests.get(href, headers={"Range": "bytes=0-15"}, timeout=30)
    signed = planetary_computer.sign(href)
    expiry = urllib.parse.parse_qs(urllib.parse.urlparse(signed).query)["se"][0]
    token = next(iter(planetary_computer.sas.TOKEN_CACHE.values()))
    with rasterio.open(signed) as src:
        window = src.read(1, window=((5000, 5004), (5000, 5004)))
    tampered = requests.get(signed.replace("se=", "se=2020-01-01T00%3A00%3A00Z&x="),
                            headers={"Range": "bytes=0-15"}, timeout=30)
    print(f"planetary-computer: unsigned {unsigned.status_code} {_azure_code(unsigned)}; "
          f"token ttl {token.ttl():.0f} s (se={expiry}); signed read {window.shape}; "
          f"expired/tampered {tampered.status_code} {_azure_code(tampered)}")


def _azure_code(response):
    return response.headers.get("x-ms-error-code") or response.text.split("<Code>")[-1].split("</Code>")[0]


def same_scene_two_catalogues():
    loaded = {}
    for name, item_id in SAME_SCENE.items():
        url, collection = ENDPOINTS[name]
        modifier = planetary_computer.sign_inplace if name == "planetary-computer" else None
        item = next(client(url, modifier=modifier).search(ids=[item_id], collections=[collection]).items())
        ds = odc.stac.load([item], bands=["red"], bbox=[26.72, 58.375, 26.73, 58.38], chunks=None)
        bands = item.assets["red" if name == "earth-search" else "B04"].extra_fields.get("raster:bands")
        loaded[name] = ds
        print(f"{name}: baseline {item.properties.get('s2:processing_baseline')}, dtype {ds.red.dtype}, "
              f"attrs {ds.red.attrs}, raster:bands {bands}")
    a, b = (loaded[n].red.values.astype("float64") for n in SAME_SCENE)
    print(f"same grid {loaded['earth-search'].odc.geobox == loaded['planetary-computer'].odc.geobox}; "
          f"identical values {np.array_equal(a, b)}")


if __name__ == "__main__":
    stac_endpoints()
    planetary_computer_reads()
    same_scene_two_catalogues()
