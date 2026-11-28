"""Visits by `utm_campaign`, per site: what the breakdown collector found, merged across a site's hosts.

A paid trial's landing URL carries `utm_campaign=trial-<item id>` (logic/spend_case.py, `tracked_url`), so the
visits a trial bought are the page views that arrived with that tag. The shared loader is cookieless and has no
sessions, and PostHog reads the tag from each page's own address: a "visit" here is a page view that carried the
tag (the arrival), not the pages viewed after it.

Each host's PostHog document (analytics_hosts, source 'posthog') holds `campaigns`: a list of
{"campaign", "views", "week", "first_day", "last_day", "sources", "mediums", "days"}, or null when that part of the
collector run failed (not measured). A host whose document has no `campaigns` key was collected before campaigns
were broken down: that is not measured either.
"""
import sqlite3

from .. import analytics_store, db


def merge(found: list[tuple[str, dict]]) -> list[dict] | None:
    """One site's campaigns from the documents of its hosts, most visits first; None when none measured them."""
    measured = [doc for _, doc in found if isinstance(doc.get("campaigns"), list)]
    if not measured:
        return None
    out: dict = {}
    for doc in measured:
        for entry in doc["campaigns"]:
            name = entry.get("campaign")
            if not name:
                continue
            into = out.setdefault(name, {"campaign": name, "views": 0, "week": 0, "first_day": None,
                                         "last_day": None, "sources": {}, "mediums": {}, "days": {}})
            into["views"] += entry.get("views") or 0
            into["week"] += entry.get("week") or 0
            for key, pick in (("first_day", min), ("last_day", max)):
                if entry.get(key):
                    into[key] = entry[key] if into[key] is None else pick(into[key], entry[key])
            for key in ("sources", "mediums", "days"):
                for label, views in (entry.get(key) or {}).items():
                    into[key][label] = into[key].get(label, 0) + views
    for entry in out.values():
        entry["days"] = dict(sorted(entry["days"].items()))
    return sorted(out.values(), key=lambda e: (-e["views"], e["campaign"]))


def project_hosts(conn: sqlite3.Connection, project_id: int) -> list[str]:
    return [r["host"] for r in db.rows(conn, "SELECT host FROM project_hosts WHERE project_id = ?", (project_id,))]


def visits(conn: sqlite3.Connection, project_id: int, campaign: str) -> dict:
    """The visits one campaign brought to a project's hosts in the collector's window (the last 30 complete days),
    with the count per day. `measured` is False (and `views` None) when the collector has not broken campaigns
    down for these hosts yet; then `why` says so."""
    hosts = project_hosts(conn, project_id)
    state = analytics_store.state(conn, "posthog") or {}
    window = {"from": state.get("from"), "to": state.get("to"), "updated_at": state.get("updated_at")}
    docs = analytics_store.read(conn, "posthog", hosts) if hosts else {}
    merged = merge(list(docs.items()))
    if merged is None:
        why = ("this project has no host" if not hosts else
               "the breakdown collector has not broken visits down by utm_campaign for its hosts yet")
        return {"campaign": campaign, "measured": False, "views": None, "week": None, "days": {}, **window,
                "why": why}
    entry = next((e for e in merged if e["campaign"] == campaign), None)
    return {"campaign": campaign, "measured": True, "views": entry["views"] if entry else 0,
            "week": entry["week"] if entry else 0, "days": entry["days"] if entry else {},
            "sources": entry["sources"] if entry else {}, **window, "why": ""}
