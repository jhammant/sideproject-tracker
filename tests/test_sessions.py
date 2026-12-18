"""Open in Claude Code (23 Nov 2026): the links on the owner's tasks and on actions waiting for them, the session log
(POST /api/sessions and its rules), the summary card's week maths, the session-learning tasks and the owner brief's
`session_learnings`, the skill's brief, and the CLI's `sp work start|end` against the real app."""
import importlib.util
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, sql  # noqa: E402,F401

from app import config  # noqa: E402
from app.logic import agent, sessions, spend  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OWNER = {"Sec-Fetch-Site": "same-origin"}
TRACKER = "/Users/you/dev/utilities/sideprojects"
PAILPAL = "/Users/you/dev/pailpal"            # the seed's "~/dev/pailpal", expanded


def utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_task(test_client, title="Write the council page", lane="now", owner="owner", project="pailpal", **extra):
    response = test_client.post("/api/tasks", json={"title": title, "lane": lane, "owner": owner,
                                                    **({"project": project} if project else {}), **extra})
    assert response.status_code == 201, response.text
    return response.json()


def make_action(test_client, title="Post the launch on Hacker News", risk="approval", status="proposed",
                project="pailpal", author="agent", **extra):
    response = test_client.post("/api/actions", json={"title": title, "risk": risk, "status": status,
                                                      "author": author, "kind": "launch", "detail": "The draft",
                                                      **({"project": project} if project else {}), **extra})
    assert response.status_code == 201, response.text
    return response.json()


def post_event(test_client, **body):
    return test_client.post("/api/sessions", json=body)


def ended(test_client, kind, ref, needed="judgement", outcome="done", note="Chose the wording", **extra):
    response = post_event(test_client, event="ended", kind=kind, ref=ref, needed=needed, outcome=outcome, note=note,
                          **extra)
    assert response.status_code == 201, response.text
    return response.json()


def put_event(test_client, kind, ref, event, at, **extra):
    """An event stored at a chosen time (the summary maths)."""
    conn = connect(test_client)
    try:
        sessions.record(conn, {"event": event, "kind": kind, "ref": ref, **extra}, at=utc(at))
        conn.commit()
    finally:
        conn.close()


# ---- the link ----

def test_the_link_names_only_the_item_and_keeps_claude_codes_own_link_as_the_fallback():
    # Arrange
    path = "/Users/you/dev/utilities/my tool"

    # Act
    made = sessions.link("task", 313, path)

    # Assert
    assert made["url"] == "sideprojects-item://open?kind=task&id=313"
    assert made["plain_url"].startswith("claude-cli://open?")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(made["plain_url"]).query)
    assert query == {"cwd": [path], "q": ["/sideproject work task 313"]}
    assert "+" not in made["plain_url"] and "%20" in made["plain_url"]   # quote, not quote_plus: spaces stay spaces
    assert "cwd=%2FUsers%2Fyou%2Fdev%2Futilities%2Fmy%20tool" in made["plain_url"]
    assert made == {"url": made["url"], "plain_url": made["plain_url"], "cwd": path,
                    "prompt": "/sideproject work task 313", "live": None}


@pytest.mark.parametrize("local_path, cwd", [
    ("/Users/you/dev/pailpal/pailpal", "/Users/you/dev/pailpal/pailpal"),
    ("~/dev/pailpal/pailpal", "/Users/you/dev/pailpal/pailpal"),
    ("/Users/you/dev/utilities/fixture-clay-index/", "/Users/you/dev/utilities/fixture-clay-index"),
    ("", TRACKER),                                                          # missing
    (None, TRACKER),
    ("pailpal", TRACKER),                                                 # not absolute
    ("/tmp/project", TRACKER),                                              # not under ~/dev
    ("/Users/you/dev", TRACKER),                                       # ~/dev itself is no project
    ("/Users/you/devious/x", TRACKER),                                 # a prefix is not a parent
    ("/Users/you/dev/dayjob", TRACKER),                               # dayjob work, never
    ("/Users/you/dev/dayjob/triage/build-watcher", TRACKER),
    ("/Users/you/dev/dayjob/triage", TRACKER),                        # the Mac's disk ignores case
    ("~/dev/dayjob/x", TRACKER),
    ("/Users/you/dev/utilities/../dayjob/x", TRACKER),                # no way round it with ..
    ("/Users/you/dev/utilities/x/../../..", TRACKER),
    ("/Users/you/dev/x\nrm -rf", TRACKER),                             # not a real-looking path
])
def test_the_folder_is_the_projects_own_under_dev_and_never_dayjob(local_path, cwd):
    # Act
    found = sessions.folder(local_path)

    # Assert
    assert found == cwd


def test_owners_tasks_in_now_and_next_link_and_nothing_else_does(client):
    # Arrange
    now = make_task(client, "Now, the owner's", lane="now")
    nxt = make_task(client, "Next, the owner's", lane="next")
    later = make_task(client, "Later, the owner's", lane="later")
    gaffers = make_task(client, "Now, Gaffer's", lane="now", owner="agent")
    done = make_task(client, "Done, the owner's", lane="done")
    portfolio = make_task(client, "Portfolio-wide", lane="now", project=None)

    # Act
    listed = {t["id"]: t for t in client.get("/api/tasks").json()["items"]}
    page = {t["id"]: t for t in client.get("/api/projects/pailpal").json()["tasks"]}

    # Assert
    assert listed[now["id"]]["open_in_claude"] == sessions.link("task", now["id"], PAILPAL)
    assert listed[nxt["id"]]["open_in_claude"]["prompt"] == f"/sideproject work task {nxt['id']}"
    assert listed[nxt["id"]]["open_in_claude"]["cwd"] == PAILPAL
    for t in (later, gaffers, done):
        assert listed[t["id"]]["open_in_claude"] is None
    assert listed[portfolio["id"]]["open_in_claude"]["cwd"] == TRACKER
    assert page[now["id"]]["open_in_claude"] == listed[now["id"]]["open_in_claude"]
    assert now["open_in_claude"] is not None                            # the POST answer carries it too


