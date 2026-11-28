"""breakdown: channels, referrers, campaigns, landing pages, countries, devices and events per tracked host, from
PostHog."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import add_project, conn, no_network, serve, setting  # noqa: E402,F401

import app.collectors as collectors  # noqa: E402
from app import analytics_store, config, db  # noqa: E402
from app.collectors import breakdown, common  # noqa: E402
from app.logic.util import shift  # noqa: E402

PATH = "/api/projects/99999/query/"
FIRST = shift(db.today(), -12)

# host, referring domain, utm_source, bucket (0 = last 7 days, 1 = the 7 before, 2 = older), views, first day
SOURCES = [
    ["www.pailpal.example", "www.google.com", None, 0, 300, FIRST],
    ["www.pailpal.example", "www.google.com", None, 1, 200, FIRST],
    ["pailpal.example", "www.bing.com", None, 2, 100, shift(FIRST, -3)],
    ["www.pailpal.example", "$direct", None, 0, 150, FIRST],
    ["www.pailpal.example", "$direct", "chatgpt.com", 0, 40, FIRST],
    ["www.pailpal.example", "www.pailpal.example", None, 0, 210, FIRST],       # moving around the site
    ["www.pailpal.example", "www.linkedin.com", None, 1, 10, FIRST],
    ["quillmate.example", "pailpal.example", None, 0, 5, FIRST],                    # from another of the owner's sites
    ["quillmate.example", "github.com", None, 0, 15, FIRST],
    ["someone-elses.com", "www.google.com", None, 0, 9999, FIRST],              # not ours: ignored
    ["quillmate.example", "bad row"],
]
PAGES = [["www.pailpal.example", "/check", 500, 60], ["pailpal.example", "/check", 20, 5],
         ["www.pailpal.example", "/bin-collection/leeds", 90, 90], ["www.pailpal.example", None, 3, 3],
         ["quillmate.example", "/", 20, 15]]
PLACES = [["www.pailpal.example", "GB", "Mobile", 600], ["www.pailpal.example", "GB", "Desktop", 300],
          ["www.pailpal.example", "IE", "Mobile", 100], ["www.pailpal.example", None, "Desktop", 10],
          ["quillmate.example", "US", "Desktop", 20]]
EVENTS = [["quillmate.example", "signup_completed", 4, 3], ["quillmate.example", "opening_played", 30, 12]]
LEAVES = [["www.pailpal.example", 800, 33.4, 0.22], ["pailpal.example", 12, 5.0, 0.9], ["quillmate.example", 2, 60.0, 0.5]]
# host, utm_campaign, utm_source, utm_medium, day, views: a paid trial (#7) over two days on both forms of the host
CAMPAIGNS = [["www.pailpal.example", "trial-7", "google-ads", "paid", shift(db.today(), -2), 30],
             ["pailpal.example", "trial-7", "google-ads", "paid", shift(db.today(), -2), 4],
             ["www.pailpal.example", "trial-7", "google-ads", "paid", shift(db.today(), -9), 6],
             ["www.pailpal.example", "newsletter-nov", "email", "email", shift(db.today(), -20), 11],
             ["someone-elses.com", "trial-7", "google-ads", "paid", shift(db.today(), -2), 999]]


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "phx_test_key")
    monkeypatch.setattr(config, "POSTHOG_HOST", "https://eu.posthog.com")
    monkeypatch.setattr(config, "POSTHOG_PROJECT", "99999")


def kind(sql: str) -> str:
    """Which of the six queries this is."""
    if "utm_campaign" in sql:
        return "campaigns"
    if "$pageleave" in sql:
        return "leaves"
    if "startsWith(event" in sql:
        return "events"
    if "$geoip_country_code" in sql:
        return "places"
    if "$pathname" in sql:
        return "pages"
    return "sources"


def fake_posthog(fail=(), **answers):
    """Answers each query by its kind; a kind named in `fail` answers 500."""
    rows = {"sources": SOURCES, "campaigns": CAMPAIGNS, "pages": PAGES, "places": PLACES, "events": EVENTS,
            "leaves": LEAVES, **answers}

    def handler(request):
        asked = kind(json.loads(request.content)["query"]["query"])
        if asked in fail:
            return 500, {}, "boom"
        return 200, {"content-type": "application/json"}, json.dumps({"results": rows[asked]})
    return serve({("eu.posthog.com", PATH): handler})


def sqls(site):
    return [json.loads(r.content)["query"]["query"] for r in site.requests]


def projects(conn):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "quillmate", ["quillmate.example"])
    add_project(conn, "quiet", ["quiet.example.com"])


def test_the_two_analytics_collectors_are_registered_with_their_intervals():
    assert collectors.COLLECTORS["breakdown"] is breakdown.collect
    assert collectors.INTERVALS["breakdown"] == 6 * 3600 and collectors.INTERVALS["gsc"] == 24 * 3600


def test_without_a_key_it_is_not_connected_and_asks_nothing(conn):
    add_project(conn, "bins", ["pailpal.example"])
    site = serve({})

    summary = breakdown.collect(conn)

    assert summary == "not connected"
    assert site.requests == [] and analytics_store.state(conn, "posthog") is None


def test_the_window_is_the_30_complete_days_ending_yesterday():
    span = breakdown.window("2026-11-20")

    assert span == {"from": "2026-10-21", "to": "2026-11-19", "end": "2026-11-20", "week": "2026-11-13",
                    "previous_week": "2026-11-06"}


def test_channels_are_summed_per_host_with_the_last_two_weeks_split_out(conn, key):
    projects(conn)
    fake_posthog()

    summary = breakdown.collect(conn)

    doc = analytics_store.read(conn, "posthog")["pailpal.example"]
    assert doc["views"] == 1010 and doc["arrivals"] == 800                     # 210 came from the site itself
    assert doc["channels"]["search"] == {"views": 600, "week": 300, "previous_week": 200}
    assert doc["channels"]["direct"] == {"views": 150, "week": 150, "previous_week": 0}
    assert doc["channels"]["ai"]["views"] == 40                                # tagged by ChatGPT, no referrer
    assert doc["channels"]["social"] == {"views": 10, "week": 0, "previous_week": 10}
    assert doc["channels"]["internal"]["views"] == 210
    assert doc["first_day"] == shift(FIRST, -3)
    assert summary.startswith("2 of 3 hosts have page views from ") and "(1030 page views, 6 queries)" in summary


def test_referrers_and_tags_are_named_with_their_channel_and_the_site_itself_is_left_out(conn, key):
    projects(conn)
    fake_posthog()

    breakdown.collect(conn)

    docs = analytics_store.read(conn, "posthog")
    assert docs["pailpal.example"]["referrers"] == [
        {"referrer": "google.com", "channel": "search", "views": 500},
        {"referrer": "bing.com", "channel": "search", "views": 100},
        {"referrer": "linkedin.com", "channel": "social", "views": 10}]
    assert docs["pailpal.example"]["utm"] == [{"source": "chatgpt.com", "channel": "ai", "views": 40}]
    assert docs["quillmate.example"]["referrers"] == [
        {"referrer": "github.com", "channel": "referral", "views": 15},
        {"referrer": "pailpal.example", "channel": "internal", "views": 5}]     # another tracked site: listed, internal
    assert docs["quillmate.example"]["arrivals"] == 15


def test_landing_pages_countries_devices_events_and_time_on_page_are_kept_per_host(conn, key):
    projects(conn)
    fake_posthog()

    breakdown.collect(conn)

    docs = analytics_store.read(conn, "posthog")
    bins, quillmate = docs["pailpal.example"], docs["quillmate.example"]
    assert bins["landing"] == [{"path": "/bin-collection/leeds", "views": 90, "arrivals": 90},
                               {"path": "/check", "views": 520, "arrivals": 65}]          # www and bare host are one site
    assert bins["pages"] == 2 and bins["pages_capped"] is False
    assert bins["countries"] == [{"code": "GB", "views": 900}, {"code": "IE", "views": 100}, {"code": "??", "views": 10}]
    assert bins["devices"] == {"Mobile": 700, "Desktop": 310}
    assert bins["engagement"] == {"leaves": 800, "median_seconds": 33.4, "scroll_pct": 22}   # the busier host speaks
    assert bins["events"] == []                                                # asked, and it sends none
    assert quillmate["events"] == [{"event": "opening_played", "count": 30, "loads": 12},
                                {"event": "signup_completed", "count": 4, "loads": 3}]
    assert quillmate["engagement"] is None                                        # 2 page leaves say nothing


def test_visits_are_broken_down_by_utm_campaign_per_host_with_the_count_per_day(conn, key):
    # Arrange
    projects(conn)
    fake_posthog()

    # Act
    breakdown.collect(conn)

    # Assert
    docs = analytics_store.read(conn, "posthog")
    trial, newsletter = docs["pailpal.example"]["campaigns"]
    assert trial == {"campaign": "trial-7", "views": 40, "week": 34, "first_day": shift(db.today(), -9),
                     "last_day": shift(db.today(), -2), "sources": {"google-ads": 40}, "mediums": {"paid": 40},
                     "days": {shift(db.today(), -9): 6, shift(db.today(), -2): 34}}   # www and bare host are one site
    assert newsletter["campaign"] == "newsletter-nov" and newsletter["views"] == 11 and newsletter["week"] == 0
    assert docs["quillmate.example"]["campaigns"] == []                     # asked, and none came tagged


def test_a_campaign_breakdown_that_could_not_be_read_is_null_and_named(conn, key):
    # Arrange
    projects(conn)
    fake_posthog(fail=("campaigns",))

    # Act
    summary = breakdown.collect(conn)

    # Assert
    doc = analytics_store.read(conn, "posthog")["pailpal.example"]
    assert doc["campaigns"] is None and doc["views"] == 1010
    assert "not measured this run: campaigns (HTTP 500)" in summary


def test_only_tracked_public_hosts_are_named_and_every_query_covers_complete_days(conn, key):
    add_project(conn, "bins", ["pailpal.example", "ops.loom.home.example", "10.20.30.221", "it's-a-trap.com"])
    site = fake_posthog()

    breakdown.collect(conn)

    span = breakdown.window()
    assert [kind(s) for s in sqls(site)] == ["sources", "campaigns", "pages", "places", "events", "leaves"]
    for sql in sqls(site):
        assert "'pailpal.example', 'www.pailpal.example'" in sql
        assert "loom.home.example" not in sql and "10.20.30.221" not in sql and "trap" not in sql
        assert f"timestamp >= toDateTime('{span['from']} 00:00:00', 'UTC')" in sql
        assert f"timestamp < toDateTime('{span['end']} 00:00:00', 'UTC')" in sql          # today is not finished
    assert site.requests[0].headers["authorization"] == "Bearer phx_test_key"


def test_a_part_that_could_not_be_read_is_null_not_empty_and_is_named(conn, key):
    projects(conn)
    fake_posthog(fail=("pages", "events"))

    summary = breakdown.collect(conn)

    doc = analytics_store.read(conn, "posthog")["pailpal.example"]
    assert doc["landing"] is None and doc["pages"] is None and doc["events"] is None      # not measured, not "none"
    assert doc["countries"] and doc["views"] == 1010                                      # the rest was kept
    assert "not measured this run: landing pages (HTTP 500); events (HTTP 500)" in summary
    assert analytics_store.state(conn, "posthog")["failed"] == ["landing pages (HTTP 500)", "events (HTTP 500)"]


def test_a_failed_sources_query_fails_the_run_and_keeps_what_was_there(conn, key):
    projects(conn)
    fake_posthog()
    breakdown.collect(conn)
    before = analytics_store.read(conn, "posthog")
    fake_posthog(fail=("sources",))

    with pytest.raises(common.CollectorError) as caught:
        breakdown.collect(conn)
    conn.rollback()

    assert str(caught.value) == "PostHog: HTTP 500" and "phx_test_key" not in str(caught.value)
    assert analytics_store.read(conn, "posthog") == before


def test_a_second_run_replaces_the_first_and_drops_a_host_that_went_quiet(conn, key):
    projects(conn)
    fake_posthog()
    breakdown.collect(conn)
    fake_posthog(sources=[["quillmate.example", "github.com", None, 0, 7, FIRST]], campaigns=[], pages=[], places=[],
                 events=[], leaves=[])

    breakdown.collect(conn)
    breakdown.collect(conn)

    docs = analytics_store.read(conn, "posthog")
    assert list(docs) == ["quillmate.example"] and docs["quillmate.example"]["views"] == 7
    assert conn.execute("SELECT COUNT(*) AS n FROM analytics_hosts").fetchone()["n"] == 1
    assert setting(conn, "analytics_posthog")["hosts"] == 1


def test_no_page_views_anywhere_costs_one_query_and_records_an_empty_window(conn, key):
    projects(conn)
    site = fake_posthog(sources=[])

    summary = breakdown.collect(conn)

    assert len(site.requests) == 1
    assert summary.startswith("0 of 3 hosts have page views")
    assert analytics_store.state(conn, "posthog")["hosts"] == 0 and analytics_store.read(conn, "posthog") == {}
