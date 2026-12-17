"""A new operator's display settings and credentials, and an upgrade of an existing portfolio."""
import importlib
import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, db
from app.logic import chat, identity, notify
from test_api_support import client, make_app


def test_operator_name_from_environment_is_display_only(client, monkeypatch):
    monkeypatch.setenv("SP_OWNER_NAME", "Alex Rivera")
    monkeypatch.setenv("SP_DISCORD_WEBHOOK", "")
    with patch.dict(vars(config)):
        importlib.reload(config)
        settings = client.get("/api/config").json()
        task = client.post("/api/tasks", json={"title": "Review the launch"}).json()

        assert settings == {"owner_name": "Alex Rivera"}
        assert task["owner"] == "owner"
        assert identity.author_name(task["owner"]) == settings["owner_name"]
        assert identity.author_name("limit") == "Alex Rivera's limit"
        message = notify.approval_text({"title": "Review the launch", "author": "agent"})
        assert "Waiting for Alex Rivera's approval" in message
        assert "Alex Rivera" in chat.system_prompt(None, db.today())


def test_owner_key_from_environment_authorizes_the_approval(client, monkeypatch):
    monkeypatch.setenv("SP_OWNER_KEY", "example-approval-key")
    monkeypatch.setenv("SP_DISCORD_WEBHOOK", "")
    with patch.dict(vars(config)):
        importlib.reload(config)
        asked = client.put("/api/projects/pailpal/spend/envelope",
                           json={"launch_budget_gbp": 20, "max_drawdown_gbp": 20, "author": "owner"})
        asked.raise_for_status()
        path = f"/api/actions/{asked.json()['action']['id']}/approve"
        browser = {"Sec-Fetch-Site": "same-origin"}

        refused = client.post(path, headers=browser)
        approved = client.post(path, headers={**browser, "X-Owner-Key": "example-approval-key"})

        assert refused.status_code == 403 and refused.headers["X-Owner-Key"] == "needed"
        assert approved.status_code == 200 and approved.json()["approver"] == "owner"
        assert set(client.get("/api/config").json()) == {"owner_name"}


def test_startup_migrates_legacy_actors_defaults_and_child_rows(tmp_path):
    legacy = "jon"
    schema = db.SCHEMA.read_text().replace("DEFAULT 'owner'", f"DEFAULT '{legacy}'")
    schema = schema.replace(f"owner TEXT NOT NULL DEFAULT '{legacy}'",
                            f"owner TEXT NOT NULL DEFAULT '{legacy}' CHECK(owner IN ('{legacy}', 'agent'))")
    with db.session(tmp_path / "test.db") as conn:
        conn.executescript(schema)
        conn.execute("INSERT INTO tasks(id,title,created_at) VALUES(1,'First task','2026-01-01')")
        conn.execute("INSERT INTO tasks(title,owner,created_at) VALUES('Agent task','agent','2026-01-01')")
        conn.execute("INSERT INTO sessions(kind,ref,event,at,learning_task_id) VALUES('task',1,'ended','2026-01-01',1)")
        conn.execute("INSERT INTO actions(title,created_at,author,approver) VALUES(?,'2026-01-01',?,?)",
                     (legacy, legacy, legacy))
        conn.execute("INSERT INTO settings VALUES('spend_limits',?)", (json.dumps({"changed_by": legacy}),))

        conn.execute("INSERT INTO opportunities(key,name,week,first_seen,updated_at,handoff,outcome,decided_by) "
                     "VALUES('old','Idea','w','t','t',?,?,?)",
                     (json.dumps({"owner": legacy}), json.dumps({"author": legacy}), legacy))
        reviews = [{"author": legacy, "why": legacy}, {"author": "agent"}]
        conn.execute("INSERT INTO demand_tests(opportunity_id,hypothesis,created_at,updated_at,reviews) "
                     "VALUES(1,'test','t','t',?)", (json.dumps(reviews),))

    for _ in range(2):
        with TestClient(make_app(tmp_path, seeded=False), base_url="http://127.0.0.1:8765") as console:
            assert console.get("/health").status_code == 200
        with db.session(tmp_path / "test.db") as conn:
            assert [r[0] for r in conn.execute("SELECT owner FROM tasks ORDER BY id")] == ["owner", "agent"]
            assert tuple(conn.execute("SELECT author,approver,title FROM actions").fetchone()) == ("owner", "owner", legacy)
            assert conn.execute("SELECT learning_task_id FROM sessions").fetchone()[0] == 1
            assert json.loads(conn.execute("SELECT value FROM settings WHERE key='spend_limits'").fetchone()[0]) == {
                "changed_by": "owner"}
            handoff, outcome, decider = conn.execute("SELECT handoff,outcome,decided_by FROM opportunities").fetchone()
            assert (json.loads(handoff)["owner"], json.loads(outcome)["author"], decider) == ("owner",) * 3
            reviews = json.loads(conn.execute("SELECT reviews FROM demand_tests").fetchone()[0])
            assert reviews == [{"author": "owner", "why": legacy}, {"author": "agent"}]
            for table, field in (("tasks", "owner"), ("experiments", "author"), ("notes", "author"), ("demand_tests", "author")):
                defaults = {r["name"]: r["dflt_value"] for r in conn.execute(f"PRAGMA table_info({table})")}
                assert defaults[field] == "'owner'"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("INSERT INTO tasks(title,created_at) VALUES('New task','2026-01-02') RETURNING owner"
                                ).fetchone()[0] == "owner"
            conn.rollback()
