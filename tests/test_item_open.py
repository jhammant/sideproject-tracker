"""Open in Claude Code, version 2 (23 Nov 2026): skills/sideproject/scripts/item_open.py, one persistent Claude Code
session per item in the herdr session "sideprojects", against a fake herdr (tests/fake_herdr.py) and the tracker under
test. Nothing real is started: no herdr server, no iTerm window, no osascript, no launchctl, no detached process."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect  # noqa: E402,F401

from app import config  # noqa: E402
from app.logic import sessions  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "sideproject" / "scripts"
FAKE = Path(__file__).with_name("fake_herdr.py")
TRACKER = "/Users/you/dev/utilities/sideprojects"
PAILPAL = "/Users/you/dev/pailpal"            # the seed's "~/dev/pailpal", expanded
ON_THIS_MAC = {TRACKER, PAILPAL, "/Users/you/dev/games/minigame"}
SYSTEM_PYTHON = "/usr/bin/python3"


def load_item_open():
    spec = importlib.util.spec_from_file_location("item_open_under_test", SCRIPTS / "item_open.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Mac:
    """What item_open.py would have done on the Mac outside herdr, recorded instead."""

    def __init__(self, state: Path):
        self.state = state
        self.osascript, self.spawned, self.kickstarts, self.processes = [], [], 0, []

    def herdr(self) -> dict:
        return json.loads(self.state.read_text())

    def change(self, fn) -> None:
        st = self.herdr()
        fn(st)
        self.state.write_text(json.dumps(st))

    def calls(self) -> list[list[str]]:
        return [c["args"] for c in self.herdr().get("calls", [])]

    def run_spawned(self, n: int = -1, delay: str = "0") -> None:
        """Run a recorded detached command now (the closing timer with no wait)."""
        args, env = self.spawned[n]
        args = [delay if (i == 4 and args[0] == "/bin/sh") else a for i, a in enumerate(args)]
        subprocess.run(args, env=env, check=True, timeout=30)


@pytest.fixture
def io(client, monkeypatch, tmp_path):
    """item_open.py with herdr faked, the tracker answered by the app under test and the Mac's own effects recorded."""
    module = load_item_open()
    state = tmp_path / "herdr.json"
    state.write_text("{}")
    mac = Mac(state)
    monkeypatch.setenv("FAKE_HERDR_STATE", str(state))
    monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)             # not run from a herdr pane (finish's own-pane check)
    monkeypatch.delenv("HERDR_SESSION", raising=False)
    monkeypatch.setattr(module, "HERDR", str(FAKE))
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "mac" / "item-sessions.json")
    monkeypatch.setattr(module, "LOCK_FILE", tmp_path / "mac" / "item-open.lock")
    monkeypatch.setattr(module.sp, "QUEUE", tmp_path / "queue.jsonl")
    monkeypatch.setattr(module, "LOG", tmp_path / "mac" / "sideprojects-item.log")
    monkeypatch.setattr(module, "PROMPT_WAIT_S", 0)
    monkeypatch.setattr(module, "REMOTE_WAIT_S", 1)
    monkeypatch.setattr(module, "folder_exists", lambda path: path in ON_THIS_MAC)
    monkeypatch.setattr(module, "real_path", lambda path: path)
    monkeypatch.setattr(module, "run_osascript", mac.osascript.append)
    monkeypatch.setattr(module, "spawn", lambda args, env=None: mac.spawned.append((args, env)))

    def kickstart():
        mac.kickstarts += 1

    monkeypatch.setattr(module, "kickstart", kickstart)
    monkeypatch.setattr(module, "processes", lambda: mac.processes)

    def call(method, path, body=None, timeout=20):
        response = client.request(method, path, json=body)
        if response.status_code >= 400:
            raise module.sp.Refused(response.status_code, response.json().get("detail", response.text))
        return response.json()

    monkeypatch.setattr(module.sp, "call", call)
    module.mac = mac
    return module


def make_task(test_client, title="Write the council page", lane="now", owner="owner", project="pailpal", **extra):
    response = test_client.post("/api/tasks", json={"title": title, "lane": lane, "owner": owner,
                                                    **({"project": project} if project else {}), **extra})
    assert response.status_code == 201, response.text
    return response.json()


def make_action(test_client, title="Post the launch on Hacker News", risk="approval", status="proposed",
                project="pailpal", kind="launch"):
    response = test_client.post("/api/actions", json={"title": title, "risk": risk, "status": status,
                                                      "author": "agent", "kind": kind, "detail": "The draft",
                                                      "project": project})
    assert response.status_code == 201, response.text
    return response.json()


def spend_request(test_client):
    """A launch budget asked for by the owner: an approval with their key, which never gets a session."""
    found = test_client.put("/api/projects/pailpal/spend/envelope",
                            json={"launch_budget_gbp": 50, "max_drawdown_gbp": 20, "author": "owner"}).json()["action"]
    assert found["kind"] == "spend" and found["status"] == "proposed"
    return found


def task_link(test_client, task_id):
    return next(t for t in test_client.get("/api/tasks").json()["items"] if t["id"] == task_id)["open_in_claude"]


def logged(test_client, kind, ref):
    """The item's session log, oldest first: (event, where)."""
    events = test_client.get("/api/sessions", params={"limit": 500}).json()["sessions"]
    return [(e["event"], e["where"]) for e in reversed(events) if e["kind"] == kind and e["ref"] == ref]


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- the link ----

