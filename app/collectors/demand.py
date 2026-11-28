"""demand: once a week, Hacker News threads asking for what a focus product sells (app/logic/demand.py).

The scheduler looks every few hours; the search itself runs once per week (the first look on or after Monday 00:00
UTC), so the Monday summary at 08:00 UTC carries the new list. Nothing is posted anywhere.
"""
from ..logic import demand
from . import common, net


def fetcher(http):
    def fetch(url: str) -> tuple[int | None, bytes]:
        r = net.fetch(http, url, headers={"Accept": "application/json"})
        return (None if r.error else r.status), r.body
    return fetch


def make(conn, force: bool = False) -> dict:
    """This week's list, made now if it is missing (or `force`). Raises CollectorError when HN does not answer."""
    try:
        with net.client(timeout=20.0) as http:
            return demand.build(conn, fetcher(http), force=force)
    except RuntimeError as error:
        raise common.CollectorError(str(error)) from None


def collect(conn) -> str:
    made = make(conn)
    items = len(made.get("items") or [])
    if not made.get("made"):
        return f"this week's list is already made ({items} thread{'s' if items != 1 else ''}); next on Monday"
    by = f", drafted by {made['drafted_by']}" if made.get("drafted_by") else ""
    return (f"{items} thread{'s' if items != 1 else ''} kept from {made['candidates']} candidates "
            f"({made['searches']} searches){by}")
