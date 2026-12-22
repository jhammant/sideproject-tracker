"""Real money over HTTP: launch budgets, the maximum drawdown, the portfolio caps, approvals that bind an amount,
the freeze, and the week-long trials with their business cases (logic/spend.py, spend_case.py, spend_trials.py,
docs/GROWTH.md "Money")."""
import copy
import sqlite3
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, sql  # noqa: E402,F401

from app import config, db  # noqa: E402
from app.logic import notify, spend  # noqa: E402
from app.logic.util import shift  # noqa: E402

KEY = "a-long-key-only-owner-has"
OWNER = {"Sec-Fetch-Site": "same-origin", "X-Owner-Key": KEY}   # the owner's browser on the console's own page, with their key
BIG = 10_000
START, END = shift(db.today(), 1), shift(db.today(), 7)


def assumed(value, reason="first trial: nothing measured yet"):
    return {"value": value, "basis": "assumed", "reason": reason}


# £5 a month for six months, 3% fees, 20p a visit, 10% sign up, half of those check out, half of those pay:
# 2.5% of visits pay, a customer is worth £29.10, so the expected ROI is 263.75% at any amount.
CASE = {
    "revenue_model": "paid", "kind": "return",
    "price_gbp": assumed(5.0), "months_paid": assumed(6),
    "payment_fee_pct": {"value": 3, "basis": "measured", "source": "Stripe's UK card fee", "dates": "2026-11-22"},
    "cost_per_visit_gbp": {"value": 0.2, "basis": "assumed", "reason": "the middle of the quoted range",
                           "source": "Google Ads keyword planner"},
    "visit_to_signup": assumed(0.1), "signup_to_checkout": assumed(0.5), "checkout_to_paid": assumed(0.5),
    "best": {"visit_to_signup": assumed(0.2, "bin-day pages convert twice as well")},
    "results_needed": 1,
}
AD = {"kind": "ads", "vendor": "Google Ads", "what": "Search ads on bin day pages",
      "hypothesis": "People searching for their bin day sign up for reminders",
      "metric": "cost_per_signup", "success_threshold": 1.0, "stop_rule": "Stop if no sign-up after £20",
      "daily_cap_gbp": 1.0, "starts_on": START, "ends_on": END,
      "creative": {"variants": [{"id": "A", "text": "Never miss bin day / Free reminders"},
                                {"id": "B", "text": "Which bin is it this week? / Ask PailPal"}], "image": ""},
      "landing_url": "https://pailpal.example/?utm_source=old&ref=x",
      "targeting": "keywords: bin day, bin collection, which bin this week; UK only",
      "business_case": CASE}
SEEN = {"impressions": 4000, "clicks": 120, "visits": 100, "signups": 8, "checkouts": 2, "paid": 1,
        "revenue_gbp": 5, "verdict": "loss", "learnings": "Sign-ups cost £2.50 each, more than the £1 aimed for.",
        "recommendation": "stop"}


@pytest.fixture(autouse=True)
def owner_key(monkeypatch):
    """the owner's approval key is configured on the server: no budget, cap or spending is approved without it (the money
    lock, tested in test_api_gaffer.py)."""
    monkeypatch.setattr(config, "OWNER_KEY", KEY)


@pytest.fixture
def alerts(monkeypatch):
    """Every Discord post the app makes, in order (no network)."""
    sent = []
    monkeypatch.setattr(notify, "post", lambda text: sent.append(text) or True)
    return sent


def approve(test_client, action_id: int) -> None:
    """the owner pressing Approve in the console."""
    response = test_client.post(f"/api/actions/{action_id}/approve", json={"note": "the owner"}, headers=OWNER)
    assert response.status_code == 200, response.text


def owner_sets_envelope(test_client, launch: float, drawdown: float, slug: str = "pailpal") -> dict:
    """What the Spend panel does for the owner: ask, then approve the request in the same approval queue."""
    asked = test_client.put(f"/api/projects/{slug}/spend/envelope",
                            json={"launch_budget_gbp": launch, "max_drawdown_gbp": drawdown, "author": "owner"})
    assert asked.status_code == 202, asked.text
    approve(test_client, asked.json()["action"]["id"])
    return test_client.get(f"/api/projects/{slug}/spend").json()


def owner_sets_caps(test_client, drawdown: float, monthly: float) -> dict:
    asked = test_client.put("/api/spend/settings", json={"portfolio_max_drawdown_gbp": drawdown,
                                                         "portfolio_monthly_cap_gbp": monthly, "author": "owner"})
    assert asked.status_code == 202, asked.text
    approve(test_client, asked.json()["action"]["id"])
    return test_client.get("/api/spend").json()


def spending_allowed(test_client, launch=BIG, drawdown=BIG, portfolio_drawdown=BIG, monthly=BIG,
                     slug: str = "pailpal") -> None:
    owner_sets_caps(test_client, portfolio_drawdown, monthly)
    owner_sets_envelope(test_client, launch, drawdown, slug)


def propose(test_client, amount: float, slug: str = "pailpal", **changes):
    return test_client.post(f"/api/projects/{slug}/spend", json={**AD, "amount_gbp": amount, **changes})


def approved_item(test_client, amount: float, slug: str = "pailpal") -> dict:
    made = propose(test_client, amount, slug)
    assert made.status_code == 201, made.text
    approve(test_client, made.json()["action"]["id"])
    return item_now(test_client, made.json()["item"]["id"], slug)


def item_now(test_client, item_id: int, slug: str = "pailpal") -> dict:
    return next(i for i in test_client.get(f"/api/projects/{slug}/spend").json()["items"] if i["id"] == item_id)


def spent(test_client, item_id: int, total: float):
    return test_client.post(f"/api/spend/{item_id}/actual", json={"actual_gbp": total, "evidence": "Ads dashboard"})


def ran_and_stopped(test_client, item_id: int, total: float = 20) -> None:
    assert spent(test_client, item_id, total).status_code == 200
    assert test_client.post(f"/api/spend/{item_id}/stop", json={"note": "Week over"}).status_code == 200


def backdate_envelope(test_client, days: int, slug: str = "pailpal") -> str:
    """Move the day the envelope was first set into the past, so revenue after it can be counted."""
    started = shift(db.today(), -days)
    sql(test_client, "UPDATE spend_envelopes SET started_at = ? WHERE project_id = "
                     "(SELECT id FROM projects WHERE slug = ?)", (f"{started}T09:00:00Z", slug))
    return started


def revenue_on(test_client, days_ago: int, gbp: float, slug: str = "pailpal") -> None:
    """Revenue as the pulse collector writes it."""
    conn = connect(test_client)
    pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()["id"]
    db.put_project_metric(conn, pid, shift(db.today(), -days_ago), "revenue_gbp", gbp, "pulse")
    conn.commit()
    conn.close()


def typed_revenue(test_client, days_ago: int, gbp: float, slug: str = "pailpal"):
    """Revenue typed in by hand: anyone can, the agent included."""
    return test_client.post(f"/api/projects/{slug}/metrics",
                            json={"metric": "revenue_gbp", "value": gbp, "day": shift(db.today(), -days_ago)})


def case_with(**changes) -> dict:
    found = copy.deepcopy(CASE)
    for key, value in changes.items():
        if value is None:
            found.pop(key, None)
        else:
            found[key] = value
    return found


# ---- off by default ----

