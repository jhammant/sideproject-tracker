"""Owners over HTTP: settings, what waits for the owner (an owner, level 2, a higher stage, a later kill date), the daily
stage job, the per-project run budget, promotion and demotion, the experiment start and read rules, and the owner
brief (with null for what is not measured)."""
import sqlite3
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, put_traffic, sql  # noqa: E402,F401

from app import db  # noqa: E402
from app.collectors import stage as stage_job  # noqa: E402
from app.logic import notify, owner as owner_logic  # noqa: E402
from app.logic.util import shift  # noqa: E402

TODAY = db.today()
OWNER = {"Sec-Fetch-Site": "same-origin"}          # what the owner's browser sends from the console's own page


def pr(number: int, repo: str = "example-user/pailpal") -> str:
    return f"https://github.com/{repo}/pull/{number}"


def approve(test_client, request: dict) -> dict:
    """the owner pressing Approve in the console."""
    response = test_client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def enable(test_client, slug="pailpal", **changes) -> dict:
    """Give the project an owner as the owner does: the PATCH asks for it, their approval makes it. The owner settings."""
    response = test_client.patch(f"/api/projects/{slug}/owner", json={"owner_enabled": True, "author": "owner", **changes})
    assert response.status_code in (200, 202), response.text
    if response.json()["owner_enabled_request"]:
        approve(test_client, response.json()["owner_enabled_request"])
    return owner_of(test_client, slug)["owner"]


def owner_of(test_client, slug="pailpal") -> dict:
    response = test_client.get(f"/api/projects/{slug}/owner")
    assert response.status_code == 200, response.text
    return response.json()


def run_stage_job(test_client) -> str:
    conn = connect(test_client)
    try:
        return stage_job.collect(conn)
    finally:
        conn.close()


def finished_run(test_client, cost: float, project: str | None = "pailpal") -> dict:
    started = test_client.post("/api/agent/runs", json={"engine": "claude", **({"project": project} if project else {})})
    assert started.status_code == 201, started.text
    closed = test_client.patch(f"/api/agent/runs/{started.json()['id']}", json={"ok": True, "cost_usd": cost})
    return closed.json()


def outcome(test_client, kind="merged", ref="", slug="pailpal", detail=""):
    return test_client.post(f"/api/projects/{slug}/owner/outcome", json={"kind": kind, "ref": ref, "detail": detail})


def idea(test_client, project="pailpal", **changes) -> dict:
    body = {"project": project, "title": "Council titles with the next collection day", "channel": "seo"}
    response = test_client.post("/api/experiments", json={**body, **changes})
    assert response.status_code == 201, response.text
    return response.json()


READY = {"metric": "gsc_clicks", "min_count": 400, "read_on": shift(TODAY, 14), "pages": ["/council/*"]}


# ---- settings and the list of owners ----

def test_a_project_has_no_owner_until_owner_approves_one(client):
    before = owner_of(client)["owner"]

    asked = client.patch("/api/projects/pailpal/owner", json={"owner_enabled": True, "cadence": "daily"})
    listed_before = client.get("/api/agent/owners").json()["owners"]
    approved = approve(client, asked.json()["owner_enabled_request"])
    enabled = owner_of(client)["owner"]
    listed = client.get("/api/agent/owners").json()["owners"]

    assert (before["owner_enabled"], before["level"], before["cadence"], before["due"]) == (False, 1, "weekly", False)
    assert before["why_not_due"] == "no owner"
    assert asked.status_code == 202 and asked.json()["owner_enabled"] is False     # an owner costs: the owner says yes
    assert asked.json()["owner_enabled_request"]["value"] == 1 and listed_before == []
    assert "up to $3.00 a week" in approved["detail"] and approved["status"] == "done"
    assert (enabled["owner_enabled"], enabled["cadence"], enabled["level"]) == (True, "daily", 1)
    assert enabled["stage_checked_at"] is not None and enabled["stage_why"]      # classified as soon as asked
    assert listed == [{"slug": "pailpal", "name": "PailPal", "agent_name": "Gaffer · PailPal", "stage": 1, "stage_source": "auto", "level": 1,
                       "cadence": "daily", "live_trial": False, "due": True, "why_not_due": "", "last_run_at": None,
                       "weekly_budget_usd": 3.0, "spent_week_usd": 0.0, "remaining_usd": 3.0, "kill_on": None,
                       "charter_present": False}]


def test_only_the_console_can_approve_an_owner_request(client):
    # Arrange: an owner (level 1), then a raise to level 2 waiting for the owner
    enable(client)
    request = client.patch("/api/projects/pailpal/owner", json={"level": 2}).json()["level_request"]

    # Act: a script (the agent, sp) approves without the console's page; then the owner does, from the console
    by_script = client.post(f"/api/actions/{request['id']}/approve", json={})
    from_elsewhere = client.post(f"/api/actions/{request['id']}/approve", json={}, headers={"Sec-Fetch-Site": "none"})
    level_after_script = owner_of(client)["owner"]["level"]
    by_owner = client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    rejected_by_anyone = client.patch("/api/projects/pailpal/owner", json={"stage": 4}).json()["stage_request"]
    rejected = client.post(f"/api/actions/{rejected_by_anyone['id']}/reject", json={})

    # Assert
    assert by_script.status_code == 403 and "only the owner approves a change that gives a site's Gaffer more room" in \
        by_script.json()["detail"]
    assert from_elsewhere.status_code == 403 and level_after_script == 1
    assert by_owner.status_code == 200 and owner_of(client)["owner"]["level"] == 2
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"     # less room needs no key