@pytest.mark.parametrize("url, item", [
    ("sideprojects-item://open?kind=task&id=313", ("task", 313)),
    ("sideprojects-item://open?id=57&kind=action", ("action", 57)),
    ("sideprojects-item://open/?kind=task&id=1", ("task", 1)),
    (f"sideprojects-item://open?kind=task&id={2**63 - 1}", ("task", 2**63 - 1)),
])
def test_a_link_names_one_item_by_kind_and_id(url, item):
    # Arrange
    item_open = load_item_open()

    # Act
    found = item_open.parse_url(url)

    # Assert
    assert found == item


@pytest.mark.parametrize("url", [
    "claude-cli://open?cwd=/tmp&q=hi",                                  # another scheme
    "dayjob-ticket://open?ref=BT-595",
    "sideprojects-item://close?kind=task&id=313",                       # another verb
    "sideprojects-item://open/run?kind=task&id=313",                    # a path
    "sideprojects-item://open?kind=task&id=313#x",                      # a fragment
    "sideprojects-item://open?kind=task&id=313&cwd=/Users/you/dev/dayjob",   # anything more
    "sideprojects-item://open?kind=task&id=313&q=rm",
    "sideprojects-item://open?kind=task&id=313&id=314",                 # two ids
    "sideprojects-item://open?kind=task",                               # no id
    "sideprojects-item://open?id=313",                                  # no kind
    "sideprojects-item://open?kind=ticket&id=313",                      # not a kind
    "sideprojects-item://open?kind=Task&id=313",
    "sideprojects-item://open?kind=task&id=0",                          # not an id
    "sideprojects-item://open?kind=task&id=-3",
    "sideprojects-item://open?kind=task&id=0313",
    "sideprojects-item://open?kind=task&id=3.5",
    "sideprojects-item://open?kind=task&id=313%0A",
    f"sideprojects-item://open?kind=task&id={2**63}",                   # too big for the tracker
    "sideprojects-item://open?kind=task&id=313 extra",
    "sideprojects-item://user@open?kind=task&id=313",
    "",
])
def test_any_other_link_is_refused(url):
    # Arrange
    item_open = load_item_open()

    # Act / Assert
    with pytest.raises(item_open.Refusal):
        item_open.parse_url(url)


def test_the_tracker_and_the_mac_build_and_read_the_same_link():
    # Arrange
    item_open = load_item_open()
    made = sessions.link("action", 57, "~/dev/pailpal")

    # Act
    found = item_open.parse_url(made["url"])

    # Assert
    assert found == ("action", 57)
    assert item_open.prompt_for(*found) == made["prompt"]


@pytest.mark.parametrize("local_path", [
    "/Users/you/dev/pailpal/pailpal", "~/dev/pailpal/pailpal", "/Users/you/dev/utilities/fixture-clay-index/",
    "", None, "pailpal", "/tmp/project", "/Users/you/dev", "/Users/you/devious/x",
    "/Users/you/dev/dayjob", "/Users/you/dev/dayjob/triage/build-watcher", "/Users/you/dev/dayjob/x",
    "~/dev/dayjob/x", "/Users/you/dev/utilities/../dayjob/x", "/Users/you/dev/utilities/x/../../..",
    "/Users/you/dev/x\nrm -rf",
])
def test_the_mac_applies_the_trackers_folder_rule(local_path):
    # Arrange
    item_open = load_item_open()

    # Act
    on_mac = item_open.folder(local_path)

    # Assert
    assert on_mac == sessions.folder(local_path)


def test_a_folder_missing_here_or_a_link_into_dayjob_starts_in_the_trackers_folder(monkeypatch):
    # Arrange
    item_open = load_item_open()
    monkeypatch.setattr(item_open, "folder_exists", lambda path: path in ON_THIS_MAC | {"/Users/you/dev/linked"})
    monkeypatch.setattr(item_open, "real_path", lambda path: {
        "/Users/you/dev/linked": "/Users/you/dev/dayjob/secret"}.get(path, path))

    # Act
    missing = item_open.checked_folder("/Users/you/dev/not-here")
    linked = item_open.checked_folder("/Users/you/dev/linked")
    present = item_open.checked_folder("~/dev/pailpal")

    # Assert
    assert missing == TRACKER and linked == TRACKER
    assert present == PAILPAL


# ---- opening ----

def test_opening_starts_one_session_in_the_items_folder_with_the_prompt_typed_and_not_sent(client, io):
    # Arrange
    task = make_task(client)
    name = f"task-{task['id']}"

    # Act
    opened = io.open_item("task", task["id"])

    # Assert
    herdr = io.mac.herdr()
    assert list(herdr["workspaces"].values()) == [
        {"label": f"{name} Write the council page", "cwd": PAILPAL, "pane": "w1:p1", "focus": False}]
    agent = herdr["agents"][name]
    assert agent["agent"] == "claude" and agent["pane_id"] == "w1:p1"
    assert agent["args"] == ["--remote-control", f"{name} Write the council page"]          # Remote Control on
    assert herdr["typed"] == {"w1:p1": f"/sideproject work task {task['id']}"}               # typed: no Enter
    verbs = {tuple(c[:2]) for c in io.mac.calls()}
    assert not verbs & {("pane", "run"), ("agent", "prompt"), ("pane", "send-keys"), ("agent", "send-keys")}
    assert all(c["session"] == "sideprojects" and not c["socket"] for c in herdr["calls"])
    assert opened["created"] is True and opened["agent"] == name and opened["cwd"] == PAILPAL
    assert opened["remote_url"] == "https://claude.ai/code/session_01Fake1"
    assert opened["prompt_pending"] is False
    window = io.mac.osascript[-1]
    assert "create window" in window and f"agent attach {name} --takeover" in window
    assert "HERDR_SESSION=sideprojects" in window


