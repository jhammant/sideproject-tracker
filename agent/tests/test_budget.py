"""Run the worker against the real tracker with temporary credentials and a harmless local CLI."""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import panel
import run
from app import config, db
from app.main import create_app


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "test-operator")
    monkeypatch.setattr(config, "AGENT_TOKEN", "test-worker")
    monkeypatch.setattr(config, "DISCORD_WEBHOOK", "")
    monkeypatch.setattr(run, "STATE", tmp_path / "state")
    monkeypatch.setattr(run, "WORK", tmp_path / "work")
    monkeypatch.setattr(run, "SECRETS", tmp_path / "secrets")
    monkeypatch.setattr(run, "CHAIN", "kimi")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("AGENT_RUN_BUDGET_USD", raising=False)
    (tmp_path / "state").mkdir()
    login = tmp_path / run.engines()["kimi"].login_file
    login.parent.mkdir(parents=True)
    login.write_text("{}")
    cli = tmp_path / "kimi"
    cli.write_text('#!/bin/sh\ntouch "$HOME/dispatched"\necho \'{"role":"assistant","tool_calls":[{}],"content":"finished"}\'\n')
    cli.chmod(0o755)
    app = create_app(bind_host="127.0.0.1", db_path=tmp_path / "tracker.db", seed_dir=tmp_path / "seed",
                     collect=False)
    with TestClient(app, base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer test-operator"}) as client:
        def call(method, path, body=None):
            response = client.request(method, path, json=body, headers={"Authorization": "Bearer test-worker"})
            return response.status_code, response.json()
        monkeypatch.setattr(run, "call", call)
        yield client


def test_first_model_run_requires_a_tracker_budget(tracker, tmp_path, monkeypatch):
    # A local override and credentials alone cannot authorise a first paid run.
    monkeypatch.setenv("AGENT_RUN_BUDGET_USD", "25")
    assert run.main(["run.py", "portfolio"]) == 0

    [skipped] = tracker.get("/api/agent/runs").json()["runs"]
    assert skipped["skipped"] and skipped["summary"] == "set a budget on the Gaffer page"
    assert not (tmp_path / "dispatched").exists()


@pytest.mark.parametrize("reply", [(503, {}), (200, None), (200, []), (200, {"allowed": True}),
                                   (200, {"allowed": True, "per_run_usd": "5", "weekly_usd": None,
                                          "remaining_usd": None})])
def test_unreadable_budget_is_a_logged_skip(tracker, tmp_path, monkeypatch, reply):
    tracker.post("/api/agent/budget", json={"per_run_usd": 1}).raise_for_status()
    real_call = run.call
    monkeypatch.setattr(run, "call", lambda method, path, body=None:
                        reply if path == "/api/agent/budget" else real_call(method, path, body))

    assert run.main(["run.py", "portfolio"]) == 0

    [skipped] = tracker.get("/api/agent/runs").json()["runs"]
    assert skipped["skipped"] and "budget could not be read" in skipped["summary"]
    assert not (tmp_path / "dispatched").exists()


def test_only_operator_can_enable_an_unpriced_engine_and_run_cost_stays_unknown(tracker, tmp_path):
    tracker.post("/api/agent/budget", json={"per_run_usd": 1}).raise_for_status()
    route = "/api/agent/unpriced-engines"
    assert run.call("POST", route, {"enabled": True})[0] == 403
    assert run.main(["run.py", "portfolio"]) == 0
    assert not (tmp_path / "dispatched").exists()

    tracker.post(route, json={"enabled": True}).raise_for_status()
    assert run.main(["run.py", "portfolio"]) == 0

    assert (tmp_path / "dispatched").exists()
    finished, skipped = tracker.get("/api/agent/runs").json()["runs"]
    assert skipped["skipped"] and "enable unpriced engines" in skipped["summary"]
    assert finished["ok"] and finished["cost_unknown"] and finished["cost_usd"] is None
    budget = tracker.get("/api/agent/budget").json()
    assert (budget["unpriced_runs"], budget["held_usd"]) == (1, 0)


def test_unrecognised_subscription_model_requires_opt_in(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 5}).raise_for_status()
    rid = tracker.post("/api/agent/runs", json={}).json()["id"]
    response = tracker.post(f"/api/agent/runs/{rid}/calls",
                            json={"engine": "claude", "model": "custom-subscription-model",
                                  "purpose": "view", "estimate_usd": 0.2})
    assert response.status_code == 409
    assert "enable unpriced engines" in response.json()["detail"]


@pytest.mark.parametrize("policy", [{"weekly_usd": 1}, {"per_run_usd": 1}])
def test_nested_panel_view_must_fit_alongside_parent(tracker, policy, capsys):
    tracker.post("/api/agent/budget", json=policy).raise_for_status()
    rid = tracker.post("/api/agent/runs", json={}).json()["id"]
    engine = run.engines()["claude"]
    parent = run.reserve(rid, engine, "portfolio run", 0.8)
    ask = panel.budgeted_ask(None, lambda *args: pytest.fail("over-budget model was dispatched"), rid)

    with pytest.raises(run.BudgetRefused, match="0.2 of budget remains"):
        ask(panel.View(engine, budget=0.3), "system", "task", 5)

    assert "skipped" in capsys.readouterr().out
    assert tracker.get("/api/agent/budget").json()["held_usd"] == 0.8
    run.reconcile(parent, 0.45)
    run.reconcile(parent, 0.45)
    result = tracker.get("/api/agent/budget").json()
    assert (result["spent_week_usd"], result["held_usd"]) == (0.45, 0)


