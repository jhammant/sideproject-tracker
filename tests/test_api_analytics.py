"""The analytics endpoints: the portfolio view, one project's view, and the findings worked out from them.

The router is mounted on a small app of its own, so these tests do not depend on how app/main.py wires it.
No network: what the collectors would have stored is written straight into analytics_hosts.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from collectors_support import add_project  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import analytics_store, config, db  # noqa: E402
from app.api import analytics as analytics_api  # noqa: E402
from app.collectors import breakdown, gsc  # noqa: E402
from app.logic import analytics, channels  # noqa: E402
from app.logic.util import shift, span  # noqa: E402

SPAN = breakdown.window()
WHEN = f"{analytics.nice_day(SPAN['from'])} to {analytics.nice_day(SPAN['to'])}"
OLD = SPAN["from"]                      # first seen at the start of the window: both weeks were measured
NEW = shift(SPAN["to"], -3)             # first seen four days ago: weeks cannot be compared


@pytest.fixture(autouse=True)
def nothing_from_the_shell(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "")
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", "")
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_FILE", str(tmp_path / "no-such-key.json"))


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "test.db"
    with db.session(path) as conn:
        db.init(conn)
    app = FastAPI()
    app.state.db_path = path
    app.include_router(analytics_api.router)
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def connect(test_client):
    return db.connect(test_client.app.state.db_path)


def project(test_client, slug, hosts, *, name=None, revenue_model="", status="live"):
    conn = connect(test_client)
    pid = add_project(conn, slug, hosts, name=name, status=status)
    conn.execute("UPDATE projects SET revenue_model = ? WHERE id = ?", (revenue_model, pid))
    conn.commit()
    conn.close()
    return pid


def traffic(mix, *, first_day=OLD, weeks=None, referrers=(), utm=(), landing=(), pages=None, countries=(), devices=None,
            events=(), engagement=None):
    """A host document as the breakdown collector stores it. `mix`: channel -> views; `weeks`: channel -> (week, previous)."""
    views = sum(mix.values())
    return {
        "views": views, "arrivals": views - mix.get("internal", 0), "first_day": first_day,
        "channels": {name: {"views": mix.get(name, 0), "week": (weeks or {}).get(name, (0, 0))[0],
                            "previous_week": (weeks or {}).get(name, (0, 0))[1]} for name in channels.CHANNELS},
        "referrers": [{"referrer": r, "channel": c, "views": v} for r, c, v in referrers],
        "utm": [{"source": s, "channel": c, "views": v} for s, c, v in utm],
        "landing": [{"path": p, "arrivals": a, "views": v} for p, a, v in landing],
        "pages": len(landing) if pages is None else pages, "pages_capped": False,
        "countries": [{"code": c, "views": v} for c, v in countries], "countries_other": 0,
        "devices": devices or {}, "events": [{"event": e, "count": n, "loads": loads} for e, n, loads in events],
        "engagement": engagement,
    }


def search(clicks_per_day, *, shown_per_click=100, shown_per_day=None, queries=(), near=(), prop="sc-domain:example.com"):
    """A host document as the gsc collector stores it, for the last days of the window."""
    days = [[day, clicks, clicks * shown_per_click if shown_per_day is None else shown_per_day, 8.0]
            for day, clicks in zip(span(SPAN["to"], len(clicks_per_day)), clicks_per_day)]
    clicks, shown = sum(d[1] for d in days), sum(d[2] for d in days)

    def rows(found):
        return [{"query": q, "clicks": c, "impressions": i, "ctr_pct": round(c / i * 100, 2), "position": p} for q, c, i, p in found]
    return {"property": prop, "clicks": clicks, "impressions": shown, "ctr_pct": round(clicks / shown * 100, 2) if shown else None,
            "position": 8.0 if shown else None, "first_day": days[0][0], "last_day": days[-1][0], "days": days,
            "queries": rows(queries), "query_opportunities": rows(near), "pages": [], "page_opportunities": [],
            "queries_seen": len(queries), "queries_capped": False, "pages_seen": 0, "pages_capped": False}


def store(test_client, source, hosts):
    conn = connect(test_client)
    analytics_store.replace(conn, source, SPAN["from"], SPAN["to"], hosts)
    conn.commit()
    conn.close()


def numbers(test_client, host, per_day, *, source="posthog"):
    """Visitors per day for a host: per_day maps days-ago (1 = yesterday) to a count."""
    conn = connect(test_client)
    for days_ago, value in per_day.items():
        db.put_host_metric(conn, host, shift(db.today(), -days_ago), "visitors", value, source)
    conn.commit()
    conn.close()


def revenue(test_client, pid, per_day):
    conn = connect(test_client)
    for days_ago, pounds in per_day.items():
        db.put_project_metric(conn, pid, shift(db.today(), -days_ago), "revenue_gbp", pounds, "pulse")
    conn.commit()
    conn.close()


def kinds(findings, slug=None):
    return [f["kind"] for f in findings if slug is None or f["project"] == slug]


def finding(findings, kind, slug):
    return next(f for f in findings if f["kind"] == kind and f["project"] == slug)


# ---------------------------------------------------------------- nothing read yet

def test_before_any_collector_has_run_nothing_is_reported_as_zero(client):
    project(client, "bins", ["pailpal.example"], name="PailPal")

    data = client.get("/api/analytics").json()

    assert data["window"] is None and data["channels"] is None and data["search"] is None
    assert data["totals"] == {"views": None, "arrivals": None, "internal": None, "sites_measured": 0, "sites": 1,
                              "search_clicks": None, "search_impressions": None, "search_ctr_pct": None, "search_sites": 0}
    assert data["sites"] == [] and data["findings"] == [] and data["landing_pages"] == []
    assert data["sources"]["posthog"]["collected"] is False and "POSTHOG_API_KEY" in data["sources"]["posthog"]["step"]
    assert data["sources"]["gsc"]["connected"] is False and "GSC_SERVICE_ACCOUNT_JSON" in data["sources"]["gsc"]["step"]


def test_the_sources_say_when_a_key_is_in_place_but_nothing_was_read(client, monkeypatch):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "set")
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", '{"client_email": "a@b", "private_key": "x"}')

    sources = client.get("/api/analytics").json()["sources"]

    assert sources["posthog"]["connected"] is True and sources["posthog"]["step"] == "Run the breakdown collector on the Sources page."
    assert sources["gsc"]["connected"] is True and sources["gsc"]["step"] == "Run the gsc collector on the Sources page."


# ---------------------------------------------------------------- the portfolio view

def test_the_channel_mix_adds_up_across_sites_and_shares_are_of_arrivals(client):
    project(client, "bins", ["pailpal.example", "pailpal.app"], name="PailPal")
    project(client, "racing", ["kartdash.example.com"], name="Kart Dash")
    project(client, "unmeasured", ["quiet.example.com"], name="Quiet")
    store(client, "posthog", {
        "pailpal.example": traffic({"search": 600, "direct": 100, "ai": 50, "internal": 250},
                                   referrers=[("google.com", "search", 400), ("pailpal.app", "internal", 9)]),
        "pailpal.app": traffic({"search": 50}, referrers=[("google.com", "search", 50)]),
        "kartdash.example.com": traffic({"social": 150, "direct": 50}, first_day=NEW,
                                          referrers=[("linkedin.com", "social", 150)]),
    })

    data = client.get("/api/analytics").json()

    by_channel = {c["channel"]: c for c in data["channels"]}
    assert [c["channel"] for c in data["channels"]] == list(channels.CHANNELS)
    assert data["totals"]["views"] == 1250 and data["totals"]["arrivals"] == 1000 and data["totals"]["internal"] == 250
    assert (by_channel["search"]["views"], by_channel["search"]["share_pct"]) == (650, 65.0)
    assert (by_channel["social"]["views"], by_channel["social"]["share_pct"]) == (150, 15.0)
    assert (by_channel["internal"]["views"], by_channel["internal"]["share_pct"]) == (250, None)   # not an arrival
    assert by_channel["search"]["sites"] == [{"project": "bins", "name": "PailPal", "views": 650, "share_of_site_pct": 81.2}]
    assert by_channel["referral"]["views"] == 0 and by_channel["referral"]["sites"] == []          # measured: none came
    assert data["referrers"] == [
        {"referrer": "google.com", "channel": "search", "views": 450, "site_count": 1,
         "sites": [{"project": "bins", "name": "PailPal", "views": 450}]},              # both of its hosts
        {"referrer": "linkedin.com", "channel": "social", "views": 150, "site_count": 1,
         "sites": [{"project": "racing", "name": "Kart Dash", "views": 150}]}]                    # own sites are left out
    assert [s["project"] for s in data["sites"]] == ["bins", "racing"]                              # Quiet has no numbers at all
    assert data["totals"]["sites_measured"] == 2 and data["totals"]["sites"] == 3


def test_week_on_week_counts_only_sites_measured_through_both_weeks(client):
    project(client, "old", ["old.example.com"])
    project(client, "new", ["new.example.com"])
    store(client, "posthog", {
        "old.example.com": traffic({"search": 300}, weeks={"search": (120, 100)}),
        "new.example.com": traffic({"search": 500}, weeks={"search": (500, 0)}, first_day=NEW),
    })

    data = client.get("/api/analytics").json()

    row = next(c for c in data["channels"] if c["channel"] == "search")
    sites = {s["project"]: s for s in data["sites"]}
    assert (row["week"], row["previous_week"], row["change_pct"]) == (120, 100, 20.0)       # the new site is left out
    assert data["weeks"]["sites"] == 1 and data["weeks"]["of"] == 2
    assert sites["old"]["weeks_comparable"] is True and sites["new"]["weeks_comparable"] is False
    assert next(c for c in sites["new"]["channels"] if c["channel"] == "search")["change_pct"] is None
    assert "channel_move" not in kinds(data["findings"], "new")                             # a start is not a surge


def test_a_site_counted_elsewhere_is_listed_as_not_on_posthog_rather_than_zero(client):
    project(client, "edge", ["edge.example.com"], name="Edge Site")
    numbers(client, "edge.example.com", {n: 20 for n in range(1, 11)}, source="edge")
    store(client, "posthog", {})

    data = client.get("/api/analytics").json()

    row = data["sites"][0]
    assert row["project"] == "edge" and row["measured"] is False
    assert row["views"] is None and row["arrivals"] is None and row["channels"] is None     # not measured, not 0
    assert (row["visitors_30d"], row["visitors_source"]) == (200, "edge")
    assert data["totals"]["views"] is None and data["channels"] is None


def test_landing_pages_countries_devices_and_events_across_the_portfolio(client):
    project(client, "bins", ["pailpal.example"], name="PailPal")
    project(client, "quillmate", ["quillmate.example"], name="Quillmate")
    store(client, "posthog", {
        "pailpal.example": traffic({"search": 200}, landing=[("/check", 120, 300), ("/leeds", 80, 80)], pages=40,
                                   countries=[("GB", 180), ("IE", 20)], devices={"Mobile": 150, "Desktop": 50}),
        "quillmate.example": traffic({"direct": 100}, landing=[("/", 100, 100)], countries=[("US", 100)],
                                 devices={"Desktop": 100}, events=[("signup_completed", 6, 5), ("opening_played", 80, 40)]),
    })

    data = client.get("/api/analytics").json()

    assert [(p["name"], p["path"], p["arrivals"], p["share_of_site_pct"]) for p in data["landing_pages"]] == [
        ("PailPal", "/check", 120, 60.0), ("Quillmate", "/", 100, 100.0), ("PailPal", "/leeds", 80, 40.0)]
    assert data["countries"] == [{"code": "GB", "views": 180, "share_pct": 60.0}, {"code": "US", "views": 100, "share_pct": 33.3},
                                 {"code": "IE", "views": 20, "share_pct": 6.7}]
    assert data["devices"] == [{"device": "Desktop", "views": 150, "share_pct": 50.0}, {"device": "Mobile", "views": 150, "share_pct": 50.0}]
    assert [(e["event"], e["kind"], e["rate_pct"]) for e in data["conversions"]] == [
        ("signup_completed", "conversion", 5.0), ("opening_played", "action", 40.0)]         # conversions first
    bins = next(s for s in data["sites"] if s["project"] == "bins")
    assert bins["top_page"] == {"host": "pailpal.example", "path": "/check", "arrivals": 120, "share_pct": 60.0}
    assert bins["top_country"] == {"code": "GB", "views": 180, "share_pct": 90.0} and bins["mobile_pct"] == 75.0


def test_search_console_numbers_and_sites_with_traffic_but_no_search(client):
    project(client, "bins", ["pailpal.example"], name="PailPal")
    project(client, "racing", ["kartdash.example.com"], name="Kart Dash")
    project(client, "shown", ["shown.example.com"], name="Shown")
    store(client, "posthog", {
        "pailpal.example": traffic({"search": 300}),
        "kartdash.example.com": traffic({"social": 60}),
        "shown.example.com": traffic({"direct": 40}),
    })
    store(client, "gsc", {
        "pailpal.example": search([10] * 14, queries=[("leeds bins", 30, 900, 2.1)], near=[("bin day", 4, 3200, 8.5)]),
        "shown.example.com": search([0] * 14, shown_per_day=50, prop="sc-domain:shown.example.com"),
    })

    data = client.get("/api/analytics").json()

    assert data["totals"]["search_clicks"] == 140 and data["totals"]["search_sites"] == 2
    assert data["totals"]["search_impressions"] == 14700 and data["totals"]["search_ctr_pct"] == 0.95
    top = data["search"]["sites"][0]
    assert (top["project"], top["clicks"], top["impressions"], top["ctr_pct"], top["position"]) == ("bins", 140, 14000, 1.0, 8.0)
    assert top["weeks"]["clicks"] == 70 and top["weeks"]["previous_clicks"] == 70 and top["weeks"]["clicks_change_pct"] == 0.0
    assert data["search"]["queries"][0] == {"project": "bins", "name": "PailPal", "host": "pailpal.example", "query": "leeds bins",
                                           "clicks": 30, "impressions": 900, "ctr_pct": 3.33, "position": 2.1}
    assert data["search"]["opportunities"][0]["query"] == "bin day"
    assert len(data["search"]["days"]["dates"]) == 14 and sum(data["search"]["days"]["clicks"]) == 140
    assert [(r["project"], r["search_console"]) for r in data["no_search"]] == [
        ("racing", None),                                           # no property: impressions are not known
        ("shown", {"impressions": 700, "clicks": 0})]               # shown, never clicked
    bins = next(s for s in data["sites"] if s["project"] == "bins")
    racing = next(s for s in data["sites"] if s["project"] == "racing")
    assert bins["search"]["clicks"] == 140 and racing["search"] is None


# ---------------------------------------------------------------- revenue per 1,000

def test_revenue_per_1000_uses_only_the_days_that_have_both_numbers(client):
    pid = project(client, "bins", ["pailpal.example"], name="PailPal", revenue_model="ads")
    numbers(client, "pailpal.example", {1: 500, 2: 500, 3: 500, 4: 500})        # measured for four days
    revenue(client, pid, {n: 8.0 for n in range(1, 31)})                        # paid for thirty
    store(client, "posthog", {"pailpal.example": traffic({"search": 2000}, first_day=shift(db.today(), -4))})

    data = client.get("/api/analytics").json()

    row = data["revenue"][0]
    assert (row["project"], row["days"], row["visitors"], row["revenue"]) == ("bins", 4, 2000, 32.0)
    assert row["per_1000"] == 16.0 and row["unit"] == "page views" and row["revenue_30d"] == 240.0
    assert (row["from"], row["to"]) == (shift(db.today(), -4), shift(db.today(), -1))
    told = finding(data["findings"], "revenue_rate", "bins")
    assert told["text"] == (f"PailPal earned £16.00 per 1,000 page views: £32.00 from 2,000 page views over the 4 days both "
                            f"were measured ({analytics.nice_day(row['from'])} to {analytics.nice_day(row['to'])}).")


def test_a_project_with_no_revenue_figure_has_no_rate_and_is_not_listed(client):
    project(client, "racing", ["kartdash.example.com"])
    numbers(client, "kartdash.example.com", {1: 100})
    store(client, "posthog", {"kartdash.example.com": traffic({"direct": 100})})

    data = client.get("/api/analytics").json()

    assert data["revenue"] == []
    assert data["sites"][0]["revenue"]["per_1000"] is None and data["sites"][0]["revenue"]["revenue_30d"] is None


# ---------------------------------------------------------------- findings

def test_findings_about_money_name_the_traffic_and_size_it_at_the_best_rate(client):
    pid = project(client, "bins", ["pailpal.example"], name="PailPal", revenue_model="ads")
    project(client, "racing", ["kartdash.example.com"], name="Kart Dash")
    project(client, "schools", ["schools.example.com"], name="Schools", revenue_model="ads")
    project(client, "tiny", ["tiny.example.com"], name="Tiny")
    numbers(client, "pailpal.example", {1: 1000, 2: 1000})
    revenue(client, pid, {1: 5.0, 2: 5.0})
    store(client, "posthog", {
        "pailpal.example": traffic({"search": 2000}),
        "kartdash.example.com": traffic({"social": 300}),
        "schools.example.com": traffic({"search": 500}),
        "tiny.example.com": traffic({"search": 99}),
    })

    found = client.get("/api/analytics").json()["findings"]

    racing = finding(found, "no_way_to_earn", "racing")
    assert racing["text"] == f"Kart Dash had 300 page views ({WHEN}) and no way to earn."
    assert racing["detail"] == ("No revenue model is set for it. At PailPal's rate (£5.00 per 1,000 page views) that traffic "
                                "would have earned about £1.50 in the same period.")
    schools = finding(found, "earning_nothing", "schools")
    assert schools["text"] == (f"Schools is set to earn from ads and had 500 page views ({WHEN}), but no revenue has ever "
                               "been recorded for it.")
    assert "no_way_to_earn" not in kinds(found, "tiny")                 # under 100 page views is not worth a finding
    assert "earning_nothing" not in kinds(found, "bins") and "no_way_to_earn" not in kinds(found, "bins")
    assert kinds(found).index("earning_nothing") < kinds(found).index("no_way_to_earn") < kinds(found).index("revenue_rate")


def test_findings_about_where_arrivals_come_from(client):
    project(client, "onepage", ["onepage.example.com"], name="TermTally")
    project(client, "social", ["social.example.com"], name="Oncenote")
    project(client, "direct", ["direct.example.com"], name="Racing")
    project(client, "spread", ["spread.example.com"], name="Spread")
    store(client, "posthog", {
        "onepage.example.com": traffic({"search": 60, "direct": 40}, landing=[("/terms/leeds", 62, 70), ("/", 38, 60)], pages=30),
        "social.example.com": traffic({"social": 82, "direct": 18}, referrers=[("linkedin.com", "social", 80)],
                                      landing=[("/", 100, 100)], pages=1),
        "direct.example.com": traffic({"direct": 75, "search": 25}),
        "spread.example.com": traffic({"search": 40, "social": 30, "direct": 30}, landing=[("/a", 30, 30), ("/b", 30, 30)], pages=20),
    })

    found = client.get("/api/analytics").json()["findings"]

    assert finding(found, "one_page", "onepage")["text"] == (
        f"TermTally gets 62% of its arrivals on one page (/terms/leeds): 62 of 100 ({WHEN}).")
    assert finding(found, "one_channel", "social")["text"] == (
        f"Oncenote gets 82% of its arrivals from social and communities: 82 of 100 ({WHEN}).")
    assert finding(found, "one_channel", "social")["detail"] == "The biggest single source is linkedin.com."
    assert "one_page" not in kinds(found, "social")                     # a one-page site lands on its one page
    assert finding(found, "mostly_direct", "direct")["text"] == f"75% of arrivals at Racing carry no referrer: 75 of 100 ({WHEN})."
    assert finding(found, "no_search", "social")["text"] == f"Oncenote had 100 arrivals ({WHEN}) and none came from a search engine."
    assert kinds(found, "spread") == ["no_way_to_earn"]                 # nothing about its sources stands out


def test_findings_from_search_console(client):
    project(client, "bins", ["pailpal.example"], name="PailPal", revenue_model="none")
    project(client, "falling", ["falling.example.com"], name="Falling", revenue_model="none")
    store(client, "posthog", {})
    store(client, "gsc", {
        "pailpal.example": search([13] * 30, shown_per_click=270, near=[("bin collection", 8, 4670, 9.1), ("bin day", 4, 3222, 8.5),
                                                                       ("rare", 1, 120, 6.0)]),
        "falling.example.com": search([100] * 7 + [40] * 7, shown_per_click=20),
    })

    found = client.get("/api/analytics").json()["findings"]

    low = finding(found, "low_click_rate", "bins")
    first, last = span(SPAN["to"], 30)[0], SPAN["to"]
    assert low["text"] == (f"PailPal was shown 105,300 times in Google from {analytics.nice_day(first)} to {analytics.nice_day(last)} "
                           "and clicked 390 times: a 0.37% click rate at an average position of 8.")
    assert low["detail"] == "Every extra 0.1 points of click rate is about 105 more visits over the same period."
    near = finding(found, "near_miss", "bins")
    assert near["text"] == "PailPal ranks 4th to 20th for 2 searches that are each shown 500 times or more."
    assert near["detail"].startswith('"bin collection": shown 4,670 times at position 9.1, clicked 8; "bin day"')
    drop = finding(found, "search_drop", "falling")
    assert drop["text"] == (f"Falling's clicks from Google fell 60%: 280 in the 7 days to {analytics.nice_day(last)}, 700 in the 7 before.")
    assert kinds(found)[0] == "search_drop"                              # the most urgent kind comes first
    assert "low_click_rate" not in kinds(found, "falling")               # 5% is not a low click rate


def test_findings_about_ai_conversions_short_visits_and_moving_channels(client):
    project(client, "bins", ["pailpal.example"], name="PailPal", revenue_model="none")
    store(client, "posthog", {"pailpal.example": traffic(
        {"search": 400, "ai": 67, "social": 133, "direct": 400}, weeks={"search": (150, 100), "social": (10, 60)},
        utm=[("chatgpt.com", "ai", 60)], referrers=[("perplexity.ai", "ai", 7)], countries=[("GB", 600), ("IE", 300), ("US", 100)],
        events=[("keynote_signup", 9, 8), ("unsubscribed", 3, 3), ("tab_viewed", 500, 200)],
        engagement={"leaves": 724, "median_seconds": 8.1, "scroll_pct": 21})})

    found = client.get("/api/analytics").json()["findings"]

    assert finding(found, "ai", "bins")["text"] == f"AI assistants sent 67 page views to PailPal ({WHEN})."
    assert finding(found, "ai", "bins")["detail"] == "Seen: perplexity.ai, chatgpt.com."
    signup = [f for f in found if f["kind"] == "conversion"]
    assert [f["text"] for f in signup] == [
        f'PailPal: "keynote_signup" happened on 8 of 1,000 page views of pailpal.example (0.8%, {WHEN}).']   # not "unsubscribed"
    assert finding(found, "short_visits", "bins")["text"] == (
        f"Half of the page views of pailpal.example last under 8.1 seconds (724 measured, {WHEN}).")
    moves = [f["text"] for f in found if f["kind"] == "channel_move"]
    assert moves == ["Arrivals at PailPal from search engines went from 100 to 150 week on week (+50%).",
                     "Arrivals at PailPal from social and communities went from 60 to 10 week on week (-83%)."]
    assert finding(found, "second_country", "bins")["text"] == (
        f"30% of PailPal's page views come from IE, its second country after GB ({WHEN}).")


def test_the_findings_endpoint_returns_the_same_findings_alone(client):
    project(client, "racing", ["kartdash.example.com"], name="Kart Dash")
    store(client, "posthog", {"kartdash.example.com": traffic({"social": 300})})

    alone = client.get("/api/analytics/findings").json()
    whole = client.get("/api/analytics").json()

    assert set(alone) == {"today", "window", "findings"}
    assert alone["findings"] == whole["findings"] and alone["window"]["from"] == SPAN["from"]
    assert all(set(f) == {"kind", "project", "name", "text", "detail"} for f in alone["findings"])


# ---------------------------------------------------------------- one project

def test_one_project_has_every_breakdown_merged_over_its_hosts(client):
    project(client, "schools", ["catchmentcompass.example", "money.catchmentcompass.example"], name="Catchment Compass", revenue_model="ads")
    store(client, "posthog", {
        "catchmentcompass.example": traffic({"search": 130, "direct": 170, "internal": 100}, landing=[("/", 140, 180)], pages=190,
                                      referrers=[("google.com", "search", 100)], countries=[("GB", 400)], devices={"Mobile": 250, "Desktop": 150},
                                      events=[("postcode_searched", 73, 48)], engagement={"leaves": 345, "median_seconds": 22.6, "scroll_pct": 50}),
        "money.catchmentcompass.example": traffic({"direct": 300, "internal": 300}, first_day=NEW, landing=[("/", 132, 149)], pages=400,
                                            referrers=[("catchmentcompass.example", "internal", 300), ("google.com", "search", 16)],
                                            countries=[("GB", 400), ("IE", 200)], devices={"Mobile": 600},
                                            engagement={"leaves": 724, "median_seconds": 8.1, "scroll_pct": 21}),
    })
    store(client, "gsc", {})                                    # Search Console was read, and has nothing for these hosts

    one = client.get("/api/projects/schools/analytics").json()

    assert (one["project"], one["name"], one["measured"]) == ("schools", "Catchment Compass", True)
    assert (one["views"], one["arrivals"], one["internal"], one["pages"]) == (1000, 600, 400, 590)
    assert one["first_day"] == OLD and one["weeks_comparable"] is True
    assert [(c["channel"], c["views"], c["share_pct"]) for c in one["channels"]][:1] == [("search", 130, 21.7)]
    assert one["referrers"] == [{"referrer": "catchmentcompass.example", "channel": "internal", "views": 300},
                                {"referrer": "google.com", "channel": "search", "views": 116}]
    assert [(p["host"], p["path"], p["share_pct"]) for p in one["landing_pages"]] == [
        ("catchmentcompass.example", "/", 23.3), ("money.catchmentcompass.example", "/", 22.0)]
    assert one["countries"] == [{"code": "GB", "views": 800, "share_pct": 80.0}, {"code": "IE", "views": 200, "share_pct": 20.0}]
    assert one["devices"] == [{"device": "Mobile", "views": 850, "share_pct": 85.0}, {"device": "Desktop", "views": 150, "share_pct": 15.0}]
    assert one["events"] == [{"host": "catchmentcompass.example", "event": "postcode_searched", "count": 73, "loads": 48, "views": 400,
                              "rate_pct": 12.0, "kind": "action"}]
    assert [e["host"] for e in one["engagement"]] == ["money.catchmentcompass.example", "catchmentcompass.example"]    # busiest first
    assert one["median_seconds"] == 8.1
    assert one["search"] is None and "no Search Console property for catchmentcompass.example" in one["why_no_search"]
    assert one["why_not_measured"] is None
    assert {f["project"] for f in one["findings"]} == {"schools"} and "short_visits" in kinds(one["findings"])


def test_a_project_posthog_never_saw_says_why_instead_of_showing_zeros(client):
    project(client, "quiet", ["quiet.example.com"], name="Quiet")
    project(client, "hostless", [], name="Hostless")
    store(client, "posthog", {})

    quiet = client.get("/api/projects/quiet/analytics").json()
    hostless = client.get("/api/projects/hostless/analytics").json()

    assert quiet["measured"] is False and quiet["views"] is None and quiet["channels"] is None
    assert quiet["landing_pages"] is None and quiet["countries"] is None and quiet["events"] is None
    assert quiet["why_not_measured"] == (f"PostHog recorded no page views for quiet.example.com from {WHEN}. Either nobody "
                                         "came, or the shared analytics loader is not on the site.")
    assert quiet["why_no_search"].startswith("Give the app a Google service-account key")
    assert hostless["why_not_measured"] == "This project has no host, so there is no site to count."
    assert quiet["findings"] == []


def test_a_part_the_collector_could_not_read_stays_null_in_the_project_view(client):
    project(client, "bins", ["pailpal.example"])
    doc = traffic({"search": 100}) | {"landing": None, "pages": None, "events": None, "countries": None, "devices": None}
    store(client, "posthog", {"pailpal.example": doc})

    one = client.get("/api/projects/bins/analytics").json()

    assert one["views"] == 100
    assert one["landing_pages"] is None and one["events"] is None and one["countries"] is None and one["devices"] is None
    assert one["pages"] is None and one["top_page"] is None and one["mobile_pct"] is None


def test_search_and_day_of_week_for_one_project(client):
    project(client, "bins", ["pailpal.example"], name="PailPal")
    numbers(client, "pailpal.example", {n: 100 + n for n in range(1, 22)})
    store(client, "gsc", {"pailpal.example": search(list(range(1, 29)), queries=[("leeds bins", 30, 900, 2.1)],
                                                     prop="https://www.pailpal.example/")})

    one = client.get("/api/projects/bins/analytics").json()

    assert one["search"]["properties"] == ["https://www.pailpal.example/"] and one["search"]["clicks"] == sum(range(1, 29))
    assert one["search"]["weeks"]["clicks"] == sum(range(22, 29)) and one["search"]["weeks"]["previous_clicks"] == sum(range(15, 22))
    assert one["search"]["queries"][0]["query"] == "leeds bins" and one["why_no_search"] is None
    assert one["search"]["weekdays"]["enough"] is True and one["search"]["weekdays"]["days"] == 28
    assert one["weekdays"]["enough"] is True and one["weekdays"]["days"] == 21
    assert [r["weekday"] for r in one["weekdays"]["rows"]] == list(analytics.WEEKDAYS)
    assert sum(r["days"] for r in one["weekdays"]["rows"]) == 21 and all(r["average"] > 100 for r in one["weekdays"]["rows"])


def test_day_of_week_is_not_judged_on_under_two_weeks_of_numbers(client):
    project(client, "bins", ["pailpal.example"])
    numbers(client, "pailpal.example", {1: 500, 2: 480, 3: 510, 4: 700})

    one = client.get("/api/projects/bins/analytics").json()

    assert one["weekdays"]["enough"] is False and one["weekdays"]["days"] == 4


def test_unknown_and_retired_projects(client):
    project(client, "gone", ["gone.example.com"], name="Gone", status="retired")
    store(client, "posthog", {"gone.example.com": traffic({"search": 500})})

    missing = client.get("/api/projects/nope/analytics")
    retired = client.get("/api/projects/gone/analytics")
    whole = client.get("/api/analytics").json()

    assert missing.status_code == 404 and missing.json()["detail"] == "no project with the slug 'nope'"
    assert retired.status_code == 200 and retired.json()["views"] == 500        # its own page still shows its numbers
    assert whole["sites"] == [] and whole["totals"]["views"] is None            # but it is not part of the portfolio


# ---------------------------------------------------------------- small rules

@pytest.mark.parametrize("name, expected", [
    ("signup_completed", "conversion"), ("keynote_vote", "conversion"), ("offer_accepted", "conversion"),
    ("subscribed", "conversion"), ("unsubscribed", "action"), ("tab_viewed", "action"), ("postcode_searched", "action"),
])
def test_event_kind(name, expected):
    assert analytics.event_kind(name) == expected


def test_week_totals_need_two_full_weeks():
    days = [[f"2026-11-{n:02d}", n, n * 10, 5.0] for n in range(1, 14)]

    assert analytics.week_totals(days) is None
    assert analytics.week_totals(days + [["2026-11-14", 14, 140, 5.0]])["clicks"] == sum(range(8, 15))