def test_spending_is_off_until_owner_sets_a_budget(client):
    waits = propose(client, 10)
    page = client.get("/api/projects/pailpal/spend").json()

    assert waits.status_code == 201 and waits.json()["needs_budget"] is True and waits.json()["action"] is None
    assert waits.json()["item"]["status"] == "needs_budget"
    assert "short by £10.00 under the launch budget (not set (£0))" in waits.json()["why"]
    assert page["envelope"]["launch_budget_gbp"] == 0 and page["envelope"]["max_drawdown_gbp"] == 0
    assert page["headroom_gbp"] == 0 and page["spending_on"] is False and page["committed_gbp"] == 0
    assert client.get("/api/actions?project=pailpal&status=proposed").json()["actions"] == []
    assert client.get("/api/spend").json()["settings"]["portfolio_max_drawdown_gbp"] == 0


def test_an_envelope_alone_is_not_enough_while_the_portfolio_caps_are_zero(client):
    owner_sets_envelope(client, 100, 50)

    waits = propose(client, 10)

    assert waits.status_code == 201 and waits.json()["needs_budget"] is True
    assert [s["cap"] for s in waits.json()["item"]["budget_short"]] == ["portfolio_drawdown", "portfolio_month"]


# ---- each cap binds ----

@pytest.mark.parametrize("limits, binding", [
    ({"launch": 100}, "the launch budget"),
    ({"drawdown": 100}, "the maximum drawdown"),
    ({"portfolio_drawdown": 100}, "the portfolio's maximum drawdown"),
    ({"monthly": 100}, "the portfolio's monthly cap"),
])
def test_each_cap_binds(client, limits, binding):
    spending_allowed(client, **limits)

    over = propose(client, 100.01)
    exact = propose(client, 100)

    assert over.status_code == 201 and over.json()["action"] is None
    assert f"short by £0.01 under {binding}" in over.json()["why"]
    assert [s["name"] for s in over.json()["item"]["budget_short"]] == [binding]
    assert exact.status_code == 201 and exact.json()["action"]["status"] == "proposed"
    assert exact.json()["spend"]["headroom"]["binding_name"] == binding
    assert exact.json()["spend"]["headroom_gbp"] == 0


def test_spent_money_counts_against_the_monthly_cap(client):
    spending_allowed(client, monthly=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    first = approved_item(client, 60)
    ran_and_stopped(client, first["id"], 60)

    waits = propose(client, 41, slug="minigame")

    assert waits.status_code == 201 and waits.json()["needs_budget"] is True
    assert "short by £1.00 under the portfolio's monthly cap" in waits.json()["why"]
    assert "spent in" in waits.json()["why"] and "£60.00" in waits.json()["why"]
    assert client.get("/api/spend").json()["totals"]["spent_month_gbp"] == 60


def test_proposals_waiting_for_owner_hold_their_amount(client):
    spending_allowed(client, monthly=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")

    first = propose(client, 60)
    second = propose(client, 60, slug="minigame")

    assert first.status_code == 201 and first.json()["needs_budget"] is False
    assert second.status_code == 201 and second.json()["needs_budget"] is True
    assert second.json()["item"]["budget_short"][0]["left_gbp"] == 40
    assert "short by £20.00 under the portfolio's monthly cap" in second.json()["why"]


# ---- an approval binds the exact amount ----

def test_a_proposal_is_an_approval_action_with_the_exact_amount(client, alerts):
    spending_allowed(client)

    made = propose(client, 42.5, run_id=None)
    action, item = made.json()["action"], made.json()["item"]

    assert made.status_code == 201
    assert (action["kind"], action["risk"], action["status"], action["author"]) == ("spend", "approval", "proposed", "agent")
    assert "£42.50" in action["title"] and "Google Ads" in action["title"] and f"trial #{item['id']}" in action["title"]
    assert "Approving binds this" in action["detail"] and "Stop if no sign-up" in action["detail"]
    assert (item["status"], item["amount_gbp"], item["approved_gbp"]) == ("proposed", 42.5, None)
    assert any("Waiting for approval" in text for text in alerts)
    assert [w["action_id"] for w in client.get("/api/projects/pailpal/spend").json()["waiting_for_owner"]] == [action["id"]]


def test_approval_binds_the_amount_and_nothing_raises_it(client, alerts):
    spending_allowed(client, launch=500)
    made = propose(client, 50).json()
    approve(client, made["action"]["id"])

    bound = item_now(client, made["item"]["id"])
    rewrite = client.patch(f"/api/actions/{made['action']['id']}", json={"title": "Spend up to £500.00"})
    again = client.post(f"/api/actions/{made['action']['id']}/approve", headers=OWNER)
    raise_by_body = client.post(f"/api/spend/{made['item']['id']}/actual",
                                json={"actual_gbp": 10, "evidence": "x", "amount_gbp": 500})
    while_open = propose(client, 100)
    client.post(f"/api/spend/{made['item']['id']}/stop")       # never ran, so it closes without a review
    bigger = propose(client, 100)

    assert (bound["status"], bound["approved_gbp"], bound["committed_gbp"]) == ("approved", 50, 50)
    assert rewrite.status_code == 409 and again.status_code == 409 and raise_by_body.status_code == 422
    assert while_open.status_code == 409 and "one trial per site" in while_open.json()["detail"]
    assert bigger.status_code == 201 and bigger.json()["item"]["id"] != made["item"]["id"]
    assert item_now(client, made["item"]["id"])["approved_gbp"] == 50
    assert any("Spend approved" in text and "£50.00" in text for text in alerts)


def test_an_edited_request_binds_nothing(client):
    spending_allowed(client)
    made = propose(client, 50).json()
    client.patch(f"/api/actions/{made['action']['id']}", json={"detail": "**Amount:** £5.00"})

    approve(client, made["action"]["id"])
    item = item_now(client, made["item"]["id"])
    action = client.get("/api/actions?project=pailpal").json()["actions"][0]

    assert (item["status"], item["approved_gbp"], item["committed_gbp"]) == ("rejected", None, 0)
    assert "edited after it was written" in item["note"]
    assert action["status"] == "failed" and "**Void:**" in action["result"]


def test_a_rejected_proposal_frees_its_amount(client):
    spending_allowed(client, launch=100)
    made = propose(client, 100).json()

    client.post(f"/api/actions/{made['action']['id']}/reject")

    assert item_now(client, made["item"]["id"])["status"] == "rejected"
    assert propose(client, 100).status_code == 201


def test_owner_withdrawing_an_approval_asks_the_owner_to_stop(client):
    spending_allowed(client)
    item = approved_item(client, 30)

    client.post(f"/api/actions/{item['action_id']}/reject", json={"note": "Not now"})
    after = item_now(client, item["id"])
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]

    assert after["status"] == "stop_requested" and "withdrew" in after["note"]
    assert any(t["owner"] == "agent" and "Pause PailPal" in t["title"] for t in tasks)
    assert any(t["owner"] == "owner" and "Pause PailPal's paid trial" in t["title"] for t in tasks)


def test_withdrawing_an_approval_while_paused_stops_it_for_good(client):
    spending_allowed(client, launch=100)
    item = approved_item(client, 60)
    client.post(f"/api/spend/{item['id']}/pause")
    asked = client.post(f"/api/spend/{item['id']}/resume", json={"author": "owner"}).json()

    client.post(f"/api/actions/{item['action_id']}/reject", json={"note": "Not now"})
    after = item_now(client, item["id"])
    again = client.post(f"/api/spend/{item['id']}/resume")
    late = client.post(f"/api/actions/{asked['action']['id']}/approve", headers=OWNER)

    assert after["status"] == "stopped" and "cannot be resumed" in after["note"]
    assert after["committed_gbp"] == 0
    assert again.status_code == 409 and late.status_code == 409
    assert client.get("/api/projects/pailpal/spend").json()["waiting_for_owner"] == []


def test_an_approval_given_after_the_limits_fell_binds_nothing(client, alerts):
    spending_allowed(client, launch=100)
    made = propose(client, 90).json()
    owner_sets_envelope(client, 20, 20)

    approve(client, made["action"]["id"])
    item = item_now(client, made["item"]["id"])
    page = client.get("/api/projects/pailpal/spend").json()
    action = next(a for a in client.get("/api/actions").json()["actions"] if a["id"] == made["action"]["id"])

    assert (item["status"], item["approved_gbp"], item["committed_gbp"]) == ("rejected", None, 0)
    assert "no longer fits under the launch budget" in item["note"]
    assert page["committed_gbp"] == 0 and min(page["headroom"]["terms"].values()) >= 0
    assert action["status"] == "failed" and "no money bound" in action["result"]
    assert any("Spend approval not applied" in text for text in alerts)


def test_decisions_settle_in_the_order_owner_made_them(client):
    spending_allowed(client, launch=100)
    made = propose(client, 90).json()
    lower = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 20, "max_drawdown_gbp": 20, "author": "owner"}).json()

    approve(client, lower["action"]["id"])            # nothing settles between these two clicks
    approve(client, made["action"]["id"])
    page = client.get("/api/projects/pailpal/spend").json()

    assert page["envelope"]["launch_budget_gbp"] == 20
    assert item_now(client, made["item"]["id"])["status"] == "rejected" and page["committed_gbp"] == 0


