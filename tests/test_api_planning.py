"""Goals, tasks, notes, experiments and costs: the same four routes each."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, empty, put_traffic  # noqa: E402,F401

from app import db  # noqa: E402
from app.logic.util import shift  # noqa: E402

NEW = {
    "goals": {"title": "Reach 100 stars", "metric": "stars", "target": 100, "due": "2027-01-01"},
    "tasks": {"title": "Write the README", "kind": "build", "lane": "next"},
    "notes": {"title": "Decision", "body": "Go with **ads**.", "kind": "decision"},
    "experiments": {"title": "Try a pricing page", "channel": "pricing", "impact": 7, "confidence": 4, "ease": 6},
    "costs": {"item": "Hosting", "amount_gbp": 5, "period": "month"},
}
CHANGE = {
    "goals": {"target": 200}, "tasks": {"priority": 1}, "notes": {"body": "Changed"},
    "experiments": {"ease": 9}, "costs": {"amount_gbp": 7.5},
}
RESOURCES = list(NEW)


@pytest.mark.parametrize("resource", RESOURCES)
def test_create_list_change_delete(client, resource):
    # Act
    created = client.post(f"/api/{resource}", json={"project": "minigame", **NEW[resource]})
    row = created.json()
    listed = client.get(f"/api/{resource}?project=minigame").json()["items"]
    changed = client.patch(f"/api/{resource}/{row['id']}", json=CHANGE[resource])
    deleted = client.delete(f"/api/{resource}/{row['id']}")
    after = client.get(f"/api/{resource}?project=minigame").json()["items"]

    # Assert
    assert created.status_code == 201
    assert row["project"] == "minigame" and row["project_name"] == "Mini Game"
    for key, value in NEW[resource].items():
        assert row[key] == value
    assert [r["id"] for r in listed] == [row["id"]]
    assert changed.status_code == 200
    for key, value in CHANGE[resource].items():
        assert changed.json()[key] == value
    assert deleted.json() == {"deleted": row["id"]}
    assert after == []


@pytest.mark.parametrize("resource", RESOURCES)
def test_missing_rows_are_404(client, resource):
    assert client.patch(f"/api/{resource}/9999", json=CHANGE[resource]).status_code == 404
    assert client.delete(f"/api/{resource}/9999").status_code == 404


@pytest.mark.parametrize("resource", ["goals", "tasks", "notes", "costs"])
def test_rows_can_be_portfolio_wide(client, resource):
    created = client.post(f"/api/{resource}", json=NEW[resource]).json()
    everything = client.get(f"/api/{resource}").json()["items"]
    one_project = client.get(f"/api/{resource}?project=minigame").json()["items"]

    assert created["project"] is None and created["project_id"] is None
    assert created["id"] in [r["id"] for r in everything]
    assert created["id"] not in [r["id"] for r in one_project]


def test_an_experiment_needs_a_project(client):
    response = client.post("/api/experiments", json=NEW["experiments"])

    assert response.status_code == 422
    assert "project: Field required" in response.json()["detail"]


@pytest.mark.parametrize("resource, body, phrase", [
    ("goals", {"title": ""}, "title"),
    ("goals", {"title": "x", "status": "winning"}, "status"),
    ("goals", {"title": "x", "due": "soon"}, "due: must be a date"),
    ("tasks", {"title": "x", "lane": "someday"}, "lane"),
    ("tasks", {"title": "x", "owner": "bob"}, "owner"),
    ("tasks", {"title": "x", "priority": 6}, "priority"),
    ("tasks", {"title": "x", "colour": "red"}, "colour"),
    ("notes", {}, "a note needs a title or a body"),
    ("notes", {"body": "x", "kind": "rant"}, "kind"),
    ("experiments", {"project": "minigame", "title": "x", "impact": 11}, "impact"),
    ("experiments", {"project": "minigame", "title": "x", "channel": "telepathy"}, "channel"),
    ("experiments", {"project": "minigame", "title": "x", "verdict": "maybe"}, "verdict"),
    ("costs", {"item": "x", "amount_gbp": -1}, "amount_gbp"),
    ("costs", {"item": "x", "period": "weekly"}, "period"),
    ("costs", {"amount_gbp": 3}, "item: Field required"),
])
def test_bad_input_is_422_with_the_field_named(client, resource, body, phrase):
    response = client.post(f"/api/{resource}", json=body)

    assert response.status_code == 422
    assert phrase in response.json()["detail"]
    assert response.json()["errors"]


def test_patch_null_is_only_allowed_where_a_field_can_be_empty(client):
    task = client.post("/api/tasks", json={"project": "minigame", "title": "x", "due": "2026-12-01"}).json()

    cleared = client.patch(f"/api/tasks/{task['id']}", json={"due": None, "project": None})
    refused = client.patch(f"/api/tasks/{task['id']}", json={"title": None})

    assert cleared.status_code == 200
    assert cleared.json()["due"] is None and cleared.json()["project"] is None
    assert refused.status_code == 422 and refused.json()["detail"] == "title: cannot be null"


# ---- tasks ----

def test_moving_a_task_to_done_stamps_done_at_and_moving_it_back_clears_it(client):
    task = client.post("/api/tasks", json={"project": "minigame", "title": "Ship it", "lane": "now"}).json()

    done = client.patch(f"/api/tasks/{task['id']}", json={"lane": "done"}).json()
    again = client.patch(f"/api/tasks/{task['id']}", json={"title": "Ship it properly"}).json()
    reopened = client.patch(f"/api/tasks/{task['id']}", json={"lane": "next"}).json()

    assert task["done_at"] is None
    assert done["lane"] == "done" and done["done_at"].startswith(db.today())
    assert again["done_at"] == done["done_at"]
    assert reopened["done_at"] is None


def test_a_task_created_done_is_stamped_too(client):
    task = client.post("/api/tasks", json={"title": "Already did it", "lane": "done"}).json()

    assert task["done_at"] is not None


def test_new_tasks_go_to_the_end_of_their_lane_and_follow_a_move(client):
    first = client.post("/api/tasks", json={"title": "A", "lane": "later"}).json()
    second = client.post("/api/tasks", json={"title": "B", "lane": "later"}).json()
    placed = client.post("/api/tasks", json={"title": "C", "lane": "later", "position": 0.5}).json()
    moved = client.patch(f"/api/tasks/{first['id']}", json={"lane": "now"}).json()

    later = [t["title"] for t in client.get("/api/tasks").json()["items"] if t["lane"] == "later"]
    now = [t["title"] for t in client.get("/api/tasks").json()["items"] if t["lane"] == "now"]

    assert (first["position"], second["position"], placed["position"]) == (1.0, 2.0, 0.5)
    assert later == ["C", "B"]
    assert now == ["Submit the sitemap", "A"] and moved["position"] == 1.0   # the seeded task sits at 0


def test_a_task_can_move_to_another_project(client):
    task = client.post("/api/tasks", json={"project": "minigame", "title": "x"}).json()

    moved = client.patch(f"/api/tasks/{task['id']}", json={"project": "pailpal"})
    lost = client.patch(f"/api/tasks/{task['id']}", json={"project": "nope"})

    assert moved.json()["project"] == "pailpal"
    assert lost.status_code == 404


# ---- goals ----

def test_goal_progress_comes_from_the_numbers(client):
    put_traffic(client, "minigame.example.com", {1: 300, 2: 200})
    client.post("/api/projects/minigame/metrics", json={"metric": "subscribers", "value": 30})

    traffic = client.post("/api/goals", json={"project": "minigame", "title": "1k a month", "metric": "visitors_30d",
                                              "target": 1000}).json()
    typed = client.post("/api/goals", json={"project": "minigame", "title": "50 subs", "metric": "subscribers",
                                            "baseline": 10, "target": 50}).json()
    vague = client.post("/api/goals", json={"project": "minigame", "title": "Be loved", "metric": "love"}).json()

    assert (traffic["current"], traffic["progress"]) == (500, 0.5)
    assert (typed["current"], typed["progress"]) == (30, 0.5)
    assert (vague["current"], vague["progress"]) == (None, None)


def test_closing_a_goal_stamps_closed_at(client):
    goal = client.post("/api/goals", json={"title": "x"}).json()

    hit = client.patch(f"/api/goals/{goal['id']}", json={"status": "hit"}).json()
    reopened = client.patch(f"/api/goals/{goal['id']}", json={"status": "open"}).json()

    assert goal["closed_at"] is None and hit["closed_at"] is not None and reopened["closed_at"] is None


# ---- experiments, costs ----

def test_experiments_carry_a_score_and_stamp_their_dates(client, monkeypatch):
    created = client.post("/api/experiments", json={"project": "minigame", **NEW["experiments"]}).json()
    today = db.today()
    read_on = shift(today, 1)                       # a start needs a metric, a minimum count and a later read day

    running = client.patch(f"/api/experiments/{created['id']}", json={
        "status": "running", "metric": "signups", "min_count": 20, "read_on": read_on}).json()
    monkeypatch.setattr(db, "today", lambda: read_on)
    done = client.patch(f"/api/experiments/{created['id']}", json={"status": "done", "verdict": "win", "result": 12.5,
                                                                   "learnings": "It worked"}).json()

    assert created["score"] == 7 * 4 * 6 and created["started"] is None
    assert running["started"] == today and running["ended"] is None
    assert done["ended"] == read_on and done["verdict"] == "win" and done["result"] == 12.5


@pytest.mark.parametrize("period, amount, monthly", [("month", 5, 5), ("year", 120, 10), ("once", 99, 0)])
def test_costs_carry_a_monthly_figure(client, period, amount, monthly):
    cost = client.post("/api/costs", json={"item": "x", "amount_gbp": amount, "period": period}).json()

    assert cost["monthly_gbp"] == monthly
