"""Execute the shipped mobility-analysis.md metric snippet on synthetic samples.

The samples come from tiny synthetic timetables computed here, so the test needs
no routing engine, GTFS feed, network or optional dependency. Times are whole
seconds unless a name says minutes.
"""

from __future__ import annotations

import math
from pathlib import Path
import re
import unittest


GUIDE = (
    Path(__file__).resolve().parents[1]
    / "skills/open-map-stack/references/mobility-analysis.md"
)
MIN = 60
HORIZON = 120 * MIN


def shipped_od_summary():
    pattern = r"```python\n(# mobility-metric: od-summary\n.*?)\n```"
    blocks = re.findall(pattern, GUIDE.read_text(encoding="utf-8"), re.DOTALL)
    if len(blocks) != 1:
        raise AssertionError(f"Expected one od-summary block, found {len(blocks)}")
    namespace = {"__name__": "__mobility_metric__"}
    exec(compile(blocks[0], f"{GUIDE}:od-summary", "exec"), namespace)
    return namespace["od_summary"]


od_summary = shipped_od_summary()


def travel_time(t, legs, access=0, egress=0, transfer_slack=0):
    """Earliest arrival minus the requested departure t, for a fixed chain of legs.

    Each leg is (headway, offset, ride): it departs at offset + k * headway.
    A transfer needs transfer_slack before the next departure can be boarded.
    """
    clock = t + access
    for number, (headway, offset, ride) in enumerate(legs):
        if number:
            clock += transfer_slack
        clock += (offset - clock) % headway
        clock += ride
    return clock + egress - t


def requested(start, end, step):
    """Requested departures over the half-open window [start, end)."""
    return range(start, end, step)


# The worked check: 20 min of walking and riding, a bus every 20 min.
HEADLINE = dict(legs=[(20 * MIN, 0, 10 * MIN)], access=5 * MIN, egress=5 * MIN)


class HeadlineCaseTests(unittest.TestCase):
    def samples(self, step):
        return [travel_time(t, **HEADLINE) for t in requested(7 * 3600, 9 * 3600, step)]

    def test_continuous_values_within_one_sampling_step(self):
        step = 1  # one second approximates a continuous requested departure time
        result = od_summary(self.samples(step), HORIZON)
        expected = {"mean_reachable": 30 * MIN, "p50": 30 * MIN, "p25": 25 * MIN, "p90": 38 * MIN}
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertLessEqual(abs(result[key] - value), step)
        self.assertEqual(result["reachable_fraction"], 1)
        self.assertEqual(result["mean_reachable"], result["capped_mean"])

    def test_minute_grid_values_are_the_ones_the_guide_states(self):
        result = od_summary(self.samples(MIN), HORIZON)
        self.assertEqual(result["sample_count"], 120)
        self.assertEqual(result["mean_reachable"], 29.5 * MIN)
        self.assertEqual(result["p50"], 29 * MIN)
        self.assertEqual(result["p25"], 24 * MIN)
        self.assertEqual(result["p90"], 37 * MIN)
        self.assertEqual((result["min"], result["max"]), (20 * MIN, 39 * MIN))
        # Waits 0-10 min give 20-30 min trips: 11 of every 20 requested minutes.
        self.assertEqual(result["share_within"][30 * MIN], 11 / 20)
        text = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("a mean of 29.5 min, a P50 of 29, a P25 of 24 and a P90 of 37", text)
        self.assertIn("a mean and P50 of 30 min, a P25 of 25 min and a P90 of 38 min", text)

    def test_a_step_that_shares_the_headway_aliases(self):
        """A 20 min step on a 20 min service sees one phase: the spread vanishes."""
        result = od_summary(self.samples(20 * MIN), HORIZON)
        self.assertEqual(result["min"], result["max"])
        self.assertNotEqual(result["mean_reachable"], od_summary(self.samples(MIN), HORIZON)["mean_reachable"])