# ---- only the owner sets envelopes and caps, resumes and marks live ----

def test_the_agent_cannot_set_an_envelope_or_caps_on_its_own(client):
    asked = client.put("/api/projects/pailpal/spend/envelope", json={"launch_budget_gbp": 1000, "max_drawdown_gbp": 500})
    caps = client.put("/api/spend/settings", json={"portfolio_max_drawdown_gbp": 1000, "portfolio_monthly_cap_gbp": 1000})
    page = client.get("/api/projects/pailpal/spend").json()
    portfolio = client.get("/api/spend").json()

    assert asked.status_code == 202 and caps.status_code == 202
    assert asked.json()["waiting_for_owner"] is True and asked.json()["action"]["risk"] == "approval"
    assert "£1,000.00" in asked.json()["action"]["title"] and asked.json()["action"]["author"] == "agent"
    assert page["envelope"]["launch_budget_gbp"] == 0 and page["spending_on"] is False
    assert portfolio["settings"]["portfolio_monthly_cap_gbp"] == 0
    assert propose(client, 10).json()["item"]["status"] == "needs_budget"
    assert {w["what"] for w in portfolio["waiting_for_owner"]} == {"envelope", "settings"}


def test_the_agent_cannot_approve_its_own_spending_request(client):
    asked = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 1000, "max_drawdown_gbp": 500}).json()

    by_script = client.post(f"/api/actions/{asked['action']['id']}/approve")
    from_elsewhere = client.post(f"/api/actions/{asked['action']['id']}/approve", headers={"Sec-Fetch-Site": "none"})
    page = client.get("/api/projects/pailpal/spend").json()

    assert by_script.status_code == 403 and "only the owner approves spending" in by_script.json()["detail"]
    assert from_elsewhere.status_code == 403
    assert page["envelope"]["launch_budget_gbp"] == 0 and page["spending_on"] is False
    assert page["waiting_for_owner"][0]["action_id"] == asked["action"]["id"]


def test_owners_key_is_needed_to_approve_spending(client):
    asked = client.put("/api/projects/pailpal/spend/envelope",
                       json={"launch_budget_gbp": 100, "max_drawdown_gbp": 50, "author": "owner"}).json()

    forged = client.post(f"/api/actions/{asked['action']['id']}/approve", headers={"Sec-Fetch-Site": "same-origin"})
    wrong = client.post(f"/api/actions/{asked['action']['id']}/approve", headers={**OWNER, "X-Owner-Key": "guess"})
    right = client.post(f"/api/actions/{asked['action']['id']}/approve", headers=OWNER)

    assert forged.status_code == 403 and forged.headers.get("X-Owner-Key") == "needed"
    assert wrong.status_code == 403 and "the owner's key" in wrong.json()["detail"]
    assert right.status_code == 200
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 100


def test_other_approvals_and_every_rejection_stay_open_to_scripts(client):
    spending_allowed(client)
    made = propose(client, 10).json()
    plain = client.post("/api/actions", json={"project": "pailpal", "title": "Post on Hacker News", "kind": "launch",
                                              "risk": "approval", "status": "proposed"}).json()

    approved_plain = client.post(f"/api/actions/{plain['id']}/approve")
    rejected_spend = client.post(f"/api/actions/{made['action']['id']}/reject")

    assert approved_plain.status_code == 200
    assert rejected_spend.status_code == 200
    assert item_now(client, made["item"]["id"])["status"] == "rejected"


def test_an_agent_cannot_start_its_own_envelope_request(client):
    asked = client.put("/api/projects/pailpal/spend/envelope", json={"launch_budget_gbp": 1000, "max_drawdown_gbp": 500})

    start = client.patch(f"/api/actions/{asked.json()['action']['id']}", json={"status": "running"})

    assert start.status_code == 409
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 0


def test_a_newer_envelope_request_replaces_the_one_waiting(client):
    first = client.put("/api/projects/pailpal/spend/envelope", json={"launch_budget_gbp": 10, "max_drawdown_gbp": 5}).json()
    second = client.put("/api/projects/pailpal/spend/envelope", json={"launch_budget_gbp": 20, "max_drawdown_gbp": 5}).json()

    approve(client, second["action"]["id"])
    late = client.post(f"/api/actions/{first['action']['id']}/approve", headers=OWNER)
    page = client.get("/api/projects/pailpal/spend").json()

    assert late.status_code == 409
    assert page["envelope"]["launch_budget_gbp"] == 20


def test_an_envelope_request_in_a_project_switched_off_is_refused_for_the_agent(client):
    client.patch("/api/projects/pailpal", json={"agent_mode": "off"})

    asked = client.put("/api/projects/pailpal/spend/envelope", json={"launch_budget_gbp": 10, "max_drawdown_gbp": 5})
    made = propose(client, 5)

    assert asked.status_code == 403 and made.status_code == 403


def test_pause_and_stop_need_no_approval(client):
    spending_allowed(client, launch=100)
    owner_sets_envelope(client, 100, BIG, slug="minigame")
    first = approved_item(client, 60)
    second = approved_item(client, 40, slug="minigame")

    paused = client.post(f"/api/spend/{first['id']}/pause", json={"note": "CPC too high"})
    stopped = client.post(f"/api/spend/{second['id']}/stop")

    assert paused.status_code == 200 and paused.json()["item"]["status"] == "paused"
    assert paused.json()["item"]["committed_gbp"] == 0 and paused.json()["item"]["note"] == "CPC too high"
    assert paused.json()["item"]["log"][0]["what"] == "Paused"
    assert stopped.status_code == 200 and stopped.json()["item"]["status"] == "stopped"
    assert stopped.json()["spend"]["committed_gbp"] == 0 and stopped.json()["spend"]["headroom_gbp"] == 100
    assert client.post(f"/api/spend/{second['id']}/pause").status_code == 409


