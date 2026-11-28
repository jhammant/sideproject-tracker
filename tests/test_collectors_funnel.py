"""funnel: the shared loader's funnel events per host and day, from PostHog, when a key is set."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import add_project, conn, no_network, serve  # noqa: E402,F401

from app import config  # noqa: E402
from app.collectors import funnel  # noqa: E402

PATH = "/api/projects/99999/query/"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "phx_test_key")
    monkeypatch.setattr(config, "POSTHOG_HOST", "https://eu.posthog.com")
    monkeypatch.setattr(config, "POSTHOG_PROJECT", "99999")


def fake_posthog(rows):
    def handler(request):
        return 200, {"content-type": "application/json"}, json.dumps({"results": rows})
    return serve({("eu.posthog.com", PATH): handler})


def stored(conn) -> dict:
    return {(r["host"], r["day"], r["event"]): r["count"]
            for r in conn.execute("SELECT * FROM funnel_events ORDER BY host, day, event")}


def test_without_a_key_it_is_not_connected_and_asks_nothing(conn, monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "")
    add_project(conn, "bins", ["pailpal.example"])
    site = serve({})

    summary = funnel.collect(conn)

    assert summary == "not connected"
    assert site.requests == []


def test_each_funnel_event_is_counted_per_host_and_day(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "quillmate", ["quillmate.example"])
    site = fake_posthog([
        ["pailpal.example", "signup", "2026-11-20", 3],
        ["www.pailpal.example", "signup", "2026-11-20", 2],        # www and bare host are one site
        ["pailpal.example", "cta_click", "2026-11-21", 40],
        ["quillmate.example", "paid", "2026-11-21", 1],
        ["quillmate.example", "$pageview", "2026-11-21", 900],          # not a funnel event: ignored
        ["someone-elses.com", "paid", "2026-11-21", 99],            # not ours: ignored
        ["quillmate.example", "checkout", "not a day", 1],
        ["short row"],
    ])

    summary = funnel.collect(conn)

    sql = json.loads(site.requests[0].content)["query"]["query"]
    assert len(site.requests) == 1
    assert "event in ('signup', 'checkout', 'paid', 'promo_click', 'cta_click')" in sql
    assert "'pailpal.example', 'www.pailpal.example'" in sql and "'quillmate.example'" in sql
    assert stored(conn) == {("pailpal.example", "2026-11-20", "signup"): 5,
                            ("pailpal.example", "2026-11-21", "cta_click"): 40,
                            ("quillmate.example", "2026-11-21", "paid"): 1}
    assert summary == "2 of 2 hosts sent funnel events in the last 90 days: signup 5, paid 1, cta_click 40"


def test_a_later_run_replaces_a_day_whose_count_grew(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    fake_posthog([["pailpal.example", "signup", "2026-11-22", 1]])
    funnel.collect(conn)
    fake_posthog([["pailpal.example", "signup", "2026-11-22", 4]])

    funnel.collect(conn)

    assert stored(conn) == {("pailpal.example", "2026-11-22", "signup"): 4}


def test_a_quiet_portfolio_says_so(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    fake_posthog([])

    summary = funnel.collect(conn)

    assert summary == "none of 1 hosts sent a funnel event in the last 90 days"
    assert stored(conn) == {}


def test_a_posthog_error_fails_the_run_and_keeps_what_was_stored(conn, key):
    add_project(conn, "bins", ["pailpal.example"])
    fake_posthog([["pailpal.example", "paid", "2026-11-20", 2]])
    funnel.collect(conn)
    serve({("eu.posthog.com", PATH): 401})

    with pytest.raises(Exception, match="key rejected"):
        funnel.collect(conn)

    assert stored(conn) == {("pailpal.example", "2026-11-20", "paid"): 2}
