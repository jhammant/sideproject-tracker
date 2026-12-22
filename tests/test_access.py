"""Exercise both tracker credentials at the HTTP boundary, including every operator control."""
import base64
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.logic import agent as agent_logic, notify
from app.logic.util import shift
from app.main import create_app
from test_api_support import make_app, sql
from test_api_review_fixes import discovered
from test_api_spend import AD, KEY, approved_item, spending_allowed
from test_api_radar import started_test
import test_api_radar as demand
import test_api_radar_briefs as radar

OWNER = {"Authorization": "Bearer example-operator"}
GAFFER = {"Authorization": "Bearer example-worker"}


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "example-operator")
    monkeypatch.setattr(config, "AGENT_TOKEN", "example-worker")
    monkeypatch.setattr(config, "OWNER_KEY", KEY)
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765", headers=OWNER) as client:
        yield client


@pytest.mark.parametrize("host, required", [
    ("0.0.0.0", False), ("192.0.2.1", False), ("::", False), ("tracker.example", False),
    (None, False), ("127.0.0.1", True),
])
def test_unsafe_start_refuses_before_creating_the_database(tmp_path, monkeypatch, host, required):
    monkeypatch.setattr(config, "REQUIRE_TOKEN", required)
    path = tmp_path / "tracker.db"
    with pytest.raises(RuntimeError, match="SP_ACCESS_TOKEN"), TestClient(create_app(bind_host=host, db_path=path)):
        pytest.fail("unsafe app started")
    assert not path.exists()


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.8", "localhost", "::1"])
def test_tokenless_loopback_can_serve(tmp_path, host):
    with TestClient(create_app(bind_host=host, db_path=tmp_path / "tracker.db", collect=False),
                    base_url="http://127.0.0.1:8765") as client:
        assert client.get("/health").status_code == 200


def test_tokenless_server_refuses_a_rebound_host(tmp_path):
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/projects", headers={"Host": "rebound.example:8765",
                                                       "Sec-Fetch-Site": "same-origin"})

    assert response.status_code == 403
    assert "host" in response.json()["detail"]


@pytest.mark.parametrize("owner", ["", "same"])
def test_agent_cannot_share_or_replace_the_operator_token(tmp_path, monkeypatch, owner):
    monkeypatch.setattr(config, "ACCESS_TOKEN", owner)
    monkeypatch.setattr(config, "AGENT_TOKEN", "same")
    with pytest.raises(RuntimeError, match="distinct"), TestClient(make_app(tmp_path)):
        pytest.fail("ambiguous credentials accepted")


def test_real_uvicorn_uses_its_resolved_bind_option(tmp_path):
    env = {**os.environ, "SP_NO_DOTENV": "1", "SP_ACCESS_TOKEN": "", "SP_AGENT_TOKEN": "",
           "UVICORN_HOST": "0.0.0.0", "SP_DB": str(tmp_path / "tracker.db")}
    run = subprocess.run([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "0"],
                         env=env, capture_output=True, text=True, timeout=10)
    assert run.returncode != 0 and "Set SP_ACCESS_TOKEN" in run.stderr
    assert not (tmp_path / "tracker.db").exists()


@pytest.mark.parametrize("path", ["/", "/favicon.svg", "/health", "/api/openapi.json", "/api/projects"])
def test_all_surfaces_require_credentials(tracker, path):
    assert tracker.get(path, headers={"Authorization": ""}).status_code == 401
    assert tracker.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    basic_worker = base64.b64encode(b"user:example-worker").decode()
    assert tracker.get(path, headers={"Authorization": f"Basic {basic_worker}"}).status_code == 401


def operator_change(client, method, path, body=None):
    """Same resource and payload, including the approval key. Only the credential changes."""
    fake_browser = {**GAFFER, "Sec-Fetch-Site": "same-origin", "X-Owner-Key": KEY}
    refused = client.request(method, path, json=body, headers=fake_browser)
    assert refused.status_code == 403, (method, path, refused.text)
    response = client.request(method, path, json=body, headers={**OWNER, "X-Owner-Key": KEY})
    assert response.is_success, (method, path, response.text)
    return response.json()


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/agent/unpriced-engines", {"enabled": True}),
    ("POST", "/api/agent/budget", {"weekly_usd": 10, "per_run_usd": 1}),
    ("POST", "/api/agent/state", {"paused": True}),
    ("POST", "/api/agent/state", {"paused": False}),
    ("POST", "/api/agent/scope", {"focus": "earning"}),
    ("POST", "/api/revenue/target", {"monthly_gbp": 123}),
    ("PATCH", "/api/projects/pailpal/owner", {"stage": 4}),
    ("PATCH", "/api/projects/pailpal/owner", {"owner_enabled": True, "level": 2}),
    ("PATCH", "/api/projects/pailpal/owner", {"charter_md": "Proposed charter"}),
    ("PATCH", "/api/projects/pailpal", {"agent_mode": "auto"}),
    ("PATCH", "/api/projects/pailpal", {"revenue_model": "ads"}),
    ("PATCH", "/api/projects/pailpal", {"status": "live"}),
    ("PATCH", "/api/projects/pailpal", {"launched_on": "2026-01-01"}),
    ("DELETE", "/api/projects/pailpal", None),
    ("PUT", "/api/spend/settings", {"portfolio_max_drawdown_gbp": 10, "portfolio_monthly_cap_gbp": 20}),
    ("PUT", "/api/projects/pailpal/spend/envelope", {"launch_budget_gbp": 10, "max_drawdown_gbp": 10}),
    ("PUT", "/api/spend/limits", {"site_budget_max_gbp": 10, "site_budgets_total_max_gbp": 20,
                                 "trial_max_gbp": 1, "expires_on": shift(db.today(), 30)}),
    ("DELETE", "/api/spend/limits", None),
    ("POST", "/api/collect/stage", None),
])
def test_only_operator_can_change_authority(tracker, method, path, body):
    operator_change(tracker, method, path, body)


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_decisions_and_audit_identify_the_acting_credential(tracker, decision):
    made = tracker.post("/api/actions", json={"title": "Review this draft", "risk": "approval", "author": "owner"},
                        headers=GAFFER).json()
    path = f"/api/actions/{made['id']}/{decision}"

    operator_change(tracker, "POST", path)
    listed = tracker.get("/api/actions", headers=GAFFER).json()["actions"][0]
    log = sql(tracker, "SELECT actor, path FROM api_audit ORDER BY id")

    assert listed["actor"] == "gaffer" and listed["author"] == "agent"
    assert log == [{"actor": "gaffer", "path": "/api/actions"}, {"actor": "owner", "path": path}]
    made_by_owner = tracker.post("/api/actions", json={"title": "An operator action"}).json()
    assert (made_by_owner["actor"], made_by_owner["author"]) == ("owner", "owner")


def test_agent_can_read_log_propose_and_update_tasks(tracker):
    for path in ("/health", "/api/agent/brief", "/api/agent/budget", "/api/agent/owners", "/api/agent/rules"):
        assert tracker.get(path, headers=GAFFER).is_success

    def write(method, path, body):
        reply = tracker.request(method, path, json=body, headers=GAFFER)
        assert reply.is_success, reply.text
        return reply.json()

    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    run = write("POST", "/api/agent/runs", {"engine": "gaffer"})
    write("POST", "/api/agent/runner", {"model": "test engine"})
    write("POST", "/api/actions", {"run_id": run["id"], "title": "Checked the page", "status": "done"})
    task = write("POST", "/api/tasks", {"title": "Check again tomorrow", "owner": "owner"})
    assert write("PATCH", f"/api/tasks/{task['id']}", {"lane": "done"})["owner"] == "owner"
    trial = write("POST", "/api/projects/pailpal/spend", {**AD, "amount_gbp": 10})
    assert trial["item"]["author"] == "agent"
    assert write("PATCH", f"/api/agent/runs/{run['id']}", {"ok": True})["ok"]


