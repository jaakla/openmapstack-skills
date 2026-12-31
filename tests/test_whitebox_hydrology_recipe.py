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

import contextlib
import io
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tests.markdown_blocks import located_block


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

# A race in the program, not in the tests (#320): FillDepressions unwraps the shared
# raster as soon as the last worker thread has sent its pits, sometimes before that
# thread has dropped its reference (fill_depressions.rs:318-369 in v2.4.0), and then
# panics and writes nothing. One thread does not avoid it. The rate is in
# registry/tools/whitebox.yaml. The wrapper reruns that run, and no other failure.
FILL_RACE_PANIC = ("fill_depressions.rs:368:", "Error unwrapping 'output'")
FILL_RACE_RETRIES = 2
# The program deletes these strings anywhere in its --wd value, path included
# (main.rs:145-152), so a folder named whitebox-recipe-cd... became another folder.
WD_MANGLED = ("-cd", "-wd", "-working_directory")
FOLDER_PREFIX = "whitebox_recipe_"


def lost_the_fill_race(tool_name, lines, output):
    """True only for the FillDepressions panic of #320 with its output file missing."""
    text = "\n".join(lines)
    return (tool_name == "fill_depressions" and all(part in text for part in FILL_RACE_PANIC)
            and output is not None and not output.exists())


def run_retrying_the_fill_race(run_once, tool_name, output, runs=None):
    """Call run_once() -> (output lines, status); after a lost fill race, again, at most twice.

    Every attempt goes to `runs`, and every retry is printed to stderr so that the CI
    log shows how often the race occurs. Any other result is returned at once.
    """
    attempt = 1
    while True:
        lines, status = run_once()
        if runs is not None:
            runs.append((tool_name, lines, status))
        if attempt > FILL_RACE_RETRIES or not lost_the_fill_race(tool_name, lines, output):
            return status
        attempt += 1
        print(f"whitebox retry: {tool_name} attempt {attempt} of {FILL_RACE_RETRIES + 1}: the program panicked "
              f"with \"Error unwrapping 'output'\" at fill_depressions.rs:368 and wrote no {output.name} (#320)",
              file=sys.stderr, flush=True)


def output_file(args, work_dir):
    """The file a tool run writes to, from its --output argument, or None."""
    for arg in args:
        if arg.startswith("--output="):
            return Path(work_dir or os.getcwd()) / arg[len("--output="):].strip("'\"")
    return None


def working_folder():
    folder = Path(tempfile.mkdtemp(prefix=FOLDER_PREFIX))
    mangled = [part for part in WD_MANGLED if part in str(folder)]
    if mangled:
        shutil.rmtree(folder, ignore_errors=True)
        raise AssertionError(f"WhiteboxTools would read {folder} as another folder: it deletes {mangled} "
                             "from its working directory; set TMPDIR to a path without them")
    return folder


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


def preinstalled(base, program, runs=None):
    """The class the recipe gets as whitebox.WhiteboxTools: `base` held to `program`.

    Each tool run is recorded in `runs` and a lost fill race is run again (#320).
    """
    class PreinstalledWhiteboxTools(base):
        def __init__(self):
            super().__init__()
            self.set_whitebox_dir(program)

        def run_tool(self, tool_name, args, callback=None):
            forward = callback or self.default_callback
            run = super().run_tool

            def run_once():
                lines = []

                def record(line):
                    lines.append(line)
                    forward(line)

                return lines, run(tool_name, args, record)

            return run_retrying_the_fill_race(run_once, tool_name, output_file(args, self.work_dir), runs)

    return PreinstalledWhiteboxTools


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

    cwd = os.getcwd()
    os.chdir(folder)
    try:
        with mock.patch.dict(os.environ, {"WBT_PATH": program}), \
                mock.patch.object(whitebox, "WhiteboxTools", preinstalled(whitebox.WhiteboxTools, program, runs)):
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
        self.folder = working_folder()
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


