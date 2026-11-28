"""the owner's delegated approval limits (23 Nov 2026, logic/limits.py): the owner sets the limits once with their key; a request
inside them (a site's budget, an owner for a low-stage site, a trial) is approved by the tracker itself through the
same code path as their own approval, recorded with approver `limit` and posted to Discord once; anything outside waits
for them with the limit it exceeds. Level 2, a higher stage and a later kill date are never delegated, nothing is
approved under expired limits or while SP_OWNER_KEY is unset, and lowering or clearing the limits needs no key."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, sql  # noqa: E402,F401
from test_api_spend import AD, OWNER, KEY, approve, item_now, owner_sets_caps, owner_sets_envelope  # noqa: E402

from app import config, db  # noqa: E402
from app.logic import notify  # noqa: E402
from app.logic.util import shift  # noqa: E402

BIG = 10_000
UNTIL = shift(db.today(), 60)
FORM = {"site_budget_max_gbp": 60, "site_budgets_total_max_gbp": 200, "trial_max_gbp": 25,
        "owner_enable_max_stage": 1, "expires_on": UNTIL}


@pytest.fixture
def keyed(monkeypatch):
    """SP_OWNER_KEY is configured: the owner can set limits, budgets and caps (with their key)."""
    monkeypatch.setattr(config, "OWNER_KEY", KEY)


@pytest.fixture
def posts(monkeypatch):
    """Every Discord post the app makes, in order, with the username it goes out under (no network)."""
    sent = []
    monkeypatch.setattr(notify, "post", lambda text: sent.append((str(text), getattr(text, "username", None))) or True)
    return sent


CONSOLE = {"Sec-Fetch-Site": "same-origin"}       # a call from the console's own page (no key needed to ask)


def owner_sets_limits(test_client, **changes) -> dict:
    """What the Limits box does for the owner: ask, then approve the request with their key in the same click."""
    asked = test_client.put("/api/spend/limits", json={**FORM, **changes, "author": "owner"}, headers=CONSOLE)
    assert asked.status_code == 202, asked.text
    approve(test_client, asked.json()["action"]["id"])
    return test_client.get("/api/spend/limits").json()


def agent_asks_envelope(test_client, launch: float, drawdown: float, slug: str = "pailpal"):
    return test_client.put(f"/api/projects/{slug}/spend/envelope",
                           json={"launch_budget_gbp": launch, "max_drawdown_gbp": drawdown})


def agent_asks_owner(test_client, slug: str = "pailpal"):
    return test_client.patch(f"/api/projects/{slug}/owner", json={"owner_enabled": True})


def asked_in_owners_name(test_client, path: str, method: str, body: dict):
    """What `sp budget` and `sp owner --enable` send for the owner: a request labelled as their, approved by nobody."""
    return test_client.request(method, path, json={**body, "author": "owner"})


def console_sets_envelope(test_client, launch: float, drawdown: float, slug: str = "pailpal"):
    """What the Spend panel does for the owner: ask, then approve in the same click only if it still waits (inside their
    delegated limits the tracker has approved it already: static/js/spend.js)."""
    asked = test_client.put(f"/api/projects/{slug}/spend/envelope", headers=CONSOLE,
                            json={"launch_budget_gbp": launch, "max_drawdown_gbp": drawdown, "author": "owner"})
    if asked.json().get("waiting_for_owner"):
        approve(test_client, asked.json()["action"]["id"])
    return asked


def propose(test_client, amount: float, slug: str = "pailpal", **changes):
    return test_client.post(f"/api/projects/{slug}/spend", json={**AD, "amount_gbp": amount, **changes})


def at_stage(test_client, stage: int, slug: str) -> None:
    """The site is at `stage` (pinned, as if the owner had pinned it earlier)."""
    sql(test_client, "INSERT INTO owners(project_id, stage, stage_pinned, stage_checked_at, updated_at) "
                     "SELECT id, ?, 1, ?, ? FROM projects WHERE slug = ?", (stage, db.now(), db.now(), slug))


def action(test_client, action_id: int) -> dict:
    return next(a for a in test_client.get("/api/actions").json()["actions"] if a["id"] == action_id)


def budget_room(test_client, launch: float = 100, slug: str = "pailpal") -> None:
    """the owner has set the portfolio caps and this site's budget, so a trial can go to them (or under their limits)."""
    owner_sets_caps(test_client, BIG, BIG)
    owner_sets_envelope(test_client, launch, launch, slug)


# ---- setting the limits ----

