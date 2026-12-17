"""Exercise MCP through the same HTTP middleware and SQLite database as the console."""
import json

import pytest
from fastapi.testclient import TestClient

from app import access, config, db
from app.main import create_app
from demo import load

AGENT = {"Authorization": "Bearer example-agent"}
OWNER = {"Authorization": "Bearer example-owner"}
SHARED = {"list_projects", "get_project", "portfolio_summary", "revenue_by_project", "list_tasks",
          "add_task", "update_task", "log_action", "propose_action", "search"}
DECISIONS = {"approve_action", "reject_action"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "example-owner")
    monkeypatch.setattr(config, "AGENT_TOKEN", "example-agent")
    monkeypatch.setattr(config, "TARGET_MONTHLY", 500)
    monkeypatch.setattr(load, "DATA", tmp_path)
    monkeypatch.setattr(load, "SEED", tmp_path / "seed")
    monkeypatch.setattr(load, "DB", tmp_path / "demo.db")
    load.main()
    app = create_app(load.DB, load.SEED, collect=False, bind_host="127.0.0.1")
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Accept": "application/json, text/event-stream"}) as c:
        yield c


def rpc(client, method, params=None, headers=AGENT):
    response = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": "test", "method": method, "params": {} if params is None else params})
    assert response.headers["content-type"] == "application/json"
    data = response.json()
    assert data["jsonrpc"] == "2.0" and data["id"] == "test"
    return data


def call(client, name, headers=AGENT, **args):
    data = rpc(client, "tools/call", {"name": name, "arguments": args}, headers)
    result = data["result"]
    assert not result["isError"], result["content"]
    return json.loads(result["content"][0]["text"])