def test_a_project_under_dayjob_gets_the_trackers_folder(client):
    # Arrange
    client.patch("/api/projects/pailpal", json={"local_path": "/Users/you/dev/dayjob/secret-work"})
    task = make_task(client)
    action = make_action(client)

    # Act
    task_link = client.get("/api/tasks").json()["items"]
    action_link = client.get("/api/actions", params={"status": "proposed"}).json()["actions"]

    # Assert
    assert next(t for t in task_link if t["id"] == task["id"])["open_in_claude"]["cwd"] == TRACKER
    assert next(a for a in action_link if a["id"] == action["id"])["open_in_claude"]["cwd"] == TRACKER


def test_actions_waiting_for_owner_link_and_others_do_not(client):
    # Arrange
    waiting = make_action(client)
    auto = make_action(client, "Fix the sitemap", risk="auto", status="running")
    client.patch("/api/projects/minigame", json={"agent_mode": "propose", "local_path": "~/dev/games/minigame"})
    proposes = make_action(client, "Retitle the home page", risk="auto", project="minigame")

    # Act
    found = {a["id"]: a for a in client.get("/api/actions").json()["actions"]}

    # Assert
    assert found[waiting["id"]]["open_in_claude"] == sessions.link("action", waiting["id"], PAILPAL)
    assert found[waiting["id"]]["open_in_claude"]["prompt"] == f"/sideproject work action {waiting['id']}"
    assert found[auto["id"]]["open_in_claude"] is None
    assert found[proposes["id"]]["risk"] == "approval"              # Gaffer only proposes there: it waits for the owner
    assert found[proposes["id"]]["open_in_claude"]["cwd"] == "/Users/you/dev/games/minigame"
    assert waiting["open_in_claude"] is not None                     # the POST answer carries it too


def test_a_decided_action_loses_its_link(client):
    # Arrange
    waiting = make_action(client)

    # Act
    rejected = client.post(f"/api/actions/{waiting['id']}/reject", json={}).json()

    # Assert
    assert rejected["open_in_claude"] is None


def test_money_approvals_get_no_link(client, monkeypatch):
    # Arrange
    monkeypatch.setattr(config, "OWNER_KEY", "a-key")
    envelope = client.put("/api/projects/pailpal/spend/envelope",
                          json={"launch_budget_gbp": 50, "max_drawdown_gbp": 20, "author": "owner"}).json()["action"]
    caps = client.put("/api/spend/settings", json={"portfolio_max_drawdown_gbp": 100, "portfolio_monthly_cap_gbp": 50,
                                                   "author": "owner"}).json()["action"]
    limits = client.put("/api/spend/limits", json={"site_budget_max_gbp": 60, "site_budgets_total_max_gbp": 200,
                                                   "trial_max_gbp": 25, "owner_enable_max_stage": 1,
                                                   "expires_on": "2027-01-31", "author": "owner"}, headers=OWNER)
    assert limits.status_code == 202, limits.text

    # Act
    found = {a["id"]: a for a in client.get("/api/actions", params={"status": "proposed"}).json()["actions"]}

    # Assert
    assert sessions.NO_LINK_KINDS == (spend.ACTION_KIND,)
    for made in (envelope, caps, limits.json()["action"]):
        assert found[made["id"]]["kind"] == "spend" and found[made["id"]]["risk"] == "approval"
        assert found[made["id"]]["open_in_claude"] is None


def test_the_owner_brief_links_what_waits_for_owner(client):
    # Arrange
    client.patch("/api/projects/pailpal/owner", json={"level": 2, "author": "owner"})     # an owner request
    task = make_task(client, lane="next")
    later = make_task(client, "Someday", lane="later")

    # Act
    brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    approvals = brief["waiting_for_owner"]["approvals"]
    assert approvals and all(a["open_in_claude"]["cwd"] == PAILPAL for a in approvals)
    tasks = {t["id"]: t for t in brief["waiting_for_owner"]["tasks"]}
    assert tasks[task["id"]]["open_in_claude"]["prompt"] == f"/sideproject work task {task['id']}"
    assert tasks[later["id"]]["open_in_claude"] is None


# ---- the log: POST /api/sessions ----

def test_opening_logs_the_item_and_its_project(client):
    # Arrange
    task = make_task(client)

    # Act
    response = post_event(client, event="opened", kind="task", ref=task["id"], where="plan")

    # Assert
    assert response.status_code == 201, response.text
    row = response.json()
    assert (row["event"], row["kind"], row["ref"], row["where"]) == ("opened", "task", task["id"], "plan")
    assert row["project"] == "pailpal" and row["title"] == task["title"]
    assert row["needed"] == "" and row["minutes"] is None and row["learning_task"] is None
    assert client.get("/api/sessions", params={"project": "pailpal"}).json()["sessions"][0]["id"] == row["id"]