def test_the_tracker_shows_the_running_session_on_the_item(client, io):
    # Arrange
    task = make_task(client)

    # Act
    io.open_item("task", task["id"], focus=False)

    # Assert
    live = task_link(client, task["id"])["live"]
    assert live["remote_url"] == "https://claude.ai/code/session_01Fake1"
    assert live["status"] == "idle" and live["stale"] is False and live["started_at"]
    assert client.get("/api/sessions/summary").json()["live"][0]["title"] == "Write the council page"
    assert io.mac.osascript == []                                       # --no-focus: no window


def test_opening_again_brings_the_live_session_forward_and_never_starts_a_second(client, io):
    # Arrange
    task = make_task(client)
    first = io.open_item("task", task["id"])
    io.mac.processes = [f"/opt/homebrew/bin/herdr agent attach task-{task['id']} --takeover"]   # its window is open

    # Act
    again = io.open_item("task", task["id"])

    # Assert
    assert again["created"] is False and again["workspace"] == first["workspace"]
    assert again["remote_url"] == first["remote_url"]
    herdr = io.mac.herdr()
    assert len(herdr["workspaces"]) == 1 and herdr["started"] == 1
    assert herdr["typed"]["w1:p1"] == f"/sideproject work task {task['id']}"               # typed once
    assert io.mac.osascript[-1] == 'tell application "iTerm" to activate'


def test_a_start_is_logged_as_opened_and_bringing_it_forward_logs_nothing(client, io, capsys):
    # Arrange
    task = make_task(client)
    url = sessions.item_url("task", task["id"])

    # Act
    io.main(["open-url", url])
    first = json.loads(capsys.readouterr().out)
    io.main(["open-url", url])
    again = json.loads(capsys.readouterr().out)

    # Assert
    assert first["created"] is True and again["created"] is False
    assert logged(client, "task", task["id"]) == [("opened", "link")]


@pytest.mark.parametrize("retry", [False, True])
def test_opened_during_a_flush_survives_and_is_sent_in_order(client, io, retry):
    from test_cli_sp import load_sp

    task = make_task(client)
    cli = load_sp()
    cli.QUEUE = io.sp.QUEUE
    change = {"method": "PATCH", "path": "/api/projects/pailpal", "body": {"name": "Renamed"}}
    cli.QUEUE.write_text(json.dumps(change) + "\n")
    sent = []

    def overlap(method, path, body):
        assert io.sp.flush() == 0
        io.log_opened("task", task["id"], "project")
        if retry:
            raise cli.Refused(503, "try again")
        return dispatch(method, path, body)

    def dispatch(method, path, body):
        sent.append(path)
        return io.sp.call(method, path, body)

    cli.call = overlap
    first = cli.flush()
    cli.call = dispatch
    second = cli.flush()

    assert (first, second) == ((0, 2) if retry else (1, 1))
    assert sent == ["/api/projects/pailpal", "/api/sessions"]
    assert logged(client, "task", task["id"]) == [("opened", "project")]
    assert not cli.QUEUE.exists()


def test_bringing_a_session_forward_13_hours_later_is_not_a_second_session(client, io):
    # Arrange: the item link started the session at 09:00 and the owner pressed Enter at 09:01 (`sp work start`)
    task = make_task(client)
    io.open_item("task", task["id"], focus=False, where="link")
    nine = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=13)
    conn = connect(client)
    conn.execute("UPDATE sessions SET at = ? WHERE kind = 'task' AND ref = ? AND event = 'opened'",
                 (stamp(nine), task["id"]))
    sessions.record(conn, {"event": "started", "kind": "task", "ref": task["id"], "where": "cli"},
                    at=nine + timedelta(minutes=1))
    conn.commit()
    conn.close()

    # Act: at 22:00 the button, now "Bring forward", is pressed again; the session is recorded after that
    again = io.open_item("task", task["id"], focus=False, where="link")
    ended = client.post("/api/sessions", json={"event": "ended", "kind": "task", "ref": task["id"], "where": "cli",
                                               "needed": "judgement", "outcome": "done", "note": "Chose the wording"})

    # Assert
    assert again["created"] is False and ended.status_code == 201
    assert logged(client, "task", task["id"]) == [("opened", "link"), ("started", "cli"), ("ended", "cli")]
    conn = connect(client)
    folded = sessions.fold(sessions.rows(conn))
    conn.close()
    assert len(folded) == 1 and folded[0]["events"] == ["opened", "started", "ended"]
    assert folded[0]["ended"]["needed"] == "judgement"                 # the one session has its ending: not unrecorded