def test_stopping_a_proposal_withdraws_its_request(client):
    spending_allowed(client)
    made = propose(client, 25).json()

    client.post(f"/api/spend/{made['item']['id']}/stop")
    late = client.post(f"/api/actions/{made['action']['id']}/approve", headers=OWNER)

    assert late.status_code == 409
    assert item_now(client, made["item"]["id"])["status"] == "stopped"


def test_the_agent_cannot_resume_on_its_own_only_owners_approval_does(client):
    spending_allowed(client, launch=100)
    item = approved_item(client, 60)
    client.post(f"/api/spend/{item['id']}/pause")

    asked = client.post(f"/api/spend/{item['id']}/resume")
    still_paused = item_now(client, item["id"])
    by_script = client.post(f"/api/actions/{asked.json()['action']['id']}/approve")
    approve(client, asked.json()["action"]["id"])
    resumed = item_now(client, item["id"])

    assert asked.status_code == 202 and asked.json()["waiting_for_owner"] is True
    assert "£60.00 more" in asked.json()["action"]["title"]
    assert still_paused["status"] == "paused" and by_script.status_code == 403
    assert resumed["status"] == "approved" and resumed["committed_gbp"] == 60


def test_resume_is_refused_when_the_room_was_used_while_it_was_paused(client):
    spending_allowed(client, monthly=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    first = approved_item(client, 60)
    client.post(f"/api/spend/{first['id']}/pause")
    approved_item(client, 50, slug="minigame")

    asked = client.post(f"/api/spend/{first['id']}/resume")

    assert asked.status_code == 409 and "left under the portfolio's monthly cap" in asked.json()["detail"]
    assert item_now(client, first["id"])["status"] == "paused"


def test_resume_is_checked_again_when_owner_approves(client):
    spending_allowed(client, monthly=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    first = approved_item(client, 60)
    client.post(f"/api/spend/{first['id']}/pause")
    asked = client.post(f"/api/spend/{first['id']}/resume").json()
    approved_item(client, 50, slug="minigame")        # the room went while the request waited

    approve(client, asked["action"]["id"])
    page = client.get("/api/spend").json()
    action = next(a for a in client.get("/api/actions").json()["actions"] if a["id"] == asked["action"]["id"])

    assert item_now(client, first["id"])["status"] == "paused"
    assert page["totals"]["committed_gbp"] == 50 and page["waiting_for_owner"] == []
    assert action["status"] == "failed" and "**Not applied:** not resumed" in action["result"]


def test_an_applied_change_leaves_the_agents_to_do_list(client):
    owner_sets_envelope(client, 100, 50)

    approved = client.get("/api/actions?status=approved").json()["actions"]
    done = client.get("/api/actions?status=done").json()["actions"]

    assert approved == []
    assert len(done) == 1 and "**Applied:**" in done[0]["result"]


def test_only_owner_marks_a_trial_live(client, alerts):
    spending_allowed(client)
    item = approved_item(client, 30)
    waiting = propose(client, 5, slug="minigame")

    asked = client.post(f"/api/spend/{item['id']}/live", json={"note": "Set up as approved"})
    by_script = client.post(f"/api/actions/{asked.json()['action']['id']}/approve")
    before = item_now(client, item["id"])
    approve(client, asked.json()["action"]["id"])
    after = item_now(client, item["id"])
    not_approved = client.post(f"/api/spend/{item['id'] + 99}/live")

    assert asked.status_code == 202 and "Mark trial" in asked.json()["action"]["title"]
    assert by_script.status_code == 403 and before["status"] == "approved"
    assert after["status"] == "live" and after["live_at"] and after["committed_gbp"] == 30
    assert any("Trial live" in text for text in alerts)
    assert not_approved.status_code == 404 and waiting.json()["item"]["status"] == "needs_budget"


def test_a_proposal_cannot_be_marked_live(client):
    spending_allowed(client)
    made = propose(client, 30).json()

    asked = client.post(f"/api/spend/{made['item']['id']}/live")

    assert asked.status_code == 409 and "only an approved trial" in asked.json()["detail"]


# ---- the freeze ----

def test_reaching_the_maximum_drawdown_freezes_spending(client, alerts):
    spending_allowed(client, launch=500, drawdown=50)
    live = approved_item(client, 50)

    response = spent(client, live["id"], 50)
    page = client.get("/api/projects/pailpal/spend").json()
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]
    refused = propose(client, 1)

    assert response.status_code == 200
    assert page["frozen"] is True and "reached the maximum drawdown of £50.00" in page["frozen_why"]
    assert {i["status"] for i in page["items"]} == {"stop_requested"}
    assert page["headroom_gbp"] == 0
    assert refused.status_code == 409 and "frozen" in refused.json()["detail"]
    assert any(t["owner"] == "agent" and t["lane"] == "now" and "#" in t["detail"] for t in tasks)
    assert any(t["owner"] == "owner" and t["lane"] == "now" and "Pause" in t["title"] for t in tasks)
    assert sum("Spending frozen" in text for text in alerts) == 1


def test_spending_more_than_was_approved_freezes_spending(client, alerts):
    spending_allowed(client)
    item = approved_item(client, 40)

    response = spent(client, item["id"], 45)
    page = response.json()["spend"]

    assert response.status_code == 200 and response.json()["item"]["over_gbp"] == 5
    assert page["frozen"] is True and "more than the £40.00 the owner approved" in page["frozen_why"]
    assert response.json()["item"]["status"] == "stop_requested"
    assert any("Spending frozen" in text and "PailPal" in text for text in alerts)
    assert propose(client, 1).status_code == 409


def test_spending_on_an_item_owner_never_approved_freezes_spending(client):
    spending_allowed(client)
    made = propose(client, 40).json()

    page = spent(client, made["item"]["id"], 5).json()["spend"]

    assert page["frozen"] is True and "which the owner never approved" in page["frozen_why"]
    assert item_now(client, made["item"]["id"])["status"] == "stopped"     # withdrawn before it could be approved


def test_a_pending_proposal_is_withdrawn_when_spending_freezes(client):
    spending_allowed(client, portfolio_drawdown=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    live = approved_item(client, 60)
    pending = propose(client, 40, slug="minigame").json()

    spent(client, live["id"], 100)                    # more than approved, and the portfolio is down £100
    late = client.post(f"/api/actions/{pending['action']['id']}/approve", headers=OWNER)
    portfolio = client.get("/api/spend").json()

    assert late.status_code == 409
    assert item_now(client, pending["item"]["id"], "minigame")["status"] == "stopped"
    assert portfolio["frozen"] is True and portfolio["waiting_for_owner"] == []


def test_an_actual_can_only_rise(client):
    spending_allowed(client)
    item = approved_item(client, 40)
    spent(client, item["id"], 20)

    lower = spent(client, item["id"], 10)
    no_evidence = client.post(f"/api/spend/{item['id']}/actual", json={"actual_gbp": 25, "evidence": " "})

    assert lower.status_code == 409 and "can only rise" in lower.json()["detail"]
    assert no_evidence.status_code == 422
    assert item_now(client, item["id"])["actual_gbp"] == 20


def test_setting_the_envelope_again_lifts_a_freeze(client):
    spending_allowed(client)
    item = approved_item(client, 40)
    spent(client, item["id"], 45)

    page = owner_sets_envelope(client, BIG, BIG)
    blocked = propose(client, 5)                       # its trial is still open until it is reviewed
    client.post(f"/api/spend/{item['id']}/stop")
    client.post(f"/api/spend/{item['id']}/review", json=SEEN)

    assert page["frozen"] is False and page["spending_on"] is True
    assert blocked.status_code == 409 and "one trial per site" in blocked.json()["detail"]
    assert propose(client, 5).status_code == 201


def test_setting_a_budget_to_zero_stops_what_was_approved(client):
    spending_allowed(client)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    live = approved_item(client, 30)
    waiting = propose(client, 20, slug="minigame").json()

    page = owner_sets_envelope(client, 0, 0)
    owner_sets_envelope(client, 0, 0, slug="minigame")
    stopped = item_now(client, live["id"])
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]

    assert stopped["status"] == "stop_requested" and stopped["note"].startswith("Spending turned off:")
    assert item_now(client, waiting["item"]["id"], "minigame")["status"] == "stopped"
    assert page["frozen"] is False and page["spending_on"] is False
    assert any(t["owner"] == "agent" and "Pause PailPal" in t["title"] for t in tasks)


def test_setting_a_portfolio_cap_to_zero_stops_every_project(client):
    spending_allowed(client)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    one = approved_item(client, 30)
    two = approved_item(client, 30, slug="minigame")

    portfolio = owner_sets_caps(client, BIG, 0)

    assert item_now(client, one["id"])["status"] == "stop_requested"
    assert item_now(client, two["id"], "minigame")["status"] == "stop_requested"
    assert portfolio["spending_on"] is False and portfolio["frozen"] is False


def test_a_write_holds_the_lock_while_it_checks_the_headroom(client):
    first, second = connect(client), connect(client)
    second.execute("PRAGMA busy_timeout = 50")

    spend.hold(first)
    with pytest.raises(sqlite3.OperationalError):
        spend.hold(second)
    first.rollback()
    spend.hold(second)

    assert second.in_transaction
    second.rollback()
    first.close()
    second.close()


def test_two_reads_at_once_freeze_once(client):
    spending_allowed(client, launch=500, drawdown=50)
    item = approved_item(client, 50)
    sql(client, "UPDATE spend_items SET actual_gbp = 50 WHERE id = ?", (item["id"],))   # a freeze is due
    first, second = connect(client), connect(client)
    second.execute("PRAGMA busy_timeout = 50")

    from_first = spend.settle(first)                   # a read that has to write takes the lock first
    with pytest.raises(sqlite3.OperationalError):
        spend.settle(second)
    first.commit()
    from_second = spend.settle(second)

    assert sum("Spending frozen" in text for text in from_first) == 1
    assert from_second == [] and not second.in_transaction
    first.close()
    second.close()


def test_a_read_with_nothing_to_settle_takes_no_lock(client):
    spending_allowed(client)
    reader = connect(client)

    settled = spend.settle(reader)

    assert settled == [] and not reader.in_transaction
    reader.close()


def test_the_portfolio_caps_count_every_project(client):
    spending_allowed(client, portfolio_drawdown=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    approved_item(client, 70, slug="minigame")

    waits = propose(client, 31)
    fits = propose(client, 30)

    assert waits.json()["item"]["status"] == "needs_budget"
    assert waits.json()["item"]["budget_short"][0] | {"detail": ""} == {
        "cap": "portfolio_drawdown", "name": "the portfolio's maximum drawdown", "left_gbp": 30, "short_gbp": 1,
        "set": True, "detail": ""}
    assert fits.status_code == 201 and fits.json()["action"]["status"] == "proposed"


def test_the_portfolio_freeze_marks_every_live_item_and_alerts_once(client, alerts):
    spending_allowed(client, portfolio_drawdown=100)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    one = approved_item(client, 60)
    two = approved_item(client, 40, slug="minigame")

    spent(client, one["id"], 60)
    spent(client, two["id"], 40)
    portfolio = client.get("/api/spend").json()
    tasks = client.get("/api/tasks").json()["items"]

    assert portfolio["frozen"] is True and "portfolio's drawdown of £100.00" in portfolio["frozen_why"]
    assert portfolio["spending_on"] is False
    assert item_now(client, one["id"])["status"] == "stop_requested"
    assert item_now(client, two["id"], "minigame")["status"] == "stop_requested"
    assert {t["project"] for t in tasks if t["owner"] == "agent" and "Pause" in t["title"]} == {"pailpal", "minigame"}
    assert sum("across the portfolio" in text for text in alerts) == 1
    assert "frozen across the portfolio" in propose(client, 1).json()["detail"]
    assert owner_sets_caps(client, 1000, BIG)["frozen"] is False


# ---- revenue offsets drawdown ----

def test_revenue_after_the_envelope_was_set_offsets_drawdown(client):
    spending_allowed(client, launch=200, drawdown=50)
    backdate_envelope(client, 10)
    revenue_on(client, 3, 30)
    revenue_on(client, 11, 500)                   # before the envelope was set: not counted
    item = approved_item(client, 80)              # room: the £50 drawdown plus the £30 earned back

    page = spent(client, item["id"], 60).json()["spend"]

    assert page["revenue_known"] is True and page["revenue_since_gbp"] == 30 and page["revenue_counted"] is True
    assert page["drawdown_gbp"] == 30 and page["frozen"] is False
    assert page["headroom"]["terms"]["max_drawdown"] == pytest.approx(50 - 30 - 20)


def test_unknown_revenue_counts_as_nothing(client):
    spending_allowed(client, launch=200, drawdown=50)
    backdate_envelope(client, 10)
    item = approved_item(client, 50)

    page = spent(client, item["id"], 50).json()["spend"]

    assert page["revenue_known"] is False and page["revenue_since_gbp"] == 0
    assert page["drawdown_gbp"] == 50 and page["frozen"] is True


def test_revenue_typed_in_by_hand_never_offsets_drawdown(client):
    spending_allowed(client, launch=500, drawdown=50)
    backdate_envelope(client, 10)
    item = approved_item(client, 50)

    typed = typed_revenue(client, 2, 400)
    before = client.get("/api/projects/pailpal/spend").json()
    page = spent(client, item["id"], 50).json()["spend"]
    bigger = propose(client, 300)

    assert typed.status_code == 201
    assert before["revenue_since_gbp"] == 0 and before["headroom"]["terms"]["max_drawdown"] == 0
    assert page["drawdown_gbp"] == 50 and page["frozen"] is True
    assert bigger.status_code == 409


def test_a_hand_typed_figure_does_not_count_even_where_it_replaces_the_collectors(client):
    spending_allowed(client)
    backdate_envelope(client, 10)
    revenue_on(client, 3, 30)
    revenue_on(client, 2, 20)

    typed_revenue(client, 2, 900)                 # replaces the collector's £20 for that day

    assert client.get("/api/projects/pailpal/spend").json()["revenue_since_gbp"] == 30


@pytest.mark.parametrize("change", ["revenue_label", "host"])
def test_revenue_stops_counting_when_its_sources_change_until_owner_sets_the_budget_again(client, change):
    spending_allowed(client)
    backdate_envelope(client, 10)
    revenue_on(client, 3, 30)
    if change == "revenue_label":
        response = client.post("/api/sources/revenue-map", json={"label": "stripe:account_other", "project": "pailpal"})
    else:
        response = client.post("/api/projects/pailpal/hosts", json={"host": "bins.example.org"})

    changed = client.get("/api/projects/pailpal/spend").json()
    accepted = owner_sets_envelope(client, BIG, BIG)

    assert response.status_code in (200, 201)
    assert changed["revenue_since_gbp"] == 0 and changed["revenue_counted"] is False
    assert "changed after the owner last set its budget" in changed["revenue_why"]
    assert accepted["revenue_since_gbp"] == 30 and accepted["revenue_counted"] is True


def test_revenue_on_the_day_the_envelope_was_set_and_today_is_not_counted(client):
    spending_allowed(client)
    started = backdate_envelope(client, 2)
    revenue_on(client, 2, 100)                    # the day it was set
    revenue_on(client, 0, 100)                    # today, not complete
    revenue_on(client, 1, 7)

    page = client.get("/api/projects/pailpal/spend").json()

    assert page["revenue_from"] == shift(started, 1) and page["revenue_since_gbp"] == 7


def test_one_sites_earnings_do_not_pay_for_anothers_losses(client):
    spending_allowed(client)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    backdate_envelope(client, 10)
    revenue_on(client, 2, 500)                    # pailpal is well up
    loss = approved_item(client, 30, slug="minigame")

    spent(client, loss["id"], 30)
    portfolio = client.get("/api/spend").json()

    assert {p["slug"]: p["drawdown_gbp"] for p in portfolio["projects"]} == {"pailpal": -500, "minigame": 30}
    assert portfolio["totals"]["drawdown_gbp"] == 30


# ---- every spend is a trial ----

def test_a_trial_carries_everything_owner_approves(client):
    spending_allowed(client)

    made = propose(client, 40).json()
    item, detail = made["item"], made["action"]["detail"]
    tags = parse_qs(urlsplit(item["tracked_url"]).query)

    assert tags == {"utm_source": ["google-ads"], "utm_medium": ["paid"], "utm_campaign": [f"trial-{item['id']}"],
                    "ref": ["x"]}
    assert item["tracked_url"] in detail and "**Hypothesis:**" in detail and "**Daily cap:** £1.00" in detail
    assert "- **A:** Never miss bin day" in detail and "**Targeting:** keywords: bin day" in detail
    assert f"{START} to {END}" in detail and "**Mode:** manual" in detail
    assert (item["mode"], item["metric"], item["success_threshold"]) == ("manual", "cost_per_signup", 1.0)


@pytest.mark.parametrize("missing, named", [
    ("creative", "creative.variants is missing"),
    ("landing_url", "landing_url is missing"),
    ("targeting", "targeting is missing"),
])
def test_an_ad_without_its_creative_landing_page_or_targeting_is_refused(client, missing, named):
    spending_allowed(client)

    refused = propose(client, 40, **{missing: None if missing == "creative" else ""})

    assert refused.status_code == 422 and named in refused.json()["detail"]


def test_a_tool_needs_no_creative(client):
    spending_allowed(client)

    made = propose(client, 40, kind="tool", vendor="Plausible", creative=None, landing_url="", targeting="")

    assert made.status_code == 201 and made.json()["item"]["tracked_url"] == ""


@pytest.mark.parametrize("ends_on, code", [(shift(START, 7), 201), (shift(START, 8), 422)])
def test_a_trial_lasts_a_week_at_most(client, ends_on, code):
    spending_allowed(client)

    made = propose(client, 40, ends_on=ends_on)

    assert made.status_code == code, made.text
    if code == 422:
        assert "at most 7 days after it starts" in made.json()["detail"]


def test_one_open_trial_per_site_until_its_review(client, alerts):
    spending_allowed(client)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    item = approved_item(client, 40)
    ran_and_stopped(client, item["id"])

    blocked = propose(client, 40)
    elsewhere = propose(client, 40, slug="minigame")
    reviewed = client.post(f"/api/spend/{item['id']}/review", json=SEEN)
    after = propose(client, 40)

    assert blocked.status_code == 409 and f"trial #{item['id']}" in blocked.json()["detail"]
    assert "file its review first" in blocked.json()["detail"]
    assert elsewhere.status_code == 201
    assert reviewed.status_code == 201 and after.status_code == 201


def test_owner_gets_the_set_up_sheet_when_he_approves(client):
    spending_allowed(client)

    item = approved_item(client, 40)
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]
    sheet = next(t for t in tasks if t["title"].startswith(f"Set up trial #{item['id']}"))

    assert sheet["owner"] == "owner" and sheet["lane"] == "now"
    assert "| Total budget (the platform's own limit) | £40.00 |" in sheet["detail"]
    assert f"| End date | {END} |" in sheet["detail"] and item["tracked_url"] in sheet["detail"]


# ---- the business case ----

def test_the_business_case_is_worked_out_and_shown_as_a_table(client):
    spending_allowed(client)

    made = propose(client, 40).json()
    case, detail = made["item"]["business_case"], made["action"]["detail"]

    assert case["expected"]["visits"] == pytest.approx(200)
    assert case["expected"]["paid"] == pytest.approx(5)
    assert case["expected"]["lifetime_value_gbp"] == pytest.approx(29.1)
    assert case["expected"]["roi"] == pytest.approx(2.6375)
    assert case["expected"]["break_even_visit_to_paid"] == pytest.approx(0.2 / 29.1)
    assert case["worst"]["roi"] == -1 and case["best"]["roi"] > case["expected"]["roi"]
    assert "| Line | Plan | Basis |" in detail and "| Price | £5.00 | assumed: first trial" in detail
    assert "measured: Stripe's UK card fee, 2026-11-22" in detail
    assert "| ROI | +264% |" in detail and "| Worst: the whole £40.00 is lost | £0.00 | -100% |" in detail
    assert "**Big enough to tell?**" in detail and "**Kind:** return" in detail


def test_a_proposal_without_a_business_case_is_refused(client):
    spending_allowed(client)

    body = {k: v for k, v in AD.items() if k != "business_case"}
    refused = client.post("/api/projects/pailpal/spend", json={**body, "amount_gbp": 40})

    assert refused.status_code == 422 and "business_case" in refused.json()["detail"]


def test_a_business_case_names_every_missing_field(client):
    spending_allowed(client)
    cost = {"value": 0.2, "basis": "measured"}

    refused = propose(client, 40, business_case=case_with(price_gbp=None, cost_per_visit_gbp=cost, best=None))
    detail = refused.json()["detail"]

    assert refused.status_code == 422
    for field in ("business_case.price_gbp is missing", "business_case.cost_per_visit_gbp.source is missing",
                  "business_case.cost_per_visit_gbp.dates is missing", "business_case.best is missing"):
        assert field in detail


def test_an_assumption_needs_its_reason_and_a_rate_is_a_share(client):
    spending_allowed(client)

    refused = propose(client, 40, business_case=case_with(visit_to_signup={"value": 4, "basis": "assumed"}))

    assert refused.status_code == 422
    assert "business_case.visit_to_signup.reason is missing" in refused.json()["detail"]
    assert "0.04 for 4%" in refused.json()["detail"]


def test_a_losing_case_must_be_labelled_learning_and_name_what_it_unlocks(client):
    spending_allowed(client)
    dear = {"value": 5.0, "basis": "assumed", "reason": "competitive keywords", "source": "Google Ads keyword planner"}

    as_return = propose(client, 40, business_case=case_with(cost_per_visit_gbp=dear))
    no_unlock = propose(client, 40, business_case=case_with(cost_per_visit_gbp=dear, kind="learning"))
    learning = propose(client, 40, business_case=case_with(
        cost_per_visit_gbp=dear, kind="learning", unlocks="if a sign-up costs under £5, propose £100 for week 2"))

    assert as_return.status_code == 422 and "label it learning" in as_return.json()["detail"]
    assert no_unlock.status_code == 422 and "business_case.unlocks is missing" in no_unlock.json()["detail"]
    assert learning.status_code == 201 and "**It unlocks:** if a sign-up costs" in learning.json()["action"]["detail"]


def test_an_ad_funded_site_values_a_visit_by_its_measured_revenue(client):
    spending_allowed(client)
    case = {"revenue_model": "ads", "kind": "learning", "unlocks": "if visits cost under 1p, propose £50 more",
            "revenue_per_1000_visits_gbp": {"value": 3.0, "basis": "measured", "source": "tracker revenue and visits",
                                            "dates": "2026-10-23 to 2026-11-21"},
            "cost_per_visit_gbp": CASE["cost_per_visit_gbp"],
            "best": {"cost_per_visit_gbp": {"value": 0.05, "basis": "assumed", "reason": "long-tail keywords",
                                            "source": "Google Ads keyword planner"}},
            "results_needed": 1}

    made = propose(client, 40, business_case=case)
    expected = made.json()["item"]["business_case"]["expected"]

    assert made.status_code == 201, made.text
    assert expected["revenue_90d_gbp"] == pytest.approx(0.6) and expected["value_per_visit_gbp"] == pytest.approx(0.003)
    assert expected["paid"] is None and expected["break_even_cost_per_visit_gbp"] == pytest.approx(0.003)


def test_a_trial_too_small_to_tell_needs_a_reason(client):
    spending_allowed(client)

    small = propose(client, 20, success_threshold=5, business_case=case_with(results_needed=10))
    explained = propose(client, 20, success_threshold=5, business_case=case_with(
        results_needed=10, small_trial_reason="a first look at the cost per click, nothing more"))

    assert small.status_code == 422 and "too small to tell" in small.json()["detail"]
    assert "takes £50.00" in small.json()["detail"]
    assert explained.status_code == 201


# ---- the week: changes, readings, review ----

def test_the_owner_manages_within_what_owner_approved(client):
    spending_allowed(client)
    item = approved_item(client, 40)

    paused = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "pause_variant",
                                                               "target": "B", "why": "No clicks after 2 days"})
    keyword = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "pause_target",
                                                                "target": "bin collection", "why": "Too broad"})
    shifted = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "shift_budget",
                                                                "split": {"A": 0.7, "B": 0.3}, "why": "A converts"})
    new_copy = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "resume_variant",
                                                                 "target": "C", "why": "Try a new line"})
    new_keyword = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "resume_target",
                                                                    "target": "skip hire", "why": "Related"})
    over_cap = client.post(f"/api/spend/{item['id']}/log", json={"kind": "change", "change": "shift_budget",
                                                                 "split": {"A": 1.0, "B": 0.5}, "why": "More"})
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]

    assert paused.status_code == 201 and paused.json()["entry"]["what"] == "Pause variant B"
    assert paused.json()["entry"]["why"] == "No clicks after 2 days" and paused.json()["task_for_owner"]["owner"] == "owner"
    assert keyword.status_code == 201 and shifted.status_code == 201
    assert new_copy.status_code == 409 and "new copy is a new proposal" in new_copy.json()["detail"]
    assert new_keyword.status_code == 409 and "not in the approved targeting" in new_keyword.json()["detail"]
    assert over_cap.status_code == 409 and "daily cap of £1.00" in over_cap.json()["detail"]
    assert any(t["owner"] == "owner" and t["title"].startswith("On Google Ads: pause variant B") for t in tasks)
    assert [e["kind"] for e in item_now(client, item["id"])["log"][:3]] == ["change", "change", "change"]