@pytest.mark.parametrize("body, problem", [
    ({"event": "closed"}, "event"),
    ({"kind": "ticket"}, "kind"),
    ({"ref": 0}, "ref"),
    ({"where": "somewhere"}, "where"),
    ({"surprise": 1}, "surprise"),
    ({"event": "ended"}, "needs `needed` and `outcome`"),
    ({"event": "ended", "needed": "judgement"}, "needs `needed` and `outcome`"),
    ({"event": "ended", "needed": "access", "outcome": "done"}, "needs a fix"),
    ({"event": "ended", "needed": "agent", "outcome": "done", "fix": "   "}, "needs a fix"),
    ({"event": "ended", "needed": "lazy", "outcome": "done"}, "needed"),
    ({"event": "ended", "needed": "hands", "outcome": "finished"}, "outcome"),
    ({"event": "ended", "needed": "hands", "outcome": "done", "minutes": -1}, "minutes"),
    ({"event": "opened", "needed": "hands"}, "only an ended session"),
    ({"event": "started", "minutes": 4}, "only an ended session"),
    ({"event": "ended", "needed": "hands", "outcome": "done", "fix_owner": "owner"}, "give the fix too"),
])
def test_a_bad_event_is_refused(client, body, problem):
    # Arrange
    task = make_task(client)
    sent = {"event": "opened", "kind": "task", "ref": task["id"], **body}

    # Act
    response = post_event(client, **sent)

    # Assert
    assert response.status_code == 422, response.text
    assert problem in response.text
    assert sql(client, "SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 0


def test_an_id_too_big_for_the_database_is_refused_not_a_server_error(client):
    # Arrange
    huge = 2**70

    # Act
    posted = post_event(client, event="opened", kind="task", ref=huge)
    briefed = client.get("/api/sessions/brief", params={"kind": "task", "ref": huge})
    largest = client.get("/api/sessions/brief", params={"kind": "task", "ref": 2**63 - 1})

    # Assert
    assert posted.status_code == 422 and "ref" in posted.text
    assert briefed.status_code == 422
    assert largest.status_code == 404                                   # the largest id is checked, and not there


def test_an_event_for_an_item_that_is_not_there_is_refused(client):
    # Act
    response = post_event(client, event="opened", kind="action", ref=99999)

    # Assert
    assert response.status_code == 422
    assert "no action with the id 99999" in response.json()["detail"]


def test_another_site_cannot_write_to_the_log(client):
    # Arrange
    task = make_task(client)

    # Act
    response = client.post("/api/sessions", json={"event": "opened", "kind": "task", "ref": task["id"]},
                           headers={"Sec-Fetch-Site": "cross-site"})

    # Assert
    assert response.status_code == 403


def test_an_ending_counts_the_minutes_from_the_start_when_none_are_given(client):
    # Arrange
    task = make_task(client)
    start = datetime.now(timezone.utc) - timedelta(minutes=25)
    put_event(client, "task", task["id"], "started", stamp(start), where="cli")

    # Act
    row = ended(client, "task", task["id"])

    # Assert
    assert row["minutes"] in (25, 26)


def test_an_ending_with_no_believable_start_has_no_minutes(client):
    # Arrange
    task = make_task(client)
    put_event(client, "task", task["id"], "started", stamp(datetime.now(timezone.utc) - timedelta(days=2)))

    # Act
    row = ended(client, "task", task["id"])

    # Assert
    assert row["minutes"] is None


def test_given_minutes_win(client):
    # Arrange
    task = make_task(client)
    put_event(client, "task", task["id"], "started", stamp(datetime.now(timezone.utc) - timedelta(minutes=50)))

    # Act
    row = ended(client, "task", task["id"], minutes=12)

    # Assert
    assert row["minutes"] == 12


# ---- session-learning tasks ----

def test_an_agent_ending_files_a_learning_task_for_gaffer(client):
    # Arrange
    action = make_action(client)

    # Act
    row = ended(client, "action", action["id"], needed="agent", outcome="done",
                note="It only needed the draft rewording", fix="Reword drafts to the house style before asking")

    # Assert
    learning = row["learning_task"]
    assert learning["title"] == "Session learning: Reword drafts to the house style before asking"
    task = sql(client, "SELECT * FROM tasks WHERE id = ?", (learning["id"],))[0]
    assert (task["lane"], task["owner"], task["project_id"]) == ("next", "agent",
                                                                 sql(client, "SELECT id FROM projects WHERE slug = 'pailpal'")[0]["id"])
    assert f"action #{action['id']}" in task["detail"] and "an agent could have done it alone" in task["detail"]


@pytest.mark.parametrize("fix, owner", [
    ("Give Gaffer read access to Search Console", "agent"),
    ("the owner to add the Stripe key to the runner", "owner"),
    ("Needs their key for the dashboard", "owner"),
    ("Sign in to App Store Connect once to accept the terms", "owner"),
    ("Stop parking wording choices on the owner: follow the house style", "agent"),
    ("Draft it without asking the owner first", "agent"),
])
def test_a_fix_only_owner_can_do_is_his(client, fix, owner):
    # Arrange
    task = make_task(client)

    # Act
    row = ended(client, "task", task["id"], needed="access", fix=fix)

    # Assert
    assert row["learning_task"]["owner"] == owner


def test_the_caller_can_say_who_the_fix_is_for(client):
    # Arrange
    task = make_task(client)

    # Act
    row = ended(client, "task", task["id"], needed="access", fix="the owner to do it, but Gaffer can script it",
                fix_owner="agent")

    # Assert
    assert row["learning_task"]["owner"] == "agent"


def test_a_project_where_gaffer_is_off_gives_the_fix_to_owner(client):
    # Arrange
    client.patch("/api/projects/pailpal", json={"agent_mode": "off"})
    task = make_task(client)

    # Act
    row = ended(client, "task", task["id"], needed="agent", fix="Write the brief better")

    # Assert
    assert row["learning_task"]["owner"] == "owner"


def test_the_same_fix_twice_reuses_the_open_task(client):
    # Arrange
    first, second = make_task(client, "One"), make_task(client, "Two")
    filed = ended(client, "task", first["id"], needed="agent", fix="Park fewer tasks on the owner")

    # Act
    again = ended(client, "task", second["id"], needed="agent", fix="Park  fewer tasks on the owner")

    # Assert
    assert again["learning_task"]["id"] == filed["learning_task"]["id"]
    assert sql(client, "SELECT COUNT(*) AS n FROM tasks WHERE title LIKE 'Session learning:%'")[0]["n"] == 1


def test_hands_secret_and_judgement_file_nothing(client):
    # Arrange
    task = make_task(client)

    # Act
    rows = [ended(client, "task", task["id"], needed=n) for n in ("hands", "secret", "judgement")]

    # Assert
    assert all(r["learning_task"] is None for r in rows)
    assert sql(client, "SELECT COUNT(*) AS n FROM tasks WHERE title LIKE 'Session learning:%'")[0]["n"] == 0


def test_the_owner_brief_carries_the_last_five_learnings_and_the_count(client):
    # Arrange
    task = make_task(client)
    for n in range(7):                                  # eight sessions, each started by the skill and then ended
        post_event(client, event="started", kind="task", ref=task["id"], where="cli")
        ended(client, "task", task["id"], needed="agent" if n % 2 else "access", fix=f"Fix number {n}")
    post_event(client, event="started", kind="task", ref=task["id"], where="cli")
    ended(client, "task", task["id"], needed="judgement")
    other = make_task(client, "Elsewhere", project="minigame")
    ended(client, "task", other["id"], needed="agent", fix="Not this site's")

    # Act
    brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    learned = brief["session_learnings"]
    assert [x["fix"] for x in learned] == [f"Fix number {n}" for n in (6, 5, 4, 3, 2)]
    filed = sql(client, "SELECT id FROM tasks WHERE title = 'Session learning: Fix number 6'")[0]["id"]
    assert learned[0]["task"] == {"id": filed, "lane": "next", "owner": "agent"}     # its title is the fix again
    assert learned[0]["needed"] == "access" and learned[0]["kind"] == "task" and learned[0]["ref"] == task["id"]
    line = brief["sessions_with_owner"]
    assert line["this_week"] == 8 and line["last_week"] == 0
    assert line["avoidable_this_week"] == 7 and line["learning_tasks_open"] == 7


def test_the_session_keys_come_straight_after_the_budget_in_the_owner_brief(client):
    # Act
    keys = list(client.get("/api/projects/pailpal/owner").json())

    # Assert
    at = keys.index("budget")
    assert keys[at + 1: at + 3] == ["sessions_with_owner", "session_learnings"]
    assert keys.index("session_learnings") < keys.index("funnel") < keys.index("waiting_for_owner")


def load_runner():
    """agent/run.py (the runner that hands Gaffer its brief), loaded once under its own name."""
    name = "sp_runner_for_sessions"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "agent" / "run.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module                      # its dataclasses look their module up while it loads
        spec.loader.exec_module(module)
    return sys.modules[name]


def test_gaffer_still_reads_the_learnings_when_the_brief_is_cut(client):
    # Arrange: a long approval waiting for the owner (on the live PailPal brief one runs to 6,500 characters), several
    # tasks, and a learning
    make_action(client, "A long proposal", detail="Draft: " + "word " * 3000)
    for n in range(4):
        make_task(client, f"the owner's task {n}", lane="next")
    task = make_task(client)
    ended(client, "task", task["id"], needed="agent", fix="Write the council intro without asking")
    brief = client.get("/api/projects/pailpal/owner").json()
    runner = load_runner()

    # Act
    shown = runner.brief_json(brief, "pailpal")

    # Assert
    assert "(cut here: read the rest with GET /api/projects/pailpal/owner)" in shown
    assert '"session_learnings"' in shown and "Write the council intro without asking" in shown
    assert '"sessions_with_owner"' in shown
    assert "claude-cli://" not in shown and "sideprojects-item://" not in shown and '"open_in_claude"' not in shown


def test_a_learnings_long_note_is_cut_in_the_brief_and_kept_whole_in_the_log(client):
    # Arrange
    task = make_task(client)
    note = "Long story. " * 160                                             # 1,920 characters
    ended(client, "task", task["id"], needed="agent", fix="Brief it better", note=note)

    # Act
    learned = client.get("/api/projects/pailpal/owner").json()["session_learnings"]

    # Assert
    assert len(learned[0]["note"]) == sessions.LEARNING_NOTE_CHARS and learned[0]["note"].endswith("…")
    assert learned[0]["fix"] == "Brief it better"
    assert client.get("/api/sessions").json()["sessions"][0]["note"] == note.strip()


def test_an_ending_repeated_is_one_learning_and_one_fix(client):
    # Arrange
    task = make_task(client)
    first = ended(client, "task", task["id"], needed="agent", fix="Brief it better")

    # Act
    again = ended(client, "task", task["id"], needed="agent", fix="Brief it better")

    # Assert
    assert again["learning_task"]["id"] == first["learning_task"]["id"]
    assert len(client.get("/api/projects/pailpal/owner").json()["session_learnings"]) == 1
    assert len(client.get("/api/sessions/summary").json()["fixes"]) == 1


# ---- the card: GET /api/sessions/summary ----

def test_the_summary_splits_the_weeks_at_monday_midnight_utc(client):
    # Arrange
    a, b, c = make_task(client, "A"), make_task(client, "B"), make_task(client, "C")
    put_event(client, "task", a["id"], "opened", "2026-11-22T23:59:59Z")             # Sunday: last week
    put_event(client, "task", a["id"], "ended", "2026-11-23T00:10:00Z", needed="hands", outcome="done", minutes=10)
    put_event(client, "task", b["id"], "opened", "2026-11-23T00:00:00Z")             # Monday 00:00: this week
    put_event(client, "task", b["id"], "started", "2026-11-23T00:01:00Z")            # the same session
    put_event(client, "task", b["id"], "ended", "2026-11-23T00:31:00Z", needed="agent", outcome="done", minutes=30,
              fix="Brief it better")
    put_event(client, "task", c["id"], "opened", "2026-11-15T23:59:59Z")             # two weeks back: neither
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-25T12:00:00Z"))
    conn.close()

    # Assert
    assert found["week_from"] == "2026-11-23" and found["last_week_from"] == "2026-11-16"
    assert found["this_week"] == {"sessions": 1, "ended": 1, "minutes": 30,
                                  "needed": {"hands": 0, "secret": 0, "judgement": 0, "access": 0, "agent": 1},
                                  "avoidable": 1}
    assert found["last_week"]["sessions"] == 1 and found["last_week"]["minutes"] == 10
    assert found["last_week"]["needed"]["hands"] == 1 and found["last_week"]["avoidable"] == 0
    assert [f["fix"] for f in found["fixes"]] == ["Brief it better"]
    assert [t["title"] for t in found["learning_tasks_open"]] == ["Session learning: Brief it better"]


def test_a_week_on_a_sunday_still_starts_on_monday(client):
    # Arrange
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-29T23:59:59Z"))
    conn.close()

    # Assert
    assert found["week_from"] == "2026-11-23"


def test_presses_far_apart_are_two_sessions_and_an_old_one_with_no_ending_is_unrecorded(client):
    # Arrange
    task = make_task(client)
    put_event(client, "task", task["id"], "opened", "2026-11-23T08:00:00Z")
    put_event(client, "task", task["id"], "opened", "2026-11-24T09:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-24T09:20:00Z", needed="judgement", outcome="partial",
              minutes=20)
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-25T12:00:00Z"))
    conn.close()

    # Assert
    assert found["this_week"]["sessions"] == 2 and found["this_week"]["ended"] == 1
    assert [u["at"] for u in found["unrecorded"]] == ["2026-11-23T08:00:00Z"]
    assert found["recent"][0]["needed"] == "judgement" and found["recent"][1]["open"] is True


def test_an_ending_sent_twice_is_one_session_and_the_later_one_counts(client):
    # Arrange: opened once, ended, then `sp work end` again (a queued ending sent late, or run twice)
    task = make_task(client)
    put_event(client, "task", task["id"], "opened", "2026-11-23T09:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:05:00Z", needed="hands", outcome="partial",
              minutes=5)
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:40:00Z", needed="judgement", outcome="done")
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-24T12:00:00Z"))
    conn.close()

    # Assert
    assert found["this_week"]["sessions"] == 1 and found["this_week"]["ended"] == 1
    assert found["this_week"]["minutes"] == 5                       # the later ending had none: the earlier minutes
    assert found["this_week"]["needed"]["judgement"] == 1 and found["this_week"]["needed"]["hands"] == 0
    assert [(r["needed"], r["outcome"]) for r in found["recent"]] == [("judgement", "done")]


def test_a_later_ending_with_its_own_minutes_keeps_them(client):
    # Arrange
    task = make_task(client)
    put_event(client, "task", task["id"], "started", "2026-11-23T09:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:05:00Z", needed="hands", outcome="done", minutes=5)
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:06:00Z", needed="hands", outcome="done", minutes=8)
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-24T12:00:00Z"))
    conn.close()

    # Assert
    assert found["this_week"]["sessions"] == 1 and found["this_week"]["minutes"] == 8


def test_an_ending_long_after_the_last_one_is_a_session_of_its_own(client):
    # Arrange: a session, then a day later one run by hand with no start
    task = make_task(client)
    put_event(client, "task", task["id"], "opened", "2026-11-23T09:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:05:00Z", needed="hands", outcome="done", minutes=5)
    put_event(client, "task", task["id"], "ended", "2026-11-24T10:00:00Z", needed="hands", outcome="done", minutes=7)
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-25T12:00:00Z"))
    conn.close()

    # Assert
    assert found["this_week"]["sessions"] == 2 and found["this_week"]["minutes"] == 12


def test_a_new_session_after_an_ending_is_not_folded_into_it(client):
    # Arrange: two real sessions on one item an hour apart
    task = make_task(client)
    put_event(client, "task", task["id"], "opened", "2026-11-23T09:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-23T09:05:00Z", needed="hands", outcome="partial",
              minutes=5)
    put_event(client, "task", task["id"], "opened", "2026-11-23T10:00:00Z")
    put_event(client, "task", task["id"], "ended", "2026-11-23T10:20:00Z", needed="judgement", outcome="done",
              minutes=20)
    conn = connect(client)

    # Act
    found = sessions.summary(conn, now=utc("2026-11-24T12:00:00Z"))
    conn.close()

    # Assert
    assert found["this_week"]["sessions"] == 2 and found["this_week"]["minutes"] == 25


def test_a_learning_task_that_is_done_leaves_the_open_list(client):
    # Arrange
    task = make_task(client)
    row = ended(client, "task", task["id"], needed="agent", fix="Do it yourself")
    client.patch(f"/api/tasks/{row['learning_task']['id']}", json={"lane": "done"})

    # Act
    found = client.get("/api/sessions/summary").json()

    # Assert
    assert found["learning_tasks_open"] == []
    assert found["fixes"][0]["learning_task"]["lane"] == "done"


def test_the_summary_for_one_project(client):
    # Arrange
    mine, theirs = make_task(client, "Mine"), make_task(client, "Theirs", project="minigame")
    ended(client, "task", mine["id"])
    ended(client, "task", theirs["id"])

    # Act
    found = client.get("/api/sessions/summary", params={"project": "minigame"}).json()

    # Assert
    assert found["this_week"]["sessions"] == 1
    assert found["recent"][0]["title"] == "Theirs"


# ---- the skill's brief: GET /api/sessions/brief ----

CHARTER = """# PailPal: growth charter

## Buyer

- **Who pays:** advertisers, through AdSense.

## Goal

- **The one number:** visitors a week.

## Channel

- **The one channel:** search.

## Till

- Not on sale.
"""


def test_the_brief_has_the_item_charter_run_notes_and_what_it_waits_on(client):
    # Arrange
    client.patch("/api/projects/pailpal/owner", json={"charter_md": CHARTER, "charter_path": "GROWTH.md",
                                                        "author": "owner"})
    task = make_task(client, detail="Choose the Christmas wording")
    run = client.post("/api/agent/runs", json={"engine": "claude"}).json()          # a run that worked here
    make_action(client, "Checked the pages", risk="auto", status="done", run_id=run["id"])
    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "summary": "Checked the council pages"})
    client.post("/api/notes", json={"project": "pailpal", "title": "About task #%d" % task["id"], "body": "Use UK dates"})
    client.post("/api/notes", json={"project": "pailpal", "title": "Unrelated", "body": "task 1234567"})

    # Act
    response = client.get("/api/sessions/brief", params={"kind": "task", "ref": task["id"]})

    # Assert
    assert response.status_code == 200, response.text
    b = response.json()
    assert b["item"]["title"] == task["title"] and b["project"]["slug"] == "pailpal"
    assert b["folder"] == PAILPAL and b["open_in_claude"]["prompt"] == f"/sideproject work task {task['id']}"
    assert b["charter"]["buyer"] == "- **Who pays:** advertisers, through AdSense."
    assert b["charter"]["goal"] == "- **The one number:** visitors a week."
    assert b["charter"]["channel"] == "- **The one channel:** search."
    assert b["latest_run"]["summary"] == "Checked the council pages"
    assert [n["title"] for n in b["notes"]] == [f"About task #{task['id']}"]
    assert b["waits_on"].startswith("You:")
    assert "project_local_path" not in b["item"]


