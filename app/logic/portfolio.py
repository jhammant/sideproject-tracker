"""Everything known about every project, read in a handful of queries (never one query per project).

The overview, growth page, weekly review and agent brief are all views of `load()`.

Traffic windows end on `as_of`: the last complete day that has numbers (yesterday, or up to three days back when
the daily pulse has not landed yet), so a half-finished day never reads as a drop. Revenue windows end on
yesterday: revenue only ever arrives for complete days.

Two weeks are only compared when they can be (`compare_weeks`): both fully reported, counted the same way, by a
project that was already measured when the earlier week began. Anything else gives no change figure at all,
rather than a surge or a crash that is really a gap in the data.
"""
import json
import math
import re
import sqlite3

from .. import db
from . import attention, catalogue, health
from .util import (MEASUREMENT_RANGE_SQL, PROJECT_RANGE_SQL, days_between, get_setting, pct_change,
                   repo_key, shift, span, sum_numbers, tidy, valid_number)

HOST_SUMMED = ("visitors", "views", "errors", "callers", "calls")
HOST_AVERAGED = ("uptime_pct", "response_ms")
HOST_METRICS = HOST_SUMMED + HOST_AVERAGED
STATUSES = ("idea", "building", "live", "paused", "retired")
SERIES_DAYS = 30
STALE_AFTER_DAYS = 3
MAC_SYNC_STALE_DAYS = 2                  # after this, a last commit the Mac reported says nothing about today
REVENUE_SOURCES = ("adsense", "stripe")  # names the traffic update lists under "missing" that carry money

# Names a goal or north star can use for a number that is worked out rather than stored.
METRIC_ALIASES = {
    "visitors_7d": "visitors_7d", "weekly_visitors": "visitors_7d",
    "visitors_30d": "visitors_30d", "monthly_visitors": "visitors_30d", "visitors": "visitors_30d",
    "views_7d": "views_7d", "weekly_views": "views_7d",
    "views_30d": "views_30d", "monthly_views": "views_30d", "views": "views_30d",
    "revenue_30d": "revenue_30d", "revenue_gbp_30d": "revenue_30d", "monthly_revenue": "revenue_30d",
    "revenue": "revenue_30d", "uptime": "uptime_7d", "uptime_7d": "uptime_7d",
}


def project_out(found: dict) -> dict:
    """A projects row as the API returns it: tags as a list."""
    out = dict(found)
    try:
        tags = json.loads(out.get("tags") or "[]")
    except ValueError:
        tags = []
    out["tags"] = tags if isinstance(tags, list) else []
    return out


def project_with_hosts(conn: sqlite3.Connection, found: dict) -> dict:
    """A projects row as the API returns it after a write: tags as a list, plus its host names."""
    hosts = hosts_by_project(conn, found["id"]).get(found["id"], [])
    return {**project_out(found), "hosts": [h["host"] for h in hosts],
            "primary_host": next((h["host"] for h in hosts if h["is_primary"]), None)}


def monthly_gbp(cost: dict) -> float:
    amount = cost.get("amount_gbp") or 0
    return round({"month": amount, "year": amount / 12}.get(cost.get("period"), 0), 2)


def as_of_day(conn: sqlite3.Connection, today: str) -> str:
    latest = conn.execute(
        "SELECT MAX(day) AS day FROM host_metrics WHERE metric IN ('visitors', 'views') AND day <= ?", (today,)
    ).fetchone()["day"]
    yesterday = shift(today, -1)
    if not latest:
        return yesterday
    return min(yesterday, max(latest, shift(today, -STALE_AFTER_DAYS)))


# ---- loaders: each returns a lookup keyed by project id ----