def test_daily_readings_are_logged(client):
    spending_allowed(client)
    item = approved_item(client, 40)

    reading = client.post(f"/api/spend/{item['id']}/log", json={"kind": "reading", "visits": 31, "signups": 2,
                                                                "note": "Stop rule not met"})
    empty_reading = client.post(f"/api/spend/{item['id']}/log", json={"kind": "reading"})

    assert reading.status_code == 201
    assert reading.json()["entry"]["detail"] == {"day": db.today(), "visits": 31, "signups": 2}
    assert empty_reading.status_code == 422


def test_a_proposal_cannot_be_managed(client):
    spending_allowed(client)
    made = propose(client, 40).json()

    change = client.post(f"/api/spend/{made['item']['id']}/log", json={"kind": "change", "change": "pause_variant",
                                                                       "target": "A", "why": "x"})

    assert change.status_code == 409


def test_the_review_closes_the_trial_and_feeds_the_learning_loop(client, alerts):
    spending_allowed(client)
    item = approved_item(client, 40)
    ran_and_stopped(client, item["id"], 20)

    made = client.post(f"/api/spend/{item['id']}/review", json=SEEN)
    closed = made.json()["item"]
    review = closed["review"]["numbers"]
    lines = {line["line"]: line for line in review["lines"]}
    experiment = made.json()["experiment"]
    again = client.post(f"/api/spend/{item['id']}/review", json=SEEN)
    reviews = client.get("/api/spend/reviews?limit=10").json()["reviews"]
    calibration = client.get("/api/spend/calibration").json()

    assert made.status_code == 201 and closed["status"] == "closed" and closed["committed_gbp"] == 0
    assert review["result"] == pytest.approx(2.5) and review["meets_threshold"] is False
    assert lines["visit_to_signup"]["plan"] == pytest.approx(0.1) and lines["visit_to_signup"]["actual"] == pytest.approx(0.08)
    assert lines["visit_to_signup"]["error_pct"] == pytest.approx(-20)
    assert lines["visits"]["plan"] == pytest.approx(100)          # the plan scaled to the £20 actually spent
    assert review["actual_roi"] == pytest.approx(-0.75)
    assert review["projected_lifetime_roi"] == pytest.approx((29.1 - 20) / 20)
    assert "| Visit to sign-up | 10.0% | 8.0% | -20% |" in closed["review_md"]
    assert (experiment["channel"], experiment["status"], experiment["verdict"]) == ("paid", "done", "loss")
    assert again.status_code == 409
    assert reviews[0]["item_id"] == item["id"] and reviews[0]["verdict"] == "loss" and reviews[0]["platform"] == "Google Ads"
    assert reviews[0]["learning"].startswith("Sign-ups cost £2.50")
    assert calibration["trials"] == 1 and calibration["losses"] == 1
    assert any(line["line"] == "visit_to_signup" and "1.2x" in line["text"] for line in calibration["lines"])
    assert any("Trial review" in text and "loss" in text for text in alerts)


