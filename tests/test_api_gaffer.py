"""The follow-up build (22 Nov 2026): Gaffer's name, proposals at £0 kept as `needs_budget`, the Spend page and its
Discord posts, the model panel, visits by utm_campaign, and the money lock (no budget above £0 and no spending
approval without the owner's key)."""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, sql  # noqa: E402,F401
from test_api_spend import AD, OWNER, KEY, approve, item_now, owner_sets_caps, owner_sets_envelope  # noqa: E402

from app import analytics_store, config, db  # noqa: E402
from app.collectors import breakdown  # noqa: E402
from app.logic import notify, panels  # noqa: E402
from app.logic.util import shift  # noqa: E402

BIG = 10_000


@pytest.fixture
def keyed(monkeypatch):
    """SP_OWNER_KEY is configured: the owner can set budgets and approve spending (with their key)."""
    monkeypatch.setattr(config, "OWNER_KEY", KEY)


@pytest.fixture
def no_key(monkeypatch):
    """SP_OWNER_KEY is not configured (as on homeserver today)."""
    monkeypatch.setattr(config, "OWNER_KEY", "")


@pytest.fixture
def posts(monkeypatch):
    """Every Discord post the app makes, in order, with the username it goes out under (no network)."""
    sent = []
    monkeypatch.setattr(notify, "post", lambda text: sent.append((str(text), getattr(text, "username", None))) or True)
    return sent


def propose(test_client, amount: float, slug: str = "pailpal", **changes):
    return test_client.post(f"/api/projects/{slug}/spend", json={**AD, "amount_gbp": amount, **changes})


def spending_allowed(test_client, launch=BIG, drawdown=BIG, slug="pailpal"):
    owner_sets_caps(test_client, BIG, BIG)
    owner_sets_envelope(test_client, launch, drawdown, slug)


def view(engine, lines, role="forecast", model="", **extra):
    return {"engine": engine, "model": model, "role": role,
            "lines": {name: {"low": low, "expected": expected, "high": high}
                      for name, (low, expected, high) in lines.items()}, **extra}


def store_panel(test_client, subject="decision:pailpal", views=None, **extra):
    views = views or [view("claude", {"visits": (80, 100, 150), "signups": (5, 10, 20)}, model="opus"),
                      view("codex", {"visits": (200, 400, 600), "signups": (8, 12, 16)}),
                      view("kimi", {"visits": (150, 200, 300), "signups": (6, 9, 14)}),
                      view("deepseek", {"visits": (20, 50, 90), "signups": (0, 1, 3)}, role="premortem",
                           why="nobody searches for it")]
    return test_client.post("/api/panels", json={"subject": subject, "question": "What does £50 of search ads buy?",
                                                  "views": views, "skipped": [{"engine": "gemini", "why": "no key"}],
                                                  "data_pack": {"visitors_7d": 812}, **extra})


# ---- needs a budget ----

def test_a_complete_proposal_at_zero_budget_is_kept_as_needs_budget_with_the_reason(client, no_key, posts):
    # Arrange: every budget and cap at £0 (spending off)

    # Act
    made = propose(client, 42.5)

    # Assert
    body = made.json()
    assert made.status_code == 201 and body["needs_budget"] is True and body["action"] is None
    assert body["item"]["status"] == "needs_budget" and body["item"]["approved_gbp"] is None
    assert {s["cap"]: s["short_gbp"] for s in body["item"]["budget_short"]} == {
        "launch_budget": 42.5, "max_drawdown": 42.5, "portfolio_drawdown": 42.5, "portfolio_month": 42.5}
    assert "short by £42.50 under the launch budget (not set (£0))" in body["why"]
    assert body["item"]["business_case"]["kind"] == "return" and body["item"]["plan_md"]
    assert body["spend"]["needs_budget"]["id"] == body["item"]["id"] and body["spend"]["committed_gbp"] == 0


