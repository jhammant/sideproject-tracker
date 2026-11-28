"""probe: uptime, response time and certificate days."""
import json
import pathlib
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import httpx  # noqa: E402
from collectors_support import (  # noqa: E402,F401
    REAL_CERT_EXPIRES_AT, add_project, conn, html, no_network, redirect, serve, setting)

from app import config, db  # noqa: E402
from app.collectors import probe  # noqa: E402

DAY = 86400


def status(conn, host):
    return db.row(conn, "SELECT * FROM host_status WHERE host = ?", (host,))


def stamp(days_ago=0, hour=12):
    d = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return d.strftime(f"%Y-%m-%dT{hour:02d}:00:00Z")


def test_an_up_host_is_recorded_with_its_certificate_days(conn, monkeypatch):
    add_project(conn, "labs", ["labs.example"])
    site = serve({("labs.example", "/"): html("<html>ok</html>")})
    monkeypatch.setattr(probe, "cert_expires_at", lambda host, timeout=5.0: time.time() + 60 * DAY + 3600)

    summary = probe.collect(conn)

    s = status(conn, "labs.example")
    assert (s["ok"], s["status_code"], s["error"], s["down_since"]) == (1, 200, "", None)
    assert s["cert_days"] == 60 and s["ms"] is not None
    checks = db.rows(conn, "SELECT * FROM probes")
    assert len(checks) == 1 and checks[0]["ok"] == 1 and checks[0]["host"] == "labs.example"
    assert site.requests[0].headers["user-agent"] == config.USER_AGENT
    assert str(site.requests[0].url) == "https://labs.example/"
    assert summary == "1 hosts: 1 up, 0 down"


def test_a_failing_host_is_down_since_the_first_failure_until_it_recovers(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): 503})

    first = probe.collect(conn)
    since = status(conn, "labs.example")["down_since"]
    conn.execute("UPDATE host_status SET down_since = '2026-11-01T00:00:00Z'")
    conn.commit()
    probe.collect(conn)
    still = status(conn, "labs.example")
    serve({("labs.example", "/"): html("back")})
    probe.collect(conn)
    recovered = status(conn, "labs.example")

    assert since is not None and "1 down (labs.example)" in first
    assert (still["ok"], still["status_code"], still["error"]) == (0, 503, "HTTP 503")
    assert still["down_since"] == "2026-11-01T00:00:00Z"          # kept, not moved to the latest failure
    assert (recovered["ok"], recovered["down_since"], recovered["error"]) == (1, None, "")
    assert db.row(conn, "SELECT count(*) n FROM probes")["n"] == 3


def test_network_failures_are_rows_not_exceptions(conn):
    add_project(conn, "a", ["slow.example.com"])
    add_project(conn, "b", ["gone.example.com"])
    add_project(conn, "c", ["fine.example.com"])
    serve({"slow.example.com": httpx.ReadTimeout("too slow"),
           "gone.example.com": httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known"),
           ("fine.example.com", "/"): html("ok")})

    summary = probe.collect(conn)

    assert status(conn, "slow.example.com")["error"] == "timeout"
    assert status(conn, "slow.example.com")["status_code"] is None
    assert status(conn, "gone.example.com")["error"].startswith("connect: [Errno 8]")
    assert status(conn, "fine.example.com")["ok"] == 1
    assert summary.startswith("3 hosts: 1 up, 2 down")


def test_a_failed_certificate_check_is_not_a_failed_probe(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})     # the default fake certificate check returns None

    probe.collect(conn)

    s = status(conn, "labs.example")
    assert (s["ok"], s["cert_days"]) == (1, None)


def test_the_real_certificate_reader_returns_none_when_it_cannot_connect():
    result = REAL_CERT_EXPIRES_AT("labs.example", timeout=0.1)   # sockets refuse in tests

    assert result is None


def test_certificates_are_read_occasionally_and_the_last_known_expiry_is_kept(conn, monkeypatch):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})
    calls = []

    def reader(host, timeout=5.0):
        calls.append(host)
        return time.time() + 30 * DAY + 3600 if len(calls) == 1 else None

    monkeypatch.setattr(probe, "cert_expires_at", reader)

    probe.collect(conn)
    probe.collect(conn)                                   # 5 minutes later in real life: no new look
    known = setting(conn, "cert_expiry")
    known["labs.example"]["checked"] -= probe.CERT_EVERY + 1
    conn.execute("UPDATE settings SET value = ? WHERE key = 'cert_expiry'", (json.dumps(known),))
    conn.commit()
    probe.collect(conn)                                   # due again, and this time the look fails

    assert calls == ["labs.example", "labs.example"]
    assert status(conn, "labs.example")["cert_days"] == 30