class DirectionTests(unittest.TestCase):
    def test_a_to_b_and_b_to_a_are_routed_separately(self):
        window = requested(7 * 3600, 9 * 3600, MIN)
        a_to_b = od_summary([travel_time(t, **HEADLINE) for t in window], HORIZON)
        b_to_a = od_summary(
            [travel_time(t, legs=[(10 * MIN, 3 * MIN, 15 * MIN)], access=3 * MIN, egress=3 * MIN)
             for t in window],
            HORIZON,
        )
        self.assertEqual(a_to_b["mean_reachable"], 29.5 * MIN)
        self.assertEqual(b_to_a["mean_reachable"], 25.5 * MIN)
        self.assertEqual((b_to_a["min"], b_to_a["max"]), (21 * MIN, 30 * MIN))
        self.assertNotEqual(a_to_b["p90"], b_to_a["p90"])


class TransferTests(unittest.TestCase):
    def samples(self, second_offset):
        legs = [(20 * MIN, 0, 10 * MIN), (20 * MIN, second_offset, 10 * MIN)]
        return [travel_time(t, legs, transfer_slack=2 * MIN)
                for t in requested(7 * 3600, 9 * 3600, MIN)]

    def test_a_missed_connection_waits_for_the_next_departure(self):
        # The first ride arrives at :10; the :11 connection needs 2 min and is missed.
        missed = od_summary(self.samples(11 * MIN), HORIZON)
        made = od_summary(self.samples(12 * MIN), HORIZON)  # exactly the slack: made
        self.assertEqual(made["min"], 22 * MIN)
        self.assertEqual(missed["min"], 41 * MIN)
        self.assertEqual(missed["mean_reachable"] - made["mean_reachable"], 19 * MIN)
        self.assertEqual(missed["p90"] - made["p90"], 19 * MIN)


class ServiceCalendarTests(unittest.TestCase):
    """07:00-09:00 profiles. Service runs Monday to Friday; the calendar decides each date."""

    def day(self, service, walking_fallback=None):
        result = []
        for t in requested(7 * 3600, 9 * 3600, MIN):
            ride = travel_time(t, **HEADLINE) if service else None
            options = [x for x in (ride, walking_fallback) if x is not None]
            result.append(min(options) if options else None)
        return result

    def week(self, walking_fallback=None):
        return [sample
                for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
                for sample in self.day(day not in ("Sat", "Sun"), walking_fallback)]

    def test_days_without_service_are_unreachable_not_dropped(self):
        result = od_summary(self.week(), HORIZON)
        self.assertEqual(result["sample_count"], 7 * 120)
        self.assertEqual(result["reachable_fraction"], 5 / 7)
        self.assertEqual(result["mean_reachable"], 29.5 * MIN)  # conditional on arriving
        self.assertAlmostEqual(result["capped_mean"], (5 * 29.5 + 2 * 120) / 7 * MIN)
        self.assertAlmostEqual(result["share_within"][30 * MIN], 5 / 7 * 11 / 20)

    def test_conditional_quantiles_differ_from_unconditional_ones(self):
        result = od_summary(self.week(), HORIZON)
        # Each of 20..39 min occurs 30 times, then 240 unreachable samples.
        self.assertEqual((result["p25_reachable"], result["p25"]), (24 * MIN, 26 * MIN))
        self.assertEqual((result["p50_reachable"], result["p50"]), (29 * MIN, 33 * MIN))
        self.assertEqual((result["p90_reachable"], result["p90"]), (37 * MIN, math.inf))

    def test_a_holiday_without_service_is_its_own_profile(self):
        result = od_summary(self.day(service=False), HORIZON)
        self.assertEqual(result["reachable_fraction"], 0)
        for key in ("mean_reachable", "p25_reachable", "p50_reachable", "p90_reachable"):
            with self.subTest(key=key):
                self.assertIsNone(result[key])
        self.assertEqual(result["p50"], math.inf)
        self.assertEqual(result["capped_mean"], HORIZON)

    def test_a_declared_walking_fallback_changes_the_result(self):
        result = od_summary(self.week(walking_fallback=95 * MIN), HORIZON)
        self.assertEqual(result["reachable_fraction"], 1)
        self.assertEqual(result["max"], 95 * MIN)
        self.assertEqual(result["mean_reachable"], result["capped_mean"])
        self.assertEqual(result["p90_reachable"], result["p90"])