def test_no_approval_action_exists_while_a_proposal_needs_a_budget(client, keyed):
    # Arrange
    made = propose(client, 30).json()

    # Act
    actions = client.get("/api/actions").json()["actions"]
    page = client.get("/api/projects/pailpal/spend").json()
    portfolio = client.get("/api/spend").json()
    paused = client.post(f"/api/spend/{made['item']['id']}/pause")
    reading = client.post(f"/api/spend/{made['item']['id']}/log", json={"kind": "reading", "visits": 3})

    # Assert
    assert actions == [] and made["item"]["action_id"] is None
    assert page["waiting_for_owner"] == [] and portfolio["waiting_for_owner"] == []
    assert portfolio["projects"][0]["needs_budget_items"] == 1 and portfolio["needs_budget_gbp"] == 30
    assert paused.status_code == 409 and "needs budget" in paused.json()["detail"]
    assert reading.status_code == 409


def test_a_waiting_proposal_goes_to_owner_once_a_budget_he_raises_makes_room(client, keyed, posts):
    # Arrange: the caps are set, the site's budget is not
    owner_sets_caps(client, BIG, BIG)
    made = propose(client, 42.5).json()

    # Act: the owner sets the site's budget (their request, approved with their key), then the page is read
    owner_sets_envelope(client, 100, 100)
    item = item_now(client, made["item"]["id"])
    action = client.get(f"/api/actions?project=pailpal&status=proposed").json()["actions"]

    # Assert
    assert made["needs_budget"] is True
    assert item["status"] == "proposed" and item["budget_short"] == [] and item["committed_gbp"] == 42.5
    assert len(action) == 1 and action[0]["id"] == item["action_id"] and action[0]["kind"] == "spend"
    assert "£42.50" in action[0]["title"] and f"trial #{item['id']}" in action[0]["title"]
    assert "Approving binds this" in action[0]["detail"] and "| Line | Plan | Basis |" in action[0]["detail"]
    assert any(e["what"].startswith("A budget fits now") for e in item["log"])
    approve(client, item["action_id"])
    assert item_now(client, item["id"])["approved_gbp"] == 42.5


def test_a_waiting_proposal_still_too_big_stays_waiting(client, keyed):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    made = propose(client, 80).json()

    # Act
    owner_sets_envelope(client, 50, 50)
    item = item_now(client, made["item"]["id"])

    # Assert
    assert item["status"] == "needs_budget" and item["action_id"] is None
    assert [(s["cap"], s["short_gbp"], s["left_gbp"]) for s in item["budget_short"]] == [
        ("launch_budget", 30, 50), ("max_drawdown", 30, 50)]                              # what is short now
    assert [(s["cap"], s["short_gbp"]) for s in item["budget_short_then"]] == [("launch_budget", 80),
                                                                              ("max_drawdown", 80)]   # when proposed


def test_a_newer_proposal_supersedes_the_one_waiting_for_a_budget(client, keyed):
    # Arrange
    older = propose(client, 40).json()

    # Act
    newer = propose(client, 25, what="Search ads, smaller").json()
    owner_sets_caps(client, BIG, BIG)
    owner_sets_envelope(client, 100, 100)
    page = client.get("/api/projects/pailpal/spend").json()

    # Assert
    first, second = item_now(client, older["item"]["id"]), item_now(client, newer["item"]["id"])
    assert first["status"] == "superseded" and first["superseded_by"] == second["id"] and first["action_id"] is None
    assert "Replaced by a newer proposal" in first["note"]
    assert second["status"] == "proposed" and second["action_id"]
    assert [w["item_id"] for w in page["waiting_for_owner"]] == [second["id"]]


def test_a_proposal_that_fits_also_supersedes_the_one_waiting(client, keyed):
    # Arrange: a proposal too big for the budget waits
    spending_allowed(client, launch=50, drawdown=50)
    waiting = propose(client, 80).json()

    # Act
    fits = propose(client, 40).json()

    # Assert
    assert waiting["needs_budget"] is True and fits["needs_budget"] is False
    assert item_now(client, waiting["item"]["id"])["status"] == "superseded"


def test_one_live_trial_per_site_still_holds_for_a_proposal_that_needs_a_budget(client, keyed):
    # Arrange: an open trial on the site
    spending_allowed(client, launch=100, drawdown=100)
    open_one = propose(client, 60).json()

    # Act
    second = propose(client, 500)

    # Assert
    assert open_one["needs_budget"] is False
    assert second.status_code == 409 and "one trial per site" in second.json()["detail"]


