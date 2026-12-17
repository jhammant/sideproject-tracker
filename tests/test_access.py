"""Exercise both tracker credentials at the HTTP boundary, including every operator control."""
import base64
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.logic.util import shift
from app.main import create_app
from test_api_support import make_app, sql
from test_api_spend import AD, KEY, approved_item, spending_allowed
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
])
def test_paid_model_entry_points_require_the_operator(tracker, path, body):
    response = tracker.post(path, json=body, headers=GAFFER)

    assert response.status_code == 403
    assert "operator credential" in response.json()["detail"]