def hosts_by_project(conn: sqlite3.Connection, project_id: int | None = None) -> dict:
    found = db.rows(conn, """
        SELECT ph.id, ph.project_id, ph.host, ph.is_primary, ph.probe,
               hs.host AS seen, hs.checked_at, hs.ok, hs.status_code, hs.ms, hs.error, hs.cert_days, hs.down_since
        FROM project_hosts ph
        LEFT JOIN host_status hs ON hs.host = ph.host
        WHERE (:project IS NULL OR ph.project_id = :project)
        ORDER BY ph.is_primary DESC, ph.host""", {"project": project_id})
    out: dict = {}
    for r in found:
        status = None
        if r["seen"]:
            status = {"checked_at": r["checked_at"], "ok": bool(r["ok"]), "status_code": r["status_code"],
                      "ms": r["ms"], "error": r["error"], "cert_days": r["cert_days"], "down_since": r["down_since"]}
        out.setdefault(r["project_id"], []).append({"id": r["id"], "host": r["host"], "is_primary": bool(r["is_primary"]),
                                                    "probe": bool(r["probe"]), "status": status})
    return out


# One source per host: once PostHog starts counting a host, a day it has no PostHog row is a day with no page
# views, and the edge log's (differently counted) number for that day is not read. `:recent` keeps a host whose
# PostHog rows stopped long ago from being read as empty for ever.
ONE_SOURCE_SQL = """
    LEFT JOIN (SELECT host, metric, MIN(day) AS first FROM host_metrics
               WHERE source = 'posthog' AND metric IN ('visitors', 'views')
               GROUP BY host, metric HAVING MAX(day) >= :recent) switched
           ON switched.host = hm.host AND switched.metric = hm.metric"""
ONE_SOURCE_WHERE = "(switched.first IS NULL OR hm.day < switched.first OR hm.source = 'posthog')"