def test_a_frozen_site_refuses_proposals_rather_than_keeping_them(client, keyed):
    # Arrange: a spend the owner never approved freezes the site
    spending_allowed(client)
    made = propose(client, 10).json()
    client.post(f"/api/spend/{made['item']['id']}/stop")
    client.post(f"/api/spend/{made['item']['id']}/actual", json={"actual_gbp": 5, "evidence": "Ads dashboard"})

    # Act
    refused = propose(client, 10)

    # Assert
    assert refused.status_code == 409 and "frozen" in refused.json()["detail"]


def test_a_new_proposal_and_a_needs_budget_item_post_to_discord_once_as_gaffer(client, keyed, posts):
    # Arrange
    made = propose(client, 42.5).json()
    item_id = made["item"]["id"]

    # Act: the pages are read again and again; then a budget makes room
    for _ in range(3):
        client.get("/api/spend")
        client.get("/api/spend/items")
    owner_sets_caps(client, BIG, BIG)
    owner_sets_envelope(client, 100, 100)
    for _ in range(3):
        client.get("/api/projects/pailpal/spend")

    # Assert
    about = [(text, name) for text, name in posts if f"trial #{item_id}," in text]
    assert len(about) == 2                                        # once waiting for a budget, once for approval
    (waiting, waiting_as), (asked, asked_as) = about
    assert waiting.startswith("**Needs a budget** · PailPal") and "short by £42.50" in waiting
    assert asked.startswith("**Waiting for approval** · PailPal") and "£42.50 with Google Ads" in asked
    assert waiting_as == asked_as == "Gaffer · PailPal"
    assert waiting.endswith(f"\nhttps://sideprojects.labs.example/#/spend/{item_id}")
    assert "\n" not in waiting.split("\nhttps://")[0]               # one line plus the link


# ---- the Spend page ----

def test_the_spend_page_groups_every_sites_items_with_their_figures(client, keyed):
    # Arrange: one proposal waiting for approval on PailPal, one waiting for a budget on Mini Game
    spending_allowed(client)
    waiting = propose(client, 30).json()
    parked = propose(client, 20, slug="minigame").json()

    # Act
    page = client.get("/api/spend/items").json()
    one = client.get(f"/api/spend/{parked['item']['id']}").json()
    missing = client.get("/api/spend/99999")

    # Assert
    groups = {g["key"]: g for g in page["groups"]}
    assert [g["key"] for g in page["groups"]] == ["needs_budget", "waiting", "live", "review", "closed"]
    assert [i["id"] for i in groups["needs_budget"]["items"]] == [parked["item"]["id"]]
    assert [i["id"] for i in groups["waiting"]["items"]] == [waiting["item"]["id"]]
    assert groups["waiting"]["items"][0]["site"]["headroom_gbp"] == BIG - 30
    assert groups["needs_budget"]["items"][0]["site"]["agent_name"] == "Gaffer · Mini Game"
    assert page["portfolio"]["settings"]["portfolio_monthly_cap_gbp"] == BIG and page["key_configured"] is True
    assert one["group"] == "needs_budget" and one["site"]["why_not"].startswith("spending is off for Mini Game")
    assert missing.status_code == 404


def test_the_console_serves_the_spend_page_module(client):
    # Arrange
    static = Path(__file__).resolve().parents[1] / "static"

    # Act
    page = (static / "js" / "pages" / "spend.js").read_text()
    shell = (static / "js" / "app.js").read_text()

    # Assert
    assert "/api/spend/items" in page and "export async function render" in page
    assert "pages/spend.js" in shell and "^\\/spend" in shell


# ---- the model panel ----