def test_the_brief_for_an_owner_request_says_what_approving_does(client):
    # Arrange
    asked = client.patch("/api/projects/pailpal/owner", json={"level": 2, "author": "owner"}).json()["level_request"]

    # Act
    b = client.get("/api/sessions/brief", params={"kind": "action", "ref": asked["id"]}).json()

    # Assert
    assert b["owner_request"] == {"field": "level", "value": 2}
    assert "approving makes the change" in b["waits_on"]
    assert b["open_in_claude"]["prompt"] == f"/sideproject work action {asked['id']}"


def test_the_brief_for_an_item_that_is_not_there_is_404(client):
    # Act
    response = client.get("/api/sessions/brief", params={"kind": "task", "ref": 424242})

    # Assert
    assert response.status_code == 404


def test_charter_lines_read_inline_labels_too():
    # Act
    found = sessions.charter_lines("Buyer: parents of primary children\n**Goal:** 10 sign-ups\n- Channel: Mumsnet")

    # Assert
    assert found == {"buyer": "parents of primary children", "goal": "10 sign-ups", "channel": "Mumsnet"}


# ---- version 2: the sessions running on the Mac (PUT /api/sessions/live) ----

LIVE_URL = "https://claude.ai/code/session_01AbCd"


def report(test_client, *found, **headers):
    return test_client.put("/api/sessions/live", json={"sessions": list(found)}, headers=headers or None)