def test_spend_item_controls_require_operator_and_approval_key_still_applies(tracker):
    spending_allowed(tracker)
    item = approved_item(tracker, 10)
    base = f"/api/spend/{item['id']}"

    asked = operator_change(tracker, "POST", base + "/live")
    path = f"/api/actions/{asked['action']['id']}/approve"
    assert tracker.post(path).status_code == 403
    operator_change(tracker, "POST", path)
    operator_change(tracker, "POST", base + "/pause")
    operator_change(tracker, "POST", base + "/resume")


def test_operator_controls_demand_handoff_test_thresholds_and_plan(tracker):
    radar.search_console(tracker)
    theme = radar.garden_theme(tracker)
    [site] = radar.put(tracker, radar.garden(theme)).json()["ids"]
    radar.write_brief(tracker, site, radar.modify_body(theme)).raise_for_status()
    operator_change(tracker, "POST", f"/api/demand/opportunities/{site}/hand")

    signal = radar.ask(tracker)
    [idea] = radar.put(tracker, radar.ev(signal)).json()["ids"]
    base = f"/api/demand/opportunities/{idea}"
    tracker.post(base + "/dismiss", json={"reason": "Review later"}).raise_for_status()
    operator_change(tracker, "POST", base + "/reopen")
    radar.write_brief(tracker, idea, radar.new_body(signal)).raise_for_status()
    test = operator_change(tracker, "POST", base + "/test", {})
    path = f"/api/demand/tests/{test['id']}"
    operator_change(tracker, "PATCH", path, {"days": 6, "bar_signup_pct": 5, "bar_preorders": 2, "price_gbp": 10})
    sql(tracker, "UPDATE demand_tests SET status = 'build' WHERE id = ?", (test["id"],))
    operator_change(tracker, "POST", path + "/plan")


def test_cloned_browser_author_cannot_override_project_rules(tracker):
    tracker.patch("/api/projects/pailpal", json={"agent_mode": "off"}).raise_for_status()
    response = tracker.post("/api/actions", headers=GAFFER,
                            json={"project": "pailpal", "author": "owner", "title": "Change page", "status": "done"})
    assert response.status_code == 403
    assert [] == sql(tracker, "SELECT id FROM actions WHERE title='Change page'")