def test_initialize_and_notifications(client):
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "demo", "version": "1"}}
    for version in ("2025-06-18", "2025-11-25"):
        result = rpc(client, "initialize", {**init, "protocolVersion": version})["result"]
        assert result["protocolVersion"] == "2025-06-18" and result["serverInfo"]["name"] == "sideproject-tracker"
        assert result["capabilities"] == {"tools": {}}
    notice = client.post("/mcp", headers=AGENT, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notice.status_code == 202 and notice.content == b""
    assert rpc(client, "ping", headers={**AGENT, "MCP-Protocol-Version": "2025-06-18"})["result"] == {}
    assert client.get("/mcp", headers=AGENT).status_code == 405


def test_tools_visible_by_credential(client):
    for headers, expected in [(AGENT, SHARED), (OWNER, SHARED | DECISIONS)]:
        tools = rpc(client, "tools/list", headers=headers)["result"]["tools"]
        assert {t["name"] for t in tools} == expected
        for tool in tools:
            assert tool["description"] and tool["inputSchema"]["type"] == "object"
            assert tool["inputSchema"]["additionalProperties"] is False


def test_demo_reads_and_search(client):
    rows = call(client, "list_projects", status="live", family="everyday utilities")["projects"]
    assert rows and all(p["status"] == "live" and p["category"] == "Everyday utilities" for p in rows)
    project = call(client, "get_project", slug="kettlewatch")
    assert project["health"] and project["metrics"]["stars"]["value"] > 0
    assert project["revenue"]["last_30d"] > 0 and project["open_tasks"]
    assert all(t["project"] == "kettlewatch" and t["lane"] != "done" for t in project["open_tasks"])
    summary = call(client, "portfolio_summary")
    rev = client.get("/api/revenue", headers=AGENT).json()
    assert summary["needs_attention"] and rev["target_gbp"] == 500
    for key in ("month_to_date", "last_30d", "target_gbp", "pct_of_target"):
        assert summary["revenue"][key] == rev[key]
    assert call(client, "revenue_by_project")["projects"] == rev["projects"]
    assert call(client, "search", query="kETTle")["projects"][0]["slug"] == "kettlewatch"
    assert any("sitemap" in t["title"].lower() for t in call(client, "search", query="SITEMAP")["tasks"])
    assert call(client, "search", query="%_") == {"tasks": [], "projects": []}


def test_tasks_and_write_audit(client):
    task = call(client, "add_task", title="Print office reminders", project="kettlewatch", owner="owner")
    changed = call(client, "update_task", task_id=task["id"], lane="done", detail="Printed", headers=OWNER)
    tasks = call(client, "list_tasks", project="kettlewatch", lane="done")["tasks"]
    assert changed["done_at"] and changed["detail"] == "Printed"
    assert changed in tasks and all(t["project"] == "kettlewatch" and t["lane"] == "done" for t in tasks)
    with db.session(load.DB) as conn:
        assert [tuple(r) for r in conn.execute("SELECT actor,method,path FROM api_audit ORDER BY id")] == [
            ("gaffer", "POST", "/api/tasks"), ("owner", "PATCH", f"/api/tasks/{task['id']}")]


@pytest.mark.parametrize("tool,status", [("approve_action", "approved"), ("reject_action", "rejected")])
def test_actions_and_decisions(client, tool, status):
    log = call(client, "log_action", title="Checked signup", evidence="Submitted the test form",
               evidence_url="https://example.org/check", project="kettlewatch")
    proposal = call(client, "propose_action", title="Change signup copy", detail="Use the office plan name")
    params = {"name": tool, "arguments": {"action_id": proposal["id"]}}
    denied = rpc(client, "tools/call", params, {**AGENT, "Sec-Fetch-Site": "same-origin", "X-Owner-Key": "example"})

    assert log["result"] == "Submitted the test form" and log["status"] == "done" and log["actor"] == "gaffer"
    assert proposal["risk"] == "approval" and proposal["author"] == "agent"
    assert denied["error"]["code"] == -32602
    with db.session(load.DB) as conn:
        assert conn.execute("SELECT status FROM actions WHERE id=?", (proposal["id"],)).fetchone()[0] == "proposed"
    decision = call(client, tool, headers=OWNER, action_id=proposal["id"], note="Reviewed")
    assert decision["status"] == status and "Reviewed" in decision["result"]
    with db.session(load.DB) as conn:
        assert [r[0] for r in conn.execute("SELECT actor FROM api_audit ORDER BY id")] == ["gaffer", "gaffer", "owner"]
    assert call(client, "log_action", headers=OWNER, title="Checked copy", evidence="Read the page")["author"] == "owner"


def test_closed_catalogue_and_shared_authority_policy(client, monkeypatch):
    for method, path in access.OWNER_ROUTES | set(access.OWNER_FIELDS) | {("POST", "/api/collect/stage")}:
        assert "error" in rpc(client, "tools/call", {"name": path, "arguments": {"method": method}})
    # A newly restricted API operation immediately disappears from both MCP discovery and execution.
    monkeypatch.setattr(access, "OWNER_ROUTES", access.OWNER_ROUTES | {("POST", "/api/tasks")})
    assert "add_task" not in {t["name"] for t in rpc(client, "tools/list")["result"]["tools"]}
    assert "error" in rpc(client, "tools/call", {"name": "add_task", "arguments": {"title": "Restricted"}})
    with db.session(load.DB) as conn:
        assert conn.execute("SELECT count(*) FROM api_audit").fetchone()[0] == 0


def test_spending_requires_existing_owner_key(client, monkeypatch):
    monkeypatch.setattr(config, "OWNER_KEY", "example-key")
    proposal = call(client, "propose_action", title="Draft a trial")
    with db.session(load.DB) as conn:
        conn.execute("UPDATE actions SET kind='spend' WHERE id=?", (proposal["id"],))
    params = {"name": "approve_action", "arguments": {"action_id": proposal["id"]}}
    result = rpc(client, "tools/call", params, OWNER)["result"]
    assert result["isError"] and "key" in result["content"][0]["text"]
    approved = call(client, "approve_action", headers={**OWNER, "X-Owner-Key": "example-key"}, action_id=proposal["id"])
    assert approved["status"] == "approved" and approved["approver"] == "owner"


@pytest.mark.parametrize("args", [
    {"name": "log_action", "arguments": {"title": "claim", "evidence": "read", "author": "owner"}},
    {"name": "propose_action", "arguments": {"title": "claim", "status": "approved"}},
    {"name": "update_task", "arguments": {"task_id": True, "lane": "done"}},
    {"name": "search", "arguments": {"query": " "}}, {"name": []}, {"arguments": {}},
    {"name": "add_task", "arguments": []}, {"name": "unknown"},
])
def test_bad_tool_params(client, args):
    assert rpc(client, "tools/call", args)["error"]["code"] == -32602


@pytest.mark.parametrize("body,code", [
    (r'{"id":"\ud800","method":"ping","jsonrpc":"2.0"}', -32700),
    ('{"x":1e999}', -32700), ("{", -32700), ("null", -32600), ("[]", -32600), ('{"id":1,"method":"ping"}', -32600),
    ('{"id":false,"method":"ping","jsonrpc":"2.0"}', -32600),
    ('{"id":1,"jsonrpc":"2.0","method":"ping","params":[]}', -32602),
    ('{"id":1,"jsonrpc":"2.0","method":"initialize"}', -32602),
    ('{"id":1,"jsonrpc":"2.0","method":"missing"}', -32601),
])
def test_bad_rpc(client, body, code):
    response = client.post("/mcp", content=body, headers={**AGENT, "Content-Type": "application/json"})
    assert response.json()["error"]["code"] == code


def test_notifications_do_not_write_and_failed_calls_do_not_commit(client):
    params = {"name": "add_task", "arguments": {"title": "Invisible task"}}
    client.post("/mcp", headers=AGENT, json={"jsonrpc": "2.0", "method": "tools/call", "params": params})
    denied = rpc(client, "tools/call", {"name": "add_task", "arguments": {"title": "Missing", "project": "unknown"}})
    assert denied["result"]["isError"]
    assert call(client, "search", query="Invisible task")["tasks"] == []
    with db.session(load.DB) as conn:
        assert conn.execute("SELECT count(*) FROM api_audit").fetchone()[0] == 0


def test_access_and_transport_errors(client):
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic dTpleGFtcGxlLW93bmVy"}):
        response = client.post("/mcp", json={}, headers=headers)
        assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    bad_version = {**AGENT, "MCP-Protocol-Version": "1990-01-01"}
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "ping", "id": 1}, headers=bad_version).status_code == 400
    for method in ("POST", "GET"):
        headers = {**AGENT, "Origin": "https://elsewhere.example", "Sec-Fetch-Site": "same-origin"}
        assert client.request(method, "/mcp", headers=headers).status_code == 403
    assert client.post("/mcp", content="{}", headers={**AGENT, "Content-Type": "text/plain"}).status_code == 415


