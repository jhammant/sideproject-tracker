"""Revenue against the target, families, archiving, the agent filling in details, rollouts and domain renewals."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import db  # noqa: E402
from app.collectors import pulse  # noqa: E402
from app.logic import agent as agent_logic, notify  # noqa: E402
from app.logic.util import shift  # noqa: E402
from test_api_support import client, connect, put_traffic, sql  # noqa: E402,F401


def put_revenue(test_client, slug: str, per_day: dict, source: str = "pulse") -> None:
    """per_day maps days-ago (1 = yesterday) to pounds."""
    conn = connect(test_client)
    project_id = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()["id"]
    for ago, value in per_day.items():
        db.put_project_metric(conn, project_id, shift(db.today(), -ago), "revenue_gbp", value, source)
    conn.commit()
    conn.close()


# ---- revenue ----

def test_non_finite_and_impractically_large_metrics_are_validation_errors(client):
    for raw in ("1e999", "-1e999", "1e308", "1000000000001"):
        response = client.post("/api/projects/pailpal/metrics", content=(
            '{"metric":"revenue_gbp","value":' + raw + '}'), headers={"Content-Type": "application/json"})

        assert response.status_code == 422, (raw, response.text)
        assert "value" in response.json()["detail"]


def test_extreme_legacy_measurements_cannot_break_overview_or_revenue(client):
    # Arrange: old databases and collector writes predate the request bounds.
    put_revenue(client, "pailpal", {1: 1e308})
    put_revenue(client, "minigame", {1: 1e308})

    # Act
    overview = client.get("/api/overview")
    revenue = client.get("/api/revenue")

    # Assert
    assert overview.status_code == 200, overview.text
    assert revenue.status_code == 200, revenue.text


def test_revenue_is_unknown_until_a_first_figure_arrives(client):
    # Act
    page = client.get("/api/revenue").json()

    # Assert: the target is unset, and nothing reads as zero pounds
    assert page["target_gbp"] is None
    assert page["known"] is False and page["last_30d"] is None and page["pct_of_target"] is None
    assert page["series"]["gbp"] == [None] * 90


def test_revenue_adds_up_by_site_family_and_against_the_target(client):
    client.post("/api/revenue/target", json={"monthly_gbp": 6000}).raise_for_status()
    # Arrange: PailPal earned £10 a day for the last 30 days and £5 a day in the 30 before
    client.patch("/api/projects/pailpal", json={"category": "Everyday utilities", "revenue_model": "ads"})
    put_revenue(client, "pailpal", {**{n: 10 for n in range(1, 31)}, **{n: 5 for n in range(31, 61)}})
    put_traffic(client, "pailpal.example", {n: 100 for n in range(1, 31)})

    # Act
    page = client.get("/api/revenue").json()
    site = next(p for p in page["projects"] if p["slug"] == "pailpal")
    overview = client.get("/api/overview").json()

    # Assert
    assert (page["last_30d"], page["previous_30d"]) == (300, 150)
    assert page["pct_of_target"] == 5.0 and page["gap_gbp"] == 5700 and page["per_day_now"] == 10
    assert (site["last_30d"], site["share_pct"], site["per_1000_visitors"], site["per_1000_days"]) == (300, 100.0, 100.0, 30)
    assert page["categories"][0] == {"category": "Everyday utilities", "projects": 1, "last_30d": 300,
                                     "month_to_date": site["month_to_date"]}
    assert overview["revenue"]["last_30d"] == 300 and "Everyday utilities" in overview["categories"]


def test_the_target_can_be_changed(client):
    # Act
    changed = client.post("/api/revenue/target", json={"monthly_gbp": 9000})

    # Assert
    assert changed.status_code == 200 and changed.json()["target_gbp"] == 9000
    assert client.get("/api/revenue").json()["target_gbp"] == 9000
    assert client.post("/api/revenue/target", json={"monthly_gbp": 0}).status_code == 422


def test_the_pulse_collector_splits_a_day_by_source_and_reads_recurring_revenue():
    # Arrange: what traffic-update writes, in pence
    revenue = {"adsense": {"currency": "gbp", "day": 864, "month": 9000, "sites": {"pailpal.example": 800, "termtally.example": 64}},
               "stripe": {"pailpal": {"day": {"gbp": 1200}, "month": {"gbp": 5000}, "mrr": {"gbp": 4500}, "subscriptions": 9}}}

    # Act
    sources = pulse.source_totals(revenue)
    recurring = pulse.recurring(revenue, "2026-11-19")

    # Assert
    assert sources == {"adsense": 8.64, "stripe:pailpal": 12.0}
    assert recurring == {"day": "2026-11-19", "gbp": 45.0, "subscriptions": 9, "accounts": {"pailpal": 45.0}}
    assert pulse.recurring({"adsense": {"currency": "gbp", "day": 1}}, "2026-11-19") is None


def test_the_weekly_message_sets_revenue_against_the_target():
    # Arrange
    headline = {"target_gbp": 6000.0, "last_30d": 412.1, "pct_of_target": 6.9, "not_connected": ["Stripe"],
                "failing": ["AdSense: oauth2.googleapis.com answered 400"]}

    # Act
    line = notify.target_line(headline)
    unknown = notify.target_line({**headline, "last_30d": None, "failing": []})

    # Assert
    assert line == "Revenue, last 30 days: £412.10 of £6,000 a month (6.9%) (Stripe not connected, AdSense not answering)"
    assert unknown == "Revenue: nothing recorded yet against £6,000 a month (Stripe not connected)"


# ---- families ----

def test_a_project_has_a_family_and_the_list_can_be_filtered_by_it(client):
    # Act
    client.patch("/api/projects/pailpal", json={"category": "Everyday utilities"})
    filed = client.get("/api/projects?category=everyday utilities").json()["projects"]
    row = next(p for p in client.get("/api/overview").json()["projects"] if p["slug"] == "pailpal")

    # Assert
    assert [p["slug"] for p in filed] == ["pailpal"]
    assert row["category"] == "Everyday utilities"


# ---- the agent filling in details ----

def test_the_agent_fills_in_what_is_empty_and_leaves_what_owner_set(client):
    # Arrange: the owner has set a tagline; the family and the launch date are empty
    client.patch("/api/projects/pailpal", json={"tagline": "Never miss bin day again"})
    run = client.post("/api/agent/runs", json={"engine": "test"}).json()

    # Act
    filled = client.post("/api/agent/projects/pailpal/fill", json={
        "fields": {"tagline": "Bin days, sorted", "category": "Everyday utilities", "description": "Bin day reminders by email."},
        "evidence": "From the home page.", "run_id": run["id"]}).json()
    project = client.get("/api/projects/pailpal").json()
    logged = client.get(f"/api/actions?run={run['id']}").json()["actions"]

    # Assert
    assert filled["filled"] == {"category": "Everyday utilities", "description": "Bin day reminders by email."}
    assert "already set by the owner" in filled["skipped"]["tagline"]
    assert project["project"]["tagline"] == "Never miss bin day again"
    assert project["filled_by_agent"] == ["category", "description"]
    assert len(logged) == 1 and logged[0]["status"] == "done" and logged[0]["title"].startswith("Filled in 2 details")
    assert logged[0]["result"] == "From the home page."


def test_the_agent_can_correct_its_own_answer_until_owner_edits_it(client):
    # Arrange
    fill = lambda value: client.post("/api/agent/projects/pailpal/fill",  # noqa: E731
                                     json={"fields": {"category": value}}).json()
    fill("Games and kids")

    # Act
    corrected = fill("Everyday utilities")
    client.patch("/api/projects/pailpal", json={"category": "Household"})          # the owner takes it over
    refused = fill("Business tools")

    # Assert
    assert corrected["filled"] == {"category": "Everyday utilities"}
    assert refused["filled"] == {} and "already set by the owner" in refused["skipped"]["category"]
    assert client.get("/api/projects/pailpal").json()["project"]["category"] == "Household"


def test_the_agent_cannot_fill_in_a_project_it_is_switched_off_for(client):
    # Arrange
    client.patch("/api/projects/pailpal", json={"agent_mode": "off"})

    # Act
    refused = client.post("/api/agent/projects/pailpal/fill", json={"fields": {"category": "Everyday utilities"}})
    listed = client.get("/api/agent/details").json()

    # Assert
    assert refused.status_code == 403
    assert "pailpal" not in [p["slug"] for p in listed["projects"]] and listed["agent_off"] >= 1


def test_details_missing_lists_the_gaps_and_what_is_known(client):
    # Act
    listed = client.get("/api/agent/details?limit=50").json()
    pailpal = next(p for p in listed["projects"] if p["slug"] == "pailpal")
    brief = client.get("/api/agent/brief").json()

    # Assert
    assert "category" in pailpal["missing"] and pailpal["fill"] == "POST /api/agent/projects/pailpal/fill"
    assert "pailpal.example" in pailpal["known"]["hosts"]
    assert "Everyday utilities" in listed["suggested_categories"]
    assert brief["details_missing"]["projects_with_gaps"] == listed["projects_with_gaps"]
    assert brief["revenue"]["target_gbp"] is None


# ---- rollouts ----

def test_rollouts_list_who_is_missing_each_pattern_with_analytics_first(client):
    # Arrange: the audit found no analytics tag on PailPal
    client.patch("/api/projects/pailpal/patterns/analytics", json={"manual_state": "no"})

    # Act
    rollouts = client.get("/api/rollouts").json()["rollouts"]
    brief = client.get("/api/agent/brief").json()["rollouts"]

    # Assert
    assert rollouts[0]["key"] == "analytics"
    assert [m["slug"] for m in rollouts[0]["missing"]] == ["pailpal"]
    assert brief[0]["key"] == "analytics" and brief[0]["missing"] == ["pailpal"]


# ---- archiving ----

def test_an_archived_project_keeps_its_history_and_leaves_the_working_lists(client):
    # Arrange
    put_traffic(client, "pailpal.example", {1: 50})

    # Act
    client.patch("/api/projects/pailpal", json={"status": "retired"})
    brief = client.get("/api/agent/brief").json()
    page = client.get("/api/projects/pailpal").json()

    # Assert
    assert "pailpal" not in [p["slug"] for p in brief["projects"]] + [p["slug"] for p in brief["others"]]
    assert page["project"]["status"] == "retired" and page["summary"]["visitors_7d"] == 50


# ---- domains from the Mac ----

def test_registered_domains_become_yearly_costs_with_their_renewal_date(client):
    # Arrange
    domains = [{"domain": "pailpal.example", "expires": "2027-01-15", "auto_renew": True, "renew_gbp": 7.11,
                "price_note": "US$9.00 a year, at 0.7900 on 2026-11-20"},
               {"domain": "iphoneneo.co.uk", "expires": "2027-03-03", "auto_renew": False}]

    # Act
    first = client.post("/api/ingest/mac", json={"domains": domains}).json()
    domains[0]["expires"] = "2028-01-15"
    second = client.post("/api/ingest/mac", json={"domains": domains}).json()
    costs = {c["item"]: c for c in sql(client, "SELECT c.*, p.slug FROM costs c LEFT JOIN projects p ON p.id = c.project_id")}

    # Assert
    assert first["domains"] == {"added": 1, "updated": 1} and second["domains"] == {"added": 0, "updated": 1}
    mine = costs["pailpal.example domain"]            # the row the owner typed earlier is kept and brought up to date
    assert (mine["slug"], mine["amount_gbp"], mine["period"], mine["renews_on"]) == ("pailpal", 7.11, "year", "2028-01-15")
    assert mine["note"].startswith("Route 53, renews by itself")
    spare = costs["Domain: iphoneneo.co.uk"]
    assert spare["slug"] is None and spare["amount_gbp"] == 0 and "AUTO-RENEW IS OFF" in spare["note"]


# ---- what the agent may spend, and where ----

def test_no_run_starts_once_the_weekly_budget_is_spent(client):
    # Arrange: a $5 week, and one run that cost $5.20
    client.post("/api/agent/budget", json={"weekly_usd": 5, "per_run_usd": 2})
    run = client.post("/api/agent/runs", json={"engine": "claude"}).json()
    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "cost_usd": 5.2, "turns": 61})

    # Act
    refused = client.post("/api/agent/runs", json={"engine": "claude"})
    budget = client.get("/api/agent/budget").json()
    client.post("/api/agent/budget", json={"weekly_usd": 20})
    allowed = client.post("/api/agent/runs", json={"engine": "claude"})

    # Assert
    assert refused.status_code == 409 and "budget" in refused.json()["detail"]
    assert (budget["spent_week_usd"], budget["remaining_usd"], budget["allowed"], budget["turns_week"]) == (5.2, 0, False, 61)
    assert allowed.status_code == 201


def test_clearing_the_budget_turns_model_runs_off(client):
    client.post("/api/agent/budget", json={"weekly_usd": None, "per_run_usd": None}).raise_for_status()

    budget = client.get("/api/agent/budget").json()
    assert client.post("/api/agent/runs", json={}).status_code == 409

    # Assert
    assert budget["weekly_usd"] is None and budget["remaining_usd"] is None and budget["allowed"] is False


def test_an_earning_only_agent_sees_and_touches_only_projects_that_earn(client):
    # Arrange: in the fixture only PailPal has a revenue model (ads)
    client.post("/api/agent/scope", json={"focus": "earning"})

    # Act
    brief = client.get("/api/agent/brief").json()
    outside = client.post("/api/actions", json={"project": "minigame", "title": "Add a sitemap", "status": "done"})
    by_owner = client.post("/api/actions", json={"project": "minigame", "title": "Add a sitemap", "author": "owner"})
    fill = client.post("/api/agent/projects/minigame/fill", json={"fields": {"category": "Games and kids"}})
    inside = client.post("/api/actions", json={"project": "pailpal", "title": "Check ads.txt", "status": "done"})

    # Assert
    assert [p["slug"] for p in brief["projects"]] == ["pailpal"] and brief["others"] == []
    assert brief["scope"]["focus"] == "earning" and brief["scope"]["out_of_scope"] >= 2
    assert outside.status_code == 403 and "scope" in outside.json()["detail"]
    assert fill.status_code == 403 and by_owner.status_code == 201 and inside.status_code == 201


def test_revenue_per_visitor_only_counts_days_that_have_both_numbers(client):
    # Arrange: a month of revenue, but visitors have only been counted for the last three days
    client.patch("/api/projects/pailpal", json={"revenue_model": "ads"})
    put_revenue(client, "pailpal", {n: 10 for n in range(1, 31)})
    put_traffic(client, "pailpal.example", {1: 100, 2: 100, 3: 100})

    # Act
    site = next(p for p in client.get("/api/revenue").json()["projects"] if p["slug"] == "pailpal")

    # Assert: three days is too few to state a rate, and a month of money is not divided by three days of people
    assert site["last_30d"] == 300 and site["per_1000_visitors"] is None


# ---- is it working? ----

def test_the_scorecard_says_plainly_when_nothing_has_shipped(client):
    # Arrange: the agent ran, spent money and proposed something, but nothing public changed
    run = client.post("/api/agent/runs", json={"engine": "claude"}).json()
    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "cost_usd": 1.5, "turns": 20})
    client.post("/api/actions", json={"project": "pailpal", "title": "Add an ad unit", "kind": "monetise", "run_id": run["id"]})

    # Act
    card = client.get("/api/scorecard").json()
    this_week = card["weeks"][0]

    # Assert
    assert (this_week["agent_cost_usd"], this_week["agent_runs"], this_week["shipped"], this_week["proposed"]) == (1.5, 1, 0, 1)
    assert this_week["complete"] is False and this_week["revenue_change_pct"] is None
    assert card["verdict"].startswith("Nothing public has been changed yet") and "bottleneck" in card["verdict"]
    assert card["stuck"]["proposals_open"] == 1


def test_the_scorecard_counts_a_shipped_change_and_waits_for_it_to_be_read(client):
    # Arrange
    client.post("/api/actions", json={"project": "pailpal", "title": "Shorter titles", "kind": "seo", "status": "done"})

    # Act
    card = client.get("/api/scorecard").json()

    # Assert
    assert card["weeks"][0]["shipped"] == 1 and card["agent"]["shipped"] == 1
    assert "none has been read against its metric yet" in card["verdict"]


# ---- paying customers ----

def test_the_paid_funnel_names_the_first_step_in_the_way_of_each_paid_product(client):
    # Arrange: a subscription product that is measured and has a price, with a checkout nobody has proven
    client.post("/api/projects", json={"name": "Paid Thing", "slug": "paid-thing", "kind": "product", "revenue_model": "subscriptions"})
    for key, state in (("analytics", "yes"), ("pricing_page", "yes"), ("stripe", "yes")):
        client.patch(f"/api/projects/paid-thing/patterns/{key}", json={"manual_state": state})

    # Act
    paid = client.get("/api/revenue").json()["paid"]
    row = next(r for r in paid["funnel"] if r["slug"] == "paid-thing")
    brief = client.get("/api/agent/brief").json()

    # Assert: the ad site is not in the funnel, and an unproven payment is the blocker, not a pass
    assert "pailpal" not in [r["slug"] for r in paid["funnel"]]
    assert row["next_step"]["key"] == "stripe_live" and row["next_step"]["state"] == "unknown"
    assert row["in_place"] == 3 and row["revenue_30d"] is None
    assert [p["slug"] for p in brief["projects"]][0] == "paid-thing"             # paid products before ad sites


def test_the_weekly_message_is_built_once_a_week_of_revenue_is_known():
    # Arrange: a week with revenue (BT-645: the 7-day total used to overwrite the headline, so the
    # Monday summary crashed with "'float' object is not subscriptable" and the job got HTTP 500)
    review = {"week": {"to": "2026-11-23"}, "projects": [],
              "totals": {"visitors_7d": 250, "visitors_change_pct": None, "revenue_7d": 12.5,
                         "tasks_done": 0, "actions_done": 0, "experiments_ended": 0}}
    headline = {"target_gbp": 6000.0, "last_30d": 412.1, "pct_of_target": 6.9, "not_connected": [], "failing": []}

    # Act
    text = notify.weekly_text(review, 0, headline)

    # Assert
    assert "Visitors 250 · Revenue £12.50" in text
    assert "Revenue, last 30 days: £412.10 of £6,000 a month (6.9%)" in text


def test_recorded_revenue_without_a_target_on_overview_and_revenue(client):
    put_revenue(client, "pailpal", {1: 12.50})

    overview = client.get("/api/overview").json()["revenue"]
    revenue = client.get("/api/revenue").json()

    for headline in (overview, revenue):
        assert headline["last_30d"] == 12.50
        assert all(headline[k] is None for k in ("target_gbp", "pct_of_target", "gap_gbp", "per_day_needed"))
    assert notify.target_line(overview).startswith("Revenue, last 30 days: £12.50")
    assert " of £" not in notify.target_line(overview)


def test_saved_target_and_explicit_clear_override_environment(client, monkeypatch):
    from app import config
    monkeypatch.setenv("SP_TARGET_MONTHLY", "1250.50")
    monkeypatch.setattr(config, "TARGET_MONTHLY", config.monthly_target())

    assert client.get("/api/revenue").json()["target_gbp"] == 1250.50
    assert client.post("/api/revenue/target", json={"monthly_gbp": 500}).json()["target_gbp"] == 500
    assert client.post("/api/revenue/target", json={"monthly_gbp": None}).json()["target_gbp"] is None
    assert client.get("/api/overview").json()["revenue"]["target_gbp"] is None


def test_valid_measurements_can_sum_above_the_individual_limit(client):
    amount = 600_000_000_000
    put_revenue(client, "pailpal", {1: amount, 2: amount}, "manual")
    put_revenue(client, "minigame", {1: amount}, "manual")

    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()

    assert page["last_30d"] == overview["totals"]["revenue_30d"] == amount * 3
    assert page["series"]["gbp"][-1] == amount * 2
    assert next(row for row in page["projects"] if row["slug"] == "pailpal")["last_30d"] == amount * 2
    assert page["sources"] == [{"source": "typed in by hand", "gbp": amount * 3}]


def test_invalid_legacy_revenue_does_not_swallow_a_valid_day_or_project(client):
    put_revenue(client, "pailpal", {1: 1e308, 2: 10}, "manual")
    put_revenue(client, "minigame", {2: 1e308}, "manual")

    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()

    assert page["last_30d"] == overview["totals"]["revenue_30d"] == 10
    assert page["series"]["gbp"][-2:] == [10, None]
    assert page["sources"] == [{"source": "typed in by hand", "gbp": 10}]


def test_overflowing_legacy_costs_leave_the_known_monthly_cost_intact(client):
    for _ in range(2):
        sql(client, "INSERT INTO costs(project_id,item,amount_gbp,period) "
                    "SELECT id,'invalid',1e308,'month' FROM projects WHERE slug='pailpal'")

    overview = client.get("/api/overview").json()
    page = client.get("/api/revenue").json()

    assert overview["totals"]["monthly_cost"] == page["monthly_cost"] == 1
    assert next(p for p in page["projects"] if p["slug"] == "pailpal")["monthly_cost"] == 1


def test_daily_traffic_totals_include_only_valid_host_measurements(client):
    amount = 600_000_000_000
    put_traffic(client, "pailpal.example", {1: amount, 2: 5})
    put_traffic(client, "pailpal.app", {1: amount, 2: 1e308})

    project = client.get("/api/projects/pailpal").json()

    assert project["summary"]["visitors_7d"] == 2 * amount + 5
    assert project["metrics"]["series"]["visitors"][-3:-1] == [5, 2 * amount]


# ---- fractions of a penny, and figures no total can hold ----

@pytest.mark.parametrize("each, expected", [(0.004, 0.04), (0.006, 0.06)])
def test_totals_over_projects_neither_lose_nor_inflate_fractions_of_a_penny(client, each, expected):
    # Arrange: ten sites in one family, each earning part of a penny
    for n in range(10):
        client.post("/api/projects", json={"name": f"Tiny {n}", "category": "Tiny", "status": "live",
                                           "revenue_model": "subscriptions"}).raise_for_status()
        put_revenue(client, f"tiny-{n}", {1: each})

    # Act
    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()
    review = client.get("/api/review/weekly").json()

    # Assert
    [family] = [f for f in page["categories"] if f["category"] == "Tiny"]
    assert (family["projects"], family["last_30d"]) == (10, expected)
    assert page["paid"]["last_30d"] == page["last_30d"] == expected
    assert overview["totals"]["revenue_30d"] == review["totals"]["revenue_7d"] == expected


def test_a_legacy_revenue_figure_too_large_to_add_up_leaves_analytics_working(client):
    # Arrange: rows from before the bounds, on days that also have visitors, beside one real figure
    put_revenue(client, "pailpal", {1: 1e308, 2: 1e308, 3: 5})
    put_traffic(client, "pailpal.example", {ago: 100 for ago in range(1, 8)})

    # Act
    portfolio = client.get("/api/analytics")
    project = client.get("/api/projects/pailpal/analytics")

    # Assert
    assert portfolio.status_code == project.status_code == 200
    [row] = [r for r in portfolio.json()["revenue"] if r["project"] == "pailpal"]
    assert row["revenue"] == row["revenue_30d"] == 5


def test_the_weekly_message_says_cost_unknown_when_last_weeks_charges_overflowed(client):
    # Arrange: two old charges that no total can hold, in the last complete week
    monday = agent_logic.week_start(db.today())
    for _ in range(2):
        sql(client, "INSERT INTO agent_runs(started_at, finished_at, ok, cost_usd) VALUES(?, ?, 1, 1e308)",
            (shift(monday, -3) + "T09:00:00Z", shift(monday, -3) + "T10:00:00Z"))

    # Act
    card = client.get("/api/scorecard").json()

    # Assert
    assert card["weeks"][1]["agent_cost_usd"] is None and card["weeks"][1]["unpriced_runs"] == 0
    assert notify.agent_line(card).startswith("Agent last week: cost unknown over 2 runs")


@pytest.mark.parametrize("amounts, expected", [
    ({"pailpal": 0.006, "minigame": 0.006}, {"pailpal": 50.0, "minigame": 50.0}),
    ({"pailpal": 0.1, "minigame": 0.2, "third": -0.3}, {"pailpal": None, "minigame": None, "third": None}),
    ({"pailpal": 0.004, "minigame": 0.006}, {"pailpal": 40.0, "minigame": 60.0}),
])
def test_shares_come_from_the_unrounded_amounts_and_only_when_there_is_a_total_to_share(client, amounts, expected):
    client.post("/api/projects", json={"name": "Third", "slug": "third", "status": "live"}).raise_for_status()
    for slug, gbp in amounts.items():
        put_revenue(client, slug, {1: gbp})

    rows = client.get("/api/revenue").json()["projects"]

    assert {r["slug"]: r["share_pct"] for r in rows if r["slug"] in expected} == expected


@pytest.mark.parametrize("on_product, on_no_project, ads, paid", [
    (50, -30, 0, 20), (50, -30, 7, 20), (50, 30, 7, 80), (0, -30, 7, -30),
])
def test_payments_and_refunds_on_no_project_are_never_shown_as_ad_money(client, on_product, on_no_project, ads, paid):
    client.post("/api/projects", json={"name": "Seller", "slug": "seller", "status": "live",
                                       "revenue_model": "subscriptions"}).raise_for_status()
    put_revenue(client, "seller", {1: on_product})
    put_revenue(client, "pailpal", {1: ads})
    entry = {"input_count": 3, "attributed_gbp": on_product + ads, "unattributed_gbp": on_no_project,
             "unattributed": {"stripe:SHARED:unattributed": on_no_project},
             "sources": {"stripe:SHARED": on_product + on_no_project, "adsense": ads}}
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_revenue', ?)",
        (json.dumps({shift(db.today(), -1): entry}),))

    page = client.get("/api/revenue").json()

    assert page["last_30d"] == on_product + on_no_project + ads
    assert (page["paid"]["last_30d"], page["paid"]["ads_last_30d"]) == (paid, ads)


@pytest.mark.parametrize("stripe, attributed, on_no_project, ads, expected", [
    (30, 0, 30, 0, (80, 80, 0)),                     # typed on the product, and a payment on no project
    (-10, 0, -10, 0, (40, 40, 0)),
    (30, 7, 30, 7, (87, 80, 7)),
    (30, 30, 0, 0, (50, 50, 0)),                     # the typed figure replaced the payment the feed had there
    (30, 37, 0, 7, (57, 50, 7)),
])
def test_money_typed_in_by_hand_and_payments_on_no_project_are_both_paid(
        client, stripe, attributed, on_no_project, ads, expected):
    client.post("/api/projects", json={"name": "Seller", "slug": "seller", "status": "live",
                                       "revenue_model": "subscriptions"}).raise_for_status()
    put_revenue(client, "seller", {1: 50}, source="manual")
    put_revenue(client, "pailpal", {1: ads})
    entry = {"input_count": 3, "attributed_gbp": attributed, "unattributed_gbp": on_no_project,
             "unattributed": {"stripe:SHARED:unattributed": on_no_project} if on_no_project else {},
             "sources": {"stripe:SHARED": stripe, "adsense": ads}}
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_revenue', ?)",
        (json.dumps({shift(db.today(), -1): entry}),))

    page = client.get("/api/revenue").json()

    assert (page["last_30d"], page["paid"]["last_30d"], page["paid"]["ads_last_30d"]) == expected