def test_a_panel_is_stored_with_its_combined_figures_worked_out_here(client):
    # Arrange / Act
    made = store_panel(client, combined={"visits": {"median": 1}}, diversity="high", engine_order=["x"])

    # Assert
    panel = made.json()
    assert made.status_code == 201 and panel["subject"] == "decision:pailpal" and panel["project"] == "pailpal"
    visits = panel["combined"]["visits"]
    assert (visits["median"], visits["low"], visits["high"], visits["views"]) == (200, 100, 400, 3)
    assert visits["spread"] == 4.0 and visits["disagree"] is True
    assert (visits["range_low"], visits["range_high"], visits["premortem"]) == (80, 600, 50)
    signups = panel["combined"]["signups"]
    assert (signups["median"], signups["spread"], signups["disagree"]) == (10, round(12 / 9, 3), False)
    assert panel["diversity"] == "high" and panel["engines"] == ["claude", "codex", "deepseek", "kimi"]
    assert panel["skipped"] == [{"engine": "gemini", "why": "no key"}] and panel["disagree"] == ["visits"]
    assert panel["recomputed"] == ["combined", "diversity"] and panel["ignored_fields"] == ["engine_order"]
    assert client.get(f"/api/panels/{panel['id']}").json()["data_pack"] == {"visitors_7d": 812}


def test_the_runners_panel_is_stored_as_agent_panel_py_sends_it(client):
    # Arrange: the body agent/panel.py builds (body_of): blind views have the role "view", the pre-mortem says
    # why_it_failed, and it sends its own combined figures, the line descriptions, dropped views and unpriced engines
    run = client.post("/api/agent/runs", json={"engine": "claude"}).json()
    line = {"visits": {"low": 50, "expected": 90, "high": 140, "key_assumption": "30p a click",
                       "would_change_mind": "a higher price"}}
    body = {"subject": "decision:pailpal", "project": "pailpal", "question": "What would £30 buy?",
            "lines": [{"name": "visits", "about": "visits over the window (a count)"}],
            "views": [{"engine": "claude", "model": "claude-opus-5-5", "role": "view", "lines": line,
                       "cost_usd": 0.05, "seconds": 20.5},
                      {"engine": "claude", "model": "claude-sonnet-5", "role": "view",
                       "lines": {"visits": {"low": 100, "expected": 300, "high": 500}}, "cost_usd": 0.02,
                       "seconds": 9},
                      {"engine": "claude", "model": "claude-haiku-5", "role": "premortem",
                       "why_it_failed": "the ads ran at night", "lines": {"visits": {"low": 5, "expected": 10,
                                                                                    "high": 30}},
                       "cost_usd": 0.01, "seconds": 4}],
            "combined": {"visits": {"median": 195}}, "diversity": "low",
            "skipped": [{"engine": "codex", "why": "no credential"}],
            "dropped": [{"engine": "kimi", "model": "k2", "role": "view", "why": "timed out after 240 s"}],
            "cost_usd": 0.08, "unpriced": [], "run_id": run["id"], "data_pack": {"visitors_7d": 812}}

    # Act
    made = client.post("/api/panels", json=body)
    scored = client.post(f"/api/panels/{made.json()['id']}/score",
                         json={"actuals": {"visits": 100}, "evidence": "PostHog, trial-4, 23-29 Nov"})

    # Assert
    panel = made.json()
    assert made.status_code == 201 and [v["role"] for v in panel["views"]] == ["forecast", "forecast", "premortem"]
    assert panel["views"][2]["why"] == "the ads ran at night" and panel["views"][0]["lines"]["visits"][
        "key_assumption"] == "30p a click"
    assert panel["combined"]["visits"]["median"] == 195 and panel["combined"]["visits"]["disagree"] is True
    assert panel["combined"]["visits"]["premortem"] == 10 and panel["diversity"] == "low"
    assert panel["skipped"] == [{"engine": "codex", "why": "no credential"},
                                {"engine": "kimi (k2)", "why": "dropped: timed out after 240 s"}]
    assert panel["ignored_fields"] == ["lines", "unpriced"] and panel["cost_usd"] == 0.08
    assert scored.status_code == 200
    assert scored.json()["panel"]["scores"]["evidence"][0]["evidence"] == "PostHog, trial-4, 23-29 Nov"