def test_recorded_cost_cannot_be_lowered_by_the_runner(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    run = tracker.post("/api/agent/runs", headers=GAFFER, json={"engine": "test"}).json()
    path = f"/api/agent/runs/{run['id']}"
    tracker.patch(path, headers=GAFFER, json={"cost_usd": 4}).raise_for_status()
    tracker.patch(path, headers=GAFFER, json={"cost_usd": 5}).raise_for_status()
    assert tracker.patch(path, headers=GAFFER, json={"cost_usd": 2}).status_code == 403
    assert tracker.get("/api/agent/budget").json()["spent_week_usd"] == 5
    assert tracker.patch(path, json={"cost_usd": 2}).json()["cost_usd"] == 2


def test_agent_execution_of_owner_logged_work_obeys_current_project_mode(tracker):
    work = tracker.post("/api/actions", json={"project": "pailpal", "title": "Review this page"}).json()
    tracker.patch("/api/projects/pailpal", json={"agent_mode": "off"}).raise_for_status()
    path = f"/api/actions/{work['id']}"
    assert tracker.patch(path, headers=GAFFER, json={"status": "done"}).status_code == 403


@pytest.mark.parametrize("method,path,body", [
    ("PATCH", "/api/projects/pailpal", {"name": "Renamed by worker"}),
    ("POST", "/api/projects/pailpal/hosts", {"host": "worker.example"}),
    ("POST", "/api/projects/pailpal/metrics", {"metric": "subscribers", "value": 10}),
    ("PATCH", "/api/projects/pailpal/patterns/sitemap", {"manual_state": "yes"}),
])
def test_agent_cannot_write_an_off_project(tracker, method, path, body):
    tracker.patch("/api/projects/pailpal", json={"agent_mode": "off"}).raise_for_status()

    response = tracker.request(method, path, json=body, headers=GAFFER)

    assert response.status_code == 403, response.text


def test_agent_cannot_change_or_remove_hosts_on_an_off_project(tracker):
    host = sql(tracker, "SELECT id FROM project_hosts WHERE host = 'pailpal.example'")[0]
    tracker.patch("/api/projects/pailpal", json={"agent_mode": "off"}).raise_for_status()

    changed = tracker.patch(f"/api/hosts/{host['id']}", json={"probe": False}, headers=GAFFER)
    deleted = tracker.delete(f"/api/hosts/{host['id']}", headers=GAFFER)

    assert (changed.status_code, deleted.status_code) == (403, 403)
    assert sql(tracker, "SELECT probe FROM project_hosts WHERE id = ?", (host["id"],)) == [{"probe": 1}]


PLANNING_BODIES = {
    "goals": {"title": "Worker goal", "metric": "subscribers", "target": 20},
    "tasks": {"title": "Worker task"},
    "notes": {"title": "Worker note"},
    "experiments": {"title": "Worker experiment"},
    "costs": {"item": "Worker cost", "amount_gbp": 5, "period": "month"},
}


@pytest.mark.parametrize("resource", list(PLANNING_BODIES))
def test_agent_planning_writes_obey_project_mode(tracker, resource):
    body = {"project": "pailpal", **PLANNING_BODIES[resource]}
    made = tracker.post(f"/api/{resource}", json=body).json()
    tracker.patch("/api/projects/pailpal", json={"agent_mode": "off"}).raise_for_status()

    created = tracker.post(f"/api/{resource}", json=body, headers=GAFFER)
    changed = tracker.patch(f"/api/{resource}/{made['id']}", json={"project": "pailpal"}, headers=GAFFER)
    deleted = tracker.delete(f"/api/{resource}/{made['id']}", headers=GAFFER)

    assert (created.status_code, changed.status_code, deleted.status_code) == (403, 403, 403)
    assert len(tracker.get(f"/api/{resource}?project=pailpal").json()["items"]) >= 1


@pytest.mark.parametrize("resource", list(PLANNING_BODIES))
def test_only_operator_can_delete_planning_rows(tracker, resource):
    made = tracker.post(f"/api/{resource}", json={"project": "pailpal", **PLANNING_BODIES[resource]}).json()

    denied = tracker.delete(f"/api/{resource}/{made['id']}", headers=GAFFER)
    allowed = tracker.delete(f"/api/{resource}/{made['id']}")

    assert denied.status_code == 403 and allowed.status_code == 200


def test_agent_project_writes_obey_earning_scope(tracker):
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()

    renamed = tracker.patch("/api/projects/minigame", json={"name": "Out of scope"}, headers=GAFFER)
    tasked = tracker.post("/api/tasks", json={"project": "minigame", "title": "Out of scope"}, headers=GAFFER)

    assert (renamed.status_code, tasked.status_code) == (403, 403)
    assert tracker.get("/api/projects/minigame").json()["project"]["name"] == "Mini Game"


@pytest.mark.parametrize("path,body", [
    ("/api/chat", {"message": "Spend the provider budget"}),
    ("/api/demand/refresh", None),
    ("/api/collect/demand", None),
])
def test_paid_model_entry_points_require_the_operator(tracker, path, body):
    response = tracker.post(path, json=body, headers=GAFFER)

    assert response.status_code == 403
    assert "operator credential" in response.json()["detail"]


@pytest.mark.parametrize("host", ["web:8080", "sideprojects:8080"])
def test_internal_worker_hosts_require_authentication(tracker, host):
    headers = {"Host": host}

    health = tracker.get("/health", headers={**headers, **GAFFER})
    state = tracker.get("/api/agent/state", headers={**headers, **GAFFER})
    anonymous = tracker.get("/health", headers={**headers, "Authorization": ""})

    assert (health.status_code, state.status_code, anonymous.status_code) == (200, 200, 401)


def test_internal_addresses_are_exact_and_never_enable_tokenless_access(tracker, monkeypatch):
    monkeypatch.setattr(config, "INTERNAL_HOSTS", ("custom:8080",))

    def health(host):
        return tracker.get("/health", headers={"Host": host, **GAFFER}).status_code

    results = [health(host) for host in ("custom:8080", "custom:8081", "web:8080", "custom.example:8080")]
    monkeypatch.setattr(config, "ACCESS_TOKEN", "")
    tokenless = health("custom:8080")

    assert results == [200, 403, 403, 403]
    assert tokenless == 403


def protect(tracker, mode="off"):
    tracker.patch("/api/projects/pailpal", json={"agent_mode": mode}).raise_for_status()


@pytest.mark.parametrize("kind,key", [("host", "moved.example"), ("repo", "example-user/pailpal"),
                                      ("local_repo", "~/dev/pailpal")])
def test_inbox_checks_the_source_before_moving_or_ignoring_an_asset(tracker, kind, key):
    item_id = discovered(tracker, kind, key)
    path = f"/api/inbox/{item_id}"
    tracker.post(path + "/assign", json={"project": "pailpal"}).raise_for_status()
    sql(tracker, "INSERT INTO project_metrics(project_id, metric, day, value, source) "
                 "SELECT id,'stars',?,42,'github' FROM projects WHERE slug='pailpal'", (db.today(),))
    protect(tracker)

    moved = tracker.post(path + "/assign", headers=GAFFER, json={"project": "minigame"})
    created = tracker.post(path + "/assign", headers=GAFFER, json={"create": {"name": "New home"}})
    ignored = tracker.post(path + "/ignore", headers=GAFFER)

    assert (moved.status_code, created.status_code, ignored.status_code) == (403, 403, 403)
    assert sql(tracker, "SELECT slug FROM projects WHERE slug='new-home'") == []
    assert sql(tracker, "SELECT value FROM project_metrics WHERE metric='stars'") == [{"value": 42}]
    assert sql(tracker, "SELECT p.slug FROM discovered d JOIN projects p ON d.project_id=p.id WHERE d.id=?",
               (item_id,)) == [{"slug": "pailpal"}]


def test_propose_mode_accepts_proposals_but_no_direct_edits(tracker):
    protect(tracker, "propose")

    direct = tracker.patch("/api/projects/pailpal", headers=GAFFER, json={"name": "Changed"})
    proposed = tracker.post("/api/actions", headers=GAFFER, json={"project": "pailpal", "title": "Rename it"})

    assert direct.status_code == 403
    assert proposed.status_code == 201 and proposed.json()["risk"] == "approval"
    assert tracker.get("/api/projects/pailpal").json()["project"]["name"] == "PailPal"


@pytest.mark.parametrize("destination", [None, "minigame"])
def test_revenue_mapping_protects_the_previous_project(tracker, destination):
    path = "/api/sources/revenue-map"
    tracker.post(path, json={"label": "shop", "project": "pailpal"}).raise_for_status()
    protect(tracker)

    response = tracker.post(path, headers=GAFFER, json={"label": "shop", "project": destination})

    assert response.status_code == 403
    assert tracker.get("/api/sources").json()["revenue"]["map"] == {"shop": "pailpal"}


def test_session_logging_cannot_create_learning_tasks_or_replace_protected_live_sessions(tracker):
    task = tracker.get("/api/tasks?project=pailpal").json()["items"][0]
    ref = {"kind": "task", "ref": task["id"]}
    tracker.put("/api/sessions/live", json={"sessions": [ref]}).raise_for_status()
    protect(tracker)

    ended = tracker.post("/api/sessions", headers=GAFFER, json={**ref, "event": "ended", "needed": "agent",
                                                              "outcome": "partial", "fix": "Extra work"})
    cleared = tracker.put("/api/sessions/live", headers=GAFFER, json={"sessions": []})
    replaced = tracker.put("/api/sessions/live", headers=GAFFER, json={"sessions": [{**ref, "status": "idle"}]})

    assert (ended.status_code, cleared.status_code, replaced.status_code) == (403, 200, 403)
    assert not sql(tracker, "SELECT id FROM tasks WHERE title LIKE '%Extra work%'")
    assert not sql(tracker, "SELECT id FROM sessions")
    assert sql(tracker, "SELECT ref FROM live_sessions") == [{"ref": task["id"]}]


@pytest.mark.parametrize("expired", [False, True])
def test_worker_replaces_only_writable_sessions_even_after_expiry(tracker, expired):
    old = tracker.get("/api/tasks?project=pailpal").json()["items"][0]["id"]
    active = tracker.post("/api/tasks", json={"project": "minigame", "title": "Active"}).json()["id"]
    path = "/api/sessions/live"
    before = {"kind": "task", "ref": old, "status": "idle"}
    after = {"kind": "task", "ref": active}
    tracker.put(path, headers=GAFFER, json={"sessions": [before]}).raise_for_status()
    protect(tracker)
    if expired:
        sql(tracker, "UPDATE live_sessions SET seen_at='2020-01-01T00:00:00Z'")
    original = sql(tracker, "SELECT * FROM live_sessions")

    added = tracker.put(path, headers=GAFFER, json={"sessions": [after]})
    mixed = tracker.put(path, headers=GAFFER, json={"sessions": [after, {**before, "status": "working"}]})
    cleared = tracker.put(path, headers=GAFFER, json={"sessions": []})

    assert added.status_code == mixed.status_code == cleared.status_code == 200
    assert {s["ref"] for s in added.json()["live"]} == ({active} if expired else {active, old})
    assert mixed.json()["dropped"] == [{"kind": "task", "ref": old}]
    assert sql(tracker, "SELECT * FROM live_sessions") == original


@pytest.mark.parametrize("expired", [True, False])
def test_a_transferred_task_can_replace_its_protected_session_only_after_expiry(tracker, expired):
    task = tracker.get("/api/tasks?project=pailpal").json()["items"][0]["id"]
    path = "/api/sessions/live"
    body = {"sessions": [{"kind": "task", "ref": task}]}
    tracker.put(path, headers=GAFFER, json=body).raise_for_status()
    protect(tracker)
    if expired:
        sql(tracker, "UPDATE live_sessions SET seen_at='2020-01-01T00:00:00Z'")
    tracker.patch(f"/api/tasks/{task}", json={"project": "minigame"}).raise_for_status()

    response = tracker.put(path, headers=GAFFER, json=body)

    assert response.status_code == (200 if expired else 403)
    [live] = tracker.get(path).json()["live"]
    assert live["project"] == ("minigame" if expired else "pailpal")


def test_reporting_only_protected_sessions_clears_omitted_writable_sessions(tracker):
    path = "/api/sessions/live"
    old = tracker.get("/api/tasks?project=pailpal").json()["items"][0]["id"]
    active = tracker.post("/api/tasks", json={"project": "minigame", "title": "Active"}).json()["id"]
    before = {"kind": "task", "ref": old}
    tracker.put(path, headers=GAFFER, json={"sessions": [before, {"kind": "task", "ref": active}]}).raise_for_status()
    protect(tracker)
    original = sql(tracker, "SELECT * FROM live_sessions WHERE ref=?", (old,))

    response = tracker.put(path, headers=GAFFER, json={"sessions": [{**before, "status": "working"}]})

    assert response.status_code == 200 and response.json()["dropped"] == [before]
    assert sql(tracker, "SELECT * FROM live_sessions") == original


@pytest.mark.parametrize("mode", ["off", "propose"])
def test_mac_ingest_skips_protected_matches_without_losing_other_updates(tracker, mode):
    protect(tracker, mode)
    tracker.patch("/api/projects/minigame", json={"local_path": "~/dev/minigame"}).raise_for_status()
    payload = {"repos": [{"path": "/extra-repo"}, {"path": "~/dev/pailpal", "commits_7d": 44},
                         {"path": "~/dev/minigame", "commits_7d": 4}],
               "domains": [{"domain": "pailpal.example", "renew_gbp": 940}],
               "hlsites": [{"url": "https://pailpal.example/"}], "railway": [{"project": "pailpal"}]}

    response = tracker.post("/api/ingest/mac", headers=GAFFER, json=payload)

    assert response.status_code == 200
    assert response.json()["repos"] == {"matched": 1, "discovered": 1}
    assert {s["kind"] for s in response.json()["skipped"]} == {"local_repo", "domain", "hlsite", "railway"}
    assert sql(tracker, "SELECT key FROM discovered WHERE state='new'") == [{"key": "/extra-repo"}]
    assert sql(tracker, "SELECT p.slug, m.value FROM projects p JOIN project_metrics m ON m.project_id=p.id "
                        "WHERE metric='commits'") == [{"slug": "minigame", "value": 4}]
    assert sql(tracker, "SELECT amount_gbp FROM costs") == [{"amount_gbp": 12}]


def test_mac_ingest_counts_a_shared_checkout_once_when_one_project_is_protected(tracker):
    tracker.patch("/api/projects/minigame", json={"local_path": "~/dev/pailpal"}).raise_for_status()
    protect(tracker)

    response = tracker.post("/api/ingest/mac", headers=GAFFER, json={"repos": [{"path": "~/dev/pailpal"}]})

    assert response.json()["repos"] == {"matched": 1, "discovered": 0}
    assert [m["project"] for m in response.json()["matched"]] == ["minigame"]
    assert len(response.json()["skipped"]) == 1


def test_mac_sync_client_finishes_with_an_out_of_scope_checkout(tracker, monkeypatch, tmp_path):
    from sync import mac_sync

    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    tracker.patch("/api/projects/minigame", json={"local_path": "~/dev/minigame"}).raise_for_status()
    repos = [{"path": f"~/dev/{slug}", "commits_7d": 6} for slug in ("minigame", "pailpal")]
    monkeypatch.setattr(mac_sync, "tracked", lambda *args: [])
    monkeypatch.setattr(mac_sync, "gather_repos", lambda *args: (repos, {}))
    monkeypatch.setattr(mac_sync, "gather_hlsites", lambda *args: ([], 0))
    monkeypatch.setattr(mac_sync, "gather_railway", lambda *args: [])
    monkeypatch.setattr(mac_sync, "gather_domains", lambda: [])

    def post(url, payload):
        response = tracker.post(url, headers=GAFFER, json=payload)
        return response.status_code, response.text

    monkeypatch.setattr(mac_sync, "post", post)
    status = mac_sync.main(["--root", str(tmp_path), "--url", str(tracker.base_url)])

    assert status == 0
    assert sql(tracker, "SELECT p.slug FROM project_metrics m JOIN projects p ON p.id=m.project_id "
                        "WHERE m.metric='commits'") == [{"slug": "pailpal"}]


def test_spend_actual_and_trial_changes_check_the_item_project(tracker):
    spending_allowed(tracker)
    item = approved_item(tracker, 20)
    path = f"/api/spend/{item['id']}"
    before = sql(tracker, "SELECT actual_gbp, state FROM spend_items")
    protect(tracker)

    actual = tracker.post(path + "/actual", headers=GAFFER, json={"actual_gbp": 30, "evidence": "statement"})
    logged = tracker.post(path + "/log", headers=GAFFER, json={"kind": "reading", "visits": 2})
    stopped = tracker.post(path + "/stop", headers=GAFFER)
    reviewed = tracker.post(path + "/review", headers=GAFFER, json={
        "visits": 2, "verdict": "loss", "learnings": "No sales", "recommendation": "stop"})

    assert all(r.status_code == 403 for r in (actual, logged, stopped, reviewed))
    assert sql(tracker, "SELECT actual_gbp, state FROM spend_items") == before


@pytest.mark.parametrize("mode", ["off", "propose", "outside_scope", "auto"])
def test_monthly_forecasts_only_pay_for_writable_projects(tracker, mode, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(config.ROOT / "agent" / "tests"))
    from test_panel import FakeAsker, PanelChain, panel, run

    def call(method, path, body=None):
        response = tracker.request(method, path, headers=GAFFER, json=body)
        return response.status_code, response.json()

    monkeypatch.setattr(run, "call", call)
    monkeypatch.setattr(run, "STATE", tmp_path)
    monkeypatch.setattr(panel, "SITES", "")
    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    owner = tracker.patch("/api/projects/pailpal/owner", json={"owner_enabled": True}).json()
    tracker.post(f"/api/actions/{owner['owner_enabled_request']['id']}/approve",
                 headers={"X-Owner-Key": KEY}).raise_for_status()
    if mode == "outside_scope":
        tracker.patch("/api/projects/pailpal", json={"revenue_model": "none"}).raise_for_status()
        tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    else:
        tracker.patch("/api/projects/pailpal", json={"agent_mode": mode}).raise_for_status()
    asker = FakeAsker(costs={"claude": 0.05})
    chain = PanelChain({"claude": ("ready", "")})

    for day in (1, 2, 3):
        run_id = call("POST", "/api/agent/runs", {})[1]["id"]
        panel.monthly(datetime(2026, 12, day, tzinfo=timezone.utc), run.Ledger(tmp_path / "schedule.json"),
                      run_id, chain=chain, asker=asker)

    panels = tracker.get("/api/panels").json()["panels"]
    spent = tracker.get("/api/agent/budget").json()["spent_week_usd"]
    assert (len(asker.calls), len(panels), spent) == ((3, 1, 0.15) if mode == "auto" else (0, 0, 0))


def test_panel_subject_and_explicit_project_cannot_bypass_protection(tracker):
    panel = {"subject": "decision:pailpal",
             "views": [{"engine": "test", "lines": {"views": {"low": 1, "expected": 2, "high": 3}}}]}
    saved = tracker.post("/api/panels", json=panel).json()
    protect(tracker)

    implicit = tracker.post("/api/panels", headers=GAFFER, json=panel)
    override = tracker.post("/api/panels", headers=GAFFER, json={**panel, "project": "minigame"})
    score = tracker.post(f"/api/panels/{saved['id']}/score", headers=GAFFER, json={"actuals": {"views": 2}})

    attached = tracker.post("/api/projects/minigame/spend", headers=GAFFER,
                            json={**AD, "amount_gbp": 10, "panel_id": saved["id"]})

    assert all(r.status_code == 403 for r in (implicit, override, score, attached))
    assert sql(tracker, "SELECT item_id FROM panels") == [{"item_id": None}]
    assert not sql(tracker, "SELECT id FROM spend_items")


def test_demand_test_cannot_attach_a_host_or_file_a_review_on_an_off_project(tracker):
    trial = radar.passed_test(tracker)
    slug = sql(tracker, "SELECT p.slug FROM projects p JOIN demand_tests d ON p.id=d.project_id WHERE d.id=?",
               (trial["id"],))[0]["slug"]
    tracker.patch(f"/api/projects/{slug}", json={"agent_mode": "off"}).raise_for_status()
    path = f"/api/demand/tests/{trial['id']}"

    changed = tracker.patch(path, headers=GAFFER, json={"page_url": "https://trial.example/"})
    reviewed = tracker.post(path + "/review", headers=GAFFER, json={"verdict": "kill", "why": "no visits"})

    assert (changed.status_code, reviewed.status_code) == (403, 403)
    assert not sql(tracker, "SELECT id FROM project_hosts WHERE host='trial.example'")


def validation_page(tracker):
    [idea] = demand.put(tracker, demand.garden()).json()["ids"]
    trial = tracker.post(f"/api/demand/opportunities/{idea}/test", json={}).json()
    return trial, f"/api/demand/tests/{trial['id']}", {"page_url": "https://garden.example.com/", "started_on": db.today()}


def test_worker_can_propose_a_validation_page_but_only_the_operator_can_start_it(tracker):
    trial, path, page = validation_page(tracker)
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()

    proposed = tracker.patch(path, headers=GAFFER, json=page)
    retry = tracker.patch(path, headers=GAFFER, json=page)
    different = tracker.patch(path, headers=GAFFER, json={**page, "started_on": shift(db.today(), 1)})
    pending = tracker.get(path).json()
    [action] = tracker.get("/api/actions?status=proposed").json()["actions"]
    decision = f"/api/actions/{action['id']}"
    edited = tracker.patch(decision, json={"detail": "Something else"})
    assert not sql(tracker, "SELECT id FROM project_hosts WHERE host='garden.example.com'")
    approved = operator_change(tracker, "POST", decision + "/approve")
    live = tracker.get(path).json()

    assert proposed.status_code == retry.status_code == 202
    assert proposed.json() == retry.json() == {"action_id": action["id"]}
    assert different.status_code == edited.status_code == 409
    assert (action["kind"], action["risk"], action["actor"]) == ("demand_start", "approval", "gaffer")
    assert page["page_url"] in action["detail"] and page["started_on"] in action["title"]
    assert (pending["status"], pending["page_url"], pending["started_on"]) == ("building", "", None)
    assert approved["status"] == "done" and approved["approver"] == "owner"
    assert (live["status"], live["page_url"], live["ends_on"]) == ("running", page["page_url"], shift(db.today(), 7))
    project = tracker.get(f"/api/projects/{trial['project']['slug']}").json()
    assert project["project"]["agent_mode"] == "propose"
    assert [h["host"] for h in project["hosts"]] == ["garden.example.com"]


def test_start_proposals_cannot_bypass_validation_or_request_other_changes(tracker):
    _, path, page = validation_page(tracker)
    invalid = [({"hypothesis": "Changed"}, 403), ({"days": 3}, 403), ({"started_on": shift(db.today(), -1)}, 422),
               ({"page_url": "https://pailpal.example/"}, 409), ({"page_url": "http://localhost/"}, 422),
               ({"page_url": "https://garden.example.com/\nDifferent page"}, 422)]

    replies = [tracker.patch(path, headers=GAFFER, json={**page, **change}) for change, _ in invalid]

    assert [r.status_code for r in replies] == [code for _, code in invalid]
    assert not sql(tracker, "SELECT id FROM actions WHERE kind='demand_start'")


@pytest.mark.parametrize("change, expected", [("off", 403), ("terms", 409), ("taken", 409), ("late", 422), ("reject", 200)])
def test_start_decision_checks_the_current_project_and_host(tracker, change, expected, monkeypatch):
    trial, path, page = validation_page(tracker)
    action = tracker.patch(path, headers=GAFFER, json=page).json()["action_id"]
    if change == "off":
        tracker.patch(f"/api/projects/{trial['project']['slug']}", json={"agent_mode": "off"}).raise_for_status()
    elif change == "terms":
        tracker.patch(path, json={"days": 8}).raise_for_status()
    elif change == "taken":
        tracker.post("/api/projects", json={"name": "Taken", "hosts": ["garden.example.com"]}).raise_for_status()
    elif change == "late":
        monkeypatch.setattr(db, "today", lambda: shift(page["started_on"], 1))

    decision = "reject" if change == "reject" else "approve"
    reply = tracker.post(f"/api/actions/{action}/{decision}")

    assert reply.status_code == expected
    assert tracker.get(path).json()["status"] == "building"
    assert not tracker.get(f"/api/projects/{trial['project']['slug']}").json()["hosts"]


def test_review_proposal_is_immutable_and_rejection_leaves_the_test_running(tracker):
    opportunity, trial = started_test(tracker)
    path = f"/api/demand/tests/{trial['id']}"
    body = {"visits": 400, "signups": 1, "verdict": "kill", "why": "Too few joined", "author": "owner"}

    first = tracker.post(path + "/review", headers=GAFFER, json=body)
    again = tracker.post(path + "/review", headers=GAFFER, json=body)
    changed = tracker.post(path + "/review", headers=GAFFER, json={**body, "verdict": "extend"})
    action = f"/api/actions/{first.json()['action_id']}"
    edited = tracker.patch(action, headers=GAFFER, json={"detail": "Only extend it"})
    rejected = tracker.post(action + "/reject")

    assert first.status_code == again.status_code == 202 and first.json() == again.json()
    assert changed.status_code == edited.status_code == 409
    assert rejected.json()["status"] == "rejected"
    assert tracker.get(path).json()["reviews"] == []
    assert tracker.get(f"/api/demand/opportunities/{opportunity}").json()["state"] == "testing"
    assert not sql(tracker, "SELECT id FROM notes WHERE kind='review'")


@pytest.mark.parametrize("change, expected", [("off", 403), ("bar", 409)])
def test_review_approval_cannot_apply_a_stale_proposal(tracker, change, expected):
    _, trial = started_test(tracker)
    path = f"/api/demand/tests/{trial['id']}"
    body = {"visits": 400, "signups": 20, "verdict": "build", "why": "Passed the bar"}
    proposal = tracker.post(path + "/review", headers=GAFFER, json=body).json()
    if change == "off":
        tracker.patch(f"/api/projects/{trial['project']['slug']}", json={"agent_mode": "off"}).raise_for_status()
    else:
        tracker.patch(path, json={"bar_signup_pct": 6}).raise_for_status()

    decision = tracker.post(f"/api/actions/{proposal['action_id']}/approve")

    assert decision.status_code == expected
    assert tracker.get(path).json()["reviews"] == []


def test_review_approval_keeps_the_figures_the_operator_saw(tracker):
    _, trial = started_test(tracker)
    path = f"/api/demand/tests/{trial['id']}"
    tracker.patch(path, json={"price_gbp": 10}).raise_for_status()
    body = {"visits": 400, "signups": 20, "verdict": "build", "why": "Passed the bar"}
    proposed = tracker.post(path + "/review", headers=GAFFER, json=body).json()
    sql(tracker, "INSERT INTO funnel_events(host, day, event, count) VALUES ('garden.example.com', ?, 'paid', 3)",
        (trial["started_on"],))

    tracker.post(f"/api/actions/{proposed['action_id']}/approve").raise_for_status()
    reviewed = tracker.get(path).json()

    assert reviewed["measured"]["preorders"] == 3
    assert reviewed["review"]["preorders"] is None
    assert reviewed["review"]["author"] == "agent"


def test_demand_outcome_checks_the_handed_task_project(tracker):
    radar.search_console(tracker)
    theme = radar.garden_theme(tracker)
    [site] = radar.put(tracker, radar.garden(theme)).json()["ids"]
    radar.write_brief(tracker, site, radar.modify_body(theme)).raise_for_status()
    path = f"/api/demand/opportunities/{site}"
    tracker.post(path + "/hand").raise_for_status()
    protect(tracker)

    outcome = tracker.post(path + "/outcome", headers=GAFFER, json={"clicks_after": 5})

    assert outcome.status_code == 403
    assert not sql(tracker, "SELECT id FROM notes WHERE title LIKE 'Demand radar outcome%'")


def test_extreme_call_settlements_are_refused_and_leave_holds_in_place(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 10}).raise_for_status()
    calls = []
    for _ in range(2):
        run = tracker.post("/api/agent/runs", headers=GAFFER, json={"engine": "claude"}).json()
        reserved = tracker.post(f"/api/agent/runs/{run['id']}/calls", headers=GAFFER, json={
            "engine": "claude", "model": "sonnet", "purpose": "test", "estimate_usd": 1})
        calls.append(reserved.json()["id"])

    replies = [tracker.patch(f"/api/agent/calls/{n}", headers=GAFFER, json={"cost_usd": 1e308}) for n in calls]
    budget = tracker.get("/api/agent/budget").json()

    assert [r.status_code for r in replies] == [422, 422]
    assert budget == tracker.get("/api/agent/state").json()["budget"]
    assert (budget["held_usd"], budget["remaining_usd"]) == (2, 8)