def test_a_tracker_that_will_not_log_the_opening_does_not_stop_the_session(client, io, monkeypatch, capsys):
    # Arrange
    task = make_task(client)
    answer = io.sp.call

    def no_log(method, path, body=None, timeout=20):
        if method == "POST" and path == "/api/sessions":
            raise io.sp.Refused(503, "busy")
        return answer(method, path, body, timeout)

    monkeypatch.setattr(io.sp, "call", no_log)

    # Act
    code = io.main(["open", "task", str(task["id"]), "--no-focus"])

    # Assert
    out = capsys.readouterr()
    assert code == 0 and json.loads(out.out)["created"] is True        # stdout is still exactly the JSON
    assert "did not log the session as opened" in out.err
    assert io.mac.herdr()["agents"][f"task-{task['id']}"]


def test_two_quick_clicks_start_one_session(client, io, monkeypatch):
    # Arrange
    task = make_task(client)
    brief = client.get("/api/sessions/brief", params={"kind": "task", "ref": task["id"]}).json()
    monkeypatch.setattr(io, "tracker_item", lambda kind, ref: brief)      # the test client is not shared by threads
    monkeypatch.setattr(io, "report", lambda found: True)
    opened = []
    monkeypatch.setattr(io, "log_opened", lambda kind, ref, where: opened.append((kind, ref, where)))
    results, errors = [], []

    def click():
        try:
            results.append(io.open_item("task", task["id"], focus=False))
        except Exception as error:      # noqa: BLE001
            errors.append(error)

    # Act
    threads = [threading.Thread(target=click) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)

    # Assert
    assert errors == []
    assert sorted(r["created"] for r in results) == [False, True]
    assert len(io.mac.herdr()["workspaces"]) == 1
    assert opened == [("task", task["id"], "cli")]                     # one session, logged once


@pytest.mark.parametrize("make, why", [
    (lambda c: ("task", make_task(c, owner="agent")["id"]), "not waiting for the owner"),        # Gaffer's
    (lambda c: ("task", make_task(c, lane="later")["id"]), "not waiting for the owner"),          # not in Now or Next
    (lambda c: ("task", make_task(c, lane="done")["id"]), "not waiting for the owner"),
    (lambda c: ("action", make_action(c, status="running", risk="auto")["id"]), "not waiting for the owner"),
    (lambda c: ("action", spend_request(c)["id"]), "not waiting for the owner"),                  # money: one click instead
    (lambda c: ("task", 99999), "not on the tracker"),
])
def test_an_item_that_is_not_a_live_owner_item_is_refused_before_herdr_is_touched(client, io, monkeypatch, make, why):
    # Arrange
    monkeypatch.setattr(config, "OWNER_KEY", "a-key")                    # so the owner can ask for a launch budget
    kind, ref = make(client)

    # Act
    with pytest.raises(io.Refusal) as refused:
        io.open_item(kind, ref)

    # Assert
    assert why in str(refused.value)
    assert io.mac.calls() == [] and io.mac.osascript == []


def test_a_link_cannot_be_checked_away_from_the_tracker_so_nothing_opens(client, io, monkeypatch):
    # Arrange
    task = make_task(client)

    def unreachable(*args, **kwargs):
        raise io.sp.Unreachable("could not reach the tracker")

    monkeypatch.setattr(io.sp, "call", unreachable)

    # Act
    with pytest.raises(io.Refusal) as refused:
        io.open_item("task", task["id"])

    # Assert
    assert "cannot check task" in str(refused.value)
    assert io.mac.calls() == []


def test_the_link_handler_refuses_a_bad_link_out_loud_without_touching_anything(io, capsys):
    # Act
    code = io.main(["open-url", "sideprojects-item://open?kind=task&id=313&cwd=/Users/you/dev/dayjob"])

    # Assert
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["refused"] is True
    assert io.mac.calls() == []
    assert len(io.mac.osascript) == 1 and "display notification" in io.mac.osascript[0]


def test_the_link_handler_opens_a_good_link(client, io, capsys):
    # Arrange
    action = make_action(client)

    # Act
    code = io.main(["open-url", sessions.item_url("action", action["id"])])

    # Assert
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["created"] is True and out["agent"] == f"action-{action['id']}"
    assert io.mac.herdr()["typed"]["w1:p1"] == f"/sideproject work action {action['id']}"


def test_an_dayjob_project_opens_in_the_trackers_folder(client, io):
    # Arrange
    client.patch("/api/projects/pailpal", json={"local_path": "/Users/you/dev/dayjob/secret-work"})
    task = make_task(client)

    # Act
    opened = io.open_item("task", task["id"], focus=False)

    # Assert
    assert opened["cwd"] == TRACKER
    assert [w["cwd"] for w in io.mac.herdr()["workspaces"].values()] == [TRACKER]


def test_the_label_and_session_name_keep_only_plain_characters(client, io):
    # Arrange
    task = make_task(client, title='Fix "the" `bin` page; $(rm -rf ~) & more\nnow ' + "x" * 80)

    # Act
    io.open_item("task", task["id"], focus=False)

    # Assert
    label = next(iter(io.mac.herdr()["workspaces"].values()))["label"]
    assert label.startswith(f"task-{task['id']} Fix the bin page (rm -rf ) & more now x")
    assert not set(label) & set('"`$;\\\n~')
    assert len(label) <= len(f"task-{task['id']} ") + 60