def running(kind, ref, **extra):
    return {"kind": kind, "ref": ref, "status": "idle", "remote_url": LIVE_URL, "started_at": "2026-11-23T10:00:00Z",
            **extra}


def test_the_macs_report_replaces_the_last_and_drops_items_the_tracker_does_not_have(client):
    # Arrange
    task = make_task(client)
    action = make_action(client)
    report(client, running("task", task["id"]))

    # Act
    response = report(client, running("action", action["id"], status="working"), running("task", 99999))

    # Assert
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(s["kind"], s["ref"], s["status"]) for s in body["live"]] == [("action", action["id"], "working")]
    assert body["live"][0]["title"] == action["title"] and body["live"][0]["project"] == "pailpal"
    assert body["dropped"] == [{"kind": "task", "ref": 99999}]
    assert sql(client, "SELECT COUNT(*) AS n FROM live_sessions")[0]["n"] == 1
    assert client.get("/api/sessions/live").json()["live"] == body["live"]


def test_an_empty_report_means_nothing_runs(client):
    # Arrange
    task = make_task(client)
    report(client, running("task", task["id"]))

    # Act
    response = report(client)

    # Assert
    assert response.status_code == 200 and response.json()["live"] == []
    assert next(t for t in client.get("/api/tasks").json()["items"] if t["id"] == task["id"])["open_in_claude"]["live"] is None


