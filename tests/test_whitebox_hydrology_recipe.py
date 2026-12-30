"""Run the shipped WhiteboxTools watershed recipe on a synthetic valley (#311).

Opt in with OPENMAPSTACK_WHITEBOX_TESTS=1 after installing
evals/requirements-whitebox.txt, and set OPENMAPSTACK_WHITEBOX_DIR to the folder
that holds the `whitebox_tools` program. `raster-examples.yml` downloads that
program, checks it against its pinned SHA-256 and sets the variable. Missing
dependencies then fail, never skip. The test sets `WBT_PATH`, so the `whitebox`
wrapper never downloads a program of its own.

The recipe's python block from terrain-and-point-clouds.md runs unchanged, with
its own file names, threshold and snap distance, in a folder that holds only a
DTM and an outlet. The expected answers do not come from WhiteboxTools: a
separate D8 calculation in numpy routes the same valley.

The valley slopes south, and its sides rise towards the east and west edges, so
every cell drains through the centre column to the cell at the bottom edge. A
side cell flows diagonally towards the centre and downhill, because that drop
per metre (0.8 / sqrt(2) = 0.57) is larger than the drop straight down (0.5)
or sideways (0.3); a centre cell flows straight down. The valley has no pit, so
breaching and filling leave it as it is. The outlet is one cell east of the
channel: `jenson_snap_pour_points` searches a window `snap_dist` wide, so the
recipe's 30 m reaches one 10 m cell to each side, not three.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_raster_reference_snippets import located_block


GUIDE = Path(__file__).resolve().parents[1] / "skills/open-map-stack/references/terrain-and-point-clouds.md"
SECTION = "Whitebox Tools — hydrological conditioning and watersheds"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/raster-examples.yml"

ROWS, COLS, CELL = 60, 41, 10.0
CENTRE = COLS // 2
WEST, NORTH = 650000.0, 6480000.0
DOWN_SLOPE, SIDE_SLOPE = 0.5, 0.3  # metres of drop per cell
THRESHOLD = 1000  # the recipe's extract_streams threshold, in cells
OUTLET_CELL = (50, CENTRE + 1)  # (row, column): 10 m east of the channel
SNAPPED_CELL = (50, CENTRE)

# The answers in closed form. A centre cell at row r above the bottom edge
# collects every cell (y, x) with y + |x - CENTRE| <= r: rows 0..20 give
# 1 + 3 + ... + 41 = 441 cells, and each further row the full width of 41. The
# bottom row's side cells flow sideways, so its centre cell collects all of them.
CENTRE_ACCUMULATION = [sum(min(2 * k + 1, COLS) for k in range(r + 1)) for r in range(ROWS - 1)]
CENTRE_ACCUMULATION.append(ROWS * COLS)
WATERSHED_CELLS = CENTRE_ACCUMULATION[SNAPPED_CELL[0]]  # 441 + 41 * 30 = 1671
STREAM_ROWS = [r for r, cells in enumerate(CENTRE_ACCUMULATION) if cells > THRESHOLD]  # rows 34..59

POINTER_FLAG = ", pntr=True)"
WORKING_DIR = "wbt.set_working_dir(str(Path.cwd()))\n"
RECIPE_TOOLS = ["breach_depressions_least_cost", "fill_depressions", "d8_pointer", "d8_flow_accumulation",
                "extract_streams", "jenson_snap_pour_points", "watershed"]


def whitebox_tests(cls):
    return unittest.skipUnless(
        os.environ.get("OPENMAPSTACK_WHITEBOX_TESTS") == "1",
        "optional WhiteboxTools runtime; set OPENMAPSTACK_WHITEBOX_TESTS=1 and OPENMAPSTACK_WHITEBOX_DIR",
    )(cls)


def valley():
    import numpy as np

    row, col = np.mgrid[0:ROWS, 0:COLS].astype("float64")
    return (100.0 - DOWN_SLOPE * row + SIDE_SLOPE * np.abs(col - CENTRE)).astype("float32")


def independent_d8(dem):
    """Route each cell to its steepest downhill neighbour inside the grid.

    Returns (accumulation in cells, each cell included, and the receiver of each
    cell as (row, col) or None). It shares no code with WhiteboxTools.
    """
    import numpy as np

    receiver = {}
    for r in range(ROWS):
        for c in range(COLS):
            best, target = 0.0, None
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    rr, cc = r + dr, c + dc
                    if (dr, dc) == (0, 0) or not (0 <= rr < ROWS and 0 <= cc < COLS):
                        continue
                    slope = (float(dem[r, c]) - float(dem[rr, cc])) / math.hypot(dr, dc)
                    if slope > best + 1e-9:
                        best, target = slope, (rr, cc)
                    elif target is not None and abs(slope - best) <= 1e-9:
                        raise AssertionError(f"tie at {(r, c)}: the valley must route without ties")
            receiver[(r, c)] = target
    accumulation = np.ones((ROWS, COLS), dtype="int64")
    for r, c in sorted(receiver, key=lambda cell: -float(dem[cell])):
        if receiver[(r, c)] is not None:
            accumulation[receiver[(r, c)]] += accumulation[r, c]
    return accumulation, receiver


def upstream(receiver, outlet):
    cells = set()
    for start in receiver:
        path, cell = [], start
        while cell is not None and cell != outlet:
            path.append(cell)
            cell = receiver[cell]
        if cell == outlet:
            cells.update(path)
    return cells | {outlet}


def cell_centre(row, col):
    return WEST + (col + 0.5) * CELL, NORTH - (row + 0.5) * CELL


def run_recipe(folder, replace=(), runs=None):
    """Run the shipped block in `folder`; replace is a list of (old, new) edits.

    Each tool run is appended to `runs` as (tool name, output lines, status). With
    verbose mode on, the first output line is the command the wrapper ran.
    """
    import geopandas as gpd
    import numpy as np  # noqa: F401  (fails here, not inside the block, when missing)
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import Point
    import whitebox

    program = os.environ.get("OPENMAPSTACK_WHITEBOX_DIR", "")
    if not (Path(program) / "whitebox_tools").is_file():
        raise AssertionError(f"OPENMAPSTACK_WHITEBOX_DIR={program!r} holds no whitebox_tools program")

    with rasterio.open(folder / "dtm.tif", "w", driver="GTiff", width=COLS, height=ROWS, count=1,
                       dtype="float32", crs="EPSG:3301", nodata=-9999.0,
                       transform=from_origin(WEST, NORTH, CELL, CELL)) as dst:
        dst.write(valley(), 1)
    gpd.GeoDataFrame({"outlet_id": [7]}, geometry=[Point(*cell_centre(*OUTLET_CELL))],
                     crs="EPSG:3301").to_file(folder / "outlets.gpkg", layer="outlets")

    _position, code = located_block(SECTION, guide=GUIDE)
    for old, new in replace:
        if code.count(old) != 1:
            raise AssertionError(f"mutation target {old!r} drifted in {SECTION!r}")
        code = code.replace(old, new)

    class PreinstalledWhiteboxTools(whitebox.WhiteboxTools):
        def __init__(self):
            super().__init__()
            self.set_whitebox_dir(program)

        def run_tool(self, tool_name, args, callback=None):
            lines = []
            forward = callback or self.default_callback

            def record(line):
                lines.append(line)
                forward(line)

            status = super().run_tool(tool_name, args, record)
            if runs is not None:
                runs.append((tool_name, lines, status))
            return status

    cwd = os.getcwd()
    os.chdir(folder)
    try:
        with mock.patch.dict(os.environ, {"WBT_PATH": program}), \
                mock.patch.object(whitebox, "WhiteboxTools", PreinstalledWhiteboxTools):
            exec(compile(code, f"{GUIDE}:{SECTION}", "exec"), {"__name__": "__terrain_reference__"})
    finally:
        os.chdir(cwd)


def read(path):
    import rasterio

    with rasterio.open(path) as src:
        return src.read(1, masked=True)


@whitebox_tests
class WatershedRecipeTests(unittest.TestCase):
    def setUp(self):
        import numpy as np

        self.np = np
        self.accumulation, self.receiver = independent_d8(valley())
        self.folder = Path(tempfile.mkdtemp(prefix="whitebox-recipe-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_the_independent_d8_agrees_with_the_closed_form(self):
        np = self.np
        self.assertEqual(self.accumulation.max(), ROWS * COLS)
        np.testing.assert_array_equal(self.accumulation[:, CENTRE], CENTRE_ACCUMULATION)
        self.assertEqual(len(upstream(self.receiver, SNAPPED_CELL)), WATERSHED_CELLS)
        self.assertEqual(int((self.accumulation > THRESHOLD).sum()), len(STREAM_ROWS))

    def test_the_recipe_finds_the_streams_and_the_watershed_of_the_valley(self):
        import geopandas as gpd

        np = self.np
        run_recipe(self.folder)

        accumulation = read(self.folder / "flowacc.tif")
        np.testing.assert_array_equal(accumulation.filled(-1), self.accumulation,
                                      "flow accumulation differs from the independent D8")

        streams = read(self.folder / "streams.tif").filled(0) == 1
        self.assertTrue(streams.any(), "the recipe found no stream cell")
        expected_streams = np.zeros((ROWS, COLS), dtype=bool)
        expected_streams[STREAM_ROWS, CENTRE] = True
        np.testing.assert_array_equal(streams, expected_streams)

        snapped = gpd.read_file(self.folder / "outlets.gpkg", layer="snapped_outlets")
        self.assertEqual(list(snapped["outlet_id"]), [7])
        x, y = cell_centre(*SNAPPED_CELL)
        self.assertAlmostEqual(snapped.geometry.iloc[0].x, x, places=6)
        self.assertAlmostEqual(snapped.geometry.iloc[0].y, y, places=6)

        watershed = read(self.folder / "watersheds.tif").filled(0) == 1
        self.assertEqual(int(watershed.sum()), WATERSHED_CELLS)
        expected = np.zeros((ROWS, COLS), dtype=bool)
        for cell in upstream(self.receiver, SNAPPED_CELL):
            expected[cell] = True
        np.testing.assert_array_equal(watershed, expected)

    def test_control_without_pntr_the_recipe_finds_no_stream_and_a_sliver_of_a_watershed(self):
        """The bug of #311: without the flag the pointer is read as elevations, as the issue measured."""
        run_recipe(self.folder, replace=[(POINTER_FLAG, ")")])
        self.assertLess(int(read(self.folder / "flowacc.tif").max()), THRESHOLD)
        self.assertFalse((read(self.folder / "streams.tif").filled(0) == 1).any())
        watershed = int((read(self.folder / "watersheds.tif").filled(0) == 1).sum())
        # Unsnapped, the outlet drains only its diagonal chain of side cells.
        self.assertEqual(watershed, len(upstream(self.receiver, OUTLET_CELL)))
        self.assertLess(watershed, WATERSHED_CELLS / 10)

    def test_control_without_the_working_directory_the_recipe_writes_nothing(self):
        """The tool resolves bare names away from the script's folder and still returns 0."""
        runs = []
        # Only the recipe's own output check may stop the block. A missing program or a
        # drifted mutation target raises AssertionError, a missing package ImportError, and
        # the read of a snapped file that was never written a DataSourceError whose message
        # does not match: each fails this test instead of counting as the expected failure.
        with self.assertRaisesRegex(RuntimeError, r"^WhiteboxTools wrote no \[") as raised:
            run_recipe(self.folder, replace=[(WORKING_DIR, "")], runs=runs)
        self.assertIn("'filled.tif'", str(raised.exception))
        self.assertIn("'watersheds.tif'", str(raised.exception))
        # The program did run, every tool of the recipe, without --wd, and each run returned 0.
        self.assertEqual([name for name, _lines, _status in runs], RECIPE_TOOLS)
        for name, lines, status in runs:
            with self.subTest(tool=name):
                self.assertTrue(lines and "whitebox_tools" in lines[0], lines)
                self.assertNotIn("--wd=", lines[0])
                self.assertEqual(status, 0)
        breach_output = "\n".join(runs[0][1][1:])
        self.assertIn("No such file or directory", breach_output)
        for name in ("breached.tif", "filled.tif", "d8.tif", "flowacc.tif", "streams.tif", "watersheds.tif"):
            self.assertFalse((self.folder / name).exists(), name)