def test_no_limits_are_in_force_until_owner_sets_them_and_the_form_offers_the_defaults(client, keyed):
    # Arrange: a fresh tracker

    # Act
    found = client.get("/api/spend/limits").json()

    # Assert
    assert found["limits"] is None and found["active"] is False and "no limits are set" in found["why_inactive"]
    assert found["defaults"] == {"site_budget_max_gbp": 60.0, "site_budgets_total_max_gbp": 200.0,
                                 "trial_max_gbp": 25.0, "owner_enable_max_stage": 1, "expires_on": "2027-01-31"}
    assert found["approved"] == [] and found["key_configured"] is True


def test_owner_sets_the_limits_with_his_key_in_one_click(client, keyed, posts):
    # Arrange
    asked = client.put("/api/spend/limits", json={**FORM, "author": "owner"})

    # Act
    approve(client, asked.json()["action"]["id"])
    found = client.get("/api/spend/limits").json()

    # Assert
    assert asked.status_code == 202 and asked.json()["action"]["kind"] == "spend"
    assert asked.json()["limits"]["active"] is False                       # nothing changes before their approval
    assert found["active"] is True and found["limits"] == {**FORM, "site_budget_max_gbp": 60.0,
                                                           "site_budgets_total_max_gbp": 200.0,
                                                           "trial_max_gbp": 25.0}
    assert found["set_at"] and found["owner_budget_usd"] == 3
    assert action(client, asked.json()["action"]["id"])["status"] == "done"
    assert any("Limits for Gaffer set" in text for text, _ in posts)


def test_without_the_key_configured_limits_cannot_be_set_or_raised(client, monkeypatch):
    # Arrange
    monkeypatch.setattr(config, "OWNER_KEY", "")

    # Act
    asked = client.put("/api/spend/limits", json={**FORM, "author": "owner"})

    # Assert
    assert asked.status_code == 409 and "Set the owner approval key first" in asked.json()["detail"]
    assert client.get("/api/spend/limits").json()["limits"] is None
    assert client.get("/api/actions").json()["actions"] == []


def test_the_agent_cannot_approve_its_own_request_to_raise_the_limits(client, keyed):
    # Arrange: the agent asks for limits (it may ask; only the owner approves)
    asked = client.put("/api/spend/limits", json=FORM).json()

    # Act
    plain = client.post(f"/api/actions/{asked['action']['id']}/approve")
    forged = client.post(f"/api/actions/{asked['action']['id']}/approve", headers={"Sec-Fetch-Site": "same-origin"})
    wrong = client.post(f"/api/actions/{asked['action']['id']}/approve",
                        headers={"Sec-Fetch-Site": "same-origin", "X-Owner-Key": "a guess"})

    # Assert
    assert [plain.status_code, forged.status_code, wrong.status_code] == [403, 403, 403]
    assert client.get("/api/spend/limits").json()["active"] is False
    assert action(client, asked["action"]["id"])["status"] == "proposed"


def test_raising_any_limit_waits_for_owner(client, keyed):
    # Arrange
    owner_sets_limits(client)

    # Act: the agent asks for a higher trial limit and a later expiry
    asked = client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 80, "expires_on": shift(UNTIL, 30)})

    # Assert
    assert asked.status_code == 202 and sorted(asked.json()["raised"]) == ["expires_on", "trial_max_gbp"]
    assert client.get("/api/spend/limits").json()["limits"]["trial_max_gbp"] == 25


def test_lowering_the_limits_needs_no_key(client, keyed, monkeypatch):
    # Arrange: the owner set the limits; then the key is gone from the server
    owner_sets_limits(client)
    monkeypatch.setattr(config, "OWNER_KEY", "")

    # Act: the agent lowers the trial limit and brings the expiry forward, with no key
    lowered = client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 10, "expires_on": shift(db.today(), 5)})

    # Assert
    assert lowered.status_code == 200 and lowered.json()["applied"] is True
    found = lowered.json()["limits"]
    assert found["limits"]["trial_max_gbp"] == 10 and found["limits"]["expires_on"] == shift(db.today(), 5)
    assert found["narrowed_at"] and found["changed_by"] == "agent"
    assert not [a for a in client.get("/api/actions").json()["actions"] if a["status"] == "proposed"]
    assert any(a["title"].startswith("Limits for Gaffer narrowed") for a in client.get("/api/actions").json()["actions"])