def test_two_models_of_one_engine_are_low_diversity_and_a_bad_view_is_named(client):
    # Arrange
    same = [view("claude", {"visits": (1, 2, 3)}, model="opus"), view("claude", {"visits": (1, 2, 4)}, model="sonnet")]
    bad = [view("claude", {"visits": (1, 2, 3)}), {"engine": "codex", "lines": {"visits": {"low": 1}}}]

    # Act
    low = store_panel(client, views=same)
    refused = store_panel(client, views=bad, subject="nonsense")

    # Assert
    assert low.json()["diversity"] == "low"
    assert refused.status_code == 422
    assert "subject:" in refused.json()["detail"] and "views[1].lines.visits: needs low, expected and high" in \
        refused.json()["detail"]


def test_models_disagree_when_high_over_low_is_more_than_three(client):
    # Arrange: exactly 3x is not "disagree"; 3.5x is; a zero beside a positive figure is
    views = [view("claude", {"at_three": (1, 10, 20), "above": (1, 10, 20), "zero": (0, 0, 1)}),
             view("codex", {"at_three": (1, 30, 40), "above": (1, 35, 40), "zero": (0, 2, 5)})]

    # Act
    panel = store_panel(client, views=views).json()

    # Assert
    assert [panel["combined"][k]["disagree"] for k in ("at_three", "above", "zero")] == [False, True, True]
    assert panel["disagree"] == ["above", "zero"]
    assert "**models disagree**" in panel["table_md"] and "Models disagree (high / low above 3x) on: above, zero" in \
        panel["table_md"]


def test_scoring_works_out_each_views_absolute_log_ratio_and_skips_lines_without_an_actual(client):
    # Arrange
    panel = store_panel(client).json()

    # Act
    scored = client.post(f"/api/panels/{panel['id']}/score", json={"actuals": {"visits": 200, "signups": None,
                                                                              "made_up": 3}})

    # Assert
    body = scored.json()
    views = body["panel"]["scores"]["views"]
    assert scored.status_code == 200 and body["scored"] == ["visits"] and body["unknown_lines"] == ["made_up"]
    assert views[0]["lines"]["visits"]["error"] == round(math.log(2), 4)        # claude said 100: half
    assert views[1]["lines"]["visits"]["error"] == round(math.log(2), 4)        # codex said 400: double
    assert views[2]["lines"]["visits"]["error"] == 0                            # kimi said 200
    assert "signups" not in views[0]["lines"] and views[0]["scored_lines"] == 1
    assert body["panel"]["scores"]["median"]["lines"]["visits"]["error"] == 0


def test_a_zero_is_scored_with_one_added_to_both_figures(client):
    # Arrange
    panel = store_panel(client).json()

    # Act
    body = client.post(f"/api/panels/{panel['id']}/score", json={"actuals": {"signups": 0}}).json()

    # Assert
    line = body["panel"]["scores"]["views"][0]["lines"]["signups"]
    assert line == {"expected": 10, "actual": 0, "error": round(math.log(11), 4), "smoothed": True}


def test_the_track_record_is_each_engines_mean_error_and_count(client):
    # Arrange: two panels scored
    first = store_panel(client).json()
    second = store_panel(client, subject="forecast:pailpal:2026-12").json()
    client.post(f"/api/panels/{first['id']}/score", json={"actuals": {"visits": 200, "signups": 10}})
    client.post(f"/api/panels/{second['id']}/score", json={"actuals": {"visits": 100}})

    # Act
    record = client.get("/api/panels/track-record").json()

    # Assert
    engines = {e["engine"]: e for e in record["engines"]}
    claude = [math.log(100 / 200), 0.0, 0.0]                                     # visits, signups, visits again
    codex = [math.log(400 / 200), math.log(12 / 10), math.log(400 / 100)]
    assert engines["claude"]["count"] == 3 and engines["claude"]["panels"] == 2
    assert engines["claude"]["mean_error"] == round(sum(abs(x) for x in claude) / 3, 4)
    assert engines["codex"]["mean_error"] == round(sum(abs(x) for x in codex) / 3, 4)
    assert record["engines"][0]["engine"] == "claude"                            # most accurate first
    assert [p["engine"] for p in record["premortem"]] == ["deepseek"] and "deepseek" not in engines
    assert record["panels_scored"] == 2 and record["panel_median"]["count"] == 3