def test_a_plain_approval_still_needs_no_console(client):
    # Arrange: an ordinary approval action (not money, not an owner request)
    made = client.post("/api/actions", json={"project": "pailpal", "title": "Post the launch thread",
                                             "kind": "content", "risk": "approval", "status": "proposed"}).json()

    # Act
    approved = client.post(f"/api/actions/{made['id']}/approve", json={})

    # Assert
    assert approved.status_code == 200 and approved.json()["status"] == "approved"


def test_switching_an_owner_off_needs_no_approval_and_is_logged(client):
    enable(client)

    off = client.patch("/api/projects/pailpal/owner", json={"owner_enabled": False})
    log = client.get("/api/actions?project=pailpal").json()["actions"]

    assert off.status_code == 200 and off.json()["owner_enabled"] is False
    assert (log[0]["title"], log[0]["author"]) == ("Gaffer · PailPal settings changed: owner", "agent")


def test_the_kill_date_moves_earlier_at_once_but_later_or_off_only_with_owner(client):
    enable(client, kill_on=shift(TODAY, 60))                          # the first kill date: no approval needed

    earlier = client.patch("/api/projects/pailpal/owner", json={"kill_on": shift(TODAY, 30)})
    later = client.patch("/api/projects/pailpal/owner", json={"kill_on": shift(TODAY, 90)})
    removed_meanwhile = client.patch("/api/projects/pailpal/owner", json={"kill_on": None})
    approve(client, later.json()["kill_on_request"])
    after_approval = owner_of(client)["owner"]
    removed = client.patch("/api/projects/pailpal/owner", json={"kill_on": None})

    assert earlier.status_code == 200 and earlier.json()["kill_on"] == shift(TODAY, 30)
    assert later.status_code == 202 and later.json()["kill_on"] == shift(TODAY, 30)
    assert later.json()["kill_on_request"]["value"] == shift(TODAY, 90)
    assert removed_meanwhile.status_code == 409                       # the owner answers the first request first
    assert after_approval["kill_on"] == shift(TODAY, 90)
    assert removed.status_code == 202 and removed.json()["kill_on_request"]["value"] is None
    assert removed.json()["kill_on"] == shift(TODAY, 90)


def test_charter_and_cadence_changes_are_made_at_once_and_logged_with_what_changed(client):
    enable(client, charter_md="# PailPal\n\n## Never\n- Prices\n- Mailings")

    changed = client.patch("/api/projects/pailpal/owner",
                           json={"charter_md": "# PailPal\n\n## Never\n- Mailings", "cadence": "daily"})
    unchanged = client.patch("/api/projects/pailpal/owner", json={"cadence": "daily"})
    log = client.get("/api/actions?project=pailpal").json()["actions"]

    assert changed.status_code == 200 and changed.json()["cadence"] == "daily"
    assert unchanged.status_code == 200
    assert (log[0]["title"], log[0]["author"]) == ("Gaffer · PailPal settings changed: cadence, charter", "agent")
    assert "cadence: weekly -> daily" in log[0]["detail"] and "-- Prices" in log[0]["detail"]   # the diff shows it
    assert log[1]["title"] == "Gaffer · PailPal settings changed: charter"       # written when the owner enabled it


def test_owners_come_most_important_first_and_say_when_a_run_is_owed(client):
    enable(client, "minigame")
    enable(client, "pailpal", cadence="daily")
    finished_run(client, 0.5, "minigame")              # weekly: ran this week, so not owed again until Monday

    listed = client.get("/api/agent/owners").json()["owners"]

    assert [o["slug"] for o in listed] == ["pailpal", "minigame"]     # earns from ads and is priority 1
    minigame = listed[1]
    assert (minigame["due"], minigame["why_not_due"]) == (False, "it already ran this week")
    assert (minigame["spent_week_usd"], minigame["remaining_usd"]) == (0.5, 2.5)
    assert minigame["last_run_at"] is not None


def test_owner_settings_are_checked(client):
    assert client.patch("/api/projects/pailpal/owner", json={"level": 3}).status_code == 422
    assert client.patch("/api/projects/pailpal/owner", json={"stage": 5}).status_code == 422
    assert client.patch("/api/projects/pailpal/owner", json={"cadence": "hourly"}).status_code == 422
    assert client.patch("/api/projects/pailpal/owner", json={"kill_on": "soon"}).status_code == 422
    assert client.patch("/api/projects/pailpal/owner", json={"owner_enabled": None}).status_code == 422
    assert client.patch("/api/projects/pailpal/owner", json={"surprise": 1}).status_code == 422
    assert client.patch("/api/projects/nope/owner", json={"owner_enabled": True}).status_code == 404
    assert client.get("/api/projects/nope/owner").status_code == 404


# ---- the daily stage job ----

def test_the_daily_stage_job_works_the_stage_out_and_says_why(client):
    enable(client)
    put_traffic(client, "pailpal.example", {day: 200 for day in range(1, 8)})

    summary = run_stage_job(client)
    brief = owner_of(client)

    assert summary.startswith("4 projects staged (1 with an owner)") and "pailpal 1 -> 3" in summary
    assert (brief["stage"]["number"], brief["stage"]["name"], brief["stage"]["source"]) == (3, "Conversion tests", "auto")
    assert brief["stage"]["why"].startswith("1,400 visitors in the last 7 days (over 1,000).")
    assert brief["budget"]["weekly_usd"] == 15.0


