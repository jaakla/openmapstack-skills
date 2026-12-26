"""The New York pipeline writes the same derived data on every run and on every machine (issue 250).

Two things made it differ. `trips_stddev_day` came from a floating-point aggregate whose last digits
followed the order in which threads delivered the rows. `recorded_at` was written in the time zone of
the machine. The pipeline is run here from the pinned captures, in clean copies of the example.

What these tests do not hold: the bytes of the two Parquet files across DuckDB versions (the writer
puts its version in the file), and `mean_trip_km` across DuckDB versions (an average of doubles;
DuckDB 1.5.3 and 2.0 differ in its last digit for three zones).
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import yaml

from openmapstack.checks.rerun import outputs_semantically_equal
from openmapstack.checks.spatial import connect_spatial
from openmapstack.rerun import prepare_clean_workspace
from openmapstack.validation import validate_project
from tests.test_nyc_dashboard import EXAMPLE, pipeline_module

REPOSITORY = EXAMPLE.parents[1]
DERIVED = ("existing-hubs.geojson", "fleet-positions.geojson", "hub-candidates.geojson",
           "hub-candidates.parquet", "zone-metrics.geojson", "zone-metrics.parquet")
# Fourteen hours ahead of UTC: another offset, and another calendar day for most of the day.
OTHER_ZONE = "Pacific/Kiritimati"
UTC_TEXT = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?\+00"
SESSION_ZONE = "import duckdb; print(duckdb.connect().execute(\"SELECT current_setting('TimeZone')\").fetchone()[0])"


def environment(zone: str) -> dict[str, str]:
    """This process's environment with another time zone; the pipeline imports the tree under test."""
    return {**os.environ, "TZ": zone, "PYTHONPATH": str(REPOSITORY), "PYTHONDONTWRITEBYTECODE": "1"}


class PipelineRunsTests(unittest.TestCase):
    """Three runs of the documented command: two in UTC and one in a far time zone."""

    @classmethod
    def setUpClass(cls) -> None:
        duck = connect_spatial()
        if duck is None:
            raise unittest.SkipTest("DuckDB Spatial unavailable")
        duck.close()
        if importlib.util.find_spec("h3") is None:
            raise unittest.SkipTest("h3 is not installed; the pipeline needs it")
        scratch = tempfile.TemporaryDirectory(prefix="openmapstack-nyc-runs-")
        cls.addClassCleanup(scratch.cleanup)
        cls.runs: dict[str, Path] = {}
        for name, zone in (("first", "UTC"), ("second", "UTC"), ("far", OTHER_ZONE)):
            root = Path(scratch.name) / name
            root.mkdir()
            # The clean-rerun copy: the manifest, everything under data/source, the declared inputs and README.md.
            command, _, _ = prepare_clean_workspace(EXAMPLE, root)
            run = subprocess.run(command, cwd=root, env=environment(zone), capture_output=True, text=True, timeout=300)
            if run.returncode != 0:
                raise AssertionError(f"the pipeline failed in the {name} run:\n{run.stderr[-2000:]}")
            cls.runs[name] = root

    def derived(self, run: str, name: str) -> bytes:
        return (self.runs[run] / "data/derived" / name).read_bytes()

    def test_two_runs_write_the_same_bytes(self) -> None:
        for name in DERIVED:
            with self.subTest(file=name):
                self.assertEqual(self.derived("first", name), self.derived("second", name),
                                 f"{name} differs between two runs in one environment")

    def test_the_time_zone_of_the_machine_does_not_change_a_byte(self) -> None:
        zone = subprocess.run([sys.executable, "-c", SESSION_ZONE], env=environment(OTHER_ZONE),
                              capture_output=True, text=True, timeout=120).stdout.strip()
        if zone != OTHER_ZONE:
            self.skipTest(f"DuckDB does not take its time zone from TZ here (it reports {zone!r}), so this run shows nothing")
        for name in DERIVED:
            with self.subTest(file=name):
                if self.derived("first", name) != self.derived("second", name):
                    self.fail(f"{name} is not the same in two UTC runs, so this comparison says nothing about the time zone")
                self.assertEqual(self.derived("first", name), self.derived("far", name),
                                 f"{name} differs between a run in UTC and a run in {OTHER_ZONE}")

    def test_recorded_at_is_written_in_utc(self) -> None:
        for run in ("first", "far"):
            features = json.loads(self.derived(run, "fleet-positions.geojson"))["features"]
            self.assertGreater(len(features), 500)
            written = {feature["properties"]["recorded_at"] for feature in features}
            wrong = sorted(text for text in written if not re.fullmatch(UTC_TEXT, text))
            self.assertEqual(wrong, [], f"{run} run: recorded_at that is not UTC text")
        # The text that readers of the committed file already have.
        self.assertEqual(self.derived("far", "fleet-positions.geojson"),
                         (EXAMPLE / "data/derived/fleet-positions.geojson").read_bytes())

    def test_the_dashboard_holds_the_same_data_in_any_time_zone(self) -> None:
        # The page is not a declared output, and it carries the run id and the completion time. The rest
        # of its data must not follow the machine: the fleet summary holds the earliest and the latest
        # recorded_at, which no view shows and no derived file holds.
        payloads = {}
        for run in ("first", "second", "far"):
            page = (self.runs[run] / "dashboard.html").read_text(encoding="utf-8")
            match = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', page, re.S)
            payload = json.loads(match.group(1))
            for key in ("earliest", "latest"):
                self.assertIsNotNone(re.fullmatch(UTC_TEXT, payload["fleet"][key]),
                                     f"{run} run: fleet.{key} is {payload['fleet'][key]!r}, not UTC text")
            self.assertTrue(payload.pop("run_id"))
            self.assertTrue(payload["credits"].pop("analysis_at"))
            payloads[run] = payload
        if payloads["first"] != payloads["second"]:
            self.fail("the page's data is not the same in two UTC runs, so this comparison says nothing about the time zone")
        self.assertEqual(payloads["first"], payloads["far"], f"the page's data differs between a run in UTC and a run in {OTHER_ZONE}")

    def test_a_fresh_run_gives_the_committed_outputs(self) -> None:
        # By the comparison of `verify --rerun`: rows and features in any order, floats to 12 decimals.
        # Byte for byte the committed files are held for one DuckDB version only; see the module text.
        paths = [f"data/derived/{name}" for name in DERIVED]
        for run in ("first", "far"):
            result = outputs_semantically_equal(EXAMPLE, str(self.runs[run]), paths)
            self.assertEqual(result.status, "passed", f"{run} run: {result.detail}")


