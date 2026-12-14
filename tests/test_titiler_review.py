"""Review checks for TiTiler, run against the shipped web-delivery.md snippet.

Opt in with OPENMAPSTACK_TITILER_TESTS=1 where `docker` can pull and run the
image that the shipped snippet pins. Missing docker then fails, never skips.
The test takes the image, the `docker run` flags and the tile URLs from the
shipped text, so a version bump there is tested here. The fixture COG is
written inside the TiTiler image, which ships rasterio; no network data.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


GUIDE = Path(__file__).resolve().parents[1] / "skills/open-map-stack/references/web-delivery.md"
ENABLED = os.environ.get("OPENMAPSTACK_TITILER_TESTS") == "1"
TILE = "12/2352/1225"  # covers the fixture near Tartu
FIXTURE = """
import numpy as np, rasterio
from rasterio.transform import from_origin
bands = np.stack([np.full((256, 256), (i + 1) * 1000, "uint16") for i in range(8)])
bands[3], bands[7] = 1000, 3000   # b4, b8: NDVI 0.5 everywhere
grid = dict(width=256, height=256, crs="EPSG:4326", compress="deflate",
            transform=from_origin(26.6, 58.45, 0.001, 0.0005))
with rasterio.open("/data/eight.tif", "w", driver="COG", count=8, dtype="uint16", **grid) as dst:
    dst.write(bands)
with rasterio.open("/data/rgb.tif", "w", driver="COG", count=3, dtype="uint8", **grid) as dst:
    dst.write(np.stack([np.full((256, 256), v, "uint8") for v in (200, 120, 40)]))
"""


def shipped_snippet():
    """The docker command and the two tile URLs of the TiTiler section."""
    text = GUIDE.read_text(encoding="utf-8")
    section = text[text.index("### TiTiler for COG / STAC"):]
    block = re.search(r"```bash\n(.*?)\n```", section, re.S).group(1)
    lines = [line for line in block.splitlines() if line and not line.startswith("#")]
    command = next(line for line in lines if line.startswith("docker run"))
    urls = [line for line in lines if line.startswith("http://localhost:8000/cog/")]
    if len(urls) != 2:
        raise AssertionError(f"expected a plain and a band-math tile URL, found {urls}")
    return shlex.split(command), urls


def get(url, timeout=10):
    try:
        with urlopen(url, timeout=timeout) as response:
            return response.status, response.headers.get("Content-Type"), response.read()
    except HTTPError as error:
        return error.code, error.headers.get("Content-Type"), error.read()


@unittest.skipUnless(ENABLED, "TiTiler review; set OPENMAPSTACK_TITILER_TESTS=1")
class TitilerReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("docker") is None:
            raise AssertionError("OPENMAPSTACK_TITILER_TESTS=1 but docker is missing")
        cls.command, cls.urls = shipped_snippet()
        cls.image = cls.command[-1]
        cls.temp = tempfile.TemporaryDirectory()
        data = cls.temp.name
        os.chmod(data, 0o777)
        cls.docker("run", "--rm", "--entrypoint", "python", "-v", f"{data}:/data", cls.image, "-c", FIXTURE)
        cls.containers = []
        flags = cls.command[2:-1]                      # e.g. -d -p 8000:8000 -e PORT=8000
        cls.shipped = cls.start(flags, data)
        cls.without_port = cls.start([f for f in flags if f not in ("-e", "PORT=8000")], data)
        cls.wait(cls.shipped)

    @classmethod
    def tearDownClass(cls):
        for container in getattr(cls, "containers", []):
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        cls.temp.cleanup()

    @classmethod
    def docker(cls, *args):
        result = subprocess.run(["docker", *args], capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(f"docker {args[0]} failed: {result.stderr}")
        return result.stdout.strip()

    @classmethod
    def start(cls, flags, data):
        """Run with the shipped flags, publishing the container port on a free loopback port."""
        flags = list(flags)
        published = flags[flags.index("-p") + 1]
        container_port = published.split(":")[-1]
        flags[flags.index("-p") + 1] = f"127.0.0.1::{container_port}"
        container = cls.docker("run", *flags, "-v", f"{data}:/data:ro", cls.image)
        cls.containers.append(container)
        host = cls.docker("port", container, container_port).splitlines()[0]
        return f"http://{host}"

    @classmethod
    def wait(cls, base, seconds=90):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                if get(f"{base}/healthz", timeout=2)[0] == 200:
                    return
            except (URLError, ConnectionError, OSError):
                pass
            time.sleep(1)
        raise AssertionError(f"TiTiler at {base} did not become healthy")

    def url(self, shipped, cog="eight.tif"):
        local = shipped.replace("http://localhost:8000", self.shipped).replace("{z}/{x}/{y}", TILE)
        return re.sub(r"url=[^&]+", f"url=/data/{cog}", local)

    def test_shipped_pin_is_the_running_version(self):
        self.assertNotRegex(self.image, r":latest$")
        status, _, body = get(f"{self.shipped}/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["versions"]["titiler"], self.image.rsplit(":", 1)[1])

    def test_image_listens_on_port_80_unless_port_is_set(self):
        env = json.loads(self.docker("image", "inspect", self.image, "--format", "{{json .Config.Env}}"))
        self.assertIn("PORT=80", env)
        with self.assertRaises((URLError, ConnectionError, OSError)):
            get(f"{self.without_port}/healthz", timeout=5)

    def test_shipped_tile_url_returns_a_png_and_the_old_path_does_not(self):
        status, kind, body = get(self.url(self.urls[0], "rgb.tif"))
        self.assertEqual((status, kind), (200, "image/png"))
        self.assertTrue(body.startswith(b"\x89PNG"))
        old = self.url(self.urls[0], "rgb.tif").replace("/tiles/WebMercatorQuad/", "/tiles/")
        self.assertEqual(get(old)[0], 404)

    def test_plain_png_tile_of_a_many_band_cog_needs_bidx(self):
        status, _, body = get(self.url(self.urls[0]))
        self.assertEqual(status, 400)
        self.assertIn(b"Could not encode array of shape (8", body)
        picked = self.url(self.urls[0]) + "&bidx=4&bidx=3&bidx=2&rescale=0,10000"
        self.assertEqual(get(picked)[:2], (200, "image/png"))

    def test_band_math_needs_url_encoding(self):
        encoded = self.url(self.urls[1])
        self.assertIn("%2B", encoded)
        self.assertEqual(get(encoded)[:2], (200, "image/png"))
        literal = encoded.replace("%28", "(").replace("%29", ")").replace("%2F", "/").replace("%2B", "+")
        status, _, body = get(literal)
        self.assertEqual(status, 400)
        self.assertIn(b"Invalid expression", body)
        expression = re.search(r"expression=([^&]+)", encoded).group(1)
        status, _, body = get(f"{self.shipped}/cog/point/26.73,58.38?url=/data/eight.tif&expression={expression}")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(json.loads(body)["values"][0], 0.5)


if __name__ == "__main__":
    unittest.main()