def test_a_review_waits_for_the_last_day_or_a_stop(client):
    spending_allowed(client)
    item = approved_item(client, 40)
    spent(client, item["id"], 10)

    early = client.post(f"/api/spend/{item['id']}/review", json=SEEN)
    sql(client, "UPDATE spend_items SET ends_on = ? WHERE id = ?", (db.today(), item["id"]))
    on_the_last_day = client.post(f"/api/spend/{item['id']}/review", json=SEEN)

    assert early.status_code == 409 and "stop it first" in early.json()["detail"]
    assert on_the_last_day.status_code == 201 and on_the_last_day.json()["item"]["status"] == "closed"


def test_a_trial_that_never_ran_needs_no_review(client):
    spending_allowed(client)
    item = approved_item(client, 40)
    client.post(f"/api/spend/{item['id']}/stop")

    review = client.post(f"/api/spend/{item['id']}/review", json=SEEN)
    next_one = propose(client, 40)

    assert review.status_code == 409 and "nothing to review" in review.json()["detail"]
    assert next_one.status_code == 201


def test_the_owner_brief_carries_the_trial_and_the_learning_loop(client):
    spending_allowed(client)
    owner_sets_envelope(client, BIG, BIG, slug="minigame")
    done = approved_item(client, 40, slug="minigame")
    ran_and_stopped(client, done["id"])
    client.post(f"/api/spend/{done['id']}/review", json=SEEN)
    live = approved_item(client, 40)
    asked = client.post(f"/api/spend/{live['id']}/live", json={"author": "owner"}).json()
    approve(client, asked["action"]["id"])
    conn = connect(client)
    project = conn.execute("SELECT * FROM projects WHERE slug = 'pailpal'").fetchone()

    summary = spend.owner_summary(conn, dict(project))
    conn.close()

    assert summary["live_trial"]["id"] == live["id"] and summary["live_trial"]["due_daily"] is True
    assert summary["live_trial"]["utm_campaign"] == f"trial-{live['id']}"
    assert [r["item_id"] for r in summary["trial_reviews"]] == [done["id"]]
    assert summary["calibration"] and "text" in summary["calibration"][0]