def test_a_startup_question_holds_the_prompt_until_claudes_input_box_shows(client, io):
    # Arrange
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(start_screen="2 new MCP servers found in .mcp.json\nEnter to confirm"))

    # Act
    opened = io.open_item("task", task["id"], focus=False)
    before = io.wait_for_prompt(name, 0)
    io.mac.change(lambda st: st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}))    # the owner answered it
    typed = io.wait_for_prompt(name, 0)
    again = io.wait_for_prompt(name, 0)

    # Assert
    assert opened["prompt_pending"] is True
    assert io.mac.spawned[0][0][-2:] == ["type-prompt", name]          # a waiter types it when the box shows
    assert before is False and typed is True and again is False
    assert io.mac.herdr()["typed"] == {"w1:p1": f"/sideproject work task {task['id']}"}    # once


def test_herdr_failing_a_start_blocked_on_a_question_is_still_one_started_session_with_the_prompt_held(client, io):
    # Arrange: the real herdr 0.9.0 answers `agent start` with agent_not_ready when Claude opens on its "trust this
    # folder" question, and keeps the agent, blocked (seen at the deploy check on task 313, 23 Nov 2026)
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(start_blocked=True))

    # Act
    opened = io.open_item("task", task["id"], focus=False)
    before = io.wait_for_prompt(name, 0)
    io.mac.change(lambda st: st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}))    # the owner answered it
    typed = io.wait_for_prompt(name, 0)

    # Assert
    herdr = io.mac.herdr()
    assert opened["created"] is True and opened["prompt_pending"] is True and opened["status"] == "blocked"
    assert list(herdr["workspaces"]) == ["w1"] and "closed" not in herdr          # the session is kept, not closed
    assert io.mac.spawned[0][0][-2:] == ["type-prompt", name]
    assert before is False and typed is True
    assert herdr["typed"] == {"w1:p1": f"/sideproject work task {task['id']}"}              # once, after the answer
    assert logged(client, "task", task["id"]) == [("opened", "cli")]
    assert task_link(client, task["id"])["live"]["status"] == "blocked"


def test_opening_again_while_claude_waits_on_its_question_brings_that_session_forward(client, io):
    # Arrange
    task = make_task(client)
    io.mac.change(lambda st: st.update(start_blocked=True))
    io.open_item("task", task["id"], focus=False)

    # Act
    again = io.open_item("task", task["id"], focus=False)

    # Assert
    assert again["created"] is False and again["workspace"] == "w1"
    assert io.mac.herdr()["started"] == 1 and list(io.mac.herdr()["workspaces"]) == ["w1"]


def test_a_not_ready_start_with_no_agent_left_in_the_pane_is_a_failed_start(client, io):
    # Arrange: agent_not_ready, and herdr has no such agent (Claude did not start)
    task = make_task(client)
    io.mac.change(lambda st: st.update(fail_start=True))

    # Act
    with pytest.raises(io.HerdrError):
        io.open_item("task", task["id"], focus=False)

    # Assert
    assert ["agent", "get", f"task-{task['id']}"] in io.mac.calls()
    assert io.mac.herdr()["workspaces"] == {} and io.load_state() == {}
    assert logged(client, "task", task["id"]) == []


def test_status_types_a_pending_prompt_once_the_input_box_shows(client, io):
    # Arrange
    task = make_task(client)
    io.mac.change(lambda st: st.update(start_screen="Do you trust the files in this folder?\nEnter to confirm"))
    io.open_item("task", task["id"], focus=False)
    io.mac.change(lambda st: st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}))

    # Act
    found = io.status(push=False)
    io.status(push=False)

    # Assert
    assert found[f"task-{task['id']}"]["prompt_pending"] is False
    assert io.mac.herdr()["typed"] == {"w1:p1": f"/sideproject work task {task['id']}"}


def test_a_prompt_held_back_past_the_waiters_time_is_dropped_not_typed_into_owners_input(client, io):
    # Arrange: Claude opened on a question; the owner answered it long after the waiter gave up, and is typing their own words
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(start_screen="Do you trust the files in this folder?\nEnter to confirm"))
    io.open_item("task", task["id"], focus=False)
    st = io.load_state()
    st[name]["started_at"] = stamp(datetime.now(timezone.utc) - timedelta(minutes=10))
    io.save_state(st)
    io.mac.change(lambda st: st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}))

    # Act
    found = io.status(push=False)
    waited = io.wait_for_prompt(name, 0)

    # Assert
    assert found[name]["prompt_pending"] is False and waited is False
    assert io.mac.herdr()["typed"] == {}                               # never typed
    assert io.load_state()[name]["prompt_pending"] is False


def test_the_waiter_drops_a_prompt_whose_time_is_up_and_stops(client, io):
    # Arrange
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(start_screen="2 new MCP servers found in .mcp.json\nEnter to confirm"))
    io.open_item("task", task["id"], focus=False)
    st = io.load_state()
    st[name]["started_at"] = stamp(datetime.now(timezone.utc) - timedelta(hours=2))
    io.save_state(st)
    io.mac.change(lambda st: st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}))

    # Act
    waited = io.wait_for_prompt(name, 60)                               # returns at once: nothing left to wait for

    # Assert
    assert waited is False
    assert io.load_state()[name]["prompt_pending"] is False and io.mac.herdr()["typed"] == {}


