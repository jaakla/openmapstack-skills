# Mobility analysis: comparable travel times and accessibility

Use this reference to produce origin–destination (OD) travel times and
accessibility by walking, cycling and scheduled public transport that can be
compared across places, times and runs. It defines the method: speeds, requested
departure times, how samples are summarised, and what to do with trips that do
not arrive. It does not choose a routing engine; for engines, see
[choosing a routing engine](analytics.md#choosing-a-routing-engine).

Published methodologies are precedents, not regulatory standards. No single
mandatory EU or Estonian standard fixes all speeds and time windows. Keep a
named, sourced preset apart from OpenMapStack's own proposals, and say which one
a result uses.

## Contents

- [Methodology presets](#methodology-presets)
- [OpenMapStack proposals](#openmapstack-proposals)
- [Time profiles and service calendars](#time-profiles-and-service-calendars)
- [OD metrics](#od-metrics)
- [Unreachable trips](#unreachable-trips)
- [Metric definitions in code](#metric-definitions-in-code)
- [OD output and provenance](#od-output-and-provenance)

## Methodology presets

Each preset below was checked against the pages cited. "Not stated" means the
source leaves the parameter open. Do not fill it with an OpenMapStack default and
then call the result a reproduction of the preset; record the value you chose as
an assumption instead.

| Preset | Walking | Cycling | Public transport: requested departures and aggregation | Thresholds | Source |
|---|---|---|---|---|---|
| `ec_2020` | Routed on the OSM street network. Routing speed not stated; the 5 km/h in the report only sizes the straight-line "nearby population" radius. | 15 km/h on flat segments, 4 km/h in pedestrian areas, 10 km/h on walkways; −10 % on uphill slopes of 3–6 %, −20 % from 6 %. Where the OSM-based router was used, 14.9 km/h with no slope adjustment. | Every 15 min over a two-hour morning peak, nine departures. The clock times and the date are not stated; the date was chosen per feed. Arithmetic mean of the total times: access walk, initial wait, rides, transfers and egress walk. Router limits: walking up to 5 km, trips up to 60 min. | Public transport 30 and 45 min, on the mean; walking 30 min; cycling 15 and 30 min | European Commission, [How many people can you reach by public transport, bicycle or on foot in European cities?](https://ec.europa.eu/regional_policy/sources/work/012020_low_carbon_urban.pdf) (2020), pp. 37–40 |
| `oecd_local_data` | 4 km/h to and from stops, up to 15 min each way | Not part of the method | A 60 min window from 07:30 on a reference weekday that is never a public holiday. The weekday falls in the six months after data collection and is picked at the 80th percentile of trip counts. Up to four rides. Travel time is the 25th percentile over the window. The sampling interval is not stated. | 30 min, against the population within 8 km in a straight line | OECD Local Data Portal [methodology](https://localdataportal.oecd.org/methodology.html?lang=en&view=general), public transport section, read on 2026-12-15 |
| `tallinn_2024` | 5 km/h on the OSM street network; stops within 1,300 m at each end; transfers on foot. Public transport is used only when it arrives before walking. | Not part of the method | Every 2 min for 20 min from 07:00 on a working-day morning, with the optimal journey for each departure. Trips are computed up to 120 min. GTFS of December 2023. How the departures are aggregated is not stated. | 30, 40 and 70 min | [Tallinna linnakeskuse ligipääsetavuse ja liikuvuse uuring](https://uuringud.tallinn.ee/file_download/1688) (2024), pp. 40–41 |
| `itf_oecd_2019` | Fixed at 4 km/h, including walks to and from stops on the road network. Exclude high-capacity roads (highways and trunk roads) for both walking and cycling. | Fixed at 16 km/h. Perceived distance increases in steps with uphill gradient. | A peak hour on a random weekday. Use mean GTFS ride times by stop pair on each line. Set the initial wait and each transfer time to half the interval between consecutive services. Choose the fastest door-to-door route. The cited pages give no specific date, clock time, departure sampling interval or OD percentile. | 15, 30 and 45 min. The corresponding straight-line proximity radii are 1, 2 and 3 km for walking and 4, 8 and 12 km for cycling and public transport. | ITF, [Benchmarking Accessibility in Cities](https://doi.org/10.1787/4b1f722b-en) (2019), p. 23 (Box 1 and surrounding text), p. 25 (Table 3) and p. 75 (annex) |

For public transport under `itf_oecd_2019`, combine the GTFS feeds for the
functional urban area. Require a stop within 1 km of the origin and allow
transfers between stops within 200 m of each other. For public transport, 16 km/h
sets only the straight-line proximity radii. Use peak-hour service times and
frequencies for routing. For cycling, 16 km/h is also the riding speed.

For `oecd_local_data`, recheck the living OECD Local Data Portal methodology
and record the date you read it. A report is fixed, but its original timetables
usually are not available: a reproduction applies the method to current data and
does not recover the original travel times.

## OpenMapStack proposals

These are OpenMapStack proposals, not a published standard. Label results that
use them `oms_general_v1` and record every value you override.

- **Inputs.** An OSM routable network and the operators' GTFS feeds. When GTFS
  exists, route on the schedule; never assume a fixed bus speed.
- **Walking and cycling profiles.** Speeds in km/h:

  | Profile | Walking | Cycling |
  |---|---|---|
  | conservative | 3 | 10 |
  | reference (default) | 4 | 16 |
  | active adult | 5 | 18 |
  | e-bike | — | 22 |

  Model gradient, surface, crossings and cycling infrastructure where the
  question justifies it. A travel speed is neither a legal speed limit nor an
  observed speed; do not mix them.
- **Public transport limits.** Access and egress walks of up to 15 min each, up
  to four boardings, and a 120 min search horizon H.
- **Travel time.** For a requested departure time t, T_AB(t) is the earliest
  feasible arrival at B minus t. It includes the access walk, the initial wait,
  the rides, transfer walks and waits, and the egress walk. Route A→B and B→A
  separately; schedules make them differ. Record whether a walking-only trip may
  replace public transport when it is faster.
- **Sampling.** Request a departure every minute in the agency's local time over
  a half-open window [start, end), or compute exact departure-time profiles (for
  example with Range RAPTOR). A coarse sampling step that shares a period with
  the headways sees the same phase of every timetable cycle: a 15 min step on a
  15 min service always gets the same wait. Every-minute sampling avoids this
  aliasing for minute-resolution timetables.

## Time profiles and service calendars

OpenMapStack proposes these profiles. Windows are half-open, in the agency's
local time, over the requested departure time:

| Profile | Days | Window | Use |
|---|---|---|---|
| `weekday_am_peak` | Mon–Fri | 07:00–09:00 | Work and school |
| `weekday_daytime` | Mon–Fri | 09:00–16:00 | Services and shopping |
| `weekday_pm_peak` | Mon–Fri | 16:00–18:00 | Return commute |
| `weekday_evening` | Mon–Fri | 18:00–23:00 | Culture and leisure |
| `weekday_general` | Mon–Fri | 07:00–21:00 | General weekday access |
| `saturday` | Sat | 09:00–21:00 | Saturday access |
| `sunday` | Sun | 09:00–21:00 | Sunday access |
| `weekly_general` (default) | Mon–Sun | 07:00–21:00 | Overall urban accessibility |
| `weekly_24h` | Mon–Sun | 00:00–24:00 | Full service coverage |

- Declare one representative service week and the reference dates. Resolve the
  service that runs on each reference date from `calendar.txt` and
  `calendar_dates.txt`; some feeds define service only in `calendar_dates.txt`.
  Check the exceptions on public holidays: some operators run a Sunday or
  holiday timetable, others keep the weekday one.
- Treat holidays and seasonal timetables as their own profiles, never as noise
  in a normal week.
- Use the agency time zone. On a daylight-saving change day the local clock
  skips or repeats an hour; say how the window treats it.
- A GTFS stop time after 24:00 belongs to the service day that started the
  previous calendar day.
- A weekly profile pools every requested minute of the week with equal weight.
  Do not average differently defined Saturday and Sunday profiles into a week,
  and use a 5:1:1 weekday–Saturday–Sunday weighting only when the windows and
  schedules make it equivalent. A demand-weighted profile is optional, and must
  be declared with its weights.

## OD metrics

All metrics are computed over the samples of one OD pair, mode and profile: one
travel time per requested departure.

| Metric | Meaning and use |
|---|---|
| Min | The best, perfectly timed trip. Potential access, not typical service. |
| Mean | The expected time for a uniformly random requested departure. The primary OpenMapStack planning metric; the EC 2020 aggregation. |
| P25 | A favourable trip. This is the benchmark for `oecd_local_data`. |
| P50 | A typical trip; suits consumer-facing maps. |
| P90 | A conservative scheduled time; shows service consistency. |
| Max | The worst scheduled connection within the window and horizon. |
| P(T ≤ X) | The share of all sampled departures that arrive within X, for X of 5, 10, 15, 30, 45 and 60 min. Use it for probabilistic isochrones. |
| Reachable fraction | The share of samples that arrive within the horizon. Required whenever a statistic covers only reachable trips. |

The spread of scheduled times is not punctuality or observed reliability; that
needs real-time or vehicle-location data.

## Unreachable trips

A sample is unreachable when no trip arrives within the horizon H; a trip that
takes exactly H arrives. Never drop such samples silently.

- A missing travel time, such as None or NaN in a table, counts as unreachable:
  routing tools commonly write one when no trip arrives within their limit.
  First check that it means no trip, not a failed join or an origin that could
  not be placed on the network; count those apart, not as unreachable.
- Always report the reachable fraction next to any statistic.
- A mean or quantile over reachable samples only is conditional. Label it as
  such, for example `mean_reachable` or `p50_reachable`.
- For a finite headline figure when some samples fail, report the capped mean
  E[min(T, H)] with unreachable samples counted as H, and report H with it.
- Unconditional quantiles use all samples, with unreachable ones as infinite.
  When a quantile falls on an unreachable sample, write "beyond horizon", never
  a number.
- P(T ≤ X) divides by all samples, reachable or not.

## Metric definitions in code

The function below is the reference implementation of these definitions. It
uses only the Python standard library and works in seconds. Quantiles are
nearest-rank: P_q is the smallest sample with at least q % of the samples at or
below it, so a quantile is always an observed travel time, or infinite.

```python
# mobility-metric: od-summary
import math


THRESHOLDS = tuple(minutes * 60 for minutes in (5, 10, 15, 30, 45, 60))


def travel_time_or_inf(sample, horizon):
    """One sample in seconds, or math.inf if it did not arrive within the horizon."""
    if sample is None:
        return math.inf
    sample = float(sample)
    if math.isnan(sample) or sample > horizon:
        return math.inf
    return sample


def nearest_rank(ordered, percent):
    """The smallest value with at least percent % of the values at or below it."""
    if not ordered:
        return None
    return ordered[-(-percent * len(ordered) // 100) - 1]


def od_summary(samples, horizon, thresholds=THRESHOLDS):
    """Summarise one OD pair's travel times, one per requested departure.

    Times, the horizon and the thresholds are in seconds. None, NaN, math.inf
    or a value above the horizon means the sample did not arrive within it.
    """
    times = sorted(travel_time_or_inf(t, horizon) for t in samples)
    if not times:
        raise ValueError("no requested departures")
    n = len(times)
    reached = [t for t in times if t != math.inf]
    return {
        "sample_count": n,
        "reachable_count": len(reached),
        "reachable_fraction": len(reached) / n,
        "horizon": horizon,
        "min": times[0],
        "p25": nearest_rank(times, 25),
        "p50": nearest_rank(times, 50),
        "p90": nearest_rank(times, 90),
        "max": times[-1],
        "mean_reachable": sum(reached) / len(reached) if reached else None,
        "p25_reachable": nearest_rank(reached, 25),
        "p50_reachable": nearest_rank(reached, 50),
        "p90_reachable": nearest_rank(reached, 90),
        "capped_mean": sum(min(t, horizon) for t in times) / n,
        "share_within": {x: sum(t <= x for t in times) / n for x in thresholds},
    }
```

When every sample is reachable, each `_reachable` statistic equals its
unconditional counterpart; when none is, they are `None`. A value of `math.inf`
in the result means beyond the horizon; write it as such in outputs, not as a
number.

Worked check: a 20 min walk and ride with a bus every 20 min gives, for a
uniformly random requested departure, a mean and P50 of 30 min, a P25 of 25 min
and a P90 of 38 min. Sampled every minute, the 20 waits are 0–19 min, so the
same function gives a mean of 29.5 min, a P50 of 29, a P25 of 24 and a P90 of
37. The minute grid lowers each value by up to one sampling step.

## OD output and provenance

Write one row per OD pair, mode and profile with these fields:

- `origin_id`, `destination_id`, `mode`;
- `methodology_id` and its version, for example `oms_general_v1` or
  `oecd_local_data` with the date the method page was read;
- `time_profile`, the reference dates and the time zone;
- `min`, `mean_reachable`, `capped_mean`, `p25`, `p50`, `p90` and `max`, and
  the conditional `p25_reachable`, `p50_reachable` and `p90_reachable`, in
  seconds;
- the threshold shares P(T ≤ X);
- `sample_count`, `reachable_count`, `reachable_fraction` and the horizon;
- the walking-fallback policy;
- the OSM and GTFS versions, and the routing engine and its version.

Keep the samples, or a summary that reproduces their distribution, where
practical. In a reproducible project, record the preset and every value you
chose as an assumption with its rationale, pin the OSM extract and GTFS archives
as sources, and declare the speeds, window and horizon as step parameters. See
[project-spec.md](project-spec.md).