@pytest.mark.parametrize("change, problem", [
    ({"remote_url": "javascript:alert(1)"}, "remote_url"),
    ({"remote_url": "http://claude.ai/code/session_01Ab"}, "remote_url"),
    ({"remote_url": "https://claude.ai.evil.example/code/session_01Ab"}, "remote_url"),
    ({"remote_url": "https://claude.ai/code/session_01Ab?next=https://evil.example"}, "remote_url"),
    ({"status": "Idle!"}, "status"),
    ({"started_at": "yesterday"}, "started_at"),
    ({"kind": "ticket"}, "kind"),
    ({"ref": 0}, "ref"),
    ({"surprise": 1}, "surprise"),
])
def test_a_report_with_anything_odd_is_refused_whole(client, change, problem):
    # Arrange
    task = make_task(client)
    report(client, running("task", task["id"]))

    # Act
    response = report(client, {**running("task", task["id"]), **change})

    # Assert
    assert response.status_code == 422, response.text
    assert problem in response.text
    assert [s["ref"] for s in client.get("/api/sessions/live").json()["live"]] == [task["id"]]    # unchanged


def test_a_report_is_held_to_a_hundred_sessions(client):
    # Arrange
    many = [running("task", n) for n in range(1, sessions.LIVE_MAX + 2)]

    # Act
    response = report(client, *many)

    # Assert
    assert response.status_code == 422