def test_only_probe_hosts_of_live_projects_are_requested(conn):
    add_project(conn, "labs", ["labs.example", "talltale.loom.home.example", "10.20.30.221", "ghost.your-tailnet.ts.net",
                               "localhost"])
    add_project(conn, "old", ["retired.example.com"], status="retired")
    add_project(conn, "quiet", ["unprobed.example.com"], probe=0)
    add_project(conn, "idea", ["idea.example.com"], status="idea")
    site = serve({("labs.example", "/"): html("ok"), ("idea.example.com", "/"): html("ok")})

    probe.collect(conn)

    assert site.hosts == {"labs.example", "idea.example.com"}
    assert {r["host"] for r in db.rows(conn, "SELECT host FROM host_status")} == {"labs.example", "idea.example.com"}


def test_redirects_are_followed_to_the_final_answer(conn):
    add_project(conn, "brieflet", ["brieflet.example"])
    serve({("brieflet.example", "/"): redirect("https://www.brieflet.example/"),
           ("www.brieflet.example", "/"): html("home")})

    probe.collect(conn)

    assert (status(conn, "brieflet.example")["ok"], status(conn, "brieflet.example")["status_code"]) == (1, 200)


def test_a_redirect_to_an_internal_address_counts_as_down_and_is_not_followed(conn):
    add_project(conn, "odd", ["odd.example.com"])
    site = serve({("odd.example.com", "/"): redirect("http://10.20.30.5/")})

    probe.collect(conn)

    assert status(conn, "odd.example.com")["ok"] == 0
    assert status(conn, "odd.example.com")["error"].startswith("blocked host")
    assert site.hosts == {"odd.example.com"}


def test_each_day_gets_an_uptime_and_a_median_response_time(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})
    for hour, (ok, ms) in enumerate([(1, 100), (1, 300), (1, 200), (0, None)]):
        conn.execute("INSERT INTO probes(host, checked_at, ok, status_code, ms) VALUES(?,?,?,?,?)",
                     ("labs.example", stamp(days_ago=1, hour=hour), ok, 200 if ok else 500, ms))
    conn.commit()
    yesterday = stamp(days_ago=1)[:10]

    probe.collect(conn)

    rows = {(r["day"], r["metric"]): r for r in db.rows(conn, "SELECT * FROM host_metrics WHERE host = 'labs.example'")}
    assert rows[(yesterday, "uptime_pct")]["value"] == 75.0
    assert rows[(yesterday, "response_ms")]["value"] == 200.0
    assert rows[(yesterday, "uptime_pct")]["source"] == "probe"
    assert rows[(db.today(), "uptime_pct")]["value"] == 100.0
    assert setting(conn, "probe_rollup_day") == db.today()


def test_a_closed_day_is_not_recounted_after_its_probes_are_gone(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})
    old_day = stamp(days_ago=3)[:10]
    db.put_host_metric(conn, "labs.example", old_day, "uptime_pct", 99.5, "probe")
    conn.commit()

    probe.collect(conn)
    probe.collect(conn)

    kept = db.row(conn, "SELECT value FROM host_metrics WHERE host='labs.example' AND day=? AND metric='uptime_pct'",
                  (old_day,))
    assert kept["value"] == 99.5


def test_probes_older_than_fourteen_days_are_deleted(conn):
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): html("ok")})
    for days_ago in (20, 15, 13, 1):
        conn.execute("INSERT INTO probes(host, checked_at, ok, status_code, ms) VALUES('labs.example', ?, 1, 200, 50)",
                     (stamp(days_ago=days_ago),))
    conn.commit()

    probe.collect(conn)

    left = [r["checked_at"][:10] for r in db.rows(conn, "SELECT checked_at FROM probes ORDER BY checked_at")]
    assert left == [stamp(13)[:10], stamp(1)[:10], db.today()]


def test_nothing_to_probe_is_a_quiet_success(conn):
    serve({})

    assert probe.collect(conn) == "no hosts to probe"