def test_overflow_in_old_run_costs_blocks_new_spend_without_breaking_the_budget(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 10}).raise_for_status()
    for _ in range(2):
        sql(tracker, "INSERT INTO agent_runs(started_at, engine, cost_usd) VALUES(?, 'old', 1e308)", (db.now(),))

    budget = tracker.get("/api/agent/budget").json()
    start = tracker.post("/api/agent/runs", headers=GAFFER, json={"engine": "claude"})

    assert start.status_code == 409
    assert budget == tracker.get("/api/agent/state").json()["budget"]
    assert not budget["allowed"] and budget["remaining_usd"] == 0 and "overflow" in budget["why"]


@pytest.mark.parametrize("previous_week", [False, True])
def test_scorecard_handles_legacy_cost_overflow_within_and_across_weeks(tracker, previous_week):
    for day in (db.today(), shift(db.today(), -7) if previous_week else db.today()):
        sql(tracker, "INSERT INTO agent_runs(started_at, engine, cost_usd) VALUES(?, 'old', 1e308)", (day,))

    card = tracker.get("/api/scorecard").json()

    assert card["agent"]["cost_usd"] is None
    assert [w["agent_cost_usd"] for w in card["weeks"][:2]] == ([1e308, 1e308] if previous_week else [None, 0])
    assert card["agent"]["budget"] == tracker.get("/api/agent/state").json()["budget"]
    assert card["weeks"][0]["agent_runs"] == (1 if previous_week else 2)