def test_status_still_reports_when_the_pane_will_not_take_the_prompt(client, io):
    # Arrange: a prompt is pending, the input box shows, and typing into the pane fails (it has just closed)
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(start_screen="Do you trust the files in this folder?\nEnter to confirm"))
    io.open_item("task", task["id"], focus=False)
    client.put("/api/sessions/live", json={"sessions": []})            # the tracker has forgotten it
    io.mac.change(lambda st: (st["screens"].update({"w1:p1": "> \n  ? for shortcuts\n"}), st.update(fail_send=True)))

    # Act
    found = io.status()

    # Assert
    assert found[name]["prompt_pending"] is True                       # left for the next run or the waiter
    assert io.load_state()[name]["prompt_pending"] is True
    assert task_link(client, task["id"])["live"] is not None           # reported all the same
    assert io.mac.herdr()["typed"] == {}


def test_a_start_whose_prompt_cannot_be_typed_leaves_it_to_the_waiter(client, io):
    # Arrange
    task = make_task(client)
    name = f"task-{task['id']}"
    io.mac.change(lambda st: st.update(fail_send=True))

    # Act
    opened = io.open_item("task", task["id"], focus=False)

    # Assert
    assert opened["created"] is True and opened["prompt_pending"] is True
    assert io.mac.spawned[0][0][-2:] == ["type-prompt", name]
    assert io.load_state()[name]["pane"] == "w1:p1"                    # the session is known: not lost to the error


def test_a_failed_start_leaves_no_workspace_behind(client, io):
    # Arrange
    task = make_task(client)
    io.mac.change(lambda st: st.update(fail_start=True))

    # Act
    with pytest.raises(io.HerdrError):
        io.open_item("task", task["id"], focus=False)

    # Assert
    herdr = io.mac.herdr()
    assert herdr["workspaces"] == {} and herdr["closed"] == ["w1"]
    assert io.load_state() == {}


def test_an_item_whose_claude_was_quit_gets_a_fresh_session_in_place_of_the_old(client, io):
    # Arrange
    task = make_task(client)
    name = f"task-{task['id']}"
    io.open_item("task", task["id"], focus=False)
    io.mac.change(lambda st: st["agents"].pop(name))                    # Claude quit; its shell is left

    # Act
    opened = io.open_item("task", task["id"], focus=False)

    # Assert
    herdr = io.mac.herdr()
    assert opened["created"] is True
    assert herdr["closed"] == ["w1"] and list(herdr["workspaces"]) == ["w2"]


# ---- what runs, reported to the tracker ----

def test_status_lists_the_item_sessions_reports_them_and_forgets_ended_ones(client, io):
    # Arrange
    task = make_task(client)
    action = make_action(client)
    io.open_item("task", task["id"], focus=False)
    io.open_item("action", action["id"], focus=False)
    io.mac.change(lambda st: st["agents"].update(
        {"bt-595": {"name": "bt-595", "agent_status": "idle", "pane_id": "w9:p1", "workspace_id": "w9"},
         "reviewer": {"name": "reviewer", "agent_status": "idle", "pane_id": "w8:p1", "workspace_id": "w8"}}))
    io.mac.change(lambda st: (st["agents"].pop(f"task-{task['id']}"), st["workspaces"].pop("w1")))

    # Act
    found = io.status()

    # Assert
    assert list(found) == [f"action-{action['id']}"]
    assert found[f"action-{action['id']}"]["remote_url"] == "https://claude.ai/code/session_01Fake2"
    assert list(io.load_state()) == [f"action-{action['id']}"]
    reported = client.get("/api/sessions/live").json()["live"]
    assert [(s["kind"], s["ref"]) for s in reported] == [("action", action["id"])]
    assert task_link(client, task["id"])["live"] is None


def test_when_herdr_does_not_answer_nothing_is_reported(client, io):
    # Arrange
    task = make_task(client)
    io.open_item("task", task["id"], focus=False)
    io.mac.change(lambda st: st.update(running=False))

    # Act
    found = io.status()

    # Assert
    assert found == {}
    assert task_link(client, task["id"])["live"]["remote_url"]          # the last report stands
    assert list(io.load_state()) == [f"task-{task['id']}"]


def test_the_server_is_asked_for_through_its_launchd_job_when_it_is_down(io, monkeypatch):
    # Arrange
    monkeypatch.setattr(io, "SERVER_JOB", "sideprojects-herdr")
    io.mac.change(lambda st: st.update(running=False))

    # Act
    with pytest.raises(io.HerdrError) as down:
        io.ensure_server(tries=2, pause=0)

    # Assert
    assert "(job sideprojects-herdr)" in str(down.value)
    assert io.mac.kickstarts == 1


# ---- finishing ----