def test_a_stage_owner_pins_wins_over_the_daily_job_until_he_unpins_it(client):
    enable(client)
    put_traffic(client, "pailpal.example", {day: 200 for day in range(1, 8)})

    pinned = enable(client, stage=1)                                  # lower than the numbers: at once
    run_stage_job(client)
    after_job = owner_of(client)
    asked = client.patch("/api/projects/pailpal/owner", json={"stage": None, "author": "owner"})
    approved = approve(client, asked.json()["stage_request"])
    unpinned = owner_of(client)["owner"]

    assert (pinned["stage"], pinned["stage_source"], pinned["stage_pinned"]) == (1, "pinned", True)
    assert (after_job["stage"]["number"], after_job["stage"]["auto_stage"]) == (1, 3)
    assert after_job["stage"]["why"].startswith("Pinned at stage 1 (Getting found). The numbers say stage 3:")
    assert asked.status_code == 202 and asked.json()["stage_request"]["value"] is None    # unpinning raises it
    assert "$3.00 to $15.00" in approved["detail"] and "follows the numbers again (stage 3)" in approved["result"]
    assert (unpinned["stage"], unpinned["stage_source"], unpinned["weekly_budget_usd"]) == (3, "auto", 15.0)


def test_the_agent_cannot_lift_a_low_pin_of_owners_to_raise_its_own_budget(client):
    enable(client)
    put_traffic(client, "pailpal.example", {day: 200 for day in range(1, 8)})       # the numbers say stage 3
    enable(client, stage=1)                                                         # the owner holds it at 1: $3 a week

    repinned = client.patch("/api/projects/pailpal/owner", json={"stage": 2})
    client.post(f"/api/actions/{repinned.json()['stage_request']['id']}/reject", json={})
    unpinned = client.patch("/api/projects/pailpal/owner", json={"stage": None})
    finished_run(client, 3.0)
    refused = client.post("/api/agent/runs", json={"project": "pailpal"})

    assert repinned.status_code == 202 and repinned.json()["stage"] == 1     # higher than the stage in force
    assert unpinned.status_code == 202
    assert (unpinned.json()["stage"], unpinned.json()["stage_pinned"], unpinned.json()["weekly_budget_usd"]) == (1, True, 3.0)
    assert unpinned.json()["stage_request"]["value"] is None
    assert refused.status_code == 409 and "owner budget of $3.00 (stage 1) is spent" in refused.json()["detail"]


def test_pinning_a_stage_above_the_numbers_waits_for_owner_because_it_raises_the_budget(client):
    enable(client)                                       # no traffic: stage 1, $3 a week

    asked = client.patch("/api/projects/pailpal/owner", json={"stage": 3})
    other = client.patch("/api/projects/pailpal/owner", json={"stage": 4})
    finished_run(client, 3.0)
    still_capped = client.post("/api/agent/runs", json={"project": "pailpal"})
    request = asked.json()["stage_request"]
    approved = client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    after = owner_of(client)

    assert asked.status_code == 202
    assert (asked.json()["stage"], asked.json()["stage_pinned"], asked.json()["weekly_budget_usd"]) == (1, False, 3.0)
    assert request["value"] == 3 and "$3.00 to $15.00" in approved.json()["detail"]
    assert other.status_code == 409 and f"action #{request['id']}" in other.json()["detail"]
    assert still_capped.status_code == 409                       # the agent cannot raise its own budget by pinning
    assert approved.json()["status"] == "done" and "pinned at stage 3" in approved.json()["result"]
    assert (after["stage"]["number"], after["stage"]["source"], after["budget"]["weekly_usd"]) == (3, "pinned", 15.0)
    assert after["stage"]["waiting_for_owner"] is None and after["budget"]["allowed"] is True


def test_unpinning_withdraws_a_higher_pin_still_waiting_for_owner(client):
    # Arrange: stage 1 by the numbers, and a pin at stage 3 waiting for the owner
    enable(client)
    request = client.patch("/api/projects/pailpal/owner", json={"stage": 3}).json()["stage_request"]

    # Act: the stage is unpinned (sp owner --unpin) before the owner answers
    unpinned = client.patch("/api/projects/pailpal/owner", json={"stage": None, "author": "owner"})
    late = client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    action = next(a for a in client.get("/api/actions?project=pailpal").json()["actions"] if a["id"] == request["id"])

    # Assert
    assert unpinned.status_code == 200 and unpinned.json()["stage_request"] is None
    assert action["status"] == "failed" and "unpinned instead" in action["result"]
    assert late.status_code == 409                                  # nothing left to approve
    assert owner_of(client)["owner"]["stage"] == 1


def test_a_site_launched_under_two_weeks_ago_is_in_the_launch_kit(client):
    client.patch("/api/projects/minigame", json={"launched_on": shift(TODAY, -3)})
    put_traffic(client, "minigame.example.com", {day: 500 for day in range(1, 8)})

    run_stage_job(client)
    brief = owner_of(client, "minigame")

    assert brief["stage"]["number"] == 0
    assert brief["stage"]["why"].startswith(f"Launched on {shift(TODAY, -3)}, 3 days ago")


def test_a_hand_typed_paying_customers_number_does_not_move_the_stage_but_stripe_does(client):
    enable(client)                                                    # no traffic: stage 1

    typed = client.post("/api/projects/pailpal/metrics", json={"metric": "paying_customers", "value": 10})
    run_stage_job(client)
    after_typing = owner_of(client)
    conn = connect(client)
    from app.logic.util import set_setting
    set_setting(conn, "pulse_mrr", {"products": [{"project": "pailpal", "subscriptions": 12}]})
    conn.commit()
    conn.close()
    run_stage_job(client)
    after_stripe = owner_of(client)

    assert typed.status_code == 201
    assert (after_typing["stage"]["number"], after_typing["budget"]["weekly_usd"]) == (1, 3.0)
    assert after_typing["paying_customers"] == {"count": None, "source": "no payments feed for it yet"}
    assert after_stripe["stage"]["number"] == 4
    assert after_stripe["paying_customers"] == {"count": 12, "source": "Stripe subscriptions"}