def test_new_projects_must_be_in_scope_whether_created_directly_or_from_the_inbox(tracker):
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    item_id = discovered(tracker, "host", "new-site.example")
    project = {"name": "Outside scope", "revenue_model": "none"}

    direct = tracker.post("/api/projects", json=project, headers=GAFFER)
    assigned = tracker.post(f"/api/inbox/{item_id}/assign", json={"create": project}, headers=GAFFER)

    assert (direct.status_code, assigned.status_code) == (403, 403)
    assert not sql(tracker, "SELECT id FROM projects WHERE name='Outside scope'")
    assert not sql(tracker, "SELECT id FROM project_hosts WHERE host='new-site.example'")


# ---- a panel is paid for only when the tracker will keep it ----

@pytest.mark.parametrize("mode", ["off", "propose", "outside_scope", "auto"])
def test_a_panel_before_a_spend_proposal_is_only_paid_for_when_it_can_be_stored(tracker, mode, tmp_path, monkeypatch):
    # Arrange
    monkeypatch.syspath_prepend(str(config.ROOT / "agent" / "tests"))
    from test_panel import FakeAsker, PanelChain, panel, run

    def call(method, path, body=None):
        response = tracker.request(method, path, headers=GAFFER, json=body)
        return response.status_code, response.json()

    monkeypatch.setattr(run, "call", call)
    monkeypatch.setattr(run, "STATE", tmp_path)
    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    if mode == "outside_scope":
        tracker.patch("/api/projects/pailpal", json={"revenue_model": "none"}).raise_for_status()
        tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    else:
        protect(tracker, mode)
    run_id = call("POST", "/api/agent/runs", {})[1]["id"]
    asker = FakeAsker(costs={"claude": 0.05})

    # Act: the documented order, the panel first and then the proposal that rests on it
    result = panel.run_panel("decision:pailpal", "What would a £10 trial bring?", dict(panel.SPEND_LINES), {},
                             run_id=run_id, chain=PanelChain({"claude": ("ready", "")}), asker=asker)
    trial = tracker.post("/api/projects/pailpal/spend", headers=GAFFER,
                         json={**AD, "amount_gbp": 10, "panel_id": result.panel_id})

    # Assert
    spent = tracker.get("/api/agent/budget").json()["spent_week_usd"]
    if mode in ("auto", "propose"):
        assert result.stored and (len(asker.calls), spent) == (3, 0.15)
        assert trial.status_code == 201 and trial.json()["item"]["panel_id"] == result.panel_id
    else:
        assert (result.stored, result.exit_code, len(asker.calls), spent) == (False, 3, 0, 0)
        assert result.why_not_stored.startswith("no permission for decision:pailpal: ")