def test_finish_closes_the_items_own_workspace_after_the_delay_and_the_tracker_stops_showing_it(client, io):
    # Arrange
    task = make_task(client)
    other = make_task(client, "Another of the owner's")
    io.open_item("task", task["id"], focus=False)
    io.open_item("task", other["id"], focus=False)

    # Act
    done = io.finish("task", task["id"])
    shown_after = task_link(client, task["id"])["live"]
    io.mac.run_spawned()

    # Assert
    args, env = io.mac.spawned[-1]
    assert args[:3] == ["/bin/sh", "-c", 'sleep "$1"; exec "$2" workspace close "$3"']
    assert args[4:] == ["20", str(FAKE), "w1"] and env["HERDR_SESSION"] == "sideprojects"
    assert done["closed"] is True and "20 seconds" in done["message"]
    assert shown_after is None                                          # not shown while it closes
    herdr = io.mac.herdr()
    assert list(herdr["workspaces"]) == ["w2"] and list(herdr["agents"]) == [f"task-{other['id']}"]
    assert task_link(client, other["id"])["live"] is not None


def test_opening_a_session_that_is_closing_is_refused(client, io):
    # Arrange
    task = make_task(client)
    io.open_item("task", task["id"], focus=False)
    io.finish("task", task["id"])

    # Act
    with pytest.raises(io.Refusal) as refused:
        io.open_item("task", task["id"], focus=False)

    # Assert
    assert "closing" in str(refused.value)
    assert len(io.mac.herdr()["workspaces"]) == 1


def test_finish_with_no_session_running_says_so(client, io):
    # Arrange
    task = make_task(client)

    # Act
    done = io.finish("task", task["id"])

    # Assert
    assert done["closed"] is False and "No session is running" in done["message"]
    assert io.mac.spawned == []


def test_finish_never_closes_a_workspace_not_labelled_as_the_items_own(client, io):
    # Arrange
    task = make_task(client)
    io.open_item("task", task["id"], focus=False)
    io.mac.change(lambda st: st["workspaces"]["w1"].update(label="the owner's own shell"))

    # Act
    with pytest.raises(io.HerdrError):
        io.finish("task", task["id"])

    # Assert
    assert io.mac.spawned == []


def test_finish_from_another_items_session_is_refused_and_closes_nothing(client, io, monkeypatch, capsys):
    # Arrange: task A's session runs finish with task B's id by mistake
    a, b = make_task(client, "Item A"), make_task(client, "Item B")
    io.open_item("task", a["id"], focus=False)
    io.open_item("task", b["id"], focus=False)
    monkeypatch.setenv("HERDR_SESSION", "sideprojects")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")                      # A's pane

    # Act
    code = io.main(["finish", "task", str(b["id"])])

    # Assert
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["refused"] is True and f"not the task-{b['id']} session" in out["error"]
    assert io.mac.spawned == []
    assert "closing_at" not in io.load_state()[f"task-{b['id']}"]
    assert task_link(client, b["id"])["live"] is not None


def test_finish_from_the_items_own_pane_closes_it(client, io, monkeypatch):
    # Arrange
    task = make_task(client)
    io.open_item("task", task["id"], focus=False)
    monkeypatch.setenv("HERDR_SESSION", "sideprojects")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")

    # Act
    done = io.finish("task", task["id"])

    # Assert
    assert done["closed"] is True and io.mac.spawned[-1][0][-1] == "w1"


@pytest.mark.parametrize("session, pane", [("sideprojects", "w2:p1"), ("tickets", "w1:p1")])
def test_force_closes_an_items_session_from_another_pane(client, io, monkeypatch, session, pane):
    # Arrange: run from another item's pane, or from a pane of another herdr session (its pane ids are its own)
    task = make_task(client)
    io.open_item("task", task["id"], focus=False)
    monkeypatch.setenv("HERDR_SESSION", session)
    monkeypatch.setenv("HERDR_PANE_ID", pane)
    with pytest.raises(io.Refusal):
        io.finish("task", task["id"])

    # Act
    done = io.finish("task", task["id"], force=True)

    # Assert
    assert done["closed"] is True and io.mac.spawned[-1][0][-1] == "w1"


# ---- the window ----

def test_bring_forward_attaches_a_new_iterm_window_only_when_none_shows_it(io):
    # Arrange
    io.mac.processes = ["/opt/homebrew/bin/herdr agent attach task-3130 --takeover",       # another item
                        "/opt/homebrew/bin/herdr agent attach task-31 --takeover"]

    # Act
    io.bring_forward("task-313")
    io.mac.processes.append("/opt/homebrew/bin/herdr agent attach task-313 --takeover")
    io.bring_forward("task-313")

    # Assert
    first, second = io.mac.osascript
    assert 'create window with default profile' in first
    assert "agent attach task-313 --takeover" in first and "read -r _" in first
    assert second == 'tell application "iTerm" to activate'


def osascript_held(monkeypatch):
    """subprocess.run as on the first click: osascript waits on macOS's "may control iTerm?" question past its timeout.
    Every other command (the fake herdr) runs as usual."""
    real = subprocess.run

    def run(args, *a, **kw):
        if args and args[0] == "/usr/bin/osascript":
            raise subprocess.TimeoutExpired(args, kw.get("timeout", 20))
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)


def test_an_osascript_that_times_out_is_reported_and_never_raises(monkeypatch, capsys):
    # Arrange
    item_open = load_item_open()
    osascript_held(monkeypatch)

    # Act
    item_open.run_osascript('tell application "iTerm" to activate')

    # Assert
    assert "did not finish in 20 s" in capsys.readouterr().err