def test_loopback_preserves_tokenless_behavior(tmp_path):
    with TestClient(create_app(tmp_path / "db", tmp_path, bind_host="127.0.0.1", collect=False),
                    base_url="http://127.0.0.1:8765") as local:
        tools = rpc(local, "tools/list", headers={})["result"]["tools"]
        assert {t["name"] for t in tools} == SHARED | DECISIONS
        log = call(local, "log_action", headers={}, title="Checked", evidence="Inspected the console")
        assert log["actor"] is None and log["author"] == "agent"


def test_agent_cannot_mark_work_done_on_proposal_only_project(client):
    changed = client.patch("/api/projects/kettlewatch", headers=OWNER, json={"agent_mode": "propose"})
    assert changed.is_success
    args = {"project": "kettlewatch", "title": "Changed the headline", "evidence": "Read the draft"}
    result = rpc(client, "tools/call", {"name": "log_action", "arguments": args})["result"]
    assert result["isError"] and "approval" in result["content"][0]["text"]
    proposal = call(client, "propose_action", title=args["title"], project=args["project"])
    assert proposal["status"] == "proposed" and proposal["risk"] == "approval"


def test_mcp_task_writes_obey_current_project_mode(client):
    task = call(client, "add_task", title="Before switch off", project="kettlewatch")
    client.patch("/api/projects/kettlewatch", headers=OWNER, json={"agent_mode": "off"}).raise_for_status()

    added = rpc(client, "tools/call", {"name": "add_task", "arguments": {
        "title": "After switch off", "project": "kettlewatch"}})["result"]
    changed = rpc(client, "tools/call", {"name": "update_task", "arguments": {
        "task_id": task["id"], "lane": "done"}})["result"]

    assert added["isError"] and "switched off" in added["content"][0]["text"]
    assert changed["isError"] and "switched off" in changed["content"][0]["text"]
    assert call(client, "get_project", slug="kettlewatch")["open_tasks"]


def test_audit_failure_rolls_back_write(client):
    with db.session(load.DB) as conn:
        conn.execute("""CREATE TRIGGER refuse_audit BEFORE INSERT ON api_audit
                        BEGIN SELECT RAISE(ABORT, 'injected write failure'); END""")
    reply = rpc(client, "tools/call", {"name": "add_task", "arguments": {"title": "Uncommitted"}})
    assert reply["error"]["code"] == -32603
    assert call(client, "search", query="Uncommitted")["tasks"] == []