def test_another_site_cannot_report_sessions(client):
    # Arrange
    task = make_task(client)

    # Act
    response = report(client, running("task", task["id"]), **{"Sec-Fetch-Site": "cross-site"})

    # Assert
    assert response.status_code == 403
    assert sql(client, "SELECT COUNT(*) AS n FROM live_sessions")[0]["n"] == 0


def test_every_link_carries_its_running_session(client):
    # Arrange
    client.patch("/api/projects/pailpal/owner", json={"level": 2, "author": "owner"})      # an owner request
    task = make_task(client)
    quiet = make_task(client, "No session for this one")
    action = make_action(client)
    report(client, running("task", task["id"]), running("action", action["id"], status="blocked"))

    # Act
    tasks = {t["id"]: t for t in client.get("/api/tasks").json()["items"]}
    actions = {a["id"]: a for a in client.get("/api/actions", params={"status": "proposed"}).json()["actions"]}
    conn = connect(client)
    try:
        one = agent.shown(agent.action(conn, action["id"]))           # the one-action answers (approve, spend)
    finally:
        conn.close()
    owner = client.get("/api/projects/pailpal/owner").json()["waiting_for_owner"]
    brief = client.get("/api/sessions/brief", params={"kind": "task", "ref": task["id"]}).json()

    # Assert
    live = tasks[task["id"]]["open_in_claude"]["live"]
    assert live["remote_url"] == LIVE_URL and live["status"] == "idle" and live["stale"] is False
    assert live["started_at"] == "2026-11-23T10:00:00Z" and live["seen_at"]
    assert tasks[quiet["id"]]["open_in_claude"]["live"] is None
    assert actions[action["id"]]["open_in_claude"]["live"]["status"] == "blocked"
    assert one["open_in_claude"]["live"]["status"] == "blocked"
    assert not any(k.startswith("live_") for k in one)                 # the join's columns stay inside
    assert next(a for a in owner["approvals"] if a["id"] == action["id"])["open_in_claude"]["live"]["status"] == "blocked"
    assert next(t for t in owner["tasks"] if t["id"] == task["id"])["open_in_claude"]["live"]["remote_url"] == LIVE_URL
    assert brief["live"] == live and brief["open_in_claude"]["live"] == live
    assert tasks[task["id"]]["open_in_claude"]["url"] == f"sideprojects-item://open?kind=task&id={task['id']}"


def test_a_session_still_running_after_its_item_stops_waiting_shows_in_the_brief_and_the_card(client):
    # Arrange
    action = make_action(client)
    report(client, running("action", action["id"]))
    client.post(f"/api/actions/{action['id']}/reject", json={})

    # Act
    brief = client.get("/api/sessions/brief", params={"kind": "action", "ref": action["id"]}).json()
    card = client.get("/api/sessions/summary").json()

    # Assert
    assert brief["open_in_claude"] is None and brief["live"]["remote_url"] == LIVE_URL
    assert [(s["kind"], s["ref"]) for s in card["live"]] == [("action", action["id"])]


def test_an_old_report_shows_as_last_seen_and_a_day_old_one_not_at_all(client):
    # Arrange
    fresh, old, gone = make_task(client, "Fresh"), make_task(client, "Old"), make_task(client, "Gone")
    now = datetime.now(timezone.utc)
    conn = connect(client)
    try:
        sessions.report_live(conn, [running("task", fresh["id"]), running("task", old["id"]),
                                    running("task", gone["id"])], at=now)
        conn.execute("UPDATE live_sessions SET seen_at = ? WHERE ref = ?", (stamp(now - timedelta(minutes=20)), old["id"]))
        conn.execute("UPDATE live_sessions SET seen_at = ? WHERE ref = ?", (stamp(now - timedelta(hours=25)), gone["id"]))
        conn.commit()
    finally:
        conn.close()

    # Act
    tasks = {t["id"]: t["open_in_claude"]["live"] for t in client.get("/api/tasks").json()["items"]
             if t["open_in_claude"]}
    card = client.get("/api/sessions/summary").json()["live"]

    # Assert
    assert tasks[fresh["id"]]["stale"] is False
    assert tasks[old["id"]]["stale"] is True
    assert tasks[gone["id"]] is None
    assert sorted(s["title"] for s in card) == ["Fresh", "Old"]


def test_a_bad_link_stored_somehow_is_never_shown():
    # Act
    shown = sessions.live_out("idle", "javascript:alert(1)", "", sessions.text(datetime.now(timezone.utc)))

    # Assert
    assert shown["remote_url"] == ""


# ---- the CLI: `sp work start|end` against the real app ----

