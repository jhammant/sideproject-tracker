"""The background scheduler: one daemon thread that runs each collector when it is due.

"Due" is worked out from collector_runs (the last time the collector started, by this thread or from the
API's "run now"), so a restart does not re-run everything, and nothing is kept in memory that matters.
On startup the first runs are spaced out so the app does not open with every collector at once.
"""
import calendar
import logging
import threading
import time

from .. import db
from . import runner

log = logging.getLogger("sideprojects.collectors")

MINUTE, HOUR = 60, 3600
INTERVALS = {            # seconds between runs
    "probe": 5 * MINUTE,
    "pulse": 30 * MINUTE,
    "loom": 30 * MINUTE,
    "github": 6 * HOUR,
    "posthog": 6 * HOUR,
    "audit": 24 * HOUR,
}
RETRY_AFTER = 10 * MINUTE     # a failed run is tried again this soon (or at its interval, if shorter)
FIRST_DELAY = 10.0            # seconds after startup before anything runs
STAGGER = 20.0                # seconds between the first runs of different collectors
TICK = 15.0                   # seconds between looks at what is due


def _epoch(stamp: str | None) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return None


class Scheduler:
    def __init__(self, intervals: dict | None = None, run=None, clock=time.time,
                 first_delay: float = FIRST_DELAY, stagger: float = STAGGER):
        self.intervals = dict(INTERVALS if intervals is None else intervals)
        self.run = run or runner.run_collector
        self.clock = clock
        started = clock()
        self.not_before = {name: started + first_delay + i * stagger for i, name in enumerate(self.intervals)}

    def last_run(self, conn, name: str) -> tuple[float | None, int | None]:
        r = conn.execute("SELECT started_at, ok FROM collector_runs WHERE collector = ? "
                         "ORDER BY started_at DESC, id DESC LIMIT 1", (name,)).fetchone()
        return (_epoch(r["started_at"]), r["ok"]) if r else (None, None)

    def next_due(self, conn, name: str) -> float:
        """Epoch seconds at which `name` should next run."""
        started, ok = self.last_run(conn, name)
        if started is None:
            return self.not_before[name]
        wait = self.intervals[name] if ok != 0 else min(self.intervals[name], RETRY_AFTER)
        return max(started + wait, self.not_before[name])

    def due(self) -> list[str]:
        conn = db.connect()
        try:
            now = self.clock()
            return [name for name in self.intervals
                    if name in runner.COLLECTORS and not runner.is_running(name) and self.next_due(conn, name) <= now]
        finally:
            conn.close()

    def tick(self) -> list[str]:
        """Run what is due, one collector at a time. Returns the names that were run."""
        ran = []
        for name in self.due():
            try:
                self.run(name)
                ran.append(name)
            except Exception:
                log.exception("collector %s raised out of run_collector", name)
        return ran

    def loop(self, stop: threading.Event, tick: float = TICK) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception:            # a locked database, a full disk: log it and carry on
                log.exception("collector scheduler tick failed")
            stop.wait(tick)


_state_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()


def close_interrupted() -> int:
    """Runs left open by a process that died are marked as failed, so they do not look in progress forever."""
    with db.session() as conn:
        open_rows = db.rows(conn, "SELECT id, collector FROM collector_runs WHERE finished_at IS NULL")
        stale = [r["id"] for r in open_rows if not runner.is_running(r["collector"])]
        for run_id in stale:
            conn.execute("UPDATE collector_runs SET finished_at = ?, ok = 0, error = ? WHERE id = ?",
                         (db.now(), "interrupted (the app restarted)", run_id))
        return len(stale)


def start_scheduler() -> None:
    """Start the background thread (once). Safe to call again; it never raises."""
    global _thread, _stop
    with _state_lock:
        if _thread is not None and _thread.is_alive():
            return
        try:
            close_interrupted()
        except Exception:
            log.exception("could not tidy unfinished collector runs")
        _stop = threading.Event()
        scheduler = Scheduler()
        _thread = threading.Thread(target=scheduler.loop, args=(_stop,), name="sideprojects-collectors", daemon=True)
        _thread.start()
        log.info("collector scheduler started: %s", ", ".join(scheduler.intervals))


def stop_scheduler(timeout: float = 5.0) -> None:
    """Ask the thread to stop after the collector it is running (tests and clean shutdown)."""
    global _thread
    with _state_lock:
        thread, _thread = _thread, None
        _stop.set()
    if thread is not None:
        thread.join(timeout)