def test_a_live_trial_makes_a_weekly_owner_due_daily_and_the_brief_carries_the_loop_once(client):
    # Arrange: PailPal has a weekly owner that already ran today, and a trial the owner has set live
    asked = client.patch("/api/projects/pailpal/owner",
                         json={"owner_enabled": True, "cadence": "weekly", "author": "owner"}).json()
    approve(client, asked["owner_enabled_request"]["id"])
    run = client.post("/api/agent/runs", json={"project": "pailpal"}).json()
    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "summary": "Ran", "cost_usd": 0.5})
    quiet = client.get("/api/agent/owners").json()["owners"][0]
    spending_allowed(client)
    live = approved_item(client, 40)
    set_live = client.post(f"/api/spend/{live['id']}/live", json={"author": "owner"}).json()
    approve(client, set_live["action"]["id"])

    # Act
    listed = client.get("/api/agent/owners").json()["owners"][0]
    brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    assert (quiet["live_trial"], quiet["why_not_due"]) == (False, "it already ran this week")
    assert (listed["live_trial"], listed["cadence"]) == (True, "weekly")
    assert listed["why_not_due"] == "it already ran today"          # the daily rule now, whatever the cadence
    assert brief["live_trial"] is True and brief["spend"]["live_trial"]["id"] == live["id"]
    assert brief["trial_reviews"] == [] and brief["calibration"]["trials"] == 0
    assert "trial_reviews" not in brief["spend"] and "calibration" not in brief["spend"]


