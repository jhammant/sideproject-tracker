"""The shared-patterns grid and the inbox."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, empty, sql  # noqa: E402,F401

from app import db  # noqa: E402


def discover(test_client, kind, key, label="", detail=None) -> int:
    conn = connect(test_client)
    db.discover(conn, kind, key, label or key, detail or {})
    conn.commit()
    found = conn.execute("SELECT id FROM discovered WHERE kind = ? AND key = ?", (kind, key)).fetchone()["id"]
    conn.close()
    return found


# ---- patterns ----

def test_grid_has_the_catalogue_every_project_and_column_totals(client):
    client.post("/api/projects", json={"name": "Old", "slug": "old", "status": "retired"})
    sql(client, "UPDATE patterns SET auto_state = 'yes', evidence = '212 URLs' WHERE key = 'sitemap' AND project_id = "
                "(SELECT id FROM projects WHERE slug = 'pailpal')")
    sql(client, "UPDATE patterns SET auto_state = 'no' WHERE key = 'sitemap' AND project_id = "
                "(SELECT id FROM projects WHERE slug = 'minigame')")

    grid = client.get("/api/patterns").json()
    rows = {p["slug"]: p for p in grid["projects"]}

    assert grid["groups"] == ["Basics", "Search", "Money", "Launch", "Audience"]
    assert [p["key"] for p in grid["patterns"]][:2] == ["analytics", "readme_quality"]        # Basics first, file order
    assert "old" not in rows and set(rows) == {"pailpal", "minigame", "chat-ledger", "someday"}
    assert rows["pailpal"]["cells"]["sitemap"] == {
        "state": "yes", "auto_state": "yes", "manual_state": "", "evidence": "212 URLs", "note": "",
        "checked_at": None, "updated_at": None}
    assert rows["minigame"]["cells"]["sitemap"]["state"] == "no"
    assert rows["chat-ledger"]["cells"]["sitemap"]["state"] == "na"
    assert rows["someday"]["cells"]["sitemap"]["state"] == "na"
    assert grid["totals"]["sitemap"] == {"yes": 1, "no": 1, "doing": 0, "unknown": 0, "na": 2, "applicable": 2}
    assert grid["totals"]["launch_post"]["applicable"] == 3 and grid["totals"]["launch_post"]["unknown"] == 3


def test_manual_state_wins_and_can_be_handed_back_to_the_audit(client):
    sql(client, "UPDATE patterns SET auto_state = 'no' WHERE key = 'sitemap'")

    doing = client.patch("/api/projects/pailpal/patterns/sitemap",
                         json={"manual_state": "doing", "note": "PR open", "evidence": "https://example.com/pr/1"})
    cleared = client.patch("/api/projects/pailpal/patterns/sitemap", json={"manual_state": ""})

    assert doing.status_code == 200
    assert {k: doing.json()[k] for k in ("project", "key", "label", "group", "state", "auto_state", "manual_state",
                                         "note", "evidence")} == {
        "project": "pailpal", "key": "sitemap", "label": "Sitemap", "group": "Search", "state": "doing",
        "auto_state": "no", "manual_state": "doing", "note": "PR open", "evidence": "https://example.com/pr/1"}
    assert doing.json()["updated_at"] is not None
    assert cleared.json()["state"] == "no" and cleared.json()["note"] == "PR open"


def test_a_pattern_that_does_not_apply_can_still_be_set_by_hand(client):
    response = client.patch("/api/projects/chat-ledger/patterns/sitemap", json={"manual_state": "yes"})

    grid = client.get("/api/patterns").json()
    cell = next(p for p in grid["projects"] if p["slug"] == "chat-ledger")["cells"]["sitemap"]

    assert response.status_code == 200 and cell["state"] == "yes"


@pytest.mark.parametrize("key, body, status", [
    ("not_a_pattern", {"manual_state": "yes"}, 404),
    ("sitemap", {"manual_state": "maybe"}, 422),
    ("sitemap", {"auto_state": "yes"}, 422),               # only the audit writes auto_state
    ("sitemap", {"note": None}, 422),
])
def test_set_pattern_rejects_bad_input(client, key, body, status):
    assert client.patch(f"/api/projects/pailpal/patterns/{key}", json=body).status_code == status


def test_the_built_in_catalogue_is_used_when_there_is_no_playbooks_file(empty):
    empty.post("/api/projects", json={"name": "Site", "kind": "site"})

    grid = empty.get("/api/patterns").json()

    assert len(grid["patterns"]) == 27
    assert grid["projects"][0]["cells"]["https"]["state"] == "unknown"
    assert grid["projects"][0]["cells"]["readme_quality"]["state"] == "na"


# ---- inbox ----

def test_inbox_lists_new_items_with_their_detail_and_counts(client):
    discover(client, "host", "newsite.example.com", detail={"visitors_7d": 12})
    discover(client, "repo", "example-user/toy", "toy", {"description": "A toy", "url": "https://github.com/example-user/toy"})

    inbox = client.get("/api/inbox").json()
    repos = client.get("/api/inbox?kind=repo").json()["items"]
    everything = client.get("/api/inbox?state=all").json()["items"]

    assert [(i["kind"], i["key"], i["state"]) for i in inbox["items"]] == [
        ("host", "newsite.example.com", "new"), ("repo", "example-user/toy", "new")]
    assert inbox["items"][0]["detail"] == {"visitors_7d": 12} and inbox["items"][0]["project"] is None
    assert inbox["counts"] == {"new": 2, "assigned": 0, "ignored": 1}
    assert [i["key"] for i in repos] == ["example-user/toy"]
    assert len(everything) == 3
    assert client.get("/api/inbox?state=lost").status_code == 422


def test_assigning_a_host_adds_it_to_the_project(client):
    item = discover(client, "host", "play.minigame.example.com")

    response = client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"})
    body = response.json()

    assert response.status_code == 200
    assert body["item"]["state"] == "assigned" and body["item"]["project"] == "minigame"
    assert body["project"]["hosts"] == ["minigame.example.com", "play.minigame.example.com"]
    assert client.get("/api/inbox").json()["items"] == []


def test_assigning_a_repo_sets_the_projects_repo(client):
    item = discover(client, "repo", "example-user/minigame", "minigame")

    body = client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"}).json()

    assert body["project"]["repo"] == "example-user/minigame"


@pytest.mark.parametrize("kind, key, detail, expected", [
    ("local_repo", "/Users/owner/dev/minigame", {"remote": "git@github.com:example-user/minigame.git"},
     {"local_path": "/Users/owner/dev/minigame", "repo": "example-user/minigame"}),
    ("loom_app", "minigame", {"public_url": "https://minigame.labs.example", "hosts": ["minigame.labs.example"]},
     {"url": "https://minigame.labs.example", "hosting": "self-hosted",
      "hosts": ["minigame.example.com", "minigame.labs.example"]}),
    ("hlsite", "https://labs.example/play/minigame/", {"title": "Mini Game"},
     {"url": "https://labs.example/play/minigame/", "hosts": ["minigame.example.com"]}),   # a page, not a host
    ("hlsite", "https://mini.labs.example", {}, {"hosts": ["minigame.example.com", "mini.labs.example"]}),
    ("railway", "minigame-prod", {"services": ["web"]}, {"hosting": "railway"}),
])
def test_assigning_other_kinds_fills_what_the_project_lacks(client, kind, key, detail, expected):
    item = discover(client, kind, key, detail=detail)

    project = client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"}).json()["project"]

    for field, value in expected.items():
        assert project[field] == value


def test_creating_a_project_from_a_host(client):
    item = discover(client, "host", "brandnew.example.com")

    response = client.post(f"/api/inbox/{item}/assign", json={"create": {"name": "Brand New", "kind": "site"}})
    body = response.json()

    assert response.status_code == 200
    assert body["project"]["slug"] == "brand-new" and body["project"]["url"] == "https://brandnew.example.com"
    assert body["project"]["hosts"] == ["brandnew.example.com"]
    assert body["item"]["project"] == "brand-new" and body["item"]["state"] == "assigned"
    assert client.get("/api/projects/brand-new").status_code == 200


def test_creating_a_project_from_a_repo_needs_nothing_typed(client):
    item = discover(client, "repo", "example-user/toy-box", "toy-box",
                    {"description": "A box of toys", "url": "https://github.com/example-user/toy-box", "homepage": ""})

    project = client.post(f"/api/inbox/{item}/assign", json={"create": {}}).json()["project"]

    assert {k: project[k] for k in ("slug", "name", "kind", "repo", "hosting", "tagline", "url")} == {
        "slug": "toy-box", "name": "toy-box", "kind": "oss", "repo": "example-user/toy-box", "hosting": "github",
        "tagline": "A box of toys", "url": "https://github.com/example-user/toy-box"}


@pytest.mark.parametrize("body, status, phrase", [
    ({}, 422, 'give either "project"'),
    ({"project": "minigame", "create": {"name": "X"}}, 422, 'give either "project"'),
    ({"project": "nope"}, 404, "no project"),
    ({"create": {"name": "X", "kind": "spaceship"}}, 422, "create: kind"),
    ({"create": {"name": "PailPal", "slug": "pailpal"}}, 409, "already exists"),
])
def test_assign_rejects_bad_input_and_leaves_the_item_new(client, body, status, phrase):
    item = discover(client, "host", "x.example.com")

    response = client.post(f"/api/inbox/{item}/assign", json=body)

    assert response.status_code == status
    assert phrase in response.json()["detail"]
    assert client.get("/api/inbox").json()["counts"]["new"] == 1


def test_a_host_that_another_project_has_cannot_be_assigned(client):
    item = discover(client, "host", "pailpal.example")

    response = client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"})

    assert response.status_code == 409
    assert sql(client, "SELECT state FROM discovered WHERE id = ?", (item,))[0]["state"] == "new"


def test_ignore_and_missing_items(client):
    item = discover(client, "host", "plexish.example.com")

    ignored = client.post(f"/api/inbox/{item}/ignore")
    again = discover(client, "host", "plexish.example.com")        # the collector sees it again tomorrow

    assert ignored.json()["item"]["state"] == "ignored"
    assert again == item and client.get("/api/inbox").json()["items"] == []
    assert client.post("/api/inbox/9999/ignore").status_code == 404
    assert client.post("/api/inbox/9999/assign", json={"project": "minigame"}).status_code == 404