def test_parallel_calls_compete_for_the_same_week_and_crash_keeps_the_hold(tracker):
    tracker.post("/api/agent/budget", json={"weekly_usd": 1}).raise_for_status()
    ids = [tracker.post("/api/agent/runs", json={}).json()["id"] for _ in range(2)]
    reservation = {"engine": "claude", "model": "opus", "purpose": "view", "estimate_usd": 0.8}

    with ThreadPoolExecutor(max_workers=2) as workers:
        answers = list(workers.map(lambda rid: run.call("POST", f"/api/agent/runs/{rid}/calls", reservation), ids))
    assert sorted(status for status, _ in answers) == [201, 409]
    hold = next(body for status, body in answers if status == 201)
    rid = ids[next(i for i, (status, _) in enumerate(answers) if status == 201)]
    tracker.patch(f"/api/agent/runs/{rid}", json={"ok": False, "summary": "Worker crashed"}).raise_for_status()
    with db.session(tracker.app.state.db_path) as conn:
        conn.execute("UPDATE agent_runs SET started_at='2020-01-01' WHERE id=?", (rid,))

    assert tracker.get("/api/agent/budget").json()["remaining_usd"] == 0.2
    run.reconcile(hold, 0.6)
    assert tracker.get("/api/agent/budget").json()["held_usd"] == 0
    assert next(r for r in tracker.get("/api/agent/runs").json()["runs"] if r["id"] == rid)["cost_usd"] == 0.6


@pytest.mark.parametrize("limit, engine_calls", [(0.005, []), (0.5, ["claude"]), (2, ["claude", "kimi"])])
def test_probe_and_failed_attempts_spend_from_the_same_run(tracker, tmp_path, monkeypatch, limit, engine_calls):
    tracker.post("/api/agent/budget", json={"per_run_usd": limit}).raise_for_status()
    tracker.post("/api/agent/unpriced-engines", json={"enabled": True}).raise_for_status()
    run.SECRETS.mkdir()
    (run.SECRETS / "claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=fixture\n")
    (tmp_path / "claude").touch(mode=0o755)
    monkeypatch.setattr(run, "CHAIN", "claude,kimi")
    probes, attempts = [], []

    def probe(*args):
        probes.append(True)
        return "ready", "", 0.1

    def engine(spec, command, env, stem, timeout):
        attempts.append(spec.name)
        if spec.name == "claude":
            assert float(command[command.index("--max-budget-usd") + 1]) == pytest.approx(limit - 0.1)
            return run.Outcome(ok=False, returncode=1, tool_calls=0, cost_usd=0.4, error_text="rate limit reached")
        return run.Outcome(ok=True, returncode=0, tool_calls=1, final_text="done")

    monkeypatch.setattr(run, "claude_probe", probe)
    monkeypatch.setattr(run, "run_engine", engine)
    run.main(["run.py", "portfolio"])

    assert attempts == engine_calls
    assert len(probes) == (1 if engine_calls else 0)
    budget = tracker.get("/api/agent/budget").json()
    assert budget["spent_week_usd"] == (0.5 if engine_calls else 0)
    if "kimi" in attempts:
        [record] = tracker.get("/api/agent/runs").json()["runs"]
        assert record["cost_unknown"] and record["cost_usd"] == 0.5


def test_tracker_outage_records_a_skip_in_the_runner_log(tracker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run, "call", lambda *args: (0, {}))

    assert run.main(["run.py", "portfolio"]) == 0

    assert "Skipped run: tracker unavailable" in capsys.readouterr().out
    assert not (tmp_path / "dispatched").exists()


def test_subscription_zero_without_price_basis_is_unknown_and_requires_opt_in_next_time(tracker):
    stdout = '{"type":"result","result":"finished","num_turns":1,"total_cost_usd":0}'
    outcome = run.read_claude(stdout)
    assert outcome.ok and outcome.cost_usd is None
    tracker.post("/api/agent/budget", json={"weekly_usd": 3}).raise_for_status()
    rid = tracker.post("/api/agent/runs", json={}).json()["id"]
    engine = run.engines({})["claude"]
    hold = run.reserve(rid, engine, "portfolio run", 1)
    run.reconcile(hold, outcome.cost_usd)

    with pytest.raises(run.BudgetRefused, match="enable unpriced engines"):
        run.reserve(rid, engine, "view", 0.2)
    tracker.post("/api/agent/unpriced-engines", json={"enabled": True}).raise_for_status()
    run.reconcile(run.reserve(rid, engine, "view", 0.2), None)
    [record] = tracker.get("/api/agent/runs").json()["runs"]
    assert record["cost_unknown"] and record["cost_usd"] is None