def test_the_monday_line_carries_the_trials(client, alerts):
    spending_allowed(client)
    item = approved_item(client, 40)
    ran_and_stopped(client, item["id"])
    client.post(f"/api/spend/{item['id']}/review", json=SEEN)

    sent = client.post("/api/review/weekly/send").json()

    assert "Paid trials reviewed: PailPal Google Ads £20.00" in sent["text"] and "(loss)" in sent["text"]


# ---- spending is never a plain action ----

@pytest.mark.parametrize("title, code", [
    ("Buy a £20 featured listing on Product Hunt", 409),
    ("Spend £50 on Reddit ads for PailPal", 409),
    ("Run paid ads at $30 a week", 409),
    ("Set the price to £4.99 a month", 201),
    ("Fix ads.txt so AdSense pays the £8.64 a day again", 201),
])
def test_an_agent_cannot_ask_for_spending_as_a_plain_action(client, title, code):
    made = client.post("/api/actions", json={"project": "pailpal", "title": title, "kind": "monetise",
                                             "risk": "approval", "status": "proposed"})

    assert made.status_code == code, made.text
    if code == 409:
        assert "POST /api/projects/{slug}/spend" in made.json()["detail"]


# ---- shapes and errors ----

def test_the_portfolio_lists_every_project_with_money(client):
    spending_allowed(client)
    approved_item(client, 25)

    portfolio = client.get("/api/spend").json()
    row = portfolio["projects"][0]

    assert set(portfolio) >= {"settings", "frozen", "totals", "projects", "waiting_for_owner", "month", "spending_on",
                              "trial_reviews", "calibration"}
    assert set(row) >= {"slug", "launch_budget_gbp", "max_drawdown_gbp", "committed_gbp", "actual_gbp",
                        "revenue_since_gbp", "drawdown_gbp", "headroom_gbp", "frozen"}
    assert (row["slug"], row["committed_gbp"], row["live_items"]) == ("pailpal", 25, 1)
    assert portfolio["totals"]["committed_gbp"] == 25


@pytest.mark.parametrize("path, method, body, code", [
    ("/api/projects/nothing/spend", "get", None, 404),
    ("/api/projects/nothing/spend", "post", {**AD, "amount_gbp": 5}, 404),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 0}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "kind": "bribe"}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "starts_on": "2026-12-02", "ends_on": "2026-12-01"}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "daily_cap_gbp": 6}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "metric": "signups"}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "hypothesis": ""}, 422),
    ("/api/projects/pailpal/spend", "post", {**AD, "amount_gbp": 5, "run_id": 999}, 422),
    ("/api/projects/pailpal/spend/envelope", "put", {"launch_budget_gbp": -1, "max_drawdown_gbp": 1}, 422),
    ("/api/spend/settings", "put", {"portfolio_max_drawdown_gbp": 1}, 422),
    ("/api/spend/999/actual", "post", {"actual_gbp": 1, "evidence": "x"}, 404),
    ("/api/spend/999/pause", "post", None, 404),
    ("/api/spend/999/stop", "post", None, 404),
    ("/api/spend/999/resume", "post", None, 404),
    ("/api/spend/999/live", "post", None, 404),
    ("/api/spend/999/log", "post", {"kind": "reading", "visits": 1}, 404),
    ("/api/spend/999/review", "post", SEEN, 404),
    ("/api/spend/reviews?limit=0", "get", None, 422),
])
def test_errors(client, path, method, body, code):
    response = getattr(client, method)(path, **({"json": body} if body is not None else {}))

    assert response.status_code == code, response.text


def test_invalid_collector_revenue_cannot_raise_spending_headroom(client):
    spending_allowed(client, launch=200, drawdown=50)
    backdate_envelope(client, 10)
    revenue_on(client, 3, 30)
    revenue_on(client, 2, 1e308)
    revenue_on(client, 1, 1e308)

    page = client.get("/api/projects/pailpal/spend").json()

    assert page["revenue_since_gbp"] == 30
    assert page["headroom"]["terms"]["max_drawdown"] == 80
