"""Projects, hosts and metrics over HTTP, plus the seeding that fills a new database."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import SEED_PROJECTS, client, empty, make_app, put_traffic, sql, write_seed  # noqa: E402,F401

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.logic.util import shift  # noqa: E402


def test_health(empty):
    response = empty.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


# ---- seeding ----

def test_seeding_loads_projects_hosts_costs_growth_and_pattern_rows(client):
    projects = client.get("/api/projects").json()["projects"]
    page = client.get("/api/projects/pailpal").json()

    assert [p["slug"] for p in projects] == ["pailpal", "chat-ledger", "minigame", "someday"]   # priority, name
    assert projects[0]["hosts"] == ["pailpal.example", "pailpal.app"]                              # primary first
    assert projects[0]["primary_host"] == "pailpal.example"
    assert projects[0]["tags"] == ["uk"]
    assert page["project"]["north_star"] == "visitors_30d" and page["project"]["north_star_target"] == 20000
    assert [c["item"] for c in page["costs"]] == ["pailpal.example domain"]
    assert [g["title"] for g in page["goals"]] == ["20k visitors a month"]
    assert [(e["title"], e["status"], e["score"]) for e in page["experiments"]] == [
        ("Email digest", "idea", 180), ("Council landing pages", "idea", 240)]
    assert [(t["title"], t["lane"]) for t in page["tasks"]] == [("Submit the sitemap", "now")]
    assert client.app.state.seed["problems"] == []
    assert client.app.state.seed["projects_added"] == 4


def test_seeding_makes_a_pattern_row_for_every_pattern_that_applies(client):
    rows = sql(client, "SELECT p.slug, pt.key, pt.auto_state FROM patterns pt JOIN projects p ON p.id = pt.project_id")
    by_project = {}
    for r in rows:
        by_project.setdefault(r["slug"], set()).add(r["key"])

    assert {"sitemap", "analytics", "launch_post"} <= by_project["pailpal"]
    assert "readme_quality" in by_project["chat-ledger"] and "sitemap" not in by_project["chat-ledger"]
    assert "someday" not in by_project                       # nothing applies to an idea
    assert {r["auto_state"] for r in rows} == {"unknown"}


def test_ignore_entries_never_reach_the_inbox(client):
    new = client.get("/api/inbox").json()
    ignored = client.get("/api/inbox?state=ignored").json()["items"]

    assert new["items"] == [] and new["counts"] == {"new": 0, "assigned": 0, "ignored": 1}
    assert [(i["kind"], i["key"], i["detail"]["why"]) for i in ignored] == [("host", "plex.home.example", "home infrastructure")]


def test_restarting_changes_nothing_owner_changed(tmp_path):
    # Arrange: first start, then the owner edits a project, deletes another, removes a host and clears the seeded tasks.
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as first:
        first.patch("/api/projects/pailpal", json={"name": "Bin Minder (mine)", "north_star": "subscribers"})
        first.delete("/api/projects/minigame")
        host_id = sql(first, "SELECT id FROM project_hosts WHERE host = 'pailpal.app'")[0]["id"]
        first.delete(f"/api/hosts/{host_id}")
        task_id = first.get("/api/tasks?project=pailpal").json()["items"][0]["id"]
        first.delete(f"/api/tasks/{task_id}")
        first.patch("/api/projects/pailpal/patterns/sitemap", json={"manual_state": "yes"})
        before = {table: sql(first, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
                  for table in ("projects", "project_hosts", "costs", "goals", "experiments", "tasks", "patterns")}

    # Act: start again on the same database and seed files.
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as second:
        after = {table: sql(second, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] for table in before}
        page = second.get("/api/projects/pailpal").json()
        slugs = [p["slug"] for p in second.get("/api/projects").json()["projects"]]
        summary = second.app.state.seed

    # Assert
    assert after == before
    assert page["project"]["name"] == "Bin Minder (mine)" and page["project"]["north_star"] == "subscribers"
    assert [h["host"] for h in page["hosts"]] == ["pailpal.example"]
    assert page["tasks"] == []
    assert next(p for p in page["patterns"] if p["key"] == "sitemap")["manual_state"] == "yes"
    assert "minigame" not in slugs
    assert {k: summary[k] for k in ("projects_added", "hosts_added", "costs_added", "goals_added", "ideas_added",
                                    "tasks_added", "pattern_rows_added")} == {
        "projects_added": 0, "hosts_added": 0, "costs_added": 0, "goals_added": 0, "ideas_added": 0, "tasks_added": 0,
        "pattern_rows_added": 0}


def test_new_seed_entries_arrive_on_the_next_start(tmp_path):
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765"):
        pass
    more = json.loads(json.dumps(SEED_PROJECTS))
    more["projects"].append({"slug": "quillmate", "name": "Hey Quillmate", "kind": "site", "hosts": ["quillmate.example"]})
    more["projects"][1]["hosts"].append("play.example.com")
    write_seed(tmp_path / "seed", projects=more)

    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as second:
        projects = {p["slug"]: p for p in second.get("/api/projects").json()["projects"]}

    assert projects["quillmate"]["hosts"] == ["quillmate.example"]
    assert projects["minigame"]["hosts"] == ["minigame.example.com", "play.example.com"]


@pytest.mark.parametrize("files", [
    {},                                                                    # no seed directory at all
    {"projects.json": "{not json"},
    {"projects.json": "[1, 2]", "growth.json": "{\"projects\": []}"},
    {"growth.json": json.dumps({"projects": {"ghost": {"ideas": [{"title": "x"}]}}})},
    {"projects.json": json.dumps({"projects": [{"nothing": "useful"}, "text", {"slug": "ok", "name": "OK",
                                                                               "kind": "spaceship",
                                                                               "hosts": ["not a host"]}]})},
])
def test_missing_or_broken_seed_files_never_stop_the_app(tmp_path, files):
    seed_dir = tmp_path / "seed"
    if files:
        seed_dir.mkdir()
    for name, text in files.items():
        (seed_dir / name).write_text(text)
    app = make_app(tmp_path, seeded=False)
    app.state.seed_dir = seed_dir

    with TestClient(app, base_url="http://127.0.0.1:8765") as started:
        overview = started.get("/api/overview")
        projects = started.get("/api/projects").json()["projects"]

    assert overview.status_code == 200
    assert [p["slug"] for p in projects] in ([], ["ok"])
    if projects:                                    # the bad kind fell back to the default, with a note
        assert projects[0]["kind"] == "site" and projects[0]["hosts"] == []
        assert any("kind" in problem for problem in app.state.seed["problems"])


# ---- projects ----

def test_create_a_project_with_hosts(empty):
    body = {"name": "Hey Quillmate", "kind": "site", "url": "https://quillmate.example", "priority": 2, "tags": ["chess"],
            "hosts": ["https://www.quillmate.example/play", "api.quillmate.example"]}

    response = empty.post("/api/projects", json=body)
    created = response.json()

    assert response.status_code == 201
    assert created["slug"] == "hey-quillmate"
    assert created["hosts"] == ["quillmate.example", "api.quillmate.example"]
    assert created["primary_host"] == "quillmate.example"
    assert created["tags"] == ["chess"] and created["status"] == "live" and created["agent_mode"] == "auto"
    assert created["created_at"] == created["updated_at"]
    assert sql(empty, "SELECT COUNT(*) AS n FROM patterns")[0]["n"] > 0      # the built-in catalogue applies


@pytest.mark.parametrize("body, status, phrase", [
    ({}, 422, "name: Field required"),
    ({"name": "  "}, 422, "name"),
    ({"name": "X", "kind": "spaceship"}, 422, "kind"),
    ({"name": "X", "status": "sleeping"}, 422, "status"),
    ({"name": "X", "priority": 9}, 422, "priority"),
    ({"name": "X", "url": "javascript:alert(1)"}, 422, "url: must start with http"),
    ({"name": "X", "slug": "Has Spaces"}, 422, "slug"),
    ({"name": "X", "launched_on": "last year"}, 422, "launched_on: must be a date"),
    ({"name": "X", "colour": "red"}, 422, "colour"),
    ({"name": "X", "hosts": ["nope"]}, 422, "not a host name"),
    ({"name": "***"}, 422, "slug"),
    ({"name": "PailPal", "slug": "pailpal"}, 409, "already exists"),
    ({"name": "Thief", "hosts": ["pailpal.example"]}, 409, "already belongs to the project 'pailpal'"),
])
def test_create_rejects_bad_input(client, body, status, phrase):
    before = len(client.get("/api/projects").json()["projects"])

    response = client.post("/api/projects", json=body)

    assert response.status_code == status
    assert phrase in response.json()["detail"]
    assert len(client.get("/api/projects").json()["projects"]) == before     # nothing half-made


def test_list_filters_by_status_and_kind(client):
    ideas = client.get("/api/projects?status=idea").json()["projects"]
    games = client.get("/api/projects?kind=game").json()["projects"]
    bad = client.get("/api/projects?status=nope")

    assert [p["slug"] for p in ideas] == ["someday"]
    assert [p["slug"] for p in games] == ["minigame"]
    assert bad.status_code == 422


def test_project_page_has_every_section(client):
    put_traffic(client, "pailpal.example", {1: 100, 2: 90, 8: 50})

    page = client.get("/api/projects/pailpal").json()

    assert set(page) == {"project", "summary", "health", "hosts", "metrics", "patterns", "playbook", "goals", "tasks",
                         "notes", "experiments", "costs", "actions", "top", "details_missing",
                         "filled_by_agent", "till"}
    assert (page["till"]["name"], page["till"]["state"]) == ("PailPal Premium", None)     # never walked yet
    assert page["summary"]["visitors_7d"] == 190 and page["summary"]["visitors_prev_7d"] == 50
    assert page["summary"]["north_star_current"] == 240 and page["summary"]["north_star_progress"] == 0.012
    assert page["health"]["grade"] in ("good", "watch", "poor") and page["health"]["components"]
    assert page["hosts"][0] == {"id": page["hosts"][0]["id"], "host": "pailpal.example", "is_primary": True,
                                "probe": True, "status": None}
    assert page["metrics"]["days"] == 90 and len(page["metrics"]["dates"]) == 90
    assert page["playbook"]["title"] == "Grow a product"
    sitemap = next(p for p in page["patterns"] if p["key"] == "sitemap")
    assert sitemap["state"] == "unknown" and sitemap["why"] == "Search engines find pages faster"
    assert next(p for p in page["patterns"] if p["key"] == "readme_quality")["state"] == "na"
    assert page["goals"][0]["current"] == 240 and page["goals"][0]["progress"] == 0.012


def test_unknown_project_is_404_everywhere(client):
    calls = [
        client.get("/api/projects/nope"), client.patch("/api/projects/nope", json={"name": "X"}),
        client.delete("/api/projects/nope"), client.post("/api/projects/nope/hosts", json={"host": "a.example.com"}),
        client.get("/api/projects/nope/metrics"), client.post("/api/projects/nope/metrics", json={"metric": "x", "value": 1}),
        client.patch("/api/projects/nope/patterns/sitemap", json={"manual_state": "yes"}),
        client.get("/api/tasks?project=nope"), client.post("/api/tasks", json={"project": "nope", "title": "x"}),
        client.get("/api/actions?project=nope"), client.post("/api/actions", json={"project": "nope", "title": "x"}),
    ]

    assert [r.status_code for r in calls] == [404] * len(calls)
    assert calls[0].json() == {"detail": "no project with the slug 'nope'"}


def test_patch_changes_only_what_is_sent(client):
    before = client.get("/api/projects/pailpal").json()["project"]

    response = client.patch("/api/projects/pailpal", json={"status": "paused", "tags": ["uk", "ads"],
                                                             "north_star_target": None, "agent_mode": "propose"})
    after = response.json()

    assert response.status_code == 200
    assert (after["status"], after["tags"], after["north_star_target"], after["agent_mode"]) == (
        "paused", ["uk", "ads"], None, "propose")
    assert after["name"] == before["name"] and after["repo"] == before["repo"] and after["slug"] == "pailpal"
    assert after["hosts"] == ["pailpal.example", "pailpal.app"]


@pytest.mark.parametrize("body, phrase", [
    ({"name": None}, "name: cannot be null"),
    ({"slug": "renamed"}, "slug"),
    ({"priority": 0}, "priority"),
    ({"revenue_model": "magic"}, "revenue_model"),
])
def test_patch_rejects_bad_input(client, body, phrase):
    response = client.patch("/api/projects/pailpal", json=body)

    assert response.status_code == 422
    assert phrase in response.json()["detail"]


def test_changing_kind_adds_the_patterns_that_now_apply(client):
    client.patch("/api/projects/someday", json={"kind": "oss"})

    keys = {r["key"] for r in sql(client, "SELECT key FROM patterns pt JOIN projects p ON p.id = pt.project_id "
                                          "WHERE p.slug = 'someday'")}

    assert "readme_quality" in keys


def test_delete_removes_everything_under_the_project_and_returns_its_finds_to_the_inbox(client):
    pid = sql(client, "SELECT id FROM projects WHERE slug = 'pailpal'")[0]["id"]
    sql(client, "INSERT INTO discovered(kind, key, state, project_id, first_seen, last_seen) "
                "VALUES('host', 'pailpal.example', 'assigned', ?, 'x', 'x')", (pid,))

    response = client.delete("/api/projects/pailpal")

    assert response.json() == {"deleted": "pailpal"}
    assert client.get("/api/projects/pailpal").status_code == 404
    for table in ("project_hosts", "goals", "tasks", "experiments", "costs", "patterns"):
        assert sql(client, f"SELECT COUNT(*) AS n FROM {table} WHERE project_id = ?", (pid,))[0]["n"] == 0
    assert [i["key"] for i in client.get("/api/inbox").json()["items"]] == ["pailpal.example"]


# ---- hosts ----

def test_add_change_and_delete_a_host(client):
    added = client.post("/api/projects/minigame/hosts", json={"host": "HTTPS://www.Mini.example.com/", "probe": False})
    host_id = added.json()["id"]
    promoted = client.patch(f"/api/hosts/{host_id}", json={"is_primary": True, "probe": True})
    hosts = client.get("/api/projects/minigame").json()["hosts"]
    deleted = client.delete(f"/api/hosts/{host_id}")
    left = client.get("/api/projects/minigame").json()["hosts"]

    assert added.status_code == 201
    assert added.json() == {"id": host_id, "host": "mini.example.com", "is_primary": False, "probe": False}
    assert promoted.json() == {"id": host_id, "host": "mini.example.com", "is_primary": True, "probe": True}
    assert [(h["host"], h["is_primary"]) for h in hosts] == [("mini.example.com", True), ("minigame.example.com", False)]
    assert deleted.json() == {"deleted": "mini.example.com"}
    assert [(h["host"], h["is_primary"]) for h in left] == [("minigame.example.com", True)]   # promoted back


def test_the_first_host_of_a_project_becomes_primary(client):
    added = client.post("/api/projects/someday/hosts", json={"host": "someday.example.com"})

    assert added.json()["is_primary"] is True


@pytest.mark.parametrize("body, status, phrase", [
    ({"host": "pailpal.example"}, 409, "already belongs to the project 'pailpal'"),
    ({"host": "minigame.example.com"}, 409, "already belongs to this project"),
    ({"host": "localhost"}, 422, "not a host name"),
    ({"host": "192.168.1.10"}, 422, "not a host name"),
    ({}, 422, "host: Field required"),
])
def test_add_host_rejects_bad_input(client, body, status, phrase):
    response = client.post("/api/projects/minigame/hosts", json=body)

    assert response.status_code == status
    assert phrase in response.json()["detail"]


def test_host_errors(client):
    primary = sql(client, "SELECT id FROM project_hosts WHERE host = 'pailpal.example'")[0]["id"]

    assert client.delete("/api/hosts/9999").status_code == 404
    assert client.patch("/api/hosts/9999", json={"probe": False}).status_code == 404
    assert client.patch(f"/api/hosts/{primary}", json={"is_primary": False}).status_code == 409


# ---- metrics ----

def test_metric_series_sums_hosts_averages_uptime_and_lines_up_with_dates(client):
    # Arrange
    put_traffic(client, "pailpal.example", {0: 5, 1: 100, 3: 80})
    put_traffic(client, "pailpal.app", {1: 20})
    put_traffic(client, "pailpal.example", {1: 300}, metric="views", source="posthog")
    put_traffic(client, "pailpal.example", {1: 100.0}, metric="uptime_pct", source="probe")
    put_traffic(client, "pailpal.app", {1: 99.0}, metric="uptime_pct", source="probe")
    put_traffic(client, "minigame.example.com", {1: 999})
    client.post("/api/projects/pailpal/metrics", json={"metric": "subscribers", "value": 42})

    # Act
    response = client.get("/api/projects/pailpal/metrics?days=4")
    data = response.json()

    # Assert
    today = db.today()
    assert data["project"] == "pailpal" and data["days"] == 4
    assert data["dates"] == [shift(today, -3), shift(today, -2), shift(today, -1), today]
    assert data["series"]["visitors"] == [80, None, 120, None]              # today's count is not finished: left out
    assert data["as_of"] == shift(today, -1)
    assert data["series"]["views"] == [None, None, 300, None]
    assert data["series"]["uptime_pct"] == [None, None, 99.5, None]
    assert data["series"]["subscribers"] == [None, None, None, 42]
    assert data["sources"] == {"visitors": "edge", "views": "posthog", "uptime_pct": "probe", "subscribers": "manual"}
    assert data["hosts"]["pailpal.app"]["visitors"] == [None, None, 20, None]


def test_metrics_always_have_visitors_and_views(client):
    data = client.get("/api/projects/someday/metrics?days=2").json()

    assert data["series"] == {"visitors": [None, None], "views": [None, None]}
    assert data["hosts"] == {} and data["sources"] == {}


@pytest.mark.parametrize("days, status", [(1, 200), (730, 200), (0, 422), (731, 422), ("many", 422)])
def test_metrics_days_is_bounded(client, days, status):
    assert client.get(f"/api/projects/pailpal/metrics?days={days}").status_code == status


def test_a_hand_typed_point_is_stored_as_manual_and_replaces_the_same_day(client):
    first = client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 8.64, "day": "2026-11-19"})
    client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 9, "day": "2026-11-19"})

    stored = sql(client, "SELECT day, metric, value, source FROM project_metrics")

    assert first.status_code == 201
    assert first.json() == {"project": "pailpal", "day": "2026-11-19", "metric": "revenue_gbp", "value": 8.64,
                            "source": "manual"}
    assert stored == [{"day": "2026-11-19", "metric": "revenue_gbp", "value": 9.0, "source": "manual"}]


@pytest.mark.parametrize("body, phrase", [
    ({"metric": "visitors", "value": 5}, "measured per host"),
    ({"metric": "Bad Name", "value": 5}, "metric"),
    ({"metric": "mrr", "value": "lots"}, "value"),
    ({"metric": "mrr", "value": 5, "day": "20/11/2026"}, "day: must be a date"),
    ({"metric": "mrr"}, "value: Field required"),
])
def test_metric_point_rejects_bad_input(client, body, phrase):
    response = client.post("/api/projects/pailpal/metrics", json=body)

    assert response.status_code == 422
    assert phrase in response.json()["detail"]