class UnreachableTests(unittest.TestCase):
    def test_rules_for_samples_beyond_the_horizon(self):
        samples = [20 * MIN, 30 * MIN, None, math.inf, 130 * MIN]  # 130 > H
        result = od_summary(samples, HORIZON)
        self.assertEqual((result["sample_count"], result["reachable_count"]), (5, 2))
        self.assertEqual(result["reachable_fraction"], 0.4)
        self.assertEqual(result["mean_reachable"], 25 * MIN)
        self.assertEqual(result["capped_mean"], (20 + 30 + 3 * 120) / 5 * MIN)
        self.assertEqual(result["horizon"], HORIZON)
        self.assertEqual(result["p25"], 30 * MIN)
        self.assertEqual(result["p50"], math.inf)
        self.assertEqual(result["p90"], math.inf)
        self.assertEqual(result["p50_reachable"], 20 * MIN)
        self.assertEqual(result["p90_reachable"], 30 * MIN)
        self.assertEqual((result["min"], result["max"]), (20 * MIN, math.inf))
        self.assertEqual(result["share_within"][30 * MIN], 0.4)
        self.assertEqual(result["share_within"][15 * MIN], 0)

    def test_nan_is_unreachable_not_a_travel_time(self):
        result = od_summary([20 * MIN, math.nan, float("nan")], HORIZON)
        self.assertEqual(result["reachable_count"], 1)
        self.assertEqual(result["mean_reachable"], 20 * MIN)
        self.assertEqual(result["capped_mean"], (20 + 2 * 120) / 3 * MIN)
        self.assertEqual((result["p25"], result["p50"]), (20 * MIN, math.inf))
        self.assertEqual(result["max"], math.inf)
        for key in ("min", "p25", "p50", "p90", "max", "mean_reachable", "capped_mean"):
            with self.subTest(key=key):
                self.assertFalse(math.isnan(result[key]))

    def test_a_trip_of_exactly_the_horizon_arrives(self):
        horizon = 45 * MIN  # not the default, so a hard-coded horizon fails
        result = od_summary([horizon - 1, horizon, horizon + 1], horizon)
        self.assertEqual(result["horizon"], horizon)
        self.assertEqual(result["reachable_count"], 2)
        self.assertEqual(result["p50"], horizon)
        self.assertEqual(result["max"], math.inf)
        self.assertEqual(result["capped_mean"], (3 * horizon - 1) / 3)
        self.assertEqual(result["share_within"][45 * MIN], 2 / 3)

    def test_dropping_unreachable_samples_would_be_caught(self):
        """Negative control: a summary that silently drops failures differs."""
        samples = [20 * MIN, 30 * MIN, None, math.inf, 130 * MIN]
        dropped = od_summary([t for t in samples if t is not None and t <= HORIZON], HORIZON)
        honest = od_summary(samples, HORIZON)
        self.assertEqual(dropped["reachable_fraction"], 1)
        self.assertNotEqual(dropped["p50"], honest["p50"])
        self.assertNotEqual(dropped["capped_mean"], honest["capped_mean"])

    def test_nothing_reachable(self):
        result = od_summary([None, None], HORIZON)
        self.assertIsNone(result["mean_reachable"])
        self.assertIsNone(result["p50_reachable"])
        self.assertEqual(result["capped_mean"], HORIZON)
        self.assertEqual(result["min"], math.inf)
        self.assertEqual(result["reachable_fraction"], 0)

    def test_no_requested_departures_is_an_error(self):
        with self.assertRaises(ValueError):
            od_summary([], HORIZON)


if __name__ == "__main__":
    unittest.main()
