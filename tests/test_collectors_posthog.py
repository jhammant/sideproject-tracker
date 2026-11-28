"""posthog: page views per tracked host, when a key is set."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import add_project, conn, no_network, serve, setting  # noqa: E402,F401

from app import config, db  # noqa: E402
from app.collectors import common, posthog  # noqa: E402

PATH = "/api/projects/99999/query/"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "phx_test_key")
    monkeypatch.setattr(config, "POSTHOG_HOST", "https://eu.posthog.com")
    monkeypatch.setattr(config, "POSTHOG_PROJECT", "99999")


def fake_posthog(daily, pages=None, referrers=None, fail_top_for=()):
    """Answers the three kinds of query the collector sends, by looking at the SQL."""
    def handler(request):
        sql = json.loads(request.content)["query"]["query"]
        if "toDate(timestamp)" in sql:
            rows = daily
        elif any(f"'{h}'" in sql for h in fail_top_for):
            return 500, {}, "boom"
        elif "$pathname" in sql:
            rows = pages or []
        else:
            rows = referrers or []
        return 200, {"content-type": "application/json"}, json.dumps({"results": rows})
    return serve({("eu.posthog.com", PATH): handler})


def sqls(site):
    return [json.loads(r.content)["query"]["query"] for r in site.requests]


def metric(conn, host, day, name):
    r = conn.execute("SELECT value, source FROM host_metrics WHERE host=? AND day=? AND metric=?",
                     (host, day, name)).fetchone()
    return (r["value"], r["source"]) if r else None


def test_without_a_key_it_is_not_connected_and_asks_nothing(conn, monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "")
    add_project(conn, "bins", ["pailpal.example"])
    site = serve({})

    summary = posthog.collect(conn)

    assert summary == "not connected"
    assert site.requests == []


def test_daily_views_and_visitors_are_written_per_host(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "quillmate", ["quillmate.example"])
    site = fake_posthog(daily=[
        ["pailpal.example", "2026-11-18", 500, 400],
        ["www.pailpal.example", "2026-11-18", 74, 60],
        ["pailpal.example", "2026-11-19", 610, 480],
        ["someone-elses.com", "2026-11-19", 9999, 9999],          # not ours: ignored even if PostHog returns it
        ["quillmate.example", "bad", 1, 1],
        ["quillmate.example"],
    ])

    summary = posthog.collect(conn)

    assert metric(conn, "pailpal.example", "2026-11-18", "views") == (574.0, "posthog")
    assert metric(conn, "pailpal.example", "2026-11-18", "visitors") == (460.0, "posthog")
    assert metric(conn, "pailpal.example", "2026-11-19", "views") == (610.0, "posthog")
    assert db.rows(conn, "SELECT * FROM host_metrics WHERE host != 'pailpal.example'") == []
    assert summary.startswith("1 of 2 hosts have page views in the last 30 days (2 host-days, 3 queries)")
    request = site.requests[0]
    assert request.method == "POST" and request.headers["authorization"] == "Bearer phx_test_key"


def test_only_tracked_public_hosts_are_named_in_the_queries(conn, key):
    add_project(conn, "bins", ["pailpal.example", "ops.loom.home.example", "10.20.30.221", "it's-a-trap.com"])
    site = fake_posthog(daily=[])

    posthog.collect(conn)

    sql = sqls(site)[0]
    assert "'pailpal.example', 'www.pailpal.example'" in sql
    assert "loom.home.example" not in sql and "10.20.30.221" not in sql and "trap" not in sql
    assert len(site.requests) == 1          # no traffic anywhere, so no top-10 queries


def test_top_pages_and_referrers_are_kept_per_host(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "quiet", ["quiet.example.com"])
    site = fake_posthog(daily=[["pailpal.example", "2026-11-19", 610, 480]],
                        pages=[["/", 300], ["/bins/sw1a", 120], [None, 5]],
                        referrers=[["google.com", 410], ["bing.com", 20]])

    posthog.collect(conn)

    top = setting(conn, "posthog_top")
    assert list(top) == ["pailpal.example"]
    assert top["pailpal.example"]["pages"] == [{"path": "/", "views": 300}, {"path": "/bins/sw1a", "views": 120}]
    assert top["pailpal.example"]["referrers"] == [{"referrer": "google.com", "visitors": 410},
                                                  {"referrer": "bing.com", "visitors": 20}]
    assert len(site.requests) == 3
    assert all("quiet.example.com" not in s for s in sqls(site)[1:])
    assert "limit 10" in sqls(site)[1] and "$direct" in sqls(site)[2]
    assert "uniq(distinct_id) as visitors" in sqls(site)[2]        # the console shows "Referrers by visitors"


def test_a_failed_top_list_does_not_lose_the_daily_numbers(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    fake_posthog(daily=[["pailpal.example", "2026-11-19", 610, 480]], fail_top_for=["pailpal.example"])

    summary = posthog.collect(conn)

    assert metric(conn, "pailpal.example", "2026-11-19", "views") == (610.0, "posthog")
    assert "top lists failed for 1" in summary and "HTTP 500" in summary


@pytest.mark.parametrize("answer, message", [
    ((401, {}, "{}"), "PostHog: HTTP 401 (key rejected)"),
    ((429, {}, "{}"), "PostHog: HTTP 429 (rate limited)"),
    ((200, {}, "not json"), None),
])
def test_a_failed_main_query_fails_the_run_without_leaking_the_key(conn, key, answer, message):
    add_project(conn, "bins", ["pailpal.example"])
    serve({"eu.posthog.com": answer})

    with pytest.raises(common.CollectorError) as caught:
        posthog.collect(conn)

    assert message is None or str(caught.value) == message
    assert "phx_test_key" not in str(caught.value)
    assert db.rows(conn, "SELECT * FROM host_metrics") == []