def test_panels_are_listed_by_subject_and_a_spend_item_finds_the_one_it_rests_on(client, keyed):
    # Arrange
    spending_allowed(client)
    panel = store_panel(client).json()
    made = propose(client, 30, panel_id=panel["id"]).json()

    # Act
    by_decision = client.get("/api/panels?subject=decision:pailpal").json()["panels"]
    by_item = client.get(f"/api/panels?subject=spend:{made['item']['id']}").json()["panels"]
    action = client.get("/api/actions?project=pailpal&status=proposed").json()["actions"][0]
    page = client.get(f"/api/spend/{made['item']['id']}").json()

    # Assert
    assert [p["id"] for p in by_decision] == [p["id"] for p in by_item] == [panel["id"]]
    assert by_item[0]["item_id"] == made["item"]["id"] and made["item"]["panel_id"] == panel["id"]
    assert f"**Model panel #{panel['id']}**" in action["detail"] and "**models disagree**" in action["detail"]
    assert page["panel"]["disagree"] == ["visits"] and "| visits |" in page["panel"]["table_md"]


def test_a_proposal_naming_a_panel_that_does_not_exist_is_refused(client, keyed):
    # Arrange
    spending_allowed(client)

    # Act
    refused = propose(client, 30, panel_id=999)

    # Assert
    assert refused.status_code == 422 and "panel_id: no model panel with the id 999" in refused.json()["detail"]


def test_the_owner_brief_carries_the_panel_track_record(client):
    # Arrange
    panel = store_panel(client).json()
    client.post(f"/api/panels/{panel['id']}/score", json={"actuals": {"visits": 200}})

    # Act
    brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    record = brief["panel_track_record"]
    assert record["panels_scored"] == 1 and {e["engine"] for e in record["engines"]} == {"claude", "codex", "kimi"}
    assert brief["agent_name"] == "Gaffer · PailPal"


# ---- visits by utm_campaign ----

def put_campaigns(test_client, host: str, found: list | None) -> None:
    conn = connect(test_client)
    span = breakdown.window()
    analytics_store.replace(conn, "posthog", span["from"], span["to"], {host: {
        "views": 120, "arrivals": 100, "first_day": span["from"], "channels": {}, "referrers": [], "utm": [],
        "campaigns": found}})
    conn.commit()
    conn.close()


def test_the_project_analytics_expose_visits_by_utm_campaign(client):
    # Arrange: pailpal.example and www.pailpal.app are PailPal's hosts
    put_campaigns(client, "pailpal.example", [
        {"campaign": "trial-3", "views": 34, "week": 34, "first_day": "2026-11-20", "last_day": "2026-11-21",
         "sources": {"google-ads": 34}, "mediums": {"paid": 34}, "days": {"2026-11-20": 30, "2026-11-21": 4}}])

    # Act
    found = client.get("/api/projects/pailpal/analytics").json()

    # Assert
    assert found["campaigns"] == [{"campaign": "trial-3", "views": 34, "week": 34, "first_day": "2026-11-20",
                                   "last_day": "2026-11-21", "sources": {"google-ads": 34},
                                   "mediums": {"paid": 34}, "days": {"2026-11-20": 30, "2026-11-21": 4}}]


def test_a_live_trials_brief_shows_the_visits_its_campaign_brought(client, keyed):
    # Arrange: an approved trial, and 12 visits tagged with its campaign
    spending_allowed(client)
    made = propose(client, 30).json()
    approve(client, made["action"]["id"])
    put_campaigns(client, "pailpal.example", [
        {"campaign": f"trial-{made['item']['id']}", "views": 12, "week": 12, "days": {shift(db.today(), -1): 12}},
        {"campaign": "something-else", "views": 50, "week": 50, "days": {}}])

    # Act
    trial = client.get("/api/projects/pailpal/spend").json()["open_trial"]
    summary = client.get("/api/projects/pailpal/owner").json()["spend"]["live_trial"]

    # Assert
    assert trial["utm_campaign"] == f"trial-{made['item']['id']}"
    assert trial["visits"]["measured"] is True and trial["visits"]["views"] == 12
    assert trial["visits"]["days"] == {shift(db.today(), -1): 12}
    assert summary["visits"]["views"] == 12