def test_search_impressions_alone_can_make_it_stage_two(client):
    conn = connect(client)
    from app import analytics_store
    analytics_store.replace(conn, "gsc", shift(TODAY, -30), shift(TODAY, -1), {"pailpal.example": {"impressions": 12000}})
    conn.commit()
    conn.close()

    run_stage_job(client)

    assert owner_of(client)["stage"]["number"] == 2
    assert "12,000 search impressions in 30 days (10,000 or more)" in owner_of(client)["stage"]["why"]


# ---- the per-project budget on runs ----

def test_an_owner_run_is_refused_once_its_weekly_budget_is_spent(client):
    enable(client)                                       # stage 1: $3 a week
    first = finished_run(client, 3.0)

    refused = client.post("/api/agent/runs", json={"engine": "claude", "project": "pailpal"})
    general = client.post("/api/agent/runs", json={"engine": "claude"})

    assert first["project_id"] is not None
    assert refused.status_code == 409
    assert "owner budget of $3.00 (stage 1) is spent ($3.00 since" in refused.json()["detail"]
    assert general.status_code == 201 and general.json()["project_id"] is None     # the global caps alone apply
    assert owner_of(client)["budget"]["allowed"] is False


def test_the_global_caps_still_apply_to_owner_runs(client):
    enable(client)
    client.post("/api/agent/budget", json={"weekly_usd": 1})
    finished_run(client, 1.0, project=None)

    refused = client.post("/api/agent/runs", json={"project": "pailpal"})

    assert refused.status_code == 409
    assert "this week's budget of $1.00 is spent" in refused.json()["detail"]


def test_a_run_still_going_holds_the_per_run_cap_so_two_cannot_start_on_the_last_dollars(client):
    client.post("/api/agent/budget", json={"weekly_usd": 60, "per_run_usd": 5})
    enable(client)                                       # stage 1: $3 a week
    first = client.post("/api/agent/runs", json={"engine": "claude", "project": "pailpal"}).json()

    second = client.post("/api/agent/runs", json={"engine": "claude", "project": "pailpal"})
    held = owner_of(client)["budget"]
    client.patch(f"/api/agent/runs/{first['id']}", json={"ok": True, "cost_usd": 0.4})
    third = client.post("/api/agent/runs", json={"engine": "claude", "project": "pailpal"})

    assert second.status_code == 409 and "a run for it is still going" in second.json()["detail"]
    assert "Try again when it has finished" in second.json()["detail"]
    assert (held["held_usd"], held["remaining_usd"], held["runs_going"], held["allowed"]) == (3.0, 0.0, 1, False)
    assert third.status_code == 201


def test_only_a_run_opened_in_the_last_three_hours_is_held(client):
    client.post("/api/agent/budget", json={"weekly_usd": 60, "per_run_usd": 5})
    enable(client)
    pid = sql(client, "SELECT id FROM projects WHERE slug = 'pailpal'")[0]["id"]
    at = {ago: (datetime.now(timezone.utc) - timedelta(hours=ago)).strftime("%Y-%m-%dT%H:%M:%SZ") for ago in (1, 4)}
    sql(client, "INSERT INTO agent_runs(started_at, engine, project_id) VALUES(?, 'claude', ?)", (at[4], pid))
    conn = connect(client)

    abandoned = owner_logic.budget(conn, pid, 1, today=at[4][:10])           # that run's own week
    conn.execute("INSERT INTO agent_runs(started_at, engine, project_id) VALUES(?, 'claude', ?)", (at[1], pid))
    going = owner_logic.budget(conn, pid, 1, today=at[1][:10])
    conn.close()

    assert (abandoned["runs_week"], abandoned["held_usd"], abandoned["allowed"]) == (1, 0.0, True)
    assert (going["held_usd"], going["allowed"]) == (3.0, False)


def test_an_owner_run_needs_a_known_project_with_an_owner_and_the_agent_on(client):
    no_owner = client.post("/api/agent/runs", json={"project": "pailpal"})
    unknown = client.post("/api/agent/runs", json={"project": "nope"})
    enable(client, "minigame")
    client.patch("/api/projects/minigame", json={"agent_mode": "off"})
    switched_off = client.post("/api/agent/runs", json={"project": "minigame"})

    assert no_owner.status_code == 409 and "PailPal has no owner" in no_owner.json()["detail"]
    assert unknown.status_code == 404
    assert switched_off.status_code == 403
    assert sql(client, "SELECT COUNT(*) AS n FROM agent_runs")[0]["n"] == 0


# ---- level: promotion, demotion and the owner-only raise ----

def test_three_self_reported_merges_leave_the_level_at_one_with_a_request_waiting_for_owner(client):
    enable(client)

    first, second = outcome(client, ref=pr(1)).json(), outcome(client, ref=pr(2)).json()
    third = outcome(client, ref=pr(3))
    asked_by_hand = client.patch("/api/projects/pailpal/owner", json={"level": 2})
    request = third.json()["level_request"]
    action = next(a for a in client.get("/api/actions?project=pailpal").json()["actions"] if a["id"] == request["id"])

    assert (first["owner"]["level"], second["owner"]["merged_streak"], second["level_request"]) == (1, 2, None)
    assert third.status_code == 201
    assert (third.json()["owner"]["level"], third.json()["level_changed"], third.json()["outcome"]["level_after"]) == (1, False, 1)
    assert request["value"] == 2 and "new" not in request
    assert third.json()["owner"]["level_request"]["id"] == request["id"]
    assert all(pr(n) in action["detail"] for n in (1, 2, 3)) and "cannot check merges" in action["detail"]
    assert (action["risk"], action["status"], action["author"]) == ("approval", "proposed", "agent")
    assert asked_by_hand.status_code == 202 and asked_by_hand.json()["level_request"]["id"] == request["id"]
    assert asked_by_hand.json()["level"] == 1


