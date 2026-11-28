"""posthog: page views and visitors per tracked host for the last 30 days, plus each host's top pages and
referrers. Does nothing ("not connected") until POSTHOG_API_KEY is set.

One HogQL query covers the daily numbers of every host at once; the top-10 lists are then asked for only
for hosts that had any page views, so a run costs 1 + 2 x (hosts with traffic) queries. Host names go into
the SQL only after passing `net.trackable` (letters, digits, dots, hyphens), and they come from
project_hosts, never from a request.
"""
import json
from datetime import datetime, timedelta, timezone

from .. import config, db
from . import common, net

DAYS = 30
TOP = 10
MAX_BYTES = 8 * 1024 * 1024


class Query:
    def __init__(self, http):
        self.http = http
        self.url = f"{config.POSTHOG_HOST.rstrip('/')}/api/projects/{config.POSTHOG_PROJECT}/query/"
        self.headers = {"Authorization": f"Bearer {config.POSTHOG_API_KEY}", "Content-Type": "application/json"}
        self.calls = 0

    def run(self, sql: str) -> list:
        self.calls += 1
        r = net.fetch(self.http, self.url, method="POST", headers=self.headers, max_bytes=MAX_BYTES,
                      json={"query": {"kind": "HogQLQuery", "query": sql}})
        if r.error:
            raise common.CollectorError(f"PostHog: {r.error}")
        if not r.ok:
            hint = {401: " (key rejected)", 403: " (key lacks query:read)", 429: " (rate limited)"}.get(r.status, "")
            raise common.CollectorError(f"PostHog: HTTP {r.status}{hint}")
        try:
            data = json.loads(r.body.decode("utf-8", "replace"))
            rows = data.get("results")
        except (ValueError, AttributeError) as e:
            raise common.CollectorError(f"PostHog: unreadable response ({e})") from e
        return rows if isinstance(rows, list) else []


def _in(hosts: list[str]) -> str:
    """A SQL list of host names, each also with its www. form."""
    names = []
    for h in hosts:
        names += [h, f"www.{h}"]
    return ", ".join(f"'{n}'" for n in names)


def _since(days: int) -> str:
    start = (datetime.now(timezone.utc) - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return f"toDateTime('{start.strftime('%Y-%m-%d %H:%M:%S')}', 'UTC')"


def _n(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def collect(conn) -> str:
    if not config.POSTHOG_API_KEY:
        return "not connected"
    hosts = sorted({h for h in common.host_projects(conn) if net.trackable(h)})
    if not hosts:
        return "no tracked hosts"
    since = _since(DAYS)

    with net.client(timeout=40.0) as http:
        q = Query(http)
        daily = q.run(
            "select properties.$host as host, toDate(timestamp) as day, count() as views, "
            "uniq(distinct_id) as visitors from events "
            f"where event = '$pageview' and timestamp >= {since} and properties.$host in ({_in(hosts)}) "
            "group by host, day order by day limit 50000")
        totals: dict[tuple[str, str], dict] = {}
        for row in daily:
            if not isinstance(row, (list, tuple)) or len(row) < 4:
                continue
            host, day = net.norm_host(row[0]), str(row[1])[:10]
            if host not in hosts or len(day) != 10:
                continue
            t = totals.setdefault((host, day), {"views": 0, "visitors": 0})
            t["views"] += _n(row[2])
            t["visitors"] += _n(row[3])          # www and bare host are added together, as pulse.py does

        top = common.get_setting(conn, "posthog_top", {}) or {}
        if not isinstance(top, dict):
            top = {}
        failed = []
        for host in sorted({h for h, _ in totals}):
            where = f"event = '$pageview' and timestamp >= {since} and properties.$host in ({_in([host])})"
            try:
                pages = q.run(f"select properties.$pathname as path, count() as views from events where {where} "
                              f"group by path order by views desc limit {TOP}")
                refs = q.run("select properties.$referring_domain as referrer, uniq(distinct_id) as visitors from events "
                             f"where {where} and properties.$referring_domain != '$direct' "
                             f"group by referrer order by visitors desc limit {TOP}")
            except common.CollectorError as e:
                failed.append(f"{host}: {e}")
                continue
            top[host] = {
                "pages": [{"path": common.clip(r[0], 300), "views": _n(r[1])}
                          for r in pages[:TOP] if isinstance(r, (list, tuple)) and len(r) >= 2 and r[0]],
                "referrers": [{"referrer": common.clip(r[0], 200), "visitors": _n(r[1])}
                              for r in refs[:TOP] if isinstance(r, (list, tuple)) and len(r) >= 2 and r[0]],
                "days": DAYS, "updated_at": db.now(),
            }

    for (host, day), t in totals.items():
        db.put_host_metric(conn, host, day, "views", t["views"], "posthog")
        db.put_host_metric(conn, host, day, "visitors", t["visitors"], "posthog")
    common.set_setting(conn, "posthog_top", {h: v for h, v in top.items() if h in hosts})
    conn.commit()

    seen = len({h for h, _ in totals})
    summary = f"{seen} of {len(hosts)} hosts have page views in the last {DAYS} days ({len(totals)} host-days, {q.calls} queries)"
    return summary + (f"; top lists failed for {len(failed)}: {common.clip('; '.join(failed), 200)}" if failed else "")