def test_campaign_visits_say_when_they_are_not_measured_yet(client, keyed):
    # Arrange: a PostHog document from before campaigns were broken down
    spending_allowed(client)
    made = propose(client, 30).json()
    put_campaigns(client, "pailpal.example", None)

    # Act
    trial = client.get("/api/projects/pailpal/spend").json()["open_trial"]

    # Assert
    assert trial["id"] == made["item"]["id"]
    assert trial["visits"]["measured"] is False and trial["visits"]["views"] is None
    assert "utm_campaign" in trial["visits"]["why"]


# ---- the money lock ----

def test_without_owners_key_no_budget_or_cap_above_zero_can_be_asked_for(client, no_key):
    # Arrange: SP_OWNER_KEY is not configured

    # Act
    envelope = client.put("/api/projects/pailpal/spend/envelope",
                          json={"launch_budget_gbp": 100, "max_drawdown_gbp": 50, "author": "owner"})
    caps = client.put("/api/spend/settings", json={"portfolio_max_drawdown_gbp": 0, "portfolio_monthly_cap_gbp": 10,
                                                   "author": "owner"})
    zero = client.put("/api/projects/pailpal/spend/envelope",
                      json={"launch_budget_gbp": 0, "max_drawdown_gbp": 0, "author": "owner"})

    # Assert
    assert envelope.status_code == 409 and "Set the owner approval key first" in envelope.json()["detail"]
    assert "launch_budget_gbp, max_drawdown_gbp" in envelope.json()["detail"]
    assert caps.status_code == 409 and "portfolio_monthly_cap_gbp" in caps.json()["detail"]
    assert zero.status_code == 202                                   # £0 never needs the key: it turns spending off
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 0


def test_without_owners_key_the_console_header_alone_never_approves_spending(client, no_key):
    # Arrange: a £0 request (allowed without the key), as the console would file it
    asked = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 0, "max_drawdown_gbp": 0, "author": "owner"}).json()

    # Act
    from_console = client.post(f"/api/actions/{asked['action']['id']}/approve",
                               headers={"Sec-Fetch-Site": "same-origin"})
    with_a_guess = client.post(f"/api/actions/{asked['action']['id']}/approve",
                               headers={"Sec-Fetch-Site": "same-origin", "X-Owner-Key": "anything"})

    # Assert
    assert from_console.status_code == 409 and "Set the owner approval key first" in from_console.json()["detail"]
    assert with_a_guess.status_code == 409
    assert from_console.headers.get("X-Owner-Key") is None                # nothing to type: the server has no key


def test_an_approval_already_given_does_not_raise_a_budget_once_the_key_is_gone(client, monkeypatch):
    # Arrange: the owner approved a budget with their key, then the key was removed before anything settled
    monkeypatch.setattr(config, "OWNER_KEY", KEY)
    asked = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 100, "max_drawdown_gbp": 50, "author": "owner"}).json()
    assert client.post(f"/api/actions/{asked['action']['id']}/approve", headers=OWNER).status_code == 200
    sql(client, "UPDATE spend_changes SET state = 'waiting'")             # as if nothing had read it yet
    sql(client, "UPDATE spend_envelopes SET launch_budget_gbp = 0, max_drawdown_gbp = 0")
    monkeypatch.setattr(config, "OWNER_KEY", "")

    # Act
    page = client.get("/api/projects/pailpal/spend").json()
    change = sql(client, "SELECT state, outcome FROM spend_changes")[0]

    # Assert
    assert page["envelope"]["launch_budget_gbp"] == 0
    assert change["state"] == "refused" and "approval key" in change["outcome"]


def test_with_owners_key_spending_and_owner_raises_need_it(client, keyed):
    # Arrange: a budget request and an owner request
    asked = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 100, "max_drawdown_gbp": 50, "author": "owner"}).json()
    owner = client.patch("/api/projects/pailpal/owner", json={"owner_enabled": True}).json()

    # Act
    header_only = client.post(f"/api/actions/{asked['action']['id']}/approve", headers={"Sec-Fetch-Site": "same-origin"})
    owner_header_only = client.post(f"/api/actions/{owner['owner_enabled_request']['id']}/approve",
                                    headers={"Sec-Fetch-Site": "same-origin"})
    with_key = client.post(f"/api/actions/{asked['action']['id']}/approve", headers=OWNER)
    owner_with_key = client.post(f"/api/actions/{owner['owner_enabled_request']['id']}/approve", headers=OWNER)

    # Assert
    assert header_only.status_code == 403 and header_only.headers.get("X-Owner-Key") == "needed"
    assert owner_header_only.status_code == 403 and owner_header_only.headers.get("X-Owner-Key") == "needed"
    assert with_key.status_code == 200 and owner_with_key.status_code == 200
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 100