def traffic_by_project(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """project id -> metric -> day -> the sum over the project's hosts."""
    found = db.rows(conn, f"""
        SELECT ph.project_id, hm.metric, hm.day, SUM(hm.value) AS value
        FROM host_metrics hm
        JOIN project_hosts ph ON ph.host = hm.host {ONE_SOURCE_SQL}
        WHERE hm.metric IN ('visitors', 'views') AND hm.day BETWEEN :start AND :end AND {ONE_SOURCE_WHERE}
          AND hm.value {MEASUREMENT_RANGE_SQL}
        GROUP BY ph.project_id, hm.metric, hm.day""", {"start": start, "end": end, "recent": start})
    out: dict = {}
    for r in found:
        if math.isfinite(r["value"]):
            out.setdefault(r["project_id"], {}).setdefault(r["metric"], {})[r["day"]] = r["value"]
    return out


def traffic_sources(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """What is known about where the visitor numbers come from, for `compare_weeks`:
    {"feed_days": source -> the days it reported anything at all, "by_project": project id -> its sources,
     "first_day": project id -> the first day it ever had a number, "switched": project id -> the latest day one
     of its hosts moved to PostHog}."""
    params = {"start": start, "end": end, "recent": start}
    feed_days: dict = {}
    for r in db.rows(conn, """
            SELECT DISTINCT source, day FROM host_metrics
            WHERE metric = 'visitors' AND day BETWEEN :start AND :end""", params):
        feed_days.setdefault(r["source"], set()).add(r["day"])
    by_project: dict = {}
    for r in db.rows(conn, f"""
            SELECT DISTINCT ph.project_id, hm.source
            FROM host_metrics hm JOIN project_hosts ph ON ph.host = hm.host {ONE_SOURCE_SQL}
            WHERE hm.metric = 'visitors' AND hm.day BETWEEN :start AND :end AND {ONE_SOURCE_WHERE}""", params):
        by_project.setdefault(r["project_id"], set()).add(r["source"])
    first_day = {r["project_id"]: r["day"] for r in db.rows(conn, """
        SELECT ph.project_id, MIN(hm.day) AS day FROM host_metrics hm JOIN project_hosts ph ON ph.host = hm.host
        WHERE hm.metric = 'visitors' GROUP BY ph.project_id""")}
    switched = {r["project_id"]: r["day"] for r in db.rows(conn, """
        SELECT ph.project_id, MAX(first.day) AS day
        FROM (SELECT host, MIN(day) AS day FROM host_metrics
              WHERE source = 'posthog' AND metric = 'visitors' GROUP BY host) first
        JOIN project_hosts ph ON ph.host = first.host
        WHERE EXISTS (SELECT 1 FROM host_metrics older WHERE older.host = first.host AND older.metric = 'visitors'
                      AND older.day < first.day)
        GROUP BY ph.project_id""")}
    return {"feed_days": feed_days, "by_project": by_project, "first_day": first_day, "switched": switched}


def compare_weeks(visitors: dict, week: list[str], previous_week: list[str], sources: set, feed_days: dict,
                  first_day: str | None, switched: str | None) -> dict | None:
    """Can this week be set against the one before? {"week": days reported, "previous_week": ..., "comparable"}.

    A day counts as reported when the project has a number for it, or when one of the sources that count this
    project reported other sites that day (so the project really had no visitors). The weeks are comparable when
    all 14 days are reported, the project was already measured when the earlier week began, and none of its hosts
    changed from the edge log to PostHog in between. None when the project has no visitor numbers at all.
    """
    if first_day is None:
        return None
    alive = set().union(*(feed_days.get(source, set()) for source in sources)) if sources else set()

    def reported(days: list[str]) -> int:
        return sum(1 for day in days if day in visitors or day in alive)

    counts = {"week": reported(week), "previous_week": reported(previous_week)}
    whole = counts["week"] == len(week) and counts["previous_week"] == len(previous_week)
    same_method = switched is None or switched <= previous_week[0]
    return {**counts, "comparable": whole and same_method and first_day <= previous_week[0]}


def project_metric_sums(conn: sqlite3.Connection, metric: str, start: str, end: str) -> dict:
    found = db.rows(conn, f"""
        SELECT project_id, SUM(value) AS value FROM project_metrics
        WHERE metric = ? AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL}
        GROUP BY project_id""", (metric, start, end))
    return {r["project_id"]: r["value"] for r in found if math.isfinite(r["value"])}


def latest_project_metrics(conn: sqlite3.Connection, on_or_before: str = "9999-12-31") -> dict:
    """project id -> metric -> {"value", "day"} for the newest point of each metric."""
    found = db.rows(conn, f"""
        SELECT pm.project_id, pm.metric, pm.value, pm.day
        FROM project_metrics pm
        JOIN (SELECT project_id, metric, MAX(day) AS day FROM project_metrics WHERE day <= ? AND value {PROJECT_RANGE_SQL}
              GROUP BY project_id, metric) newest
          ON newest.project_id = pm.project_id AND newest.metric = pm.metric AND newest.day = pm.day""",
                    (on_or_before,))
    out: dict = {}
    for r in found:
        out.setdefault(r["project_id"], {})[r["metric"]] = {"value": r["value"], "day": r["day"]}
    return out


def uptime_by_project(conn: sqlite3.Connection, today: str) -> dict:
    """Percent of checks that passed in the last 7 days; the daily roll-up when the raw checks are gone."""
    since = shift(today, -6)
    rolled = db.rows(conn, """
        SELECT ph.project_id, AVG(hm.value) AS pct
        FROM host_metrics hm JOIN project_hosts ph ON ph.host = hm.host
        WHERE hm.metric = 'uptime_pct' AND hm.day >= ? GROUP BY ph.project_id""", (since,))
    raw = db.rows(conn, """
        SELECT ph.project_id, AVG(p.ok) * 100.0 AS pct
        FROM probes p JOIN project_hosts ph ON ph.host = p.host
        WHERE ph.probe = 1 AND p.checked_at >= ? GROUP BY ph.project_id""", (since,))
    return {r["project_id"]: round(r["pct"], 2) for r in rolled + raw}


def response_by_project(conn: sqlite3.Connection, today: str) -> dict:
    """Mean response time of the passing checks since yesterday; the latest check when there are none."""
    latest = db.rows(conn, """
        SELECT ph.project_id, AVG(hs.ms) AS ms
        FROM host_status hs JOIN project_hosts ph ON ph.host = hs.host
        WHERE ph.probe = 1 AND hs.ok = 1 AND hs.ms IS NOT NULL GROUP BY ph.project_id""")
    recent = db.rows(conn, """
        SELECT ph.project_id, AVG(p.ms) AS ms
        FROM probes p JOIN project_hosts ph ON ph.host = p.host
        WHERE ph.probe = 1 AND p.ok = 1 AND p.ms IS NOT NULL AND p.checked_at >= ? GROUP BY ph.project_id""",
                     (shift(today, -1),))
    return {r["project_id"]: round(r["ms"]) for r in latest + recent}


def open_tasks(conn: sqlite3.Connection) -> list[dict]:
    """Every task that is not done, in the order they should be picked up."""
    return db.rows(conn, """
        SELECT t.*, p.slug AS project, p.name AS project_name
        FROM tasks t LEFT JOIN projects p ON p.id = t.project_id
        WHERE t.lane != 'done'
        ORDER BY CASE t.lane WHEN 'now' THEN 0 WHEN 'next' THEN 1 ELSE 2 END, t.priority, t.position, t.id""")


def all_costs(conn: sqlite3.Connection) -> list[dict]:
    found = db.rows(conn, """
        SELECT c.*, p.slug AS project, p.name AS project_name
        FROM costs c LEFT JOIN projects p ON p.id = c.project_id ORDER BY c.item COLLATE NOCASE, c.id""")
    for cost in found:
        if not valid_number(cost["amount_gbp"]) or cost["amount_gbp"] < 0:
            cost["amount_gbp"] = None
        cost["monthly_gbp"] = monthly_gbp(cost)
    return found


# The risk the server enforces, not just the one stored: an agent action in a 'propose' project needs approval
# whatever risk it was logged with (see agent.effective_risk).
NEEDS_APPROVAL_SQL = "(a.risk = 'approval' OR (a.author = 'agent' AND p.agent_mode = 'propose'))"


def waiting_actions(conn: sqlite3.Connection) -> list[dict]:
    """The approval queue, oldest first: every proposed action that cannot run until the owner approves it."""
    found = db.rows(conn, f"""
        SELECT a.*, p.slug AS project, p.name AS project_name
        FROM actions a LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.status = 'proposed' AND {NEEDS_APPROVAL_SQL} ORDER BY a.created_at, a.id""")
    for action in found:
        action["risk"] = "approval"
    return found


def pattern_rows(conn: sqlite3.Connection, project_id: int | None = None) -> dict:
    found = db.rows(conn, "SELECT * FROM patterns WHERE (:project IS NULL OR project_id = :project)",
                    {"project": project_id})
    out: dict = {}
    for r in found:
        out.setdefault(r["project_id"], {})[r["key"]] = r
    return out


def push_lookup(conn: sqlite3.Connection, today: str):
    """A function: project -> (the newest push or local commit time we know of (ISO string) or None, and whether
    that still says anything about today).

    GitHub's push times are refreshed every few hours. A commit time from the Mac is only as fresh as the last
    sync: when the sync is old (or never ran), a project known only from the Mac keeps its last commit for
    display, but nobody should conclude "no commits for 42 days" from it."""
    pushed = get_setting(conn, "repo_pushed", {}) or {}
    local = get_setting(conn, "mac_last_commit", {}) or {}
    synced = days_between(get_setting(conn, "mac_last_sync", None) or "", today)
    mac_is_fresh = synced is not None and synced <= MAC_SYNC_STALE_DAYS
    by_key, by_name = {}, {}
    for name, when in pushed.items() if isinstance(pushed, dict) else []:
        key = repo_key(name)
        if key and isinstance(when, str):
            by_key[key] = when
            by_name[key.rsplit("/", 1)[-1]] = when

    def last_push(project: dict) -> tuple[str | None, bool]:
        key = repo_key(project.get("repo") or "")
        github = by_key.get(key) or by_name.get(key.rsplit("/", 1)[-1]) if key else None
        mac = local.get(project["slug"]) if isinstance(local, dict) else None
        candidates = [c for c in (github, mac) if isinstance(c, str) and c]
        if not candidates:
            return None, False
        return max(candidates), mac_is_fresh or isinstance(github, str)

    return last_push


# ---- one project's facts ----

def window_sum(days_to_value: dict, days: list[str]) -> float | None:
    """The sum over the days that have a number; None when none of them has."""
    values = [days_to_value[d] for d in days if d in days_to_value]
    total = sum_numbers(values)
    return tidy(total) if total is not None else None


def metric_key(name: str) -> str:
    """'Paying customers' -> 'paying_customers': the name a goal's or a north star's number is stored under."""
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")


def resolve_metric(name: str, facts: dict, latest: dict) -> float | None:
    """The current value of a metric named in a goal or north star, when it is one we hold. Else None."""
    key = metric_key(name)
    if not key:
        return None
    if key in METRIC_ALIASES:
        return facts.get(METRIC_ALIASES[key])
    return tidy(latest[key]["value"]) if key in latest else None


def progress(current, baseline, target) -> float | None:
    """How far from baseline to target, 0..1. None when it cannot be worked out."""
    if current is None or target is None:
        return None
    start = baseline or 0
    if target == start:
        return 1.0 if current >= target else 0.0
    return round(max(0.0, min(1.0, (current - start) / (target - start))), 3)


def build_facts(project: dict, ctx: dict) -> dict:
    pid, today = project["id"], ctx["today"]
    hosts = ctx["hosts"].get(pid, [])
    traffic = ctx["traffic"].get(pid, {})
    visitors, views = traffic.get("visitors", {}), traffic.get("views", {})
    latest = ctx["latest"].get(pid, {})
    tasks = [t for t in ctx["open_tasks"] if t["project_id"] == pid]
    costs = [c for c in ctx["costs"] if c["project_id"] == pid]
    rows = ctx["patterns"].get(pid, {})
    patterns = catalogue.summarise(ctx["catalogue"], project["kind"], rows, project["revenue_model"])
    probed = [h for h in hosts if h["probe"] and h["status"]]
    down = [h["host"] for h in probed if not h["status"]["ok"]]
    cert_days = [h["status"]["cert_days"] for h in probed if h["status"]["cert_days"] is not None]
    last_push, push_is_current = ctx["last_push"](project)
    since_push = days_between(last_push, today) if last_push and push_is_current else None
    stars = latest.get("stars", {}).get("value")
    sources = ctx["sources"]["by_project"].get(pid, set())
    weeks = compare_weeks(visitors, ctx["week"], ctx["previous_week"], sources, ctx["sources"]["feed_days"],
                          ctx["sources"]["first_day"].get(pid), ctx["sources"]["switched"].get(pid))
    comparable = bool(weeks and weeks["comparable"])
    measured = any(day in visitors or day in views for day in ctx["month"]) if hosts else None
    if measured is False and patterns["states"].get("analytics") == "na":
        measured = None                 # marked as not to be measured (a gated tool), or analytics does not apply
    has_revenue = "revenue_gbp" in latest          # None, not 0, until a first revenue figure has ever arrived
    priced = [c for c in costs if c["amount_gbp"]]

    facts = {
        **project,
        "hosts": hosts,
        "primary_host": next((h["host"] for h in hosts if h["is_primary"]), hosts[0]["host"] if hosts else None),
        "hosts_down": down,
        "cert_days": min(cert_days) if cert_days else None,
        "visitors_7d": window_sum(visitors, ctx["week"]),
        "visitors_prev_7d": window_sum(visitors, ctx["previous_week"]),
        "visitors_30d": window_sum(visitors, ctx["month"]),
        "views_7d": window_sum(views, ctx["week"]),
        "views_30d": window_sum(views, ctx["month"]),
        "visitors_series": [tidy(visitors.get(day)) for day in ctx["month"]],
        "visitors_source": (None if not sources else next(iter(sources)) if len(sources) == 1 else "mixed"),
        "traffic_days": weeks,
        "measured": measured,
        "analytics_installed": patterns["states"].get("analytics") == "yes",
        "analytics_evidence": (rows.get("analytics") or {}).get("evidence") or "",
        "revenue_30d": round(ctx["revenue_30d"].get(pid) or 0, 2) if has_revenue else None,
        "revenue_7d": round(ctx["revenue_7d"].get(pid) or 0, 2) if has_revenue else None,
        "stars": int(stars) if stars is not None else None,
        "uptime_7d": ctx["uptime"].get(pid),
        "response_ms": ctx["response"].get(pid),
        "last_push": last_push,
        "days_since_push": max(0, since_push) if since_push is not None else None,
        "open_tasks": len(tasks),
        "overdue_tasks": sum(1 for t in tasks if t["due"] and t["due"] < today),
        "next_task": ({k: tasks[0][k] for k in ("id", "title", "lane", "due", "owner", "priority")} if tasks else None),
        "open_goals": ctx["open_goals"].get(pid, 0),
        "monthly_cost": round(sum(c["monthly_gbp"] for c in priced), 2) if priced else None,
        "patterns": patterns,
    }
    facts["visitors_change_pct"] = (pct_change(facts["visitors_7d"] or 0, facts["visitors_prev_7d"])
                                    if comparable else None)
    facts["north_star_current"] = resolve_metric(project["north_star"], facts, latest)
    facts["north_star_progress"] = progress(facts["north_star_current"], 0, project["north_star_target"])
    facts["health"] = health.score_health(health.HealthInputs(
        status=project["status"], hosts=len(probed), hosts_down=tuple(down), uptime_7d=facts["uptime_7d"],
        response_ms=facts["response_ms"], cert_days=facts["cert_days"],
        visitors_7d=(facts["visitors_7d"] or 0) if comparable else None,
        visitors_prev_7d=facts["visitors_prev_7d"] if comparable else None, measured=facts["measured"],
        analytics_installed=facts["analytics_installed"], days_since_commit=facts["days_since_push"],
        overdue_tasks=facts["overdue_tasks"], has_goal=facts["open_goals"] > 0,
        patterns_yes=patterns["yes"], patterns_applicable=patterns["applicable"],
        patterns_known=patterns["known"], patterns_no=patterns["no"]))
    return facts


def load(conn: sqlite3.Connection, today: str | None = None) -> dict:
    today = today or db.today()
    as_of = as_of_day(conn, today)
    month = span(as_of, SERIES_DAYS)
    yesterday = shift(today, -1)
    ctx = {
        "today": today, "as_of": as_of,
        "week": span(as_of, 7), "previous_week": span(shift(as_of, -7), 7), "month": month,
        "catalogue": catalogue.load(conn),
        "hosts": hosts_by_project(conn),
        "traffic": traffic_by_project(conn, month[0], as_of),
        "sources": traffic_sources(conn, month[0], as_of),
        "revenue_30d": project_metric_sums(conn, "revenue_gbp", shift(today, -30), yesterday),
        "revenue_7d": project_metric_sums(conn, "revenue_gbp", shift(today, -7), yesterday),
        "latest": latest_project_metrics(conn),
        "uptime": uptime_by_project(conn, today),
        "response": response_by_project(conn, today),
        "open_tasks": open_tasks(conn),
        "open_goals": {r["project_id"]: r["n"] for r in db.rows(
            conn, "SELECT project_id, COUNT(*) AS n FROM goals WHERE status = 'open' GROUP BY project_id")},
        "costs": all_costs(conn),
        "patterns": pattern_rows(conn),
        "last_push": push_lookup(conn, today),
        "waiting_actions": waiting_actions(conn),
    }
    found = db.rows(conn, "SELECT * FROM projects ORDER BY priority, name COLLATE NOCASE")
    ctx["projects"] = [build_facts(project_out(p), ctx) for p in found]
    return ctx


# ---- views ----

def attention_list(portfolio: dict) -> list[dict]:
    return attention.build_attention(portfolio["projects"], portfolio["costs"], portfolio["open_tasks"],
                                     portfolio["waiting_actions"], portfolio["today"])


def sum_known(values) -> float | None:
    """The sum of the values that are known, to the penny; None when none of them is."""
    total = sum_numbers(v for v in values if v is not None)
    return round(total, 2) if total is not None else None


def revenue_sum(portfolio: dict, projects: list[dict], window: str) -> float | None:
    """What these projects took in `window` ("revenue_7d" or "revenue_30d"), from the unrounded amounts, so that
    fractions of a penny are neither lost nor inflated. None when none of them has ever had a figure."""
    return sum_known(portfolio[window].get(p["id"]) or 0.0 for p in projects if p[window] is not None)


def compared(projects: list[dict]) -> dict:
    """Week on week across the projects whose two weeks can be compared (see `compare_weeks`)."""
    able = [p for p in projects if p["traffic_days"] and p["traffic_days"]["comparable"]]
    return {"projects": len(able), "week": sum(p["visitors_7d"] or 0 for p in able),
            "previous_week": sum(p["visitors_prev_7d"] or 0 for p in able)}


def revenue_not_connected(conn: sqlite3.Connection) -> list[str]:
    """The money sources the traffic update says it has no key for (AdSense, Stripe)."""
    missing = get_setting(conn, "pulse_missing", []) or []
    return [str(name) for name in (missing if isinstance(missing, list) else [])
            if str(name).strip().lower() in REVENUE_SOURCES]


def totals(conn: sqlite3.Connection, portfolio: dict) -> dict:
    everything = portfolio["projects"]
    active = [p for p in everything if p["status"] != "retired"]
    probed = [h for p in active for h in p["hosts"] if h["probe"] and h["status"]]
    down = sorted(h["host"] for h in probed if not h["status"]["ok"])
    like_for_like = compared(active)
    priced = [c for c in portfolio["costs"] if c["amount_gbp"]]
    return {
        "projects": len(everything),
        "by_status": {s: sum(1 for p in everything if p["status"] == s) for s in STATUSES},
        "visitors_7d": sum(p["visitors_7d"] or 0 for p in active),
        "visitors_prev_7d": sum(p["visitors_prev_7d"] or 0 for p in active),
        # the change is worked out only over the projects that can be compared: `visitors_compared`
        "visitors_change_pct": pct_change(like_for_like["week"], like_for_like["previous_week"]),
        "visitors_compared": like_for_like,
        "views_7d": sum(p["views_7d"] or 0 for p in active),
        "revenue_30d": revenue_sum(portfolio, everything, "revenue_30d"),
        "revenue_not_connected": revenue_not_connected(conn),
        "monthly_cost": round(sum(c["monthly_gbp"] for c in priced), 2) if priced else None,
        "costs_without_amount": len(portfolio["costs"]) - len(priced),
        "stars": sum(p["stars"] or 0 for p in everything),
        "hosts": len(probed),
        "hosts_down": len(down),
        "hosts_down_list": down,
        "open_tasks": len(portfolio["open_tasks"]),
        "overdue_tasks": sum(1 for t in portfolio["open_tasks"] if t["due"] and t["due"] < portfolio["today"]),
        "awaiting_approval": len(portfolio["waiting_actions"]),
        "inbox_new": conn.execute("SELECT COUNT(*) AS n FROM discovered WHERE state = 'new'").fetchone()["n"],
    }


OVERVIEW_FIELDS = (
    "slug", "name", "kind", "category", "status", "priority", "tagline", "url", "repo", "hosting", "revenue_model",
    "agent_mode", "tags", "primary_host", "hosts_down", "visitors_7d", "visitors_prev_7d", "visitors_change_pct", "visitors_30d",
    "views_7d", "visitors_series", "visitors_source", "traffic_days", "measured", "revenue_30d", "stars", "uptime_7d", "response_ms", "cert_days",
    "last_push", "days_since_push", "open_tasks", "overdue_tasks", "next_task", "open_goals", "monthly_cost",
    "north_star", "north_star_target", "north_star_current", "north_star_progress",
)


def overview_row(facts: dict) -> dict:
    out = {key: facts[key] for key in OVERVIEW_FIELDS}
    out["hosts"] = [h["host"] for h in facts["hosts"]]
    out["health"] = {key: facts["health"][key] for key in ("score", "grade", "reasons")}
    out["patterns"] = {key: facts["patterns"][key] for key in ("yes", "applicable", "known")}
    return out


def revenue_logic():
    from . import revenue                 # revenue reads the portfolio, so it is imported when first needed
    return revenue


def categories(projects: list[dict]) -> list[str]:
    """Every family in use, then the suggested ones nobody uses yet: what the forms and filters offer."""
    from .projects import DEFAULT_CATEGORIES
    used = sorted({p["category"] for p in projects if p.get("category")}, key=str.lower)
    return used + [c for c in DEFAULT_CATEGORIES if c.lower() not in {u.lower() for u in used}]


def overview(conn: sqlite3.Connection, today: str | None = None) -> dict:
    portfolio = load(conn, today)
    return {
        "today": portfolio["today"],
        "as_of": portfolio["as_of"],
        "series_days": portfolio["month"],
        "totals": totals(conn, portfolio),
        "revenue": revenue_logic().headline(conn, portfolio["today"]),
        "categories": categories(portfolio["projects"]),
        "attention": attention_list(portfolio),
        "projects": [overview_row(p) for p in portfolio["projects"]],
    }


def metric_series(conn: sqlite3.Connection, project_id: int, days: int, today: str | None = None) -> dict:
    """Daily series for one project: host metrics summed (or averaged) over its hosts, plus its own metrics.

    Every list lines up with `dates`; a day with no number is None. Counts that build up during a day (visitors,
    views, errors, callers, calls) stop at `as_of`, the last complete day: today's half-finished count would draw
    a dive at the right-hand edge every morning. A host's visitors and views come from one source at a time (see
    ONE_SOURCE_SQL).
    """
    today = today or db.today()
    as_of = as_of_day(conn, today)
    dates = span(today, days)
    index = {day: n for n, day in enumerate(dates)}
    host_rows = db.rows(conn, f"""
        SELECT hm.host, hm.day, hm.metric, hm.value, hm.source
        FROM host_metrics hm JOIN project_hosts ph ON ph.host = hm.host {ONE_SOURCE_SQL}
        WHERE ph.project_id = :project AND hm.day BETWEEN :start AND :end AND {ONE_SOURCE_WHERE}
          AND (hm.metric NOT IN ('visitors', 'views', 'errors', 'callers', 'calls') OR hm.day <= :as_of)
        ORDER BY hm.day""", {"project": project_id, "start": dates[0], "end": dates[-1], "as_of": as_of,
                             "recent": shift(as_of, -(SERIES_DAYS - 1))})
    own_rows = db.rows(conn, f"""
        SELECT day, metric, value, source FROM project_metrics
        WHERE project_id = ? AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL} ORDER BY day""",
                       (project_id, dates[0], dates[-1]))

    def blank() -> list:
        return [None] * len(dates)

    series = {"visitors": blank(), "views": blank()}
    counts: dict = {}
    by_host: dict = {}
    sources: dict = {}
    for r in host_rows:
        if not valid_number(r["value"]):
            continue
        at = index[r["day"]]
        by_host.setdefault(r["host"], {}).setdefault(r["metric"], blank())[at] = r["value"]
        total = series.setdefault(r["metric"], blank())
        total[at] = (total[at] or 0) + r["value"]
        counts.setdefault(r["metric"], blank())
        counts[r["metric"]][at] = (counts[r["metric"]][at] or 0) + 1
        sources[r["metric"]] = r["source"]
    for metric in HOST_AVERAGED:
        if metric in series:
            series[metric] = [None if v is None else round(v / n, 2) for v, n in zip(series[metric], counts[metric])]
    for r in own_rows:
        series.setdefault(r["metric"], blank())[index[r["day"]]] = r["value"]
        sources[r["metric"]] = r["source"]

    def clean(lists: dict) -> dict:
        return {metric: [tidy(v) for v in values] for metric, values in lists.items()}

    return {"days": days, "dates": dates, "as_of": as_of, "series": clean(series), "sources": sources,
            "hosts": {host: clean(lists) for host, lists in by_host.items()}}