class WorkflowWiringTests(unittest.TestCase):
    """Always runs: the CI job is the only place the recipe meets the program.

    Without the opt-in the recipe tests skip and the run still exits 0, so a job
    that lost its opt-in, its test command or its checksum would look green.
    """

    def test_the_job_checks_the_pinned_program_and_runs_the_recipe_opted_in(self):
        import re

        import yaml

        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        # The job runs a downloaded program: the token may only read.
        self.assertEqual(workflow.get("permissions"), {"contents": "read"})
        self.assertIn("tests/test_whitebox_hydrology_recipe.py", workflow[True]["pull_request"]["paths"])
        job = workflow["jobs"].get("whitebox-hydrology")
        self.assertIsNotNone(job, "the whitebox-hydrology job is gone")
        self.assertIsInstance(job.get("timeout-minutes"), int)
        self.assertRegex(job["env"]["WBT_SHA256"], r"^[0-9a-f]{64}$")
        steps = job["steps"]
        checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@"))
        self.assertIs((checkout.get("with") or {}).get("persist-credentials"), False)
        cache = next(step for step in steps if str(step.get("uses", "")).startswith("actions/cache@"))
        self.assertIn("env.WBT_SHA256", cache["with"]["key"])
        install = next((step for step in steps if "sha256sum" in str(step.get("run", ""))), None)
        self.assertIsNotNone(install, "no step checks the archive against WBT_SHA256")
        script = install["run"]
        self.assertRegex(script, r'if ! echo "\$WBT_SHA256  \$archive" \| sha256sum --check --strict; then')
        self.assertIn("This is not caused by the pull request", script)
        # The checksum is checked before the archive is unpacked, and only then is the folder exported.
        self.assertLess(script.index("sha256sum --check"), script.index("unzip "))
        self.assertIn('echo "OPENMAPSTACK_WHITEBOX_DIR=$program" >> "$GITHUB_ENV"', script)
        run = next((step for step in steps if "tests.test_whitebox_hydrology_recipe" in str(step.get("run", ""))), None)
        self.assertIsNotNone(run, "no step runs the recipe tests")
        self.assertEqual((run.get("env") or {}).get("OPENMAPSTACK_WHITEBOX_TESTS"), "1",
                         "without the opt-in every recipe test skips and the job is green")
        self.assertTrue(re.search(r"python -m unittest\b.*\btests\.test_whitebox_hydrology_recipe"
                                  r"\.WatershedRecipeTests\b", run["run"]), run["run"])
        self.assertLess(steps.index(install), steps.index(run))


if __name__ == "__main__":
    unittest.main()
