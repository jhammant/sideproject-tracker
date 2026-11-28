"""run_collector and the background scheduler."""
import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import add_project, conn, html, no_network, serve  # noqa: E402,F401

import app.collectors as collectors  # noqa: E402
from app import db  # noqa: E402
from app.collectors import common, runner, scheduler  # noqa: E402


class Clock:
    def __init__(self, at=1_800_000_000.0):
        self.at = at

    def __call__(self):
        return self.at

    def stamp(self, ago=0.0):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.at - ago))


def record(conn, name, started_at, ok=1):
    conn.execute("INSERT INTO collector_runs(collector, started_at, finished_at, ok) VALUES(?,?,?,?)",
                 (name, started_at, started_at, ok))
    conn.commit()


def runs(conn, name=None):
    sql = "SELECT * FROM collector_runs" + (" WHERE collector = ?" if name else "") + " ORDER BY id"
    return db.rows(conn, sql, (name,) if name else ())


# ---------------------------------------------------------------- the public names

RADAR = ("radar_gsc", "radar_hn", "radar_reddit", "radar_govuk", "radar_datagovuk", "radar_appstore", "radar_wikipedia")


def test_the_package_exposes_the_collectors_and_their_intervals():
    assert set(collectors.COLLECTORS) == {"pulse", "loom", "probe", "audit", "github", "posthog", "breakdown", "gsc",
                                          "till", "demand", "funnel", "stage", *RADAR}
    assert all(callable(fn) for fn in collectors.COLLECTORS.values())
    assert collectors.INTERVALS == {"probe": 300, "pulse": 1800, "loom": 1800, "github": 21600, "posthog": 21600,
                                    "audit": 86400, "breakdown": 21600, "gsc": 86400, "till": 86400, "demand": 10800,
                                    "funnel": 21600, "stage": 86400, **{name: 10800 for name in RADAR}}
    assert callable(collectors.run_collector) and callable(collectors.start_scheduler)


# ---------------------------------------------------------------- run_collector

def test_run_collector_records_a_successful_run(conn, monkeypatch):
    monkeypatch.setitem(runner.COLLECTORS, "demo", lambda c: "did 3 things")

    row = collectors.run_collector("demo")

    saved = runs(conn, "demo")
    assert len(saved) == 1
    assert row == saved[0]
    assert (row["ok"], row["summary"], row["error"]) == (1, "did 3 things", "")
    assert row["started_at"] and row["finished_at"]


def test_a_collector_that_raises_is_a_failed_row_not_an_exception(conn, monkeypatch):
    def explode(c):
        c.execute("INSERT INTO settings(key, value) VALUES('half', 'written')")
        raise ValueError("it broke\nbadly")

    monkeypatch.setitem(runner.COLLECTORS, "demo", explode)
    monkeypatch.setitem(runner.COLLECTORS, "polite", lambda c: (_ for _ in ()).throw(common.CollectorError("GitHub: HTTP 500")))

    row = collectors.run_collector("demo")
    polite = collectors.run_collector("polite")

    assert (row["ok"], row["error"], row["summary"]) == (0, "ValueError: it broke badly", "")
    assert polite["error"] == "GitHub: HTTP 500"
    assert runs(conn, "demo")[0]["ok"] == 0 and runs(conn, "demo")[0]["finished_at"]
    assert db.rows(conn, "SELECT * FROM settings WHERE key = 'half'") == []      # its half-done work is rolled back


def test_an_unknown_collector_is_a_key_error(conn):
    with pytest.raises(KeyError):
        collectors.run_collector("nope")

    assert runs(conn) == []


def test_a_collector_already_running_is_not_started_again(conn, monkeypatch):
    started, release, calls = threading.Event(), threading.Event(), []

    def slow(c):
        calls.append(1)
        started.set()
        release.wait(5)
        return "done"

    monkeypatch.setitem(runner.COLLECTORS, "slow", slow)
    first = {}
    worker = threading.Thread(target=lambda: first.update(collectors.run_collector("slow")))
    worker.start()
    started.wait(5)

    second = collectors.run_collector("slow")
    running_meanwhile = collectors.is_running("slow")
    release.set()
    worker.join(5)

    assert second["running"] is True and second["ok"] is None and second["summary"] == "already running"
    assert second["id"] == first["id"]
    assert running_meanwhile is True and collectors.is_running("slow") is False
    assert calls == [1] and len(runs(conn, "slow")) == 1
    assert first["ok"] == 1


def test_run_collector_survives_a_database_it_cannot_open(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "DB_PATH", tmp_path)          # a directory, not a file
    monkeypatch.setitem(runner.COLLECTORS, "demo", lambda c: "ok")

    row = collectors.run_collector("demo")

    assert row["ok"] == 0 and row["error"]
    assert collectors.is_running("demo") is False


def test_the_real_probe_runs_end_to_end_through_run_collector(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})

    row = collectors.run_collector("probe")

    assert (row["ok"], row["summary"]) == (1, "1 hosts: 1 up, 0 down")
    assert db.row(conn, "SELECT ok FROM host_status WHERE host = 'labs.example'")["ok"] == 1


# ---------------------------------------------------------------- the scheduler