@pytest.mark.parametrize("subject, project, expected", [
    ("forecast:pailpal:2026-12", None, 403), ("demand:garden", "pailpal", 403),
    ("decision:pailpal", None, 201), ("decision:minigame", "pailpal", 201),
])
def test_the_eligibility_answer_and_storage_agree_in_propose_mode(tracker, subject, project, expected):
    protect(tracker, "propose")
    body = {"subject": subject, "project": project,
            "views": [{"engine": "test", "lines": {"views": {"low": 1, "expected": 2, "high": 3}}}]}

    asked = tracker.get("/api/panels/eligibility", headers=GAFFER,
                        params={k: body[k] for k in ("subject", "project") if body[k]}).json()
    stored = tracker.post("/api/panels", headers=GAFFER, json=body)

    assert stored.status_code == expected
    assert asked["allowed"] is (expected == 201) and bool(asked["why"]) is (expected == 403)


# ---- two decisions at once ----

def overlap(monkeypatch, check, first, second):
    """Run `first` until it has read the action (`check` is called), give `second` the chance to land, then let
    `first` go on. Returns both responses."""
    read, landed = threading.Event(), threading.Event()
    original = getattr(agent_logic, check)

    def paused(*args, **kwargs):
        if not read.is_set():
            read.set()
            landed.wait(0.5)                         # times out when `second` has to wait for `first`, as it should
        return original(*args, **kwargs)

    monkeypatch.setattr(agent_logic, check, paused)
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(first)
        assert read.wait(5)
        fast = pool.submit(second)
        fast.add_done_callback(lambda _: landed.set())
        return slow.result(20), fast.result(20)


def test_an_overlapping_approval_cannot_overturn_a_rejected_demand_review(tracker, monkeypatch):
    _, trial = started_test(tracker)
    path = f"/api/demand/tests/{trial['id']}"
    body = {"visits": 400, "signups": 1, "verdict": "kill", "why": "Too few joined"}
    action = f"/api/actions/{tracker.post(path + '/review', headers=GAFFER, json=body).json()['action_id']}"

    approved, rejected = overlap(monkeypatch, "check_decision", lambda: tracker.post(action + "/approve"),
                                 lambda: tracker.post(action + "/reject"))

    assert sorted((approved.status_code, rejected.status_code)) == [200, 409]
    assert tracker.get(path).json()["status"] == ("kill" if approved.is_success else "running")


