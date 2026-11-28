"""Collectors: the background jobs that fill the database from the outside world.

    COLLECTORS: dict[str, Callable[[sqlite3.Connection], str]]   name -> function returning a one-line summary
    run_collector(name) -> dict          runs one now, records a collector_runs row, returns that row
    start_scheduler() -> None            starts the background thread (called once at app start when SP_COLLECT=1)

Also exported for the API's sources page: INTERVALS (name -> seconds between runs) and is_running(name).

| name      | every  | module       |
|-----------|--------|--------------|
| probe     | 5 min  | probe.py     |
| pulse     | 30 min | pulse.py     |
| loom      | 30 min | loom.py      |
| github    | 6 h    | github.py    |
| posthog   | 6 h    | posthog.py   |
| audit     | daily  | audit.py     |
| breakdown | 6 h    | breakdown.py |
| gsc       | daily  | gsc.py       |
| till      | daily  | till.py      |
| demand    | 3 h    | demand.py (the search itself runs once a week) |
| funnel    | 6 h    | funnel.py    |
| stage     | daily  | stage.py (reads only what the others stored) |
| radar_*   | 3 h    | radar.py: the demand radar's seven sources (each collects once a week, data.gov.uk daily) |

All network access goes through net.py (tests swap in a fake transport with net.set_transport).
"""
from . import breakdown, demand, funnel, gsc, radar, stage, till
from .runner import COLLECTORS, is_running, run_collector
from .scheduler import HOUR, INTERVALS, start_scheduler, stop_scheduler

# The analytics collectors are added here, after the six the runner and the scheduler were written with. They
# come last on purpose: `breakdown` asks PostHog about the same hosts the `posthog` collector has just counted.
COLLECTORS.update({"breakdown": breakdown.collect, "gsc": gsc.collect})
INTERVALS.update({"breakdown": 6 * HOUR, "gsc": 24 * HOUR})
# The revenue collectors (22 Nov 2026): `till` walks each earning product's payment path without paying, daily;
# `demand` looks every 3 h and searches Hacker News once a week, so Monday's summary carries a fresh list.
COLLECTORS.update({"till": till.collect, "demand": demand.collect})
INTERVALS.update({"till": 24 * HOUR, "demand": 3 * HOUR})
# Owners (22 Nov 2026): `funnel` counts the funnel events per host and day from PostHog; `stage` works out each
# project's growth stage from numbers already held, daily.
COLLECTORS.update({"funnel": funnel.collect, "stage": stage.collect})
INTERVALS.update({"funnel": 6 * HOUR, "stage": 24 * HOUR})
# The demand radar (24 Nov 2026): one collector per source, looked at every 3 h; each collects once a week (the
# first look from Monday 00:00 UTC, before the runner's radar pass at 06:30), data.gov.uk once a day.
COLLECTORS.update(radar.SOURCES)
INTERVALS.update({name: 3 * HOUR for name in radar.SOURCES})

__all__ = ["COLLECTORS", "INTERVALS", "is_running", "run_collector", "start_scheduler", "stop_scheduler"]