def make(conn, clock, **kwargs):
    ran = []
    intervals = kwargs.pop("intervals", {"probe": 300, "pulse": 1800, "audit": 86400})

    def run(name):
        ran.append(name)
        record(conn, name, clock.stamp())
        return {}

    return scheduler.Scheduler(intervals=intervals, run=kwargs.pop("run", run), clock=clock,
                               first_delay=10, stagger=20, **kwargs), ran


def test_nothing_runs_in_the_first_moments_after_startup(conn):
    clock = Clock()
    sched, ran = make(conn, clock)

    clock.at += 5
    sched.tick()

    assert ran == []


def test_first_runs_are_staggered_not_all_at_once(conn):
    clock = Clock()
    sched, ran = make(conn, clock)
    seen = []

    for _ in range(4):                      # startup + 15 s, 30 s, 45 s, 60 s
        clock.at += 15
        sched.tick()
        seen.append(list(ran))

    assert seen == [["probe"], ["probe", "pulse"], ["probe", "pulse"], ["probe", "pulse", "audit"]]


def test_a_collector_runs_again_only_when_its_interval_has_passed(conn):
    clock = Clock()
    sched, ran = make(conn, clock)
    clock.at += 60
    sched.tick()                            # everything has had its first run

    clock.at += 299
    early = sched.tick()
    clock.at += 2
    on_time = sched.tick()
    clock.at += 1800
    later = sched.tick()

    assert early == []
    assert on_time == ["probe"]
    assert later == ["probe", "pulse"]
    assert ran.count("audit") == 1


def test_last_runs_stored_in_the_database_survive_a_restart(conn):
    clock = Clock()
    record(conn, "probe", clock.stamp(ago=100))         # ran 100 s before this start
    record(conn, "pulse", clock.stamp(ago=3600))        # overdue
    record(conn, "audit", clock.stamp(ago=3600))        # not due for hours
    sched, ran = make(conn, clock)

    clock.at += 60
    first = sched.tick()
    clock.at += 150
    second = sched.tick()

    assert first == ["pulse"]
    assert second == ["probe"]


def test_a_run_started_from_the_api_counts_as_the_last_run(conn):
    clock = Clock()
    sched, ran = make(conn, clock)
    clock.at += 60
    sched.tick()
    clock.at += 200
    record(conn, "probe", clock.stamp())               # someone pressed "run now"

    clock.at += 150
    result = sched.tick()

    assert result == []


def test_a_failed_run_is_retried_sooner_than_the_interval(conn):
    clock = Clock()
    record(conn, "audit", clock.stamp(ago=30), ok=0)
    record(conn, "probe", clock.stamp(ago=30), ok=0)
    sched, ran = make(conn, clock)

    clock.at += scheduler.RETRY_AFTER - 31
    too_soon = sched.tick()
    clock.at += 2
    retried = sched.tick()

    assert "audit" not in too_soon
    assert "audit" in retried
    assert "probe" in too_soon                          # its own 5 minutes is shorter than the retry wait


def test_a_collector_in_progress_is_left_alone(conn, monkeypatch):
    clock = Clock()
    sched, ran = make(conn, clock)
    monkeypatch.setattr(runner, "is_running", lambda name: name == "probe")

    clock.at += 3600
    result = sched.tick()

    assert result == ["pulse", "audit"]


def test_an_exception_from_one_collector_does_not_stop_the_others(conn):
    clock = Clock()
    ran = []

    def run(name):
        ran.append(name)
        if name == "probe":
            raise RuntimeError("should never happen, but still")
        record(conn, name, clock.stamp())

    sched, _ = make(conn, clock, run=run)

    clock.at += 3600
    result = sched.tick()

    assert ran == ["probe", "pulse", "audit"] and result == ["pulse", "audit"]


def test_the_loop_survives_a_tick_that_blows_up(conn):
    clock = Clock()
    sched, ran = make(conn, clock)
    ticks = []

    def tick():
        ticks.append(1)
        if len(ticks) < 3:
            raise RuntimeError("database is locked")
        stop.set()

    sched.tick = tick
    stop = threading.Event()

    sched.loop(stop, tick=0.001)

    assert len(ticks) == 3


def test_names_without_a_collector_are_skipped(conn):
    clock = Clock()
    sched, ran = make(conn, clock, intervals={"probe": 300, "made-up": 60})

    clock.at += 3600
    result = sched.tick()

    assert result == ["probe"]


def test_start_scheduler_starts_one_daemon_thread_and_tidies_interrupted_runs(conn, monkeypatch):
    monkeypatch.setattr(runner, "COLLECTORS", {})                   # nothing can actually run in this test
    conn.execute("INSERT INTO collector_runs(collector, started_at) VALUES('audit', '2026-11-19T10:00:00Z')")
    conn.commit()

    try:
        collectors.start_scheduler()
        collectors.start_scheduler()                                # a second call does nothing
        threads = [t for t in threading.enumerate() if t.name == "sideprojects-collectors"]
    finally:
        collectors.stop_scheduler()

    assert len(threads) == 1 and threads[0].daemon is True
    row = runs(conn, "audit")[0]
    assert (row["ok"], row["error"]) == (0, "interrupted (the app restarted)") and row["finished_at"]
    assert not any(t.name == "sideprojects-collectors" and t.is_alive() for t in threading.enumerate())