class FillRaceRetryTests(unittest.TestCase):
    """Always runs: the wrapper's retry, with a stand-in for the program (#320)."""

    RACE = ["Finding pit cells: 100%",
            "thread 'main' panicked at whitebox-tools-app/src/tools/hydro_analysis/fill_depressions.rs:368:23:",
            "Error unwrapping 'output'"]
    MISSING_INPUT = ["thread 'main' panicked at whitebox-tools-app/src/main.rs:72:21:",
                     "No such file or directory (os error 2)"]

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.output = self.folder / "filled.tif"

    def run_attempts(self, *attempts, tool="fill_depressions", output=True):
        """Each attempt is (output lines, whether it writes the output); output=None is a run without --output."""
        queue, runs, err = list(attempts), [], io.StringIO()

        def run_once():
            lines, writes = queue.pop(0)
            if writes:
                self.output.write_bytes(b"raster")
            return list(lines), 0

        with contextlib.redirect_stderr(err):
            status = run_retrying_the_fill_race(run_once, tool, self.output if output else None, runs)
        return status, runs, err.getvalue().splitlines(), queue

    def test_a_lost_race_is_run_again_once_and_printed(self):
        status, runs, printed, _left = self.run_attempts((self.RACE, False), (["ok"], True))
        self.assertEqual(status, 0)
        self.assertEqual([lines for _name, lines, _status in runs], [self.RACE, ["ok"]])
        self.assertEqual(len(printed), 1, printed)
        self.assertRegex(printed[0], r"^whitebox retry: fill_depressions attempt 2 of 3: .*"
                                     r"Error unwrapping 'output'.* wrote no filled\.tif")
        self.assertTrue(self.output.exists())

    def test_another_panic_fails_at_once(self):
        status, runs, printed, left = self.run_attempts((self.MISSING_INPUT, False), (["ok"], True))
        self.assertEqual((len(runs), printed, len(left)), (1, [], 1))
        self.assertFalse(self.output.exists())

    def test_the_panic_of_another_tool_fails_at_once(self):
        _status, runs, printed, _left = self.run_attempts((self.RACE, False), (["ok"], True),
                                                          tool="breach_depressions_least_cost")
        self.assertEqual((len(runs), printed), (1, []))

    def test_a_near_miss_of_the_race_fails_at_once(self):
        cases = {
            "the message at another line": dict(lines=[*self.RACE[:1], self.RACE[1].replace(":368:23:", ":400:23:"),
                                                       *self.RACE[2:]]),
            "another message at that line": dict(lines=[*self.RACE[:2], "Error reading 'input'"]),
            "another fill tool": dict(tool="fill_depressions_wang_and_liu"),
            "a run without --output": dict(output=None),
        }
        for name, case in cases.items():
            with self.subTest(name):
                _status, runs, printed, left = self.run_attempts(
                    (case.get("lines", self.RACE), False), (["ok"], True),
                    tool=case.get("tool", "fill_depressions"), output=case.get("output", True))
                self.assertEqual((len(runs), printed, len(left)), (1, [], 1))

    def test_the_panic_with_the_output_present_is_not_retried(self):
        self.output.write_bytes(b"raster")
        _status, runs, printed, _left = self.run_attempts((self.RACE, False), (["ok"], True))
        self.assertEqual((len(runs), printed), (1, []))

    def test_after_two_retries_the_failure_stands(self):
        status, runs, printed, left = self.run_attempts(*[(self.RACE, False)] * 4)
        self.assertEqual((len(runs), len(printed), len(left)), (3, 2, 1))
        self.assertEqual(status, 0)  # what the wrapper's run_tool returns; the recipe's output check fails
        self.assertFalse(self.output.exists())
        self.assertIn("attempt 3 of 3", printed[-1])

    def test_the_output_file_comes_from_the_working_directory(self):
        self.assertEqual(output_file(["--dem='breached.tif'", "--output='filled.tif'", "--fix_flats"], "/data/wd"),
                         Path("/data/wd/filled.tif"))
        self.assertIsNone(output_file(["--dem='breached.tif'"], "/data/wd"))

    def test_the_recipe_gets_a_wrapper_that_retries_in_its_working_directory(self):
        """preinstalled() builds the class run_recipe hands the recipe; a stand-in plays the program."""
        attempts = []

        class StandIn:
            def __init__(self):
                self.work_dir, self.exe_dir = "", None

            def set_whitebox_dir(self, path):
                self.exe_dir = path

            def set_working_dir(self, path):
                self.work_dir = path

            def default_callback(self, line):
                pass

            def run_tool(self, tool_name, args, callback=None):
                lines, writes = attempts.pop(0)
                for line in lines:
                    callback(line)
                if writes:
                    (Path(self.work_dir) / "filled.tif").write_bytes(b"raster")
                return 0

        args = ["--dem='breached.tif'", "--output='filled.tif'", "--fix_flats"]
        runs, forwarded, err = [], [], io.StringIO()
        wbt = preinstalled(StandIn, "/opt/WBT", runs)()
        self.assertEqual(wbt.exe_dir, "/opt/WBT")
        wbt.set_working_dir(str(self.folder))  # not the current directory: the output is looked for here
        attempts[:] = [(self.RACE, False), (["ok"], True)]
        with contextlib.redirect_stderr(err):
            self.assertEqual(wbt.run_tool("fill_depressions", args, forwarded.append), 0)
        self.assertEqual([lines for _name, lines, _status in runs], [self.RACE, ["ok"]])
        self.assertEqual(forwarded, [*self.RACE, "ok"])
        self.assertEqual(len(err.getvalue().splitlines()), 1, err.getvalue())
        self.assertTrue(self.output.exists())

        # The same panic with filled.tif already in the working directory is not the lost race.
        runs.clear()
        attempts[:] = [(self.RACE, False), (["ok"], True)]
        with contextlib.redirect_stderr(err):
            wbt.run_tool("fill_depressions", args, forwarded.append)
        self.assertEqual((len(runs), len(attempts)), (1, 1))

    def test_the_working_folder_is_not_one_the_program_rewrites(self):
        # mkdtemp's random part is drawn from a-z, 0-9 and "_", so with no "-" in the prefix the
        # name holds no flag. The old "whitebox-recipe-" did whenever that part began with "cd" or "wd".
        self.assertNotIn("-", FOLDER_PREFIX)
        # Stand-ins for mkdtemp and rmtree, so that the real TMPDIR's name cannot decide this test.
        clean, mangled = "/nowhere/tmp/whitebox_recipe_abcd1234", "/nowhere/x-cdabef/whitebox_recipe_abcd1234"
        with mock.patch.object(tempfile, "mkdtemp", return_value=clean) as made:
            self.assertEqual(working_folder(), Path(clean))
        made.assert_called_once_with(prefix=FOLDER_PREFIX)
        with mock.patch.object(tempfile, "mkdtemp", return_value=mangled), \
                mock.patch.object(shutil, "rmtree") as removed:
            with self.assertRaisesRegex(AssertionError, r"deletes \['-cd'\]"):
                working_folder()
        removed.assert_called_once_with(Path(mangled), ignore_errors=True)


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

    def test_the_module_imports_with_only_the_job_requirements(self):
        """The job installs evals/requirements-whitebox.txt and nothing else: a
        module this one imports at load time may need only those packages and the
        standard library. A top-level `import yaml` broke the job once (#337).
        An import inside a test method is not loaded here: only the job itself
        catches that one."""
        import re
        import subprocess

        root = Path(__file__).resolve().parents[1]
        job_packages = set()
        for line in (root / "evals/requirements-whitebox.txt").read_text(encoding="utf-8").splitlines():
            name = re.split(r"[=<>!~;\[ ]", line.split("#", 1)[0].strip(), maxsplit=1)[0]
            if name:
                name = name.lower().replace("-", "_")
                # distribution name -> the module name it installs
                job_packages.add({"python_dateutil": "dateutil", "pyyaml": "yaml"}.get(name, name))
        self.assertIn("whitebox", job_packages)
        self.assertNotIn("yaml", job_packages, "the test proves nothing if the job installs PyYAML")
        script = (
            "import importlib.abc, sys\n"
            "root, allowed = sys.argv[1], set(sys.argv[2].split(','))\n"
            "class OnlyTheJobPackages(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        top = name.partition('.')[0]\n"
            "        if top in sys.stdlib_module_names or top in allowed:\n"
            "            return None\n"
            "        raise ModuleNotFoundError(f'No module named {name!r} in the whitebox job', name=name)\n"
            "sys.meta_path.insert(0, OnlyTheJobPackages())\n"
            "sys.path.insert(0, root)\n"
            "import tests.test_whitebox_hydrology_recipe\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(root), ",".join(sorted(job_packages | {"tests"}))],
            capture_output=True, text=True, cwd=root, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
