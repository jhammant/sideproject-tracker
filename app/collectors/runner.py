"""Running one collector and recording it in collector_runs."""
import logging
import threading

from .. import db
from . import audit, common, github, loom, posthog, probe, pulse

log = logging.getLogger("sideprojects.collectors")

COLLECTORS = {
    "pulse": pulse.collect,
    "loom": loom.collect,
    "probe": probe.collect,
    "audit": audit.collect,
    "github": github.collect,
    "posthog": posthog.collect,
}

_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _lock(name: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault(name, threading.Lock())


def is_running(name: str) -> bool:
    return _lock(name).locked()


def _text(value, limit: int = 500) -> str:
    return " ".join(str(value).split())[:limit]


def run_collector(name: str, fn=None) -> dict:
    """Run one collector now and return its collector_runs row as a dict. `fn` runs in its place, recorded under
    its name (the demand radar's "Collect now", which forces a source the scheduler would skip this week).

    Raises KeyError for a name that is not in COLLECTORS (check membership first); apart from that it never
    raises: a collector that fails is a row with ok=0 and the error text. If the same collector is already
    running, nothing is started and the row of the run in progress comes back with "running": True.
    """
    fn = fn or COLLECTORS[name]
    lock = _lock(name)
    if not lock.acquire(blocking=False):
        row = None
        try:
            with db.session() as conn:
                row = db.row(conn, "SELECT * FROM collector_runs WHERE collector = ? AND finished_at IS NULL "
                                   "ORDER BY id DESC LIMIT 1", (name,))
        except Exception:
            pass
        row = row or {"id": None, "collector": name, "started_at": db.now(), "finished_at": None, "ok": None,
                      "summary": "", "error": ""}
        return {**row, "summary": row["summary"] or "already running", "running": True}

    result = {"id": None, "collector": name, "started_at": db.now(), "finished_at": None, "ok": 0,
              "summary": "", "error": ""}
    conn = None
    try:
        conn = db.connect()
        cur = conn.execute("INSERT INTO collector_runs(collector, started_at) VALUES(?, ?)",
                           (name, result["started_at"]))
        conn.commit()
        result["id"] = cur.lastrowid
        try:
            result["summary"] = _text(fn(conn))
            conn.commit()
            result["ok"] = 1
        except Exception as e:
            conn.rollback()
            result["error"] = _text(e if isinstance(e, common.CollectorError) else f"{type(e).__name__}: {e}")
            log.warning("collector %s failed: %s", name, result["error"])
        result["finished_at"] = db.now()
        conn.execute("UPDATE collector_runs SET finished_at = ?, ok = ?, summary = ?, error = ? WHERE id = ?",
                     (result["finished_at"], result["ok"], result["summary"], result["error"], result["id"]))
        conn.commit()
    except Exception as e:   # the database itself failed: still an answer, not an exception
        result["ok"] = 0
        result["error"] = result["error"] or _text(f"{type(e).__name__}: {e}")
        result["finished_at"] = result["finished_at"] or db.now()
        log.exception("collector %s could not be recorded", name)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        lock.release()
    return result