def test_clearing_the_limits_needs_no_key_and_drops_a_wider_set_still_waiting(client, keyed, posts):
    # Arrange: limits in force, and the agent's request to raise them waiting for the owner
    owner_sets_limits(client)
    waiting = client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 90}).json()

    # Act
    cleared = client.delete("/api/spend/limits")
    late = client.post(f"/api/actions/{waiting['action']['id']}/approve", json={}, headers=OWNER)

    # Assert
    assert cleared.status_code == 200 and cleared.json()["limits"]["limits"] is None
    assert cleared.json()["limits"]["active"] is False
    assert action(client, waiting["action"]["id"])["status"] == "failed" and late.status_code == 409
    assert any("Limits for Gaffer cleared" in text for text, _ in posts)


# ---- inside and outside, each limit ----

def test_a_site_budget_inside_the_limit_is_approved_at_once(client, keyed, posts):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    posts.clear()

    # Act
    asked = agent_asks_envelope(client, 50, 60)

    # Assert
    body = asked.json()
    assert asked.status_code == 200 and body["approved_under_limit"] is True and body["waiting_for_owner"] is False
    assert body["spend"]["envelope"]["launch_budget_gbp"] == 50 and body["spend"]["envelope"]["max_drawdown_gbp"] == 60
    assert body["change"]["state"] == "applied" and body["action"]["status"] == "done"
    assert body["action"]["approver"] == "limit"


def test_a_site_budget_above_the_per_site_limit_waits_for_owner_with_the_reason(client, keyed, posts):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    posts.clear()

    # Act
    asked = agent_asks_envelope(client, 80, 60)
    page = client.get("/api/projects/pailpal/spend").json()

    # Assert
    body = asked.json()
    assert asked.status_code == 202 and body["approved_under_limit"] is False
    assert "launch budget of £80.00 is above your per-site limit of £60.00" in body["limit_why"]
    assert page["envelope"]["launch_budget_gbp"] == 0
    assert "per-site limit" in page["waiting_for_owner"][0]["limit_why"]
    assert len(posts) == 1 and "Waiting for approval" in posts[0][0] and "Outside your limits" in posts[0][0]


def test_a_maximum_drawdown_above_the_per_site_limit_also_waits(client, keyed):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)

    # Act
    asked = agent_asks_envelope(client, 40, 61)

    # Assert
    assert asked.status_code == 202 and "maximum drawdown of £61.00" in asked.json()["limit_why"]


def test_a_trial_inside_the_limit_is_approved_at_once(client, keyed):
    # Arrange
    budget_room(client)
    owner_sets_limits(client)

    # Act
    made = propose(client, 20)

    # Assert
    body = made.json()
    assert made.status_code == 201 and body["approved_under_limit"] is True
    assert body["item"]["status"] == "approved" and body["item"]["approved_gbp"] == 20
    assert body["action"]["status"] == "approved" and body["action"]["approver"] == "limit"
    assert any(e["what"] == "Approved under the owner's limit: up to £20.00" and e["author"] == "limit"
               for e in body["item"]["log"])
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]
    assert any(t["title"].startswith(f"Set up trial #{body['item']['id']}") and t["owner"] == "owner" for t in tasks)


def test_a_trial_above_the_limit_waits_for_owner_with_the_reason(client, keyed):
    # Arrange
    budget_room(client)
    owner_sets_limits(client)

    # Act
    made = propose(client, 30)
    item = item_now(client, made.json()["item"]["id"])

    # Assert
    assert made.json()["approved_under_limit"] is False and item["status"] == "proposed"
    assert "its total of £30.00 is above your trial limit of £25.00" in item["limit_why"]


def test_a_trial_inside_the_limit_still_needs_every_other_rule(client, keyed):
    # Arrange: its window ended yesterday (it still reaches the owner, who may decide; the limit may not)
    budget_room(client)
    owner_sets_limits(client)

    # Act
    made = propose(client, 10, starts_on=shift(db.today(), -3), ends_on=shift(db.today(), -1))

    # Assert
    assert made.json()["approved_under_limit"] is False
    assert f"its window ended on {shift(db.today(), -1)}" in made.json()["limit_why"]


def test_a_trial_that_needs_a_budget_is_not_approved_by_the_limits(client, keyed):
    # Arrange: limits in force, but no budget for the site
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)

    # Act
    made = propose(client, 10).json()

    # Assert
    assert made["needs_budget"] is True and made["approved_under_limit"] is False
    assert item_now(client, made["item"]["id"])["status"] == "needs_budget"