def test_owner_confirming_the_promotion_raises_the_level_and_harm_sends_it_back(client):
    enable(client)
    for n in (1, 2, 3):
        request = outcome(client, ref=pr(n)).json()["level_request"]

    approve(client, request)
    promoted = owner_of(client)["owner"]
    harm = outcome(client, "harm", ref=pr(3), detail="Clicks fell 30% on the council pages").json()
    log = [a["title"] for a in client.get("/api/actions?project=pailpal").json()["actions"]]

    assert promoted["level"] == 2
    assert (harm["owner"]["level"], harm["owner"]["merged_streak"], harm["owner"]["harm_count"]) == (1, 0, 1)
    assert harm["level_changed"] is True and harm["outcome"]["level_after"] == 1
    assert log[:2] == ["Gaffer · PailPal level 2 -> 1 (propose)",
                        "Gaffer · PailPal level 1 -> 2 (ship within limits)"]


def test_harm_withdraws_a_raise_waiting_for_owner(client):
    enable(client)
    for n in (1, 2, 3):
        request = outcome(client, ref=pr(n)).json()["level_request"]

    harm = outcome(client, "harm", detail="Sign-ups dropped").json()
    too_late = client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    action = next(a for a in client.get("/api/actions?project=pailpal").json()["actions"] if a["id"] == request["id"])

    assert harm["owner"]["level_request"] is None and harm["owner"]["level"] == 1
    assert action["status"] == "failed" and "Withdrawn" in action["result"]
    assert too_late.status_code == 409


def test_harm_ends_the_streak_so_the_count_starts_again(client):
    enable(client)
    outcome(client, ref=pr(1))
    outcome(client, ref=pr(2))
    outcome(client, "harm", detail="Sign-ups dropped")

    outcome(client, ref=pr(3))
    after = outcome(client, ref=pr(4)).json()

    assert (after["owner"]["level"], after["owner"]["merged_streak"], after["level_request"]) == (1, 2, None)


def test_a_merge_must_name_a_pull_request_on_the_projects_repository_and_counts_once(client):
    enable(client)
    enable(client, "minigame")                                       # no repository on file
    counted = outcome(client, ref=f"{pr(9)}/files")

    no_ref = outcome(client, ref="")
    made_up = outcome(client, ref="fake-1")
    a_commit = outcome(client, ref="https://github.com/example-user/pailpal/commit/abc123")
    elsewhere = outcome(client, ref=pr(9, "example-user/termtally"))
    again = outcome(client, ref=pr(9).upper().replace("HTTPS://GITHUB.COM", "https://github.com"))
    no_repo = outcome(client, slug="minigame", ref=pr(1, "example-user/minigame"))

    assert counted.status_code == 201 and counted.json()["outcome"]["ref"] == pr(9)        # stored in one form
    for refused in (no_ref, made_up, a_commit, elsewhere, no_repo):
        assert refused.status_code == 422, refused.text
    assert "example-user/pailpal" in elsewhere.json()["detail"] and "no GitHub repository" in no_repo.json()["detail"]
    assert again.status_code == 409 and "already counted" in again.json()["detail"]
    assert owner_of(client)["level"]["merged_streak"] == 1


def test_outcomes_need_an_owner(client):
    response = outcome(client, ref=pr(1))

    assert response.status_code == 409


def test_raising_the_level_by_hand_waits_for_owners_approval(client):
    enable(client)

    asked = client.patch("/api/projects/pailpal/owner", json={"level": 2})
    asked_again = client.patch("/api/projects/pailpal/owner", json={"level": 2})
    request = asked.json()["level_request"]
    run_it_anyway = client.patch(f"/api/actions/{request['id']}", json={"status": "running"})
    waiting = owner_of(client)["waiting_for_owner"]["approvals"]

    assert asked.status_code == 202 and asked.json()["level"] == 1
    assert request["status"] == "proposed" and "level 2" in request["title"]
    assert asked_again.json()["level_request"]["id"] == request["id"]          # one request, not two
    assert run_it_anyway.status_code == 409                                   # the approval guard holds
    assert [a["id"] for a in waiting] == [request["id"]]
    assert owner_of(client)["owner"]["level"] == 1


def test_owner_approving_the_raise_makes_it_and_closes_the_request(client):
    enable(client)
    request = client.patch("/api/projects/pailpal/owner", json={"level": 2, "author": "owner"}).json()["level_request"]

    approved = client.post(f"/api/actions/{request['id']}/approve", json={}, headers=OWNER)
    after = owner_of(client)
    log = client.get("/api/actions?project=pailpal").json()["actions"]

    assert approved.status_code == 200
    assert approved.json()["status"] == "done" and "now at level 2" in approved.json()["result"]
    assert (after["owner"]["level"], after["owner"]["level_request"], after["level"]["name"]) == (2, None, "Ship within limits")
    change = next(a for a in log if a["title"].startswith("Gaffer · PailPal level 1 -> 2"))
    assert change["author"] == "owner" and f"action #{request['id']}" in change["detail"]


def test_an_approval_of_a_request_whose_text_was_edited_changes_nothing(client):
    enable(client)
    request = client.patch("/api/projects/pailpal/owner", json={"level": 2}).json()["level_request"]
    edited = client.patch(f"/api/actions/{request['id']}", json={"title": "Fix a typo on the home page",
                                                                 "detail": "One word."})

    approved = approve(client, request)
    after = owner_of(client)["owner"]

    assert edited.status_code == 200                              # a proposed action can still be redrafted
    assert approved["status"] == "failed" and "Not applied" in approved["result"]
    assert (after["level"], after["level_request"]) == (1, None)