def test_starting_an_approved_action_cannot_overturn_a_rejection(tracker, monkeypatch):
    made = tracker.post("/api/actions", headers=GAFFER, json={"title": "Post it", "project": "pailpal",
                                                              "kind": "launch", "risk": "approval"}).json()
    action = f"/api/actions/{made['id']}"
    tracker.post(action + "/approve").raise_for_status()

    started, rejected = overlap(
        monkeypatch, "check_change", lambda: tracker.patch(action, headers=GAFFER, json={"status": "running"}),
        lambda: tracker.post(action + "/reject"))

    assert sorted((started.status_code, rejected.status_code)) == [200, 409]


# ---- the owner hears about demand proposals ----

def test_each_new_demand_proposal_is_announced_once(tracker, monkeypatch):
    posts = []
    monkeypatch.setattr(notify, "post", posts.append)
    _, path, page = validation_page(tracker)

    for _ in range(2):
        tracker.patch(path, headers=GAFFER, json=page).raise_for_status()
    starts, posts[:] = list(posts), []
    sql(tracker, "UPDATE demand_tests SET status='running', page_url=?, started_on=?, ends_on=?",
        (page["page_url"], shift(db.today(), -7), db.today()))
    for _ in range(2):
        tracker.post(path + "/review", headers=GAFFER, json={
            "visits": 400, "signups": 1, "verdict": "kill", "why": "Too few joined"}).raise_for_status()

    assert len(starts) == len(posts) == 1
    assert "Start validation test" in starts[0] and "Record kill for validation test" in posts[0]


# ---- running an approved trial, and scope for scheduled owner runs ----

def panel_and_trial(tracker, amount=20, slug="pailpal"):
    """An approved trial (on PailPal) that rests on a panel asked before it: (the item's path, the panel's path)."""
    spending_allowed(tracker, slug=slug)
    panel = tracker.post("/api/panels", json={"subject": f"decision:{slug}", "views": [
        {"engine": "test", "lines": {"visits": {"low": 1, "expected": 2, "high": 3}}}]}).json()
    made = tracker.post(f"/api/projects/{slug}/spend", headers=GAFFER,
                        json={**AD, "amount_gbp": amount, "panel_id": panel["id"]}).json()
    tracker.post(f"/api/actions/{made['action']['id']}/approve", headers={"X-Owner-Key": KEY}).raise_for_status()
    return f"/api/spend/{made['item']['id']}", f"/api/panels/{panel['id']}"


def run_trial(tracker, item, panel):
    """Everything GROWTH.md has Gaffer do with an approved trial, in order: the status of each call."""
    calls = [(item + "/actual", {"actual_gbp": 10, "evidence": "Ads dashboard"}),
             (item + "/log", {"kind": "reading", "visits": 2}),
             (item + "/log", {"kind": "change", "change": "shift_budget", "split": {"A": 0.7, "B": 0.3}, "why": "A wins"}),
             (item + "/stop", {"note": "stop rule hit"}),
             (item + "/review", {"visits": 2, "verdict": "loss", "learnings": "No sales", "recommendation": "stop"}),
             (panel + "/score", {"actuals": {"visits": 2}})]
    return [tracker.post(path, headers=GAFFER, json=body).status_code for path, body in calls]


@pytest.mark.parametrize("mode, expected", [
    ("auto", [200, 201, 201, 200, 201, 200]), ("propose", [200, 201, 201, 200, 201, 200]),
    ("off", [403] * 6), ("outside_scope", [200, 201, 201, 200, 201, 200]),
])
def test_an_approved_trial_can_be_run_to_its_review_unless_the_project_is_off(tracker, mode, expected):
    item, panel = panel_and_trial(tracker)
    if mode == "outside_scope":
        tracker.patch("/api/projects/pailpal", json={"revenue_model": "none"}).raise_for_status()
        tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    else:
        protect(tracker, mode)

    statuses = run_trial(tracker, item, panel)

    assert statuses == expected
    if mode == "propose":                            # reviewed, so the site is free for the next trial
        following = tracker.post("/api/projects/pailpal/spend", headers=GAFFER, json={**AD, "amount_gbp": 10})
        assert following.status_code == 201, following.text


def test_gaffer_runs_the_approved_trial_of_a_demand_test_project(tracker):
    # Arrange: the project a demand test makes is in 'propose' mode, and has no revenue model yet
    trial, _, _ = validation_page(tracker)
    slug = trial["project"]["slug"]
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    spending_allowed(tracker, slug=slug)
    item = approved_item(tracker, 20, slug)

    # Act
    read = tracker.post(f"/api/spend/{item['id']}/log", headers=GAFFER, json={"kind": "reading", "visits": 2})
    stopped = tracker.post(f"/api/spend/{item['id']}/stop", headers=GAFFER, json={"note": "stop rule hit"})

    # Assert
    assert tracker.get(f"/api/projects/{slug}").json()["project"]["agent_mode"] == "propose"
    assert (read.status_code, stopped.status_code) == (201, 200)


def closing_test(tracker):
    """A demand test on its last day, its owner on, with only earning projects in scope: (the project's slug, close)."""
    _, trial = started_test(tracker)
    slug = trial["project"]["slug"]
    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    sql(tracker, "INSERT INTO owners(project_id, owner_enabled) SELECT id, 1 FROM projects WHERE slug = ?", (slug,))
    sql(tracker, "UPDATE projects SET status = 'building' WHERE slug = ?", (slug,))

    def close(verdict="kill"):
        tracker.post(f"/api/demand/tests/{trial['id']}/review", json={
            "visits": 400, "signups": 40 if verdict == "build" else 1, "verdict": verdict, "why": "Read on its last day",
        }).raise_for_status()
    return slug, close


def owner_due(tracker, slug):
    return {o["slug"]: o["due"] for o in tracker.get("/api/agent/owners").json()["owners"]}[slug]


@pytest.mark.parametrize("verdict", ["build", "kill"])
@pytest.mark.parametrize("stopped_by", [GAFFER, OWNER])
def test_a_live_trial_is_finished_after_its_demand_test_closes(tracker, verdict, stopped_by):
    # Arrange
    slug, close = closing_test(tracker)
    item, panel = panel_and_trial(tracker, slug=slug)
    live = tracker.post(item + "/live", json={}).json()["action"]["id"]
    tracker.post(f"/api/actions/{live}/approve", headers={"X-Owner-Key": KEY}).raise_for_status()

    # Act
    close(verdict)
    due = owner_due(tracker, slug)
    started = tracker.post("/api/agent/runs", headers=GAFFER, json={"project": slug})
    reserved = tracker.post(f"/api/agent/runs/{started.json().get('id')}/calls", headers=GAFFER, json={
        "engine": "claude", "model": "opus", "purpose": "owner run", "estimate_usd": 0.05})
    sent = [tracker.post(item + path, headers=who, json=body).status_code for path, who, body in (
        ("/actual", GAFFER, {"actual_gbp": 10, "evidence": "Ads dashboard"}),
        ("/log", GAFFER, {"kind": "reading", "visits": 2}),
        ("/stop", stopped_by, {"note": "stop rule hit"}),
        ("/review", GAFFER, {"visits": 2, "verdict": "loss", "learnings": "No sales", "recommendation": "stop"}))]
    scored = tracker.post(panel + "/score", headers=GAFFER, json={"actuals": {"visits": 2}})

    # Assert: finished, and then the project is out of scope again
    assert due is True and (started.status_code, reserved.status_code) == (201, 201)
    assert sent == [200, 201, 200, 201] and scored.status_code == 200
    after = tracker.post(f"/api/projects/{slug}/spend", headers=GAFFER, json={**AD, "amount_gbp": 10})
    assert after.status_code == 403 and "outside the agent's scope" in after.json()["detail"]
    assert owner_due(tracker, slug) is False