def test_an_owner_for_a_site_at_or_below_the_stage_limit_is_turned_on_at_once(client, keyed, posts):
    # Arrange: PailPal is at stage 1 (live, under 100 visitors a week)
    owner_sets_limits(client)
    posts.clear()

    # Act
    asked = agent_asks_owner(client)

    # Assert
    assert asked.status_code == 200 and asked.json()["owner_enabled"] is True
    assert asked.json()["owner_enabled_request"] is None and asked.json()["stage"] == 1
    assert len(posts) == 1 and "approved under your limit" in posts[0][0]


def test_an_owner_for_a_site_above_the_stage_limit_waits_for_owner(client, keyed):
    # Arrange
    at_stage(client, 2, "minigame")
    owner_sets_limits(client)

    # Act
    asked = agent_asks_owner(client, "minigame")

    # Assert
    assert asked.status_code == 202 and asked.json()["owner_enabled"] is False
    waiting = client.get("/api/spend/limits").json()["outside"]
    assert [w["kind"] for w in waiting] == ["owner"]
    assert "Mini Game is at stage 2" in waiting[0]["why"] and "owner limit of stage 1" in waiting[0]["why"]


def test_the_total_of_every_sites_launch_budgets_has_its_own_limit(client, keyed):
    # Arrange: £60 each, £100 in all
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client, site_budgets_total_max_gbp=100)
    first = agent_asks_envelope(client, 60, 60, "pailpal")

    # Act
    second = agent_asks_envelope(client, 60, 60, "minigame")

    # Assert
    assert first.json()["approved_under_limit"] is True
    assert second.status_code == 202 and second.json()["approved_under_limit"] is False
    assert "would come to £120.00, above your limit of £100.00 for all sites" in second.json()["limit_why"]


def test_the_total_never_goes_above_the_portfolio_maximum_drawdown(client, keyed):
    # Arrange: the portfolio may be down £50 at most
    owner_sets_caps(client, 50, BIG)
    owner_sets_limits(client)

    # Act
    asked = agent_asks_envelope(client, 60, 60)

    # Assert
    assert asked.json()["approved_under_limit"] is False
    assert "above the portfolio's maximum drawdown of £50.00" in asked.json()["limit_why"]


def test_a_budget_request_on_a_frozen_site_waits_for_owner(client, keyed):
    # Arrange: a spend the owner never approved froze the site
    budget_room(client)
    made = propose(client, 10).json()
    client.post(f"/api/spend/{made['item']['id']}/stop")
    client.post(f"/api/spend/{made['item']['id']}/actual", json={"actual_gbp": 5, "evidence": "Ads dashboard"})
    owner_sets_limits(client)

    # Act: approving a budget lifts a freeze, and only the owner lifts a freeze
    asked = agent_asks_envelope(client, 50, 50)

    # Assert
    assert asked.json()["approved_under_limit"] is False and "frozen" in asked.json()["limit_why"]
    assert client.get("/api/projects/pailpal/spend").json()["frozen"] is True


# ---- expiry and the key ----

def test_nothing_is_approved_after_the_limits_expire(client, keyed):
    # Arrange: limits that ended yesterday
    owner_sets_caps(client, BIG, BIG)
    found = owner_sets_limits(client, expires_on=shift(db.today(), -1))

    # Act
    asked = agent_asks_envelope(client, 10, 10)

    # Assert
    assert found["active"] is False and found["expired"] is True and "expired" in found["why_inactive"]
    assert asked.status_code == 202 and asked.json()["approved_under_limit"] is False
    assert "expired" in asked.json()["limit_why"]


def test_limits_still_apply_on_their_last_day(client, keyed):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client, expires_on=db.today())

    # Act
    asked = agent_asks_envelope(client, 10, 10)

    # Assert
    assert asked.json()["approved_under_limit"] is True


def test_nothing_is_approved_under_the_limits_while_the_key_is_unset(client, keyed, monkeypatch):
    # Arrange: the owner set limits; then SP_OWNER_KEY is removed from the server
    owner_sets_limits(client)
    monkeypatch.setattr(config, "OWNER_KEY", "")

    # Act: an owner request (owner requests need no key to be asked for)
    asked = agent_asks_owner(client)

    # Assert
    assert asked.status_code == 202 and asked.json()["owner_enabled"] is False
    assert "SP_OWNER_KEY" in client.get("/api/spend/limits").json()["why_inactive"]


# ---- the sweep when the owner sets the limits ----