def test_owner_rejecting_the_raise_leaves_the_level_alone(client):
    enable(client)
    request = client.patch("/api/projects/pailpal/owner", json={"level": 2}).json()["level_request"]

    client.post(f"/api/actions/{request['id']}/reject", json={"note": "Not yet"})
    after = owner_of(client)["owner"]

    assert (after["level"], after["level_request"]) == (1, None)


def test_each_new_request_for_owner_is_posted_to_discord_once(client, monkeypatch):
    said = []
    monkeypatch.setattr(notify, "post", lambda text: said.append(text) or True)

    client.patch("/api/projects/pailpal/owner", json={"owner_enabled": True})
    client.patch("/api/projects/pailpal/owner", json={"owner_enabled": True})          # the same request again
    approve(client, owner_of(client)["owner"]["owner_enabled_request"])
    for n in (1, 2, 3):
        outcome(client, ref=pr(n))

    assert len(said) == 2
    assert said[0].startswith("**Waiting for approval** · PailPal: Give PailPal an owner")
    assert "Raise Gaffer · PailPal to level 2" in said[1]


def test_lowering_the_level_needs_no_approval_and_starts_the_streak_again(client):
    enable(client)
    for n in (1, 2, 3):
        request = outcome(client, ref=pr(n)).json()["level_request"]
    approve(client, request)

    lowered = client.patch("/api/projects/pailpal/owner", json={"level": 1})

    assert lowered.status_code == 200
    assert (lowered.json()["level"], lowered.json()["merged_streak"]) == (1, 0)


# ---- experiments: start one at a time, read on the day ----

def test_an_experiment_starts_only_with_a_metric_a_minimum_and_a_later_read_on_day(client):
    made = idea(client)

    bare = client.post(f"/api/experiments/{made['id']}/start")
    too_soon = client.post(f"/api/experiments/{made['id']}/start", json={**READY, "read_on": TODAY})
    started = client.post(f"/api/experiments/{made['id']}/start", json=READY)
    twice = client.post(f"/api/experiments/{made['id']}/start")

    assert bare.status_code == 422 and "metric, min_count, read_on" in bare.json()["detail"]
    assert too_soon.status_code == 422
    assert started.status_code == 200
    body = started.json()
    assert (body["status"], body["started"], body["read_on"], body["min_count"]) == ("running", TODAY, READY["read_on"], 400)
    assert body["pages"] == ["/council/*"] and body["stopped_for_harm"] is False
    assert twice.status_code == 409


def test_a_project_runs_one_experiment_at_a_time_by_every_route(client):
    running = idea(client, **READY)
    client.post(f"/api/experiments/{running['id']}/start")
    second = idea(client, title="Internal links from the bin calendar")

    started = client.post(f"/api/experiments/{second['id']}/start", json=READY)
    patched = client.patch(f"/api/experiments/{second['id']}", json={"status": "running", **READY})
    created = client.post("/api/experiments", json={"project": "pailpal", "title": "Third", "status": "running", **READY})
    elsewhere = client.post(f"/api/experiments/{idea(client, 'minigame', **READY)['id']}/start")

    for refused in (started, patched, created):
        assert refused.status_code == 409
        assert f"already has an experiment running (#{running['id']}" in refused.json()["detail"]
    assert elsewhere.status_code == 200


def test_an_experiment_is_not_read_before_its_day_unless_it_did_harm(client):
    made = idea(client)
    client.post(f"/api/experiments/{made['id']}/start", json=READY)

    early = client.post(f"/api/experiments/{made['id']}/read", json={"verdict": "win", "result": 12})
    patched_done = client.patch(f"/api/experiments/{made['id']}", json={"status": "done"})
    patched_verdict = client.patch(f"/api/experiments/{made['id']}", json={"verdict": "win"})
    moved_sooner = client.patch(f"/api/experiments/{made['id']}", json={"read_on": shift(TODAY, 1)})
    moved_later = client.patch(f"/api/experiments/{made['id']}", json={"read_on": shift(TODAY, 21)})
    stopped = client.post(f"/api/experiments/{made['id']}/read",
                          json={"verdict": "loss", "stopped_for_harm": True, "learnings": "Clicks fell 30%"})

    assert early.status_code == 409 and "stopped_for_harm" in early.json()["detail"]
    assert patched_done.status_code == 409 and patched_verdict.status_code == 409
    assert moved_sooner.status_code == 409 and moved_later.status_code == 200
    assert stopped.status_code == 200
    body = stopped.json()
    assert (body["status"], body["verdict"], body["stopped_for_harm"], body["ended"]) == ("done", "loss", True, TODAY)
    assert body["learnings"] == "Clicks fell 30%"


def test_an_experiment_is_read_on_its_day(client, monkeypatch):
    made = idea(client)
    client.post(f"/api/experiments/{made['id']}/start", json=READY)
    monkeypatch.setattr(db, "today", lambda: READY["read_on"])

    read = client.post(f"/api/experiments/{made['id']}/read", json={"verdict": "win", "result": 512, "learnings": "Keep it"})
    again = client.post(f"/api/experiments/{made['id']}/read", json={"verdict": "win"})

    assert read.status_code == 200
    assert (read.json()["status"], read.json()["verdict"], read.json()["result"]) == ("done", "win", 512)
    assert again.status_code == 409
    assert client.post(f"/api/experiments/{made['id']}/read", json={"verdict": "maybe"}).status_code == 422


def test_the_plain_routes_start_an_experiment_only_with_what_a_start_needs(client):
    made = idea(client)

    bare_patch = client.patch(f"/api/experiments/{made['id']}", json={"status": "running"})
    bare_post = client.post("/api/experiments", json={"project": "pailpal", "title": "Bare", "status": "running"})
    soon_patch = client.patch(f"/api/experiments/{made['id']}", json={"status": "running", **READY, "read_on": TODAY})
    ready_patch = client.patch(f"/api/experiments/{made['id']}", json={"status": "running", **READY})

    assert bare_patch.status_code == 422 and "metric, min_count, read_on" in bare_patch.json()["detail"]
    assert bare_post.status_code == 422
    assert soon_patch.status_code == 422 and "after today" in soon_patch.json()["detail"]
    assert ready_patch.status_code == 200
    assert (ready_patch.json()["status"], ready_patch.json()["started"]) == ("running", TODAY)