def load_sp():
    spec = importlib.util.spec_from_file_location("sp_work_cli", ROOT / "skills" / "sideproject" / "scripts" / "sp.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sp(client, monkeypatch, tmp_path):
    """sp.py with its network calls answered by the app under test (no network, no real queue)."""
    module = load_sp()
    monkeypatch.setattr(module, "QUEUE", tmp_path / "cli" / "queue.jsonl")

    def call(method, path, body=None, timeout=20):
        response = client.request(method, path, json=body)
        if response.status_code >= 400:
            raise module.Refused(response.status_code, response.json().get("detail", response.text))
        return response.json()

    monkeypatch.setattr(module, "call", call)
    return module


def test_cli_start_prints_the_brief_and_logs_started(client, sp, capsys):
    # Arrange
    task = make_task(client, detail="Pick the Christmas wording")

    # Act
    code = sp.main(["work", "start", "task", str(task["id"])])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert f"# Task #{task['id']}: {task['title']}" in out
    assert "Pick the Christmas wording" in out and f"Folder: {PAILPAL}" in out
    assert f"sp work end task {task['id']} --needed" in out
    assert f"item_open.py finish task {task['id']}" in out                # the last step closes the session
    events = client.get("/api/sessions").json()["sessions"]
    assert [(e["event"], e["where"]) for e in events] == [("started", "cli")]
    assert f"task:{task['id']}" in sp.started_at()


def test_cli_start_prints_the_validation_brief_without_writing_on_a_propose_project(
        client, sp, capsys, monkeypatch):  # noqa: F811 (pytest fixture)
    import test_api_radar as radar
    [idea] = radar.put(client, radar.garden()).json()["ids"]
    trial = client.post(f"/api/demand/opportunities/{idea}/test", json={}, headers=OWNER).json()
    task = trial["task"]["id"]
    monkeypatch.setattr(config, "ACCESS_TOKEN", "example-operator")
    monkeypatch.setattr(config, "AGENT_TOKEN", "example-worker")
    client.headers["Authorization"] = "Bearer example-worker"

    code = sp.main(["work", "start", "task", str(task)])

    out = capsys.readouterr().out
    assert code == 0 and "validation page" in out and "Read-only brief" in out
    assert f"PATCH /api/demand/tests/{trial['id']}" in out
    assert not sp.started_at() and not sp.QUEUE.exists()
    assert client.get("/api/sessions").json()["sessions"] == []
    assert post_event(client, kind="task", ref=task, event="started").status_code == 403


def test_cli_start_says_where_the_running_session_is(client, sp, capsys):
    # Arrange
    task = make_task(client)
    report(client, running("task", task["id"]))

    # Act
    sp.main(["work", "start", "task", str(task["id"])])

    # Assert
    assert f"runs in herdr (Remote Control on: {LIVE_URL})" in capsys.readouterr().out


def test_cli_end_records_the_session_files_the_learning_and_counts_minutes(client, sp, capsys, monkeypatch):
    # Arrange
    action = make_action(client)
    sp.main(["work", "start", "action", str(action["id"])])
    later = datetime.now(timezone.utc) + timedelta(minutes=18)
    monkeypatch.setattr(sp, "utc_now", lambda: later)
    capsys.readouterr()

    # Act
    code = sp.main(["work", "end", "action", str(action["id"]), "--needed", "access", "--outcome", "parked",
                    "--note", "Needed Search Console data", "--fix", "Give Gaffer read access to Search Console"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert "needed access" in out and "18 min" in out
    assert "session-learning task" in out and "for Gaffer" in out
    last = client.get("/api/sessions").json()["sessions"][0]
    assert (last["event"], last["needed"], last["outcome"], last["minutes"]) == ("ended", "access", "parked", 18)
    assert last["learning_task"]["title"] == "Session learning: Give Gaffer read access to Search Console"
    assert f"action:{action['id']}" not in sp.started_at()
    summary = client.get("/api/sessions/summary").json()
    assert summary["this_week"]["sessions"] == 1 and summary["this_week"]["avoidable"] == 1


def test_cli_end_refuses_access_without_a_fix(sp, capsys):
    # Act
    with pytest.raises(SystemExit) as stopped:
        sp.main(["work", "end", "task", "3", "--needed", "access", "--outcome", "done", "--note", "x"])

    # Assert
    assert stopped.value.code == 2
    assert "needs --fix" in capsys.readouterr().err


def test_cli_end_away_from_home_is_queued(client, sp, monkeypatch):
    # Arrange
    task = make_task(client)

    def unreachable(*args, **kwargs):
        raise sp.Unreachable("could not reach the tracker")

    monkeypatch.setattr(sp, "call", unreachable)

    # Act
    code = sp.main(["work", "end", "task", str(task["id"]), "--needed", "hands", "--outcome", "done", "--note", "x",
                    "--minutes", "5"])

    # Assert
    assert code == 0
    queued = sp.QUEUE.read_text()
    assert '"event": "ended"' in queued and '"minutes": 5' in queued


def test_the_skill_recognises_work_mode():
    # Arrange
    skill = (ROOT / "skills" / "sideproject" / "SKILL.md").read_text()

    # Act
    head = skill.split("---", 2)[1]
    description = next(line for line in head.splitlines() if line.startswith("description: "))[len("description: "):]

    # Assert
    assert "/sideproject work task|action ID" in description
    assert len(description) <= 1024                                  # the skills spec's maximum
    assert ": " not in description and " #" not in description      # either one breaks a plain YAML value
    assert "## Work one item with the owner" in skill
    assert "/sideproject work task <id>` or `/sideproject work action <id>`" in skill
    assert "$SP work start task <id>" in skill and "$SP work end task <id>" in skill
    assert "record it as `--needed agent` in step 4" in skill
    assert "### 5. Close the session (last)" in skill
    assert "scripts/item_open.py finish task <id>" in skill