def test_setting_the_limits_approves_the_waiting_requests_inside_them_and_only_those(client, keyed, posts):
    # Arrange: requests already waiting for the owner, before they set any limits
    owner_sets_caps(client, BIG, BIG)
    owner_sets_envelope(client, 30, 30, "pailpal")
    owner_sets_envelope(client, 50, 50, "minigame")
    small = propose(client, 20, "pailpal").json()                  # inside the trial limit
    big = propose(client, 40, "minigame").json()                     # above it
    budget = agent_asks_envelope(client, 50, 50, "chat-ledger").json()   # inside; £130 in all
    at_stage(client, 2, "minigame")
    owner_inside = agent_asks_owner(client, "pailpal").json()       # stage 1
    owner_outside = agent_asks_owner(client, "minigame").json()       # stage 2
    assert small["approved_under_limit"] is False and budget["approved_under_limit"] is False
    posts.clear()

    # Act
    found = owner_sets_limits(client)

    # Assert
    assert item_now(client, small["item"]["id"], "pailpal")["status"] == "approved"
    assert item_now(client, big["item"]["id"], "minigame")["status"] == "proposed"
    assert client.get("/api/projects/chat-ledger/spend").json()["envelope"]["launch_budget_gbp"] == 50
    assert client.get("/api/projects/pailpal/owner").json()["owner"]["owner_enabled"] is True
    assert client.get("/api/projects/minigame/owner").json()["owner"]["owner_enabled"] is False
    assert action(client, owner_outside["owner_enabled_request"]["id"])["status"] == "proposed"
    assert sorted(a["kind"] for a in found["approved"]) == ["envelope", "owner", "trial"]
    assert sorted(w["kind"] for w in found["outside"]) == ["owner", "trial"]
    assert owner_inside["owner_enabled_request"]["id"] in [a["action_id"] for a in found["approved"]]
    assert len([text for text, _ in posts if "approved under your limit" in text]) == 3


def test_a_request_outside_is_not_approved_later_until_owner_sets_the_limits_again(client, keyed):
    # Arrange: a trial checked and found outside the limits
    budget_room(client)
    owner_sets_limits(client, trial_max_gbp=10)
    made = propose(client, 20).json()

    # Act: the agent lowers another limit (no sweep), then the owner raises the trial limit (a sweep)
    client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 10, "site_budget_max_gbp": 50})
    after_narrowing = item_now(client, made["item"]["id"])["status"]
    owner_sets_limits(client, trial_max_gbp=25)

    # Assert
    assert made["approved_under_limit"] is False and after_narrowing == "proposed"
    assert item_now(client, made["item"]["id"])["status"] == "approved"


def test_a_budget_approved_under_the_limits_brings_the_waiting_trial_to_its_own_check(client, keyed, posts):
    # Arrange: a trial waiting for a budget, and limits that cover both
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    waiting = propose(client, 20).json()
    posts.clear()

    # Act: the agent asks for a budget inside the limits
    agent_asks_envelope(client, 50, 50)

    # Assert: the budget makes room, the trial goes to the owner's queue and is approved under their limit at once
    assert waiting["needs_budget"] is True
    assert item_now(client, waiting["item"]["id"])["status"] == "approved"
    assert [text.split(":")[0] for text, _ in posts] == ["**Gaffer · PailPal", "**Gaffer · PailPal"]
    assert all("approved under your limit" in text for text, _ in posts)


# ---- never delegated ----

def test_level_two_a_higher_stage_and_a_later_kill_date_are_never_delegated(client, keyed):
    # Arrange: the widest limits the owner could set, and an owner already on
    owner_sets_limits(client, owner_enable_max_stage=4)
    agent_asks_owner(client)
    client.patch("/api/projects/pailpal/owner", json={"kill_on": shift(db.today(), 30), "author": "owner"})

    # Act
    level = client.patch("/api/projects/pailpal/owner", json={"level": 2}).json()
    stage = client.patch("/api/projects/pailpal/owner", json={"stage": 3}).json()
    kill = client.patch("/api/projects/pailpal/owner", json={"kill_on": shift(db.today(), 90)}).json()
    owner_sets_limits(client, owner_enable_max_stage=4, trial_max_gbp=30)           # a sweep
    owner_now = client.get("/api/projects/pailpal/owner").json()["owner"]

    # Assert
    assert owner_now["level"] == 1 and owner_now["stage"] == 1 and owner_now["kill_on"] == shift(db.today(), 30)
    for request in (level["level_request"], stage["stage_request"], kill["kill_on_request"]):
        assert action(client, request["id"])["status"] == "proposed"