def test_a_started_experiment_never_goes_back_to_being_an_idea(client):
    made = idea(client)
    client.post(f"/api/experiments/{made['id']}/start", json=READY)

    back = client.patch(f"/api/experiments/{made['id']}", json={"status": "idea"})
    dropped = client.patch(f"/api/experiments/{made['id']}", json={"status": "dropped"})
    back_after_drop = client.patch(f"/api/experiments/{made['id']}", json={"status": "idea"})
    restarted = client.patch(f"/api/experiments/{made['id']}", json={"status": "running", **READY})

    assert back.status_code == 409 and "new idea" in back.json()["detail"]
    assert dropped.status_code == 200
    assert back_after_drop.status_code == 409
    assert restarted.status_code == 409 and "only an idea can start" in restarted.json()["detail"]


def test_an_experiment_running_from_before_these_rules_can_still_be_closed(client):
    made = idea(client)
    sql(client, "UPDATE experiments SET status = 'running', started = ? WHERE id = ?", (shift(TODAY, -10), made["id"]))

    done = client.patch(f"/api/experiments/{made['id']}", json={"status": "done", "verdict": "inconclusive"})

    assert done.status_code == 200 and done.json()["status"] == "done"


# ---- the owner brief ----

def test_the_brief_says_null_for_everything_that_is_not_measured(client):
    enable(client)

    brief = owner_of(client)

    empty = {"visit": None, "signup": None, "checkout": None, "paid": None, "promo_click": None, "cta_click": None}
    assert brief["funnel"]["last_7_days"] == empty and brief["funnel"]["last_28_days"] == empty
    assert brief["funnel"]["measured_since"] == {k: None for k in empty if k != "visit"}
    assert brief["funnel"]["collected_at"] is None
    assert brief["spend"]["envelope"]["launch_budget_gbp"] == 0 and brief["spend"]["spending_on"] is False
    assert brief["spend"]["live_trial"] is None and "trial_reviews" not in brief["spend"]   # carried once, below
    assert brief["trial_reviews"] == [] and brief["calibration"]["trials"] == 0
    assert brief["live_trial"] is False and brief["owner"]["live_trial"] is False
    assert brief["experiment"] is None
    assert brief["paying_customers"] == {"count": None, "source": "no payments feed for it yet"}


def test_the_brief_carries_the_spend_modules_figures_and_a_live_trial_is_reported(client, monkeypatch):
    enable(client)
    pid = sql(client, "SELECT id FROM projects WHERE slug = 'pailpal'")[0]["id"]
    spend = types.ModuleType("app.logic.spend")
    spend.owner_summary = lambda conn, project: {"envelope": {"launch_budget_gbp": 0.0}, "frozen": False}
    spend.trial_reviews = lambda conn, limit: [{"site": "termtally", "verdict": "loss", "limit": limit}]
    spend.calibration = lambda conn: {"conversion": "past plans assumed 3x the conversion that happened"}
    spend.live_trial_project_ids = lambda conn: {pid}
    monkeypatch.setitem(sys.modules, "app.logic.spend", spend)

    brief = owner_of(client)
    listed = client.get("/api/agent/owners").json()["owners"]

    assert brief["spend"] == {"envelope": {"launch_budget_gbp": 0.0}, "frozen": False}
    assert brief["trial_reviews"] == [{"site": "termtally", "verdict": "loss", "limit": 10}]
    assert brief["calibration"]["conversion"].startswith("past plans assumed 3x")
    assert brief["live_trial"] is True and listed[0]["live_trial"] is True


def test_the_funnel_counts_an_event_as_zero_only_from_the_first_day_the_site_sent_it(client):
    put_traffic(client, "pailpal.example", {day: 10 for day in range(1, 29)})
    conn = connect(client)
    for ago, event, n in ((20, "signup", 2), (3, "signup", 1), (3, "checkout", 1), (10, "promo_click", 5)):
        conn.execute("INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?)",
                     ("pailpal.example", shift(TODAY, -ago), event, n))
    conn.execute("INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?)",
                 ("someone-else.example", shift(TODAY, -2), "paid", 9))          # not one of its hosts
    conn.commit()
    conn.close()

    funnel = owner_of(client)["funnel"]

    assert funnel["last_7_days"] == {"visit": 70, "signup": 1, "checkout": 1, "paid": None, "promo_click": 0,
                                     "cta_click": None}
    assert funnel["last_28_days"] == {"visit": 280, "signup": 3, "checkout": 1, "paid": None, "promo_click": 5,
                                      "cta_click": None}
    assert funnel["measured_since"]["signup"] == shift(TODAY, -20)
    assert funnel["windows"]["last_7_days"] == {"from": shift(TODAY, -7), "to": shift(TODAY, -1)}