class ExactSpreadTests(unittest.TestCase):
    def test_trips_stddev_day_is_within_one_ulp_of_the_true_value_at_any_thread_count(self) -> None:
        # The true sample variance of a zone's daily counts is a fraction of integers, computed here
        # exactly. The written value must be the true standard deviation to within one unit in its last
        # place: the true variance lies between the squares of the value minus and plus math.ulp of it
        # (its two neighbouring doubles, except just at a power of two). The pipeline takes one division
        # and one root in doubles, so it is not always the nearest double; on these captures it is at
        # most 0.67 of a unit away. The floating-point aggregate that the pipeline used before was about
        # two units away at one thread and up to 3.2 at more.
        duck = connect_spatial()
        if duck is None:
            self.skipTest("DuckDB Spatial unavailable")
        self.addCleanup(duck.close)
        pipeline = pipeline_module()
        manifest = yaml.safe_load((EXAMPLE / "project.yaml").read_text(encoding="utf-8"))
        snapshots = pipeline.pinned_snapshot_paths(manifest)
        counts: dict[int, list[int]] = {}
        for zone, trips in duck.execute(f"""
            SELECT z.zone_id, count(*)
            FROM read_parquet('{snapshots["taxi_zones"].as_posix()}') z
            JOIN read_parquet('{snapshots["trip_events"].as_posix()}') t ON ST_Contains(z.geom, t.pickup_point)
            GROUP BY z.zone_id, t.pickup_date
        """).fetchall():
            counts.setdefault(zone, []).append(trips)

        def variance(daily: list[int]) -> Fraction:
            n, total, squares = len(daily), sum(daily), sum(trips * trips for trips in daily)
            return Fraction(n * squares - total * total, n * (n - 1)) if n > 1 else Fraction(0)

        def is_true_value(written: float, true: Fraction) -> bool:
            if true == 0:
                return written == 0.0
            step = Fraction(math.ulp(written))
            return written > 0 and max(Fraction(written) - step, 0) ** 2 <= true <= (Fraction(written) + step) ** 2

        for threads in (1, 4):
            with self.subTest(threads=threads):
                duck.execute(f"SET threads = {threads}")
                relation = pipeline.demand_relation(duck, snapshots)
                written = dict(duck.execute(f"SELECT taxi_zone_id, trips_stddev_day FROM {relation}").fetchall())
                self.assertEqual(len(written), 83)
                true = {zone: variance(counts.get(zone, [])) for zone in written}
                self.assertGreater(sum(1 for value in true.values() if value > 0), 60,
                                   "too few zones have a spread for this comparison to mean anything")
                wrong = {zone: (written[zone], float(true[zone]) ** 0.5) for zone in written
                         if not is_true_value(written[zone], true[zone])}
                self.assertEqual(wrong, {}, "zones whose trips_stddev_day is more than one unit in the last place "
                                            "from the true value (written, about the true value)")

    def test_zone_metrics_are_the_same_at_any_thread_count(self) -> None:
        # Every column of the zone metrics, not only the one above: none may follow the number of threads.
        duck = connect_spatial()
        if duck is None:
            self.skipTest("DuckDB Spatial unavailable")
        self.addCleanup(duck.close)
        pipeline = pipeline_module()
        manifest = yaml.safe_load((EXAMPLE / "project.yaml").read_text(encoding="utf-8"))
        snapshots = pipeline.pinned_snapshot_paths(manifest)
        metrics = {}
        for threads in (1, 4):
            duck.execute(f"SET threads = {threads}")
            metrics[threads] = pipeline.compute_zone_metrics(duck, snapshots)
        self.assertEqual(len(metrics[1]), 83)
        different = sorted({(one["zone_id"], name) for one, four in zip(metrics[1], metrics[4])
                            for name in one if one[name] != four[name]})
        self.assertEqual(different, [], "zone and column whose value differs between one and four threads")


class CommittedExampleTests(unittest.TestCase):
    def test_the_committed_example_is_what_its_run_record_attests(self) -> None:
        # No workflow validates this example. A change to the pipeline or to the template without a new
        # run, or a derived file that is not the recorded one, fails here.
        result = validate_project(EXAMPLE / "project.yaml", artifacts=True)
        failed = [(check.id, check.message) for check in result.checks if check.status == "failed"]
        self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