def test_resuming_and_marking_live_are_never_delegated_so_an_approved_trial_still_needs_owner(client, keyed):
    # Arrange: a trial approved under the limits
    budget_room(client)
    owner_sets_limits(client)
    made = propose(client, 20).json()

    # Act: the agent says it is live
    live = client.post(f"/api/spend/{made['item']['id']}/live", json={"note": "Set up"})
    item = item_now(client, made["item"]["id"])
    forged = client.post(f"/api/actions/{live.json()['action']['id']}/approve", json={})

    # Assert
    assert made["item"]["status"] == "approved"
    assert live.status_code == 202 and item["status"] == "approved" and item["live_at"] is None
    assert action(client, live.json()["action"]["id"])["status"] == "proposed" and forged.status_code == 403
    approve(client, live.json()["action"]["id"])                    # the owner marks it live themselves
    assert item_now(client, made["item"]["id"])["status"] == "live"


def test_the_portfolio_caps_are_never_delegated(client, keyed):
    # Arrange
    owner_sets_limits(client)

    # Act
    asked = client.put("/api/spend/settings", json={"portfolio_max_drawdown_gbp": 10, "portfolio_monthly_cap_gbp": 10})

    # Assert
    assert asked.status_code == 202 and action(client, asked.json()["action"]["id"])["status"] == "proposed"


def test_owners_own_budget_from_the_console_inside_the_limits_is_approved_at_once_and_not_approved_twice(client, keyed,
                                                                                                         posts):
    # Arrange: limits that cover it
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    posts.clear()

    # Act: the owner sets a budget on the project page
    asked = console_sets_envelope(client, 40, 40)
    again = client.post(f"/api/actions/{asked.json()['action']['id']}/approve", json={}, headers=OWNER)

    # Assert: approved under their limit, so the console must not (and cannot) approve it a second time
    assert asked.status_code == 200 and asked.json()["approved_under_limit"] is True
    assert asked.json()["waiting_for_owner"] is False
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 40
    assert again.status_code == 409
    assert [a["kind"] for a in client.get("/api/spend/limits").json()["approved"]] == ["envelope"]
    assert len(posts) == 1 and "approved under your limit" in posts[0][0]


def test_the_planning_asked_for_in_owners_name_is_all_approved_by_his_one_click_on_the_limits(client, keyed, posts):
    # Arrange: like the live tracker on 23 Nov: owners and budgets asked for in the owner's name (sp owner --enable,
    # sp budget) before any limits, £200 of budgets in all, and a portfolio maximum drawdown of £200
    owner_sets_caps(client, 200, BIG)
    owners = [asked_in_owners_name(client, f"/api/projects/{slug}/owner", "PATCH", {"owner_enabled": True}).json()
              for slug in ("pailpal", "minigame", "chat-ledger")]
    budgets = [asked_in_owners_name(client, f"/api/projects/{slug}/spend/envelope", "PUT",
                                  {"launch_budget_gbp": amount, "max_drawdown_gbp": amount}).json()
               for slug, amount in (("pailpal", 60), ("minigame", 60), ("chat-ledger", 40), ("someday", 40))]
    posts.clear()

    # Act: the owner's one click
    found = owner_sets_limits(client)

    # Assert
    asked = [o["owner_enabled_request"]["id"] for o in owners] + [b["action"]["id"] for b in budgets]
    assert all(action(client, a)["approver"] == "limit" and action(client, a)["status"] == "done" for a in asked)
    assert found["outside"] == [] and len(found["approved"]) == 7
    assert found["site_budgets_total_gbp"] == 200
    for slug in ("pailpal", "minigame", "chat-ledger"):
        assert client.get(f"/api/projects/{slug}/owner").json()["owner"]["owner_enabled"] is True
    assert len([text for text, _ in posts if "approved under your limit" in text]) == 7


def test_owners_own_request_outside_the_limits_waits_with_the_reason_in_its_post(client, keyed, posts):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    posts.clear()

    # Act
    asked = asked_in_owners_name(client, "/api/projects/pailpal/spend/envelope", "PUT",
                               {"launch_budget_gbp": 80, "max_drawdown_gbp": 30})

    # Assert
    assert asked.status_code == 202 and asked.json()["approved_under_limit"] is False
    assert len(posts) == 1 and "Waiting for approval" in posts[0][0]
    assert "Outside your limits: its launch budget of £80.00 is above your per-site limit of £60.00" in posts[0][0]