# ---- Gaffer ----

def test_a_finished_owner_run_is_posted_as_gaffer_for_its_site(client, posts):
    # Arrange: PailPal has an owner, and its run starts
    sql(client, "INSERT INTO owners(project_id, owner_enabled, updated_at) "
                "SELECT id, 1, '2026-11-22T00:00:00Z' FROM projects WHERE slug = 'pailpal'")
    run = client.post("/api/agent/runs", json={"engine": "claude", "project": "pailpal"}).json()
    plain = client.post("/api/agent/runs", json={"engine": "claude"}).json()

    # Act
    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "summary": "Fixed titles."})
    client.patch(f"/api/agent/runs/{plain['id']}", json={"ok": True, "summary": "Read the portfolio."})

    # Assert
    assert run["agent_name"] == "Gaffer · PailPal" and plain["agent_name"] == "Gaffer"
    (owner_text, owner_as), (plain_text, plain_as) = posts
    assert owner_text.startswith(f"**Gaffer · PailPal: run {run['id']} finished**") and owner_as == "Gaffer · PailPal"
    assert plain_text.startswith(f"**Gaffer: run {plain['id']} finished**") and plain_as == "Gaffer"


def test_gaffers_posts_carry_its_name_as_the_webhook_username_and_the_trackers_do_not():
    # Arrange
    said = notify.as_gaffer("**Waiting for approval** · PailPal: x", "PailPal")

    # Act
    gaffer, tracker = notify.payload(said), notify.payload("**Spending frozen** · PailPal: y")

    # Assert
    assert gaffer["username"] == "Gaffer · PailPal" and gaffer["allowed_mentions"] == {"parse": []}
    assert "username" not in tracker


def test_an_agent_approval_request_is_posted_as_gaffer(client, posts):
    # Arrange / Act
    client.post("/api/actions", json={"project": "pailpal", "title": "Post on Hacker News", "kind": "launch",
                                      "risk": "approval", "status": "proposed"})
    client.post("/api/actions", json={"project": "pailpal", "title": "the owner's own note", "kind": "launch",
                                      "risk": "approval", "status": "proposed", "author": "owner"})

    # Assert
    assert [name for _, name in posts] == ["Gaffer · PailPal", None]


def test_the_agent_state_and_rules_name_gaffer(client):
    # Act
    state = client.get("/api/agent/state").json()
    rules = client.get("/api/agent/rules").json()

    # Assert
    assert state["name"] == rules["name"] == "Gaffer"


def test_panel_maths_helpers():
    # Arrange / Act / Assert: the error is symmetric in the ratio and smoothed only around zero
    assert panels.error_of(50, 100) == panels.error_of(200, 100) == (math.log(2), False)
    assert panels.error_of(0, 0) == (0.0, True)
    assert panels.error_of(-1, 3) == (None, False)


@pytest.mark.parametrize("views, problem", [
    ([view("claude", {"visits": (1, 2, 3)}, cost_usd=1e308), view("codex", {"visits": (1, 2, 3)}, cost_usd=1e308)],
     "views[1].cost_usd"),
    ([view(engine, {"visits": (1, 2, 3)}, cost_usd=6e11) for engine in ("claude", "codex")], "cost_usd: the views"),
    ([view(engine, {"visits": (1, 1e308, 1e308)}) for engine in ("claude", "codex")], "views[0].lines.visits"),
])
def test_a_panel_with_figures_too_large_to_combine_is_refused_and_not_stored(client, views, problem):
    # Act
    refused = store_panel(client, views=views)

    # Assert
    assert refused.status_code == 422 and problem in refused.json()["detail"]
    assert client.get("/api/panels").json()["panels"] == []