def test_a_window_that_cannot_open_still_leaves_the_session_logged_and_reported(client, io, monkeypatch):
    # Arrange: the first click, with macOS holding the iTerm window on its permission question (seen at the deploy
    # check on task 313, 23 Nov 2026: the open stopped before logging and reporting the session it had started)
    task = make_task(client)
    monkeypatch.setattr(io, "run_osascript", load_item_open().run_osascript)     # the real one, not the recorder
    osascript_held(monkeypatch)

    # Act
    opened = io.open_item("task", task["id"], where="link")

    # Assert
    assert opened["created"] is True and list(io.mac.herdr()["workspaces"]) == ["w1"]
    assert logged(client, "task", task["id"]) == [("opened", "link")]
    assert task_link(client, task["id"])["live"]["remote_url"] == "https://claude.ai/code/session_01Fake1"


def test_applescript_strings_cannot_be_broken_out_of():
    # Arrange
    item_open = load_item_open()

    # Act
    quoted = item_open.applescript_string('say "hi" \\ end tell')

    # Assert
    assert quoted == '"say \\"hi\\" \\\\ end tell"'


# ---- the command line ----

def test_the_command_line_prints_json_and_refuses_with_exit_1(io, capsys):
    # Act
    bad_kind = io.main(["finish", "task", "abc"])
    out = json.loads(capsys.readouterr().out)

    # Assert
    assert bad_kind == 1 and out["refused"] is True and "not an item id" in out["error"]


def test_it_runs_under_the_macs_own_python():
    # Arrange
    if not Path(SYSTEM_PYTHON).exists():
        pytest.skip("no system Python here")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import item_open; "
            "print(item_open.parse_url('sideprojects-item://open?kind=task&id=313'))")

    # Act
    parsed = subprocess.run([SYSTEM_PYTHON, "-c", code, str(SCRIPTS)], capture_output=True, text=True, timeout=60,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    helped = subprocess.run([SYSTEM_PYTHON, str(SCRIPTS / "item_open.py"), "--help"], capture_output=True, text=True,
                            timeout=60, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    # Assert
    assert parsed.returncode == 0, parsed.stderr
    assert parsed.stdout.strip() == "('task', 313)"
    assert helped.returncode == 0 and "open-url" in helped.stdout


# ---- the handler app (tools/item-handler/build.sh): built and registered only by the deploy step ----

BUILD = ROOT / "tools" / "item-handler" / "build.sh"


def build(*args, home="/Users/you"):
    return subprocess.run(["/bin/bash", str(BUILD), *args], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "HOME": home})


def test_the_handler_claims_only_our_scheme_and_hands_the_link_on_quoted():
    # Act
    shown = build("--print", "--python", "/usr/bin/python3")

    # Assert
    assert shown.returncode == 0, shown.stderr
    out = shown.stdout
    assert "Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string sideprojects-item" in out
    assert "Add :CFBundleIdentifier string com.example.sideprojects-item" in out and "Add :LSUIElement bool true" in out
    assert 'quoted form of "/Users/you/.claude/skills/sideproject/scripts/item_open.py"' in out   # the live skill
    assert '" open-url " & quoted form of theURL' in out
    assert "sideprojects-item.log" in out and "dayjob" not in out.lower()


def test_the_handler_refuses_a_path_the_applescript_cannot_carry():
    # Act
    refused = build("--print", "--item-open", '/Users/you/x" & do shell script "rm')

    # Assert
    assert refused.returncode == 2 and "cannot carry safely" in refused.stderr


@pytest.mark.parametrize("option", ["--python", "--item-open", "--dest"])
def test_the_handler_refuses_an_ampersand_which_sed_would_swap_for_the_token(option):
    # Act
    refused = build("--print", option, "/Users/you/R&D/item_open.py")

    # Assert
    assert refused.returncode == 2 and "cannot carry safely" in refused.stderr
    assert "@PYTHON@" not in refused.stdout and "@ITEM_OPEN@" not in refused.stdout


def test_the_handler_compiles():
    # Arrange
    if not Path("/usr/bin/osacompile").exists():
        pytest.skip("no osacompile here")

    # Act
    checked = build("--check")

    # Assert
    assert checked.returncode == 0, checked.stderr
    assert checked.stdout.startswith("ok: the handler compiles")


def test_the_handler_builds_into_a_folder_with_our_scheme_and_bundle_id(tmp_path):
    # Arrange: a whole build, as the deploy step runs it, but into a scratch folder and not registered. osacompile's
    # applet has no CFBundleIdentifier on current macOS: a build that only `Set` it stopped before the app existed.
    if not Path("/usr/bin/osacompile").exists() or not Path("/usr/bin/codesign").exists():
        pytest.skip("no osacompile or codesign here")
    import plistlib

    # Act
    built = build("--no-register", "--dest", str(tmp_path), "--item-open", str(SCRIPTS / "item_open.py"),
                  "--python", sys.executable)

    # Assert
    assert built.returncode == 0, built.stderr
    app = tmp_path / "Side Project Tracker Item.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "com.example.sideprojects-item"
    assert info["CFBundleURLTypes"] == [{"CFBundleURLName": "Side Project Tracker item session",
                                         "CFBundleURLSchemes": ["sideprojects-item"]}]
    assert info["LSUIElement"] is True
    assert "registered" not in built.stdout
    signed = subprocess.run(["/usr/bin/codesign", "--verify", str(app)], capture_output=True, text=True, timeout=60)
    assert signed.returncode == 0, signed.stderr