def test_an_owner_switched_off_at_level_two_does_not_come_back_on_under_the_limits(client, keyed):
    # Arrange: the owner gave PailPal's owner level 2; then it was switched off and its stage pinned low (neither needs
    # an approval)
    owner_sets_limits(client)
    agent_asks_owner(client)
    level = client.patch("/api/projects/pailpal/owner", json={"level": 2, "author": "owner"}).json()
    approve(client, level["level_request"]["id"])
    client.patch("/api/projects/pailpal/owner", json={"owner_enabled": False})
    client.patch("/api/projects/pailpal/owner", json={"stage": 0})

    # Act: the owner is asked for again
    asked = agent_asks_owner(client)

    # Assert: it would come back at level 2, which only the owner gives, so it waits for them and says so
    assert asked.status_code == 202 and asked.json()["owner_enabled"] is False
    request = asked.json()["owner_enabled_request"]
    assert action(client, request["id"])["status"] == "proposed"
    assert "level 2 (ship within limits)" in action(client, request["id"])["detail"]
    outside = client.get("/api/spend/limits").json()["outside"]
    assert [w["kind"] for w in outside] == ["owner"]
    assert "would come back at level 2, and only the owner gives level 2" in outside[0]["why"]


def test_a_site_where_gaffer_may_only_propose_is_never_approved_under_the_limits(client, keyed):
    # Arrange: the owner keeps Gaffer to proposals on PailPal
    budget_room(client)
    owner_sets_limits(client)
    sql(client, "UPDATE projects SET agent_mode = 'propose' WHERE slug = 'pailpal'")

    # Act
    made = propose(client, 10).json()

    # Assert
    assert made["approved_under_limit"] is False and made["item"]["status"] == "proposed"
    assert "its agent mode is 'propose'" in made["limit_why"]


def test_an_owner_for_a_site_that_is_not_live_or_being_built_waits_for_owner(client, keyed):
    # Arrange: Someday is only an idea
    owner_sets_limits(client)

    # Act
    asked = agent_asks_owner(client, "someday")

    # Assert
    assert asked.status_code == 202 and asked.json()["owner_enabled"] is False
    assert "Someday is idea" in client.get("/api/spend/limits").json()["outside"][0]["why"]


# ---- what is recorded ----

def test_an_approval_under_the_limits_records_approver_limit_and_the_date_owner_set_them(client, keyed):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    found = owner_sets_limits(client)

    # Act
    asked = agent_asks_envelope(client, 20, 20).json()

    # Assert
    made = action(client, asked["action"]["id"])
    assert made["approver"] == "limit" and made["decided_at"]
    assert f"approved under the owner's limit set {found['set_at'][:10]}" in made["result"]
    owners = action(client, found["set_by_action"])
    assert owners["approver"] == "owner"                                # their own click, from the console's page


def test_each_approval_under_the_limits_is_posted_to_discord_once_as_gaffer(client, keyed, posts):
    # Arrange
    budget_room(client)
    owner_sets_limits(client)
    posts.clear()

    # Act
    made = propose(client, 20).json()
    for path in ("/api/spend", "/api/spend/items", "/api/spend/limits", f"/api/spend/{made['item']['id']}",
                 "/api/projects/pailpal/spend", "/api/projects/pailpal/owner"):
        client.get(path)

    # Assert
    assert len(posts) == 1
    text, username = posts[0]
    assert username == "Gaffer · PailPal"
    assert text.startswith("**Gaffer · PailPal: approved under your limit:** Spend up to £20.00 with Google Ads")
    assert "within your trial limit of £25.00" in text and "/#/spend" in text


def test_a_caller_outside_the_console_saying_it_is_owner_is_not_recorded_as_owner(client, keyed, posts):
    # Arrange
    owner_sets_limits(client)
    posts.clear()

    # Act: a script lowers and then clears the limits, sending author "owner"
    lowered = client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 10, "author": "owner"}).json()
    cleared = client.delete("/api/spend/limits?author=owner").json()

    # Assert
    titles = [a["title"] for a in client.get("/api/actions").json()["actions"]]
    assert lowered["limits"]["changed_by"] == "api" and cleared["limits"]["changed_by"] == "api"
    assert "Limits for Gaffer narrowed by a caller outside the console" in titles
    assert "Limits for Gaffer cleared by a caller outside the console" in titles
    assert not any("by You" in title for title in titles) and not any("by You" in text for text, _ in posts)


def test_owner_narrowing_and_clearing_the_limits_on_the_console_is_recorded_as_owner(client, keyed):
    # Arrange
    owner_sets_limits(client)

    # Act
    lowered = client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 10, "author": "owner"},
                         headers=CONSOLE).json()
    cleared = client.delete("/api/spend/limits?author=owner", headers=CONSOLE).json()

    # Assert
    titles = [a["title"] for a in client.get("/api/actions").json()["actions"]]
    assert lowered["limits"]["changed_by"] == "owner" and cleared["limits"]["changed_by"] == "owner"
    assert "Limits for Gaffer narrowed by You" in titles and "Limits for Gaffer cleared by You" in titles