def test_the_brief_carries_the_charter_stage_level_budget_experiment_and_what_waits_for_owner(client):
    enable(client, charter_md="# PailPal\n\n**Buyer:** households", charter_path="GROWTH.md", channel="seo",
           goal_metric="lookups", kill_on=shift(TODAY, 60))
    proposal = client.post("/api/actions", json={"project": "pailpal", "title": "Post to Show HN", "risk": "approval",
                                                 "detail": "Draft"}).json()
    client.post("/api/tasks", json={"project": "pailpal", "title": "Connect Stripe", "owner": "owner"})
    client.post("/api/tasks", json={"project": "pailpal", "title": "Agent chore", "owner": "agent"})
    running = idea(client, **READY)
    client.post(f"/api/experiments/{running['id']}/start")

    brief = owner_of(client)

    assert brief["charter"] == {"markdown": "# PailPal\n\n**Buyer:** households", "path": "GROWTH.md",
                                "present": True, "channel": "seo", "goal_metric": "lookups", "kill_on": shift(TODAY, 60)}
    assert brief["owner"]["days_to_kill"] == 60 and brief["owner"]["charter_present"] is True
    assert brief["stage"]["work"] and brief["stage"]["always"]
    assert brief["level"]["number"] == 1 and brief["level"]["may"] and brief["level"]["never"]
    assert (brief["level"]["merged_streak"], brief["level"]["promote_after"]) == (0, 3)
    assert brief["budget"]["weekly_usd"] == 3.0
    assert brief["experiment"]["id"] == running["id"] and brief["experiment"]["days_to_read"] == 14
    assert [a["id"] for a in brief["waiting_for_owner"]["approvals"]] == [proposal["id"]]
    assert [t["title"] for t in brief["waiting_for_owner"]["tasks"]] == ["Submit the sitemap", "Connect Stripe"]   # Now lane first
    assert brief["project"]["hosts"] == ["pailpal.example", "pailpal.app"]


def test_a_project_never_classified_still_gets_a_stage_in_its_brief(client):
    put_traffic(client, "minigame.example.com", {day: 30 for day in range(1, 8)})

    brief = owner_of(client, "minigame")

    assert (brief["stage"]["number"], brief["owner"]["stage"], brief["budget"]["weekly_usd"]) == (2, 2, 8.0)
    assert sql(client, "SELECT COUNT(*) AS n FROM owners")[0]["n"] == 0                  # reading wrote nothing


# ---- an older database ----

OLD_TABLES = """
CREATE TABLE agent_runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
  engine TEXT NOT NULL DEFAULT '', ok INTEGER, summary TEXT NOT NULL DEFAULT '', cost_usd REAL, turns INTEGER);
CREATE TABLE experiments (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, title TEXT NOT NULL,
  hypothesis TEXT NOT NULL DEFAULT '', change TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '',
  metric TEXT NOT NULL DEFAULT '', baseline REAL, target REAL, result REAL, status TEXT NOT NULL DEFAULT 'idea',
  verdict TEXT NOT NULL DEFAULT '', impact INTEGER NOT NULL DEFAULT 5, confidence INTEGER NOT NULL DEFAULT 5,
  ease INTEGER NOT NULL DEFAULT 5, learnings TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT 'owner',
  started TEXT, ended TEXT, created_at TEXT NOT NULL);
INSERT INTO agent_runs(started_at, engine, cost_usd) VALUES('2026-11-20T06:30:00Z', 'claude', 0.9);
INSERT INTO experiments(project_id, title, status, created_at) VALUES(1, 'Titles', 'running', '2026-11-01T00:00:00Z');
"""


def test_an_older_database_gains_the_new_columns_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(OLD_TABLES)
    old.close()
    conn = db.connect(path)

    db.init(conn)

    runs = db.rows(conn, "SELECT * FROM agent_runs")
    tests = db.rows(conn, "SELECT * FROM experiments")
    tables = {r["name"] for r in db.rows(conn, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert runs == [{"id": 1, "started_at": "2026-11-20T06:30:00Z", "finished_at": None, "engine": "claude", "ok": None,
                     "summary": "", "skipped": 0, "cost_usd": 0.9, "turns": None, "project_id": None}]
    assert (tests[0]["title"], tests[0]["pages"], tests[0]["min_count"], tests[0]["read_on"],
            tests[0]["stopped_for_harm"]) == ("Titles", "[]", None, None, 0)
    assert {"owners", "owner_outcomes", "funnel_events"} <= tables


@pytest.mark.parametrize("path", ["/api/agent/owners", "/api/projects/pailpal/owner"])
def test_the_owner_reads_answer_before_any_owner_exists(client, path):
    assert client.get(path).status_code == 200


def test_owner_crash_keeps_its_allocation_until_the_call_is_reconciled(client):  # noqa: F811 (pytest fixture)
    client.post("/api/agent/budget", json={"per_run_usd": 2, "weekly_usd": 10}).raise_for_status()
    enable(client)
    rid = client.post("/api/agent/runs", json={"project": "pailpal"}).json()["id"]
    call = {"engine": "claude", "model": "opus", "purpose": "owner run", "estimate_usd": 1.0}
    hold = client.post(f"/api/agent/runs/{rid}/calls", json=call).json()["id"]

    client.patch(f"/api/agent/runs/{rid}", json={"ok": False}).raise_for_status()

    def owner_budget():
        return client.get("/api/projects/pailpal/owner").json()["budget"]

    assert owner_budget()["held_usd"] == 2
    assert client.get("/api/agent/budget").json()["held_usd"] == 1
    client.patch(f"/api/agent/calls/{hold}", json={"cost_usd": 0.4}).raise_for_status()
    settled = owner_budget()
    assert (settled["held_usd"], settled["spent_week_usd"], settled["remaining_usd"]) == (0, 0.4, 2.6)


def test_old_owner_cost_overflow_disables_the_project_budget(client):
    enable(client)
    for _ in range(2):
        sql(client, "INSERT INTO agent_runs(project_id, started_at, engine, cost_usd) "
                    "SELECT id, ?, 'legacy', 1e308 FROM projects WHERE slug='pailpal'", (db.now(),))

    budget = owner_of(client)["budget"]

    assert budget["remaining_usd"] == 0 and not budget["allowed"]
    assert budget["spent_week_usd"] is None and "overflow" in budget["why"]