def test_an_approval_not_settled_yet_keeps_the_project_of_a_closed_test_in_scope(tracker):
    slug, close = closing_test(tracker)
    item, _ = panel_and_trial(tracker, slug=slug)
    close()
    assert sql(tracker, "SELECT approved_gbp FROM spend_items") == [{"approved_gbp": None}]

    read = tracker.post(item + "/log", headers=GAFFER, json={"kind": "reading", "visits": 2})

    assert read.status_code == 201, read.text


@pytest.mark.parametrize("trial", ["none", "waiting", "rejected", "stopped before it ran"])
def test_only_an_approved_unfinished_trial_keeps_a_closed_tests_project_in_scope(tracker, trial):
    slug, close = closing_test(tracker)
    if trial != "none":
        spending_allowed(tracker, slug=slug)
        made = tracker.post(f"/api/projects/{slug}/spend", headers=GAFFER, json={**AD, "amount_gbp": 20}).json()
        if trial != "waiting":
            decision = "reject" if trial == "rejected" else "approve"
            tracker.post(f"/api/actions/{made['action']['id']}/{decision}", headers={"X-Owner-Key": KEY},
                         json={}).raise_for_status()
        if trial == "stopped before it ran":
            tracker.post(f"/api/spend/{made['item']['id']}/stop", json={}).raise_for_status()
    before = owner_due(tracker, slug)

    close()

    assert (before, owner_due(tracker, slug)) == (True, False)
    assert tracker.post("/api/agent/runs", headers=GAFFER, json={"project": slug}).status_code == 403


def test_in_propose_mode_a_trial_not_yet_approved_can_only_be_withdrawn(tracker):
    spending_allowed(tracker)
    protect(tracker, "propose")
    made = tracker.post("/api/projects/pailpal/spend", headers=GAFFER, json={**AD, "amount_gbp": 10}).json()
    path = f"/api/spend/{made['item']['id']}"

    actual = tracker.post(path + "/actual", headers=GAFFER, json={"actual_gbp": 5, "evidence": "statement"})
    logged = tracker.post(path + "/log", headers=GAFFER, json={"kind": "reading", "visits": 2})
    untouched = sql(tracker, "SELECT actual_gbp, state FROM spend_items")
    withdrawn = tracker.post(path + "/stop", headers=GAFFER)

    assert (actual.status_code, logged.status_code, withdrawn.status_code) == (403, 403, 200)
    assert untouched == [{"actual_gbp": 0, "state": "open"}]
    assert tracker.get("/api/actions?status=proposed").json()["actions"] == []


def test_an_approval_counts_for_gaffers_first_write_before_anything_else_settles_it(tracker):
    spending_allowed(tracker)
    protect(tracker, "propose")
    made = tracker.post("/api/projects/pailpal/spend", headers=GAFFER, json={**AD, "amount_gbp": 10}).json()
    tracker.post(f"/api/actions/{made['action']['id']}/approve", headers={"X-Owner-Key": KEY}).raise_for_status()

    read = tracker.post(f"/api/spend/{made['item']['id']}/log", headers=GAFFER, json={"kind": "reading", "visits": 2})

    assert read.status_code == 201, read.text


def test_an_approval_counts_when_gaffers_first_write_is_the_panels_score(tracker):
    protect(tracker, "propose")
    _, panel = panel_and_trial(tracker)

    scored = tracker.post(panel + "/score", headers=GAFFER, json={"actuals": {"visits": 2}})

    assert scored.status_code == 200, scored.text


def owned_project(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
    asked = tracker.patch("/api/projects/pailpal/owner", json={"owner_enabled": True}).json()
    tracker.post(f"/api/actions/{asked['owner_enabled_request']['id']}/approve",
                 headers={"X-Owner-Key": KEY}).raise_for_status()


def bar_agent(tracker, how):
    if how == "off":
        protect(tracker)
        return "switched off"
    tracker.patch("/api/projects/pailpal", json={"revenue_model": "none"}).raise_for_status()
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()
    return "outside the agent's scope"


@pytest.mark.parametrize("how", ["off", "outside_scope"])
def test_no_owner_run_is_due_or_starts_where_the_agent_may_not_work(tracker, how):
    owned_project(tracker)
    [before] = tracker.get("/api/agent/owners").json()["owners"]
    reason = bar_agent(tracker, how)

    [listed] = tracker.get("/api/agent/owners").json()["owners"]
    shown = tracker.get("/api/projects/pailpal/owner").json()["owner"]
    started = [tracker.post("/api/agent/runs", headers=who, json={"project": "pailpal"}) for who in (GAFFER, OWNER)]

    assert before["due"] is True and (listed["due"], shown["due"]) == (False, False)
    assert reason in listed["why_not_due"] and listed["why_not_due"] == shown["why_not_due"]
    assert all(r.status_code == 403 and reason in r.json()["detail"] for r in started)
    assert not sql(tracker, "SELECT id FROM agent_runs")


@pytest.mark.parametrize("how", ["off", "outside_scope"])
def test_an_open_owner_run_reserves_no_more_model_calls_once_the_agent_may_not_work_there(tracker, how):
    # Arrange
    owned_project(tracker)
    run_id = tracker.post("/api/agent/runs", headers=GAFFER, json={"project": "pailpal"}).json()["id"]
    calls, body = f"/api/agent/runs/{run_id}/calls", {"engine": "claude", "model": "opus", "purpose": "owner run",
                                                      "estimate_usd": 0.05}
    first = tracker.post(calls, headers=GAFFER, json=body)
    reason = bar_agent(tracker, how)

    # Act
    second = tracker.post(calls, headers=GAFFER, json=body)
    asked = tracker.get("/api/agent/budget", headers=GAFFER, params={"run_id": run_id}).json()
    settled = tracker.patch(f"/api/agent/calls/{first.json()['id']}", headers=GAFFER, json={"cost_usd": 0.04})

    # Assert: no new spending, and what was already spent can still be reported
    assert (first.status_code, second.status_code, settled.status_code) == (201, 409, 200)
    assert reason in second.json()["detail"]
    assert asked["allowed"] is False and reason in asked["why"]


def test_an_open_demand_tests_owner_stays_due_when_only_earning_projects_are_in_scope(tracker):
    trial, _, _ = validation_page(tracker)
    owned_project(tracker)
    sql(tracker, "INSERT INTO owners(project_id, owner_enabled) SELECT id, 1 FROM projects WHERE slug = ?",
        (trial["project"]["slug"],))
    sql(tracker, "UPDATE projects SET status = 'building' WHERE slug = ?", (trial["project"]["slug"],))
    tracker.post("/api/agent/scope", json={"focus": "earning"}).raise_for_status()

    due = {o["slug"]: (o["due"], o["why_not_due"]) for o in tracker.get("/api/agent/owners").json()["owners"]}

    assert due == {"pailpal": (True, ""), trial["project"]["slug"]: (True, "")}


@pytest.mark.parametrize("own_total", [{}, {"cost_usd": 1}])
def test_a_panels_own_total_does_not_hide_views_that_cost_too_much_together(tracker, own_total):
    view = {"engine": "test", "cost_usd": 600_000_000_000, "lines": {"views": {"low": 1, "expected": 2, "high": 3}}}

    stored = tracker.post("/api/panels", json={"subject": "decision:pailpal", "views": [view, view], **own_total})

    assert stored.status_code == 422 and "the views cost more than" in str(stored.json()["detail"])
    assert not sql(tracker, "SELECT id FROM panels")