def test_the_reason_a_request_waits_follows_the_limits_when_they_are_narrowed_or_cleared(client, keyed):
    # Arrange: a trial above the £25 trial limit, waiting for the owner
    budget_room(client)
    owner_sets_limits(client)
    made = propose(client, 30).json()
    before = item_now(client, made["item"]["id"])["limit_why"]

    # Act
    client.put("/api/spend/limits", json={**FORM, "trial_max_gbp": 10})
    narrowed = item_now(client, made["item"]["id"])
    client.delete("/api/spend/limits")
    cleared = item_now(client, made["item"]["id"])

    # Assert
    assert "above your trial limit of £25.00" in before
    assert narrowed["status"] == "proposed" and "above your trial limit of £10.00" in narrowed["limit_why"]
    assert cleared["status"] == "proposed" and cleared["limit_why"] == ""
    assert client.get("/api/projects/pailpal/spend").json()["waiting_for_owner"][0]["limit_why"] == ""


def test_a_trial_approved_under_the_limits_says_so_on_owners_set_up_task_and_its_post_reads_as_sentences(client, keyed,
                                                                                                       posts):
    # Arrange
    owner_sets_caps(client, BIG, BIG)
    owner_sets_limits(client)
    posts.clear()

    # Act: a budget, then a trial, both inside the limits
    agent_asks_envelope(client, 50, 50)
    made = propose(client, 20).json()

    # Assert
    tasks = client.get("/api/tasks?project=pailpal").json()["items"]
    sheet = next(t for t in tasks if t["title"].startswith(f"Set up trial #{made['item']['id']}"))
    assert sheet["detail"].startswith(f"Trial #{made['item']['id']} was approved under your limit")
    assert "the owner approved trial" not in sheet["detail"]
    budget_post = next(text for text, _ in posts if "Set PailPal's launch budget" in text)
    assert ". Launch budget £50.00 and maximum drawdown £50.00, within your per-site limit" in budget_post


def test_the_limits_box_lists_what_was_approved_under_them(client, keyed):
    # Arrange
    budget_room(client)
    owner_sets_limits(client)
    made = propose(client, 20).json()

    # Act
    found = client.get("/api/spend/limits").json()

    # Assert
    assert len(found["approved"]) == 1 and found["approved"][0]["kind"] == "trial"
    assert found["approved"][0]["project"] == "pailpal" and found["approved"][0]["approved_gbp"] == 20
    assert found["approved"][0]["link"] == f"#/spend/{made['item']['id']}"
    assert found["approved_trials_gbp"] == 20


def test_the_owner_brief_carries_the_limits_in_force(client, keyed):
    # Arrange
    owner_sets_limits(client)

    # Act
    brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    assert brief["spend"]["limits"]["active"] is True and brief["spend"]["limits"]["trial_max_gbp"] == 25
    note = brief["spend"]["limits"]["note"]
    assert "treat it exactly as the owner's approval" in note and "never split one to fit" in note
    assert "Never delegated" in note


def test_an_edited_budget_request_is_never_approved_under_the_limits(client, keyed):
    # Arrange: a budget request waiting before the limits, then edited
    owner_sets_caps(client, BIG, BIG)
    asked = agent_asks_envelope(client, 20, 20).json()
    client.patch(f"/api/actions/{asked['action']['id']}", json={"detail": "Set it to £5,000 instead"})

    # Act
    owner_sets_limits(client)

    # Assert
    assert client.get("/api/projects/pailpal/spend").json()["envelope"]["launch_budget_gbp"] == 0
    assert action(client, asked["action"]["id"])["approver"] == ""


def test_an_edited_owner_request_is_never_approved_under_the_limits(client, keyed):
    # Arrange: an owner request waiting before the limits, then its title edited
    asked = agent_asks_owner(client).json()
    client.patch(f"/api/actions/{asked['owner_enabled_request']['id']}", json={"title": "Give it level 2 as well"})

    # Act
    found = owner_sets_limits(client)

    # Assert
    made = action(client, asked["owner_enabled_request"]["id"])
    assert made["status"] == "proposed" and made["approver"] == ""
    assert client.get("/api/projects/pailpal/owner").json()["owner"]["owner_enabled"] is False
    assert "changed after the tracker wrote it" in found["outside"][0]["why"]
