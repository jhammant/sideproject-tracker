"""Where the analytics collectors keep what they found: one bounded JSON document per source per host.

    analytics_hosts(source, host)   source is 'posthog' (the breakdown collector) or 'gsc' (Search Console)

A run replaces every row of its source in one go, so a re-run never doubles anything and a host that has gone
quiet (or was unfiled) drops out. The table is created here on first use rather than in schema.sql, and when a
run last finished is kept beside it in settings (`analytics_<source>`), which also records a source that was
asked and had nothing.
"""
import json
import sqlite3

from . import db

SOURCES = ("posthog", "gsc")

DDL = """
CREATE TABLE IF NOT EXISTS analytics_hosts (
  source TEXT NOT NULL,                 -- posthog | gsc
  host TEXT NOT NULL,                   -- lowercase, no "www.", as in project_hosts
  from_day TEXT NOT NULL,               -- the window the numbers cover, both days included
  to_day TEXT NOT NULL,
  data TEXT NOT NULL,                   -- JSON, bounded by the collector (top lists, never raw rows)
  updated_at TEXT NOT NULL,
  PRIMARY KEY (source, host)
)"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)


def replace(conn: sqlite3.Connection, source: str, from_day: str, to_day: str, hosts: dict, extra: dict | None = None) -> None:
    """Swap everything `source` knows for `hosts` (host -> document). The caller commits."""
    ensure(conn)
    now = db.now()
    conn.execute("DELETE FROM analytics_hosts WHERE source = ?", (source,))
    conn.executemany(
        "INSERT INTO analytics_hosts(source, host, from_day, to_day, data, updated_at) VALUES(?,?,?,?,?,?)",
        [(source, host.lower(), from_day, to_day, json.dumps(doc, sort_keys=True, separators=(",", ":")), now)
         for host, doc in hosts.items()])
    state = {"from": from_day, "to": to_day, "updated_at": now, "hosts": len(hosts), **(extra or {})}
    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (f"analytics_{source}", json.dumps(state, sort_keys=True)))


def state(conn: sqlite3.Connection, source: str) -> dict | None:
    """What the last finished run of `source` covered ({"from", "to", "updated_at", "hosts", ...}); None before any."""
    found = conn.execute("SELECT value FROM settings WHERE key = ?", (f"analytics_{source}",)).fetchone()
    if not found:
        return None
    try:
        value = json.loads(found["value"])
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read(conn: sqlite3.Connection, source: str, hosts=None) -> dict:
    """host -> its document, for every host of `source` (or only the ones named)."""
    ensure(conn)
    wanted = None if hosts is None else {h.lower() for h in hosts}
    out = {}
    for r in conn.execute("SELECT host, data FROM analytics_hosts WHERE source = ? ORDER BY host", (source,)):
        if wanted is not None and r["host"] not in wanted:
            continue
        try:
            doc = json.loads(r["data"])
        except (TypeError, ValueError):
            continue
        if isinstance(doc, dict):
            out[r["host"]] = doc
    return out
