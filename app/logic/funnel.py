"""One project's funnel: visits, sign-ups, checkouts and payments over the last 7 and 28 complete days.

    visit       the project's visitors, the same daily numbers as `visitors_7d` everywhere else (portfolio.py)
    signup ...  the funnel events its hosts sent through the shared loader (`hl.track`), from the `funnel`
                collector's daily counts in funnel_events

A number that was not measured is None, never 0: visits are None when no day in the window has a visitor
number; an event is None until the first day one of the project's hosts ever sent it (before that the site
simply does not send it, which says nothing about how many people signed up). From that day on, a day with no
events counts as zero.
"""
import sqlite3

from .. import db
from . import portfolio
from .util import shift, span

EVENTS = ("signup", "checkout", "paid", "promo_click", "cta_click")
STEPS = ("visit", "signup", "checkout", "paid")
WINDOWS = {"last_7_days": 7, "last_28_days": 28}


def first_sent(conn: sqlite3.Connection, project_id: int) -> dict:
    """event -> the first day any of the project's hosts sent it (events never sent are left out)."""
    return {r["event"]: r["day"] for r in db.rows(conn, """
        SELECT fe.event, MIN(fe.day) AS day FROM funnel_events fe JOIN project_hosts ph ON ph.host = fe.host
        WHERE ph.project_id = ? GROUP BY fe.event""", (project_id,))}


def collected_at(conn: sqlite3.Connection) -> str | None:
    """When the funnel collector last finished a run that read PostHog; None when it never has."""
    found = db.row(conn, """
        SELECT finished_at FROM collector_runs WHERE collector = 'funnel' AND ok = 1 AND summary != 'not connected'
        ORDER BY id DESC LIMIT 1""")
    return found["finished_at"] if found else None


def visitors_by_day(conn: sqlite3.Connection, as_of: str) -> dict:
    """project id -> day -> visitors over the 30 days to `as_of`, read exactly as portfolio.load reads them (one
    source per host), so a week summed from it is the project's `visitors_7d`."""
    month = span(as_of, portfolio.SERIES_DAYS)
    return {pid: traffic.get("visitors", {}) for pid, traffic in portfolio.traffic_by_project(conn, month[0], as_of).items()}


def project_funnel(conn: sqlite3.Connection, project_id: int, today: str | None = None) -> dict:
    """{"as_of", "windows": {name: {"from", "to"}}, "last_7_days": {step: n|None}, "last_28_days": {...},
    "measured_since": {event: day|None}, "collected_at"}. Both windows end on the last complete day of traffic
    (portfolio.as_of_day), so the visits match the project's other numbers."""
    as_of = portfolio.as_of_day(conn, today or db.today())
    spans = {name: span(as_of, days) for name, days in WINDOWS.items()}
    start = shift(as_of, -(max(WINDOWS.values()) - 1))
    visitors = visitors_by_day(conn, as_of).get(project_id, {})
    daily: dict = {}
    for r in db.rows(conn, """
            SELECT fe.event, fe.day, SUM(fe.count) AS n FROM funnel_events fe JOIN project_hosts ph ON ph.host = fe.host
            WHERE ph.project_id = ? AND fe.day BETWEEN ? AND ? GROUP BY fe.event, fe.day""", (project_id, start, as_of)):
        daily.setdefault(r["event"], {})[r["day"]] = r["n"]
    since = first_sent(conn, project_id)

    def counts(days: list[str]) -> dict:
        out = {"visit": portfolio.window_sum(visitors, days)}
        for event in EVENTS:
            first = since.get(event)
            measured = first is not None and first <= days[-1]
            out[event] = sum(n for day, n in daily.get(event, {}).items() if day in days) if measured else None
        return out

    return {"as_of": as_of, "windows": {name: {"from": days[0], "to": days[-1]} for name, days in spans.items()},
            **{name: counts(days) for name, days in spans.items()},
            "measured_since": {event: since.get(event) for event in EVENTS},
            "collected_at": collected_at(conn)}
