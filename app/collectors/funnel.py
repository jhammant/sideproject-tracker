"""funnel: how often each tracked host sent the funnel events (signup, checkout, paid, promo_click, cta_click),
day by day, from PostHog. Does nothing ("not connected") until POSTHOG_API_KEY is set.

The shared loader sends these as `hl.track(name, props)`: PostHog event names exactly those strings, tagged with
the page's host like page views. The `breakdown` collector keeps only each host's twelve busiest custom events
over 30 days, so a rare `paid` could fall off its list and it has no week to compare; this collector asks for
the five names by name, per day.

One HogQL query a run, every host at once, over the last LOOKBACK_DAYS: PostHog only returns days that had
events, and a day it returns replaces the stored count (today's count grows during the day). Rows are kept, so
the first day a host ever sent an event stays known: from that day on, a day without a row counts as zero;
before it the step is "not measured" (see app/logic/funnel.py). Host names go into the SQL only after passing
`net.trackable`, and they come from project_hosts, never from a request.
"""
from datetime import date, timedelta

from .. import config, db
from ..logic.funnel import EVENTS
from . import common, net
from .posthog import Query, _in, _n

LOOKBACK_DAYS = 90
MAX_ROWS = 50000          # newest days first, so if this ever cuts the answer short it is the oldest days that go


def collect(conn) -> str:
    if not config.POSTHOG_API_KEY:
        return "not connected"
    hosts = sorted({h for h in common.host_projects(conn) if net.trackable(h)})
    if not hosts:
        return "no tracked hosts"
    since = (date.fromisoformat(db.today()) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    names = ", ".join(f"'{name}'" for name in EVENTS)

    with net.client(timeout=40.0) as http:
        found = Query(http).run(
            "select properties.$host as host, event, toDate(timestamp) as day, count() as times from events "
            f"where event in ({names}) and timestamp >= toDateTime('{since} 00:00:00', 'UTC') "
            f"and properties.$host in ({_in(hosts)}) group by host, event, day order by day desc limit {MAX_ROWS}")

    counts: dict[tuple[str, str, str], int] = {}
    for row in found:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        host, event, day = net.norm_host(row[0]), str(row[1] or ""), str(row[2] or "")[:10]
        if host not in hosts or event not in EVENTS or len(day) != 10:
            continue
        key = (host, day, event)
        counts[key] = counts.get(key, 0) + _n(row[3])           # www and bare host are one site
    conn.executemany(
        "INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?) "
        "ON CONFLICT(host, day, event) DO UPDATE SET count = excluded.count",
        [(host, day, event, n) for (host, day, event), n in counts.items()])
    conn.commit()

    by_event: dict[str, int] = {}
    for (_, _, event), n in counts.items():
        by_event[event] = by_event.get(event, 0) + n
    sent = sorted({host for host, _, _ in counts})
    if not sent:
        return f"none of {len(hosts)} hosts sent a funnel event in the last {LOOKBACK_DAYS} days"
    totals = ", ".join(f"{event} {by_event[event]}" for event in EVENTS if event in by_event)
    return f"{len(sent)} of {len(hosts)} hosts sent funnel events in the last {LOOKBACK_DAYS} days: {totals}"
