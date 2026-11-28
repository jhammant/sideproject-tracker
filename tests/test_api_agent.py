"""The agent's brief, runs and action log, with the approval rules enforced over HTTP."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, empty, put_traffic  # noqa: E402,F401


def propose(test_client, **changes) -> dict:
    body = {"project": "pailpal", "title": "Post to Show HN", "kind": "launch", "risk": "approval",
            "detail": "Draft: **Show HN: PailPal**"}
    response = test_client.post("/api/actions", json={**body, **changes})
    assert response.status_code == 201, response.text
    return response.json()


# ---- runs ----

def test_a_run_from_start_to_finish(client):
    started = client.post("/api/agent/runs", json={"engine": "claude"})
    run = started.json()
    propose(client, run_id=run["id"])
    client.post("/api/actions", json={"project": "pailpal", "title": "Fix sitemap", "status": "done", "run_id": run["id"]})

    finished = client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "summary": "Fixed the sitemap."}).json()
    listed = client.get("/api/agent/runs").json()["runs"]

    assert started.status_code == 201
    assert run == {"skipped": False, "cost_unknown": True, "id": run["id"], "started_at": run["started_at"], "finished_at": None, "engine": "claude",
                   "ok": None, "summary": "", "cost_usd": None, "turns": None, "project_id": None, "project": None,
                   "project_name": None, "agent_name": "Gaffer"}
    assert finished["ok"] is True and finished["finished_at"] is not None and finished["summary"] == "Fixed the sitemap."
    assert listed == [{**finished, "actions": 2, "actions_done": 1, "actions_waiting": 1}]


def test_run_edge_cases(client):
    run = client.post("/api/agent/runs", json={}).json()

    summary_only = client.patch(f"/api/agent/runs/{run['id']}", json={"summary": "Halfway"}).json()
    closed = client.patch(f"/api/agent/runs/{run['id']}", json={"finished": True}).json()
    failed = client.patch(f"/api/agent/runs/{run['id']}", json={"ok": False}).json()

    assert summary_only["finished_at"] is None
    assert closed["finished_at"] is not None and closed["ok"] is None
    assert failed["ok"] is False
    assert client.patch("/api/agent/runs/9999", json={"ok": True}).status_code == 404
    assert client.patch(f"/api/agent/runs/{run['id']}", json={"ok": "perhaps"}).status_code == 422
    assert client.get("/api/agent/runs?limit=0").status_code == 422


# ---- actions ----

def test_an_auto_action_can_be_logged_as_done_straight_away(client):
    response = client.post("/api/actions", json={"project": "pailpal", "title": "Submitted sitemap to Bing",
                                                 "kind": "submit", "status": "done", "result": "Accepted",
                                                 "evidence_url": "https://www.bing.com/webmasters"})
    action = response.json()

    assert response.status_code == 201
    assert (action["risk"], action["status"], action["author"]) == ("auto", "done", "agent")
    assert action["done_at"] is not None and action["decided_at"] is None
    assert action["project"] == "pailpal" and action["project_name"] == "PailPal"
    assert "project_agent_mode" not in action


def test_an_approval_action_cannot_start_until_it_is_approved(client):
    action = propose(client)

    early = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})
    early_done = client.patch(f"/api/actions/{action['id']}", json={"status": "done"})
    approved = client.post(f"/api/actions/{action['id']}/approve", json={"note": "Go on Tuesday"})
    running = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})
    done = client.patch(f"/api/actions/{action['id']}", json={"status": "done", "result": "Posted",
                                                             "evidence_url": "https://news.ycombinator.com/item?id=1"})

    assert early.status_code == 409 and early_done.status_code == 409
    assert early.json() == {"detail": "this action needs approval before it can be 'running'"}
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert approved.json()["decided_at"] is not None and "**Approved:** Go on Tuesday" in approved.json()["result"]
    assert running.status_code == 200 and running.json()["status"] == "running"
    assert done.status_code == 200 and done.json()["done_at"] is not None and done.json()["result"] == "Posted"


def test_an_approval_action_cannot_be_created_running_or_done(client):
    for status in ("running", "done"):
        response = client.post("/api/actions", json={"project": "pailpal", "title": "Email users",
                                                     "risk": "approval", "status": status})
        assert response.status_code == 409
    assert client.get("/api/actions").json()["actions"] == []


def test_a_rejected_action_is_final(client):
    action = propose(client)

    rejected = client.post(f"/api/actions/{action['id']}/reject", json={"note": "Not yet"})
    retry = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})
    approve = client.post(f"/api/actions/{action['id']}/approve")

    assert rejected.json()["status"] == "rejected" and "**Rejected:** Not yet" in rejected.json()["result"]
    assert retry.status_code == 409 and approve.status_code == 409


def test_risk_cannot_be_lowered_to_dodge_approval(client):
    action = propose(client)

    lowered = client.patch(f"/api/actions/{action['id']}", json={"risk": "auto"})
    lowered_and_run = client.patch(f"/api/actions/{action['id']}", json={"risk": "auto", "status": "done"})

    assert lowered.status_code == 409 and lowered_and_run.status_code == 409
    assert client.get("/api/actions").json()["actions"][0]["status"] == "proposed"


def test_approve_and_reject_cannot_be_reached_through_patch(client):
    action = propose(client)

    for status in ("approved", "rejected"):
        assert client.patch(f"/api/actions/{action['id']}", json={"status": status}).status_code == 422


def test_propose_mode_forces_every_agent_action_to_need_approval(client):
    client.patch("/api/projects/pailpal", json={"agent_mode": "propose"})

    proposed = client.post("/api/actions", json={"project": "pailpal", "title": "Fix sitemap", "risk": "auto"})
    done = client.post("/api/actions", json={"project": "pailpal", "title": "Fix robots", "status": "done"})
    owner = client.post("/api/actions", json={"project": "pailpal", "title": "I did this", "status": "done",
                                            "author": "owner"})
    run_it = client.patch(f"/api/actions/{proposed.json()['id']}", json={"status": "running"})

    assert proposed.status_code == 201 and proposed.json()["risk"] == "approval"
    assert done.status_code == 409
    assert owner.status_code == 201 and owner.json()["risk"] == "auto"
    assert run_it.status_code == 409


def test_switching_to_propose_catches_actions_logged_before(client):
    action = client.post("/api/actions", json={"project": "pailpal", "title": "Rewrite the home page"}).json()
    client.patch("/api/projects/pailpal", json={"agent_mode": "propose"})

    blocked = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})
    client.post(f"/api/actions/{action['id']}/approve")
    allowed = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})

    assert blocked.status_code == 409
    assert allowed.status_code == 200 and allowed.json()["risk"] == "approval"


def test_off_mode_rejects_agent_actions(client):
    earlier = client.post("/api/actions", json={"project": "pailpal", "title": "Queued before"}).json()
    client.patch("/api/projects/pailpal", json={"agent_mode": "off"})

    new = client.post("/api/actions", json={"project": "pailpal", "title": "Fix sitemap"})
    carry_on = client.patch(f"/api/actions/{earlier['id']}", json={"status": "running"})
    owner = client.post("/api/actions", json={"project": "pailpal", "title": "Mine", "author": "owner", "status": "done"})
    elsewhere = client.post("/api/actions", json={"project": "minigame", "title": "Fix sitemap"})

    assert new.status_code == 403 and "switched off" in new.json()["detail"]
    assert carry_on.status_code == 403
    assert owner.status_code == 201 and elsewhere.status_code == 201


def test_list_actions_filters(client):
    run = client.post("/api/agent/runs", json={}).json()
    waiting = propose(client, run_id=run["id"])
    client.post("/api/actions", json={"project": "minigame", "title": "Add favicon", "status": "done"})
    client.post("/api/actions", json={"title": "Portfolio audit", "kind": "audit"})

    everything = client.get("/api/actions").json()["actions"]
    proposed = client.get("/api/actions?status=proposed").json()["actions"]
    one_project = client.get("/api/actions?project=minigame").json()["actions"]
    one_run = client.get(f"/api/actions?run={run['id']}").json()["actions"]
    limited = client.get("/api/actions?limit=1").json()["actions"]

    assert [a["title"] for a in everything] == ["Portfolio audit", "Add favicon", "Post to Show HN"]   # newest first
    assert [a["title"] for a in proposed] == ["Portfolio audit", "Post to Show HN"]
    assert [a["title"] for a in one_project] == ["Add favicon"]
    assert [a["id"] for a in one_run] == [waiting["id"]]
    assert len(limited) == 1
    assert everything[0]["project"] is None
    assert client.get("/api/actions?status=sleeping").status_code == 422


@pytest.mark.parametrize("body, status, phrase", [
    ({}, 422, "title: Field required"),
    ({"title": "x", "kind": "magic"}, 422, "kind"),
    ({"title": "x", "risk": "yolo"}, 422, "risk"),
    ({"title": "x", "status": "approved"}, 422, "status"),
    ({"title": "x", "evidence_url": "ftp://x"}, 422, "evidence_url"),
    ({"title": "x", "run_id": 9999}, 422, "no agent run"),
])
def test_create_action_rejects_bad_input(client, body, status, phrase):
    response = client.post("/api/actions", json=body)

    assert response.status_code == status
    assert phrase in response.json()["detail"]


def test_action_404s(client):
    assert client.patch("/api/actions/9999", json={"status": "done"}).status_code == 404
    assert client.post("/api/actions/9999/approve").status_code == 404
    assert client.post("/api/actions/9999/reject").status_code == 404


def test_a_failed_action_can_be_retried(client):
    action = client.post("/api/actions", json={"project": "pailpal", "title": "Deploy", "status": "running"}).json()

    failed = client.patch(f"/api/actions/{action['id']}", json={"status": "failed", "result": "Build broke"}).json()
    retried = client.patch(f"/api/actions/{action['id']}", json={"status": "running"}).json()

    assert failed["done_at"] is not None
    assert retried["status"] == "running" and retried["done_at"] is None


# ---- the brief ----

def test_the_brief_is_one_document_with_everything(client):
    # Arrange
    put_traffic(client, "pailpal.example", {**{n: 100 for n in range(1, 8)}, **{n: 50 for n in range(8, 15)}})
    client.post("/api/projects", json={"name": "Gone", "slug": "gone", "status": "retired"})
    waiting = propose(client)
    approved = propose(client, title="Email the waitlist")
    client.post(f"/api/actions/{approved['id']}/approve")
    client.post("/api/tasks", json={"title": "Portfolio tidy-up"})

    # Act
    brief = client.get("/api/agent/brief?full=true").json()
    projects = {p["slug"]: p for p in brief["projects"]}
    pailpal = projects["pailpal"]

    # Assert
    assert set(brief) == {"generated_at", "today", "as_of", "scope", "rules", "totals", "attention", "projects",
                          "others", "skipped", "portfolio_tasks", "approval_queue", "approved_to_do", "recent_runs", "patterns",
                          "playbooks", "revenue", "budget", "details_missing", "rollouts"}
    assert brief["others"] == []
    assert "gone" not in projects and set(projects) == {"pailpal", "minigame", "chat-ledger", "someday"}
    assert brief["rules"]["mode"] == "full auto" and brief["rules"]["needs_approval"]
    assert pailpal["agent_mode"] == "auto" and pailpal["playbook"] == "Grow a product"
    assert (pailpal["visitors_7d"], pailpal["visitors_prev_7d"], pailpal["visitors_change_pct"]) == (700, 350, 100.0)
    assert len(pailpal["visitors_series"]) == 30
    assert pailpal["health"]["grade"] in ("good", "watch", "poor")
    assert {g["key"] for g in pailpal["pattern_gaps"]} >= {"sitemap", "analytics", "launch_post"}
    assert set(pailpal["pattern_gaps"][0]) == {"key", "label", "group", "state", "auto"}
    assert all("how" in pattern for pattern in brief["patterns"])            # the how-to is in the catalogue, once
    assert [g["title"] for g in pailpal["goals"]] == ["20k visitors a month"]
    assert [t["title"] for t in pailpal["tasks"]] == ["Submit the sitemap"]
    assert [e["title"] for e in pailpal["experiments"]] == ["Email digest", "Council landing pages"]
    assert {a["title"] for a in pailpal["recent_actions"]} == {"Post to Show HN", "Email the waitlist"}
    assert [h["host"] for h in pailpal["hosts"]] == ["pailpal.example", "pailpal.app"]
    assert [a["id"] for a in brief["approval_queue"]] == [waiting["id"]]
    assert brief["approval_queue"][0]["detail"] == "Draft: **Show HN: PailPal**"
    assert [a["id"] for a in brief["approved_to_do"]] == [approved["id"]]
    assert [t["title"] for t in brief["portfolio_tasks"]] == ["Portfolio tidy-up"]
    assert brief["playbooks"][0]["kind"] == "product" and len(brief["patterns"]) >= 4
    assert any(i["kind"] == "approval_waiting" for i in brief["attention"])


def test_the_brief_works_on_an_empty_database(empty):
    brief = empty.get("/api/agent/brief")

    assert brief.status_code == 200
    assert brief.json()["projects"] == [] and brief.json()["attention"] == []


# ---- the pause switch ----

def test_a_paused_agent_cannot_start_a_run_and_a_resumed_one_can(client):
    # Arrange
    paused = client.post("/api/agent/state", json={"paused": True}).json()

    # Act
    refused = client.post("/api/agent/runs", json={"engine": "claude"})
    client.post("/api/agent/state", json={"paused": False})
    allowed = client.post("/api/agent/runs", json={"engine": "claude"})

    # Assert
    assert paused["paused"] is True and paused["changed_at"]
    assert refused.status_code == 409 and "paused" in refused.json()["detail"]
    assert allowed.status_code == 201


def test_the_runner_reports_its_setup_without_touching_the_switch(client):
    # Arrange
    client.post("/api/agent/state", json={"paused": True})

    # Act
    reported = client.post("/api/agent/runner", json={"schedule": "Runs daily at 06:30 UTC.", "model": "opus"}).json()

    # Assert
    assert reported["paused"] is True
    assert reported["runner"]["schedule"] == "Runs daily at 06:30 UTC." and reported["runner"]["seen_at"]
    assert client.get("/api/agent/state").json()["runner"]["model"] == "opus"
