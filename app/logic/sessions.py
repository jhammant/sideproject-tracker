"""Claude Code sessions opened from the console: a button on what waits for you, and a log of what each needed.

The link
- Tasks you own in Now or Next, and actions waiting for your approval, carry `open_in_claude`. Its `url` is
  sideprojects-item://open?kind=task&id=313, which the optional "Side Project Tracker Item" app on a Mac hands to
  skills/sideproject/scripts/item_open.py. That script checks the item here (GET /api/sessions/brief: it must still
  carry a link) and starts, or finds and brings forward, the item's one Claude Code session in a herdr session
  called "sideprojects", with Remote Control on and "/sideproject work task 313" typed in but not sent.
- `plain_url` is Claude Code's own deep link, claude-cli://open?cwd=<folder>&q=/sideproject work task <id>: a one-off
  session with the prompt typed in, the fallback when the app is not installed. Nothing runs until you press Enter.
- The link names only the item. The skill (`sp work start`) reads everything else from the tracker, so a stray link
  can do no more than name a task or an action.
- The folder is the project's local_path when that is an absolute path under SP_DEV_ROOT and not under any of
  SP_SESSION_EXCLUDE; otherwise the tracker's own folder (SP_TRACKER_DIR). The server may run on another machine
  and cannot see the Mac, so "existing" means existing-looking.
- Spending and limit or cap approvals get no link: they are one click with the approval key, and a session adds
  nothing.
- The Mac reports which item sessions are running (PUT /api/sessions/live, the whole list each time: table
  `live_sessions`), and every link carries `live`: the running session's herdr status and its claude.ai link, or
  null.

The log (table `sessions`, one row per event)
  opened   a session was opened for the item: item_open.py when it starts the item's session (`where` "link";
           pressing the button again brings that session forward and logs nothing), or the console when the plain
           claude-cli link is followed (`where`: the part of the page)
  started  the skill began (`sp work start task|action <id>`)
  ended    the skill finished (`sp work end ...`): what the session really needed from you, the outcome, minutes, a
           note
What it needed (`needed`), exactly one: hands | secret | judgement | access | agent. `access` and `agent` are the ones
to drive down: each must carry a fix, and ending with one files a task "Session learning: <fix>" on the project
(owner Gaffer, unless the fix names something only you can do) and puts it in that project's owner brief
(`session_learnings`), so the next one like it goes to an agent.
"""
import posixpath
import re
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone

from .. import config, db
from .util import insert

HOME = config.HOME
DEV_ROOT = config.DEV_ROOT
EXCLUDED = config.SESSION_EXCLUDE               # never a session's folder (e.g. work you do not track here)
TRACKER = config.TRACKER_DIR                    # the folder when the project's own is unknown or not allowed
SCHEME = "claude-cli://open"                    # Claude Code's own link: the fallback (`plain_url`)
ITEM_SCHEME = "sideprojects-item"               # ours: the Side Project Tracker Item app on the Mac -> item_open.py
KINDS = ("task", "action")
EVENTS = ("opened", "started", "ended")
NEEDED = {
    "hands": f"only {config.OWNER_REF} could physically do it",
    "secret": f"a password, token or approval only {config.OWNER_REF} can give",
    "judgement": f"a decision only {config.OWNER_REF} can make",
    "access": "the agent lacked a tool or permission it could be given",
    "agent": "an agent could have done it alone",
}
DRIVE_DOWN = ("access", "agent")                # each needs a fix, and files a session-learning task
OUTCOMES = ("done", "partial", "parked")
# Where an event came from: the part of the console page where the plain link was pressed; "link", the Side Project Tracker
# Item app (item_open.py starting the item's session); "cli", the skill or item_open.py run by hand.
WHERE = ("plan", "project", "owner", "gaffer", "link", "cli")
LINK_LANES = ("now", "next")
NO_LINK_KINDS = ("spend",)                      # spend.ACTION_KIND: spending, envelopes, the caps and the limits
LEARNING_PREFIX = "Session learning: "
LEARNINGS_IN_BRIEF = 5
LEARNING_NOTE_CHARS = 300  # a learning's note in the owner brief (the fix, the part Gaffer acts on, stays whole)
FOLD_HOURS = 12           # a press and a start on the same item within this are one session
STALE_HOURS = 12          # a session with no ending after this is "not recorded"
MAX_MINUTES = 720         # minutes worked out from a start further back than this are not believable
RECENT = 8
FIXES = 10
STAMP = "%Y-%m-%dT%H:%M:%SZ"
# A running session, as the Mac reports it. The Mac sends the list every few minutes (loom job sideprojects-live) and
# whenever item_open.py opens or finishes one: a report older than LIVE_FRESH_MINUTES is shown as "last seen", and one
# older than LIVE_KEEP_HOURS is not shown at all (the Mac has been off or away; nothing there to bring forward).
LIVE_FRESH_MINUTES = 15
LIVE_KEEP_HOURS = 24
LIVE_MAX = 100                                  # sessions in one report
REMOTE_URL = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9]{1,120}")
# A fix that names something only the owner can do makes the learning task theirs, not Gaffer's (when the caller did not say).
# the owner as the one acting ("the owner to sign...", "the owner's key"), not the owner merely mentioned ("stop parking this on the owner").
OWNER_SUBJECT = rf"(?:owner|you|{re.escape(config.OWNER_NAME)})"
ONLY_OWNER = re.compile(
    rf"\b({OWNER_SUBJECT} (to|must|needs to|has to|should|signs?|approves?|grants?|gives?|adds?|sets?|connects?|renews?|pays?)|"
    rf"({OWNER_SUBJECT}'s|their|your) (key|account|phone|mac|card|login|password|signature)|sp_owner_key|password|passcode|2fa|"
    r"two[- ]factor|sign[- ]?in|log[- ]?in|apple developer|app store connect|bank)\b", re.IGNORECASE)


class Invalid(Exception):
    """The session event cannot be recorded (the item does not exist)."""


# ---- the link ----

def folder(local_path: str | None) -> str:
    """The folder a session for this project starts in: its own when that is an absolute path under ~/dev and not
    under an excluded folder (SP_SESSION_EXCLUDE), else the tracker's folder. Compared without case, as the Mac's disk is."""
    text = (local_path or "").strip()
    if text.startswith("~/"):
        text = HOME + text[1:]
    if not text.startswith("/") or any(ord(c) < 32 or c == "\\" for c in text):
        return TRACKER
    path = posixpath.normpath(text)
    low = path.lower()
    if not low.startswith(DEV_ROOT.lower() + "/"):
        return TRACKER
    if any(low == x.lower() or low.startswith(x.lower() + "/") for x in EXCLUDED):
        return TRACKER
    return path


def item_url(kind: str, ref: int) -> str:
    """sideprojects-item://open?kind=task&id=313: names the item and nothing else (item_open.py reads the rest)."""
    return f"{ITEM_SCHEME}://open?" + urllib.parse.urlencode({"kind": kind, "id": int(ref)})


def link(kind: str, ref: int, local_path: str | None, live: dict | None = None) -> dict:
    """{"url", "plain_url", "cwd", "prompt", "live"} for one task or action. `url` is ours (the item's one herdr
    session, through the Side Project Tracker Item app); `plain_url` is Claude Code's own claude-cli link, a one-off session
    with the prompt typed in, for when that app is missing. `live`: the running session (live_out), or None."""
    cwd = folder(local_path)
    prompt = f"/sideproject work {kind} {int(ref)}"
    query = urllib.parse.urlencode({"cwd": cwd, "q": prompt}, quote_via=urllib.parse.quote)
    return {"url": item_url(kind, ref), "plain_url": f"{SCHEME}?{query}", "cwd": cwd, "prompt": prompt,
            "live": live or None}


def for_task(task: dict, local_path: str | None, live: dict | None = None) -> dict | None:
    """A task the owner owns in Now or Next gets a link; nothing else does."""
    if task.get("owner") != "owner" or task.get("lane") not in LINK_LANES:
        return None
    return link("task", task["id"], local_path, live)


def waits_for_owner(action: dict) -> bool:
    """`action` as the API shows it (its effective risk): proposed, and it needs the owner's approval."""
    return action.get("status") == "proposed" and action.get("risk") == "approval"


def for_action(action: dict, local_path: str | None, live: dict | None = None) -> dict | None:
    """An action waiting for the owner gets a link, unless approving it is one click with their key (money, the limits)."""
    if not waits_for_owner(action) or action.get("kind") in NO_LINK_KINDS:
        return None
    return link("action", action["id"], local_path, live)


def local_paths(conn: sqlite3.Connection) -> dict:
    """project id -> local_path, for the rows that link."""
    return {r["id"]: r["local_path"] for r in conn.execute("SELECT id, local_path FROM projects")}


# ---- running sessions, as the Mac reports them ----

def live_out(status: str | None, remote_url: str | None, started_at: str | None, seen_at: str | None,
             now: datetime | None = None) -> dict | None:
    """One running session as the API shows it, or None when there is none or its report is too old to believe.
    `remote_url` is only ever a claude.ai session link (checked again here: the console puts it in an href)."""
    if not seen_at:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        seen = parse(seen_at)
    except ValueError:
        return None
    if now - seen > timedelta(hours=LIVE_KEEP_HOURS):
        return None
    url = remote_url or ""
    return {"status": status or "", "remote_url": url if REMOTE_URL.fullmatch(url) else "",
            "started_at": started_at or "", "seen_at": seen_at,
            "stale": now - seen > timedelta(minutes=LIVE_FRESH_MINUTES)}


def live_map(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """(kind, ref) -> live_out for every running session the Mac last reported."""
    found = {}
    for r in db.rows(conn, "SELECT kind, ref, status, remote_url, started_at, seen_at FROM live_sessions"):
        shown = live_out(r["status"], r["remote_url"], r["started_at"], r["seen_at"], now)
        if shown:
            found[(r["kind"], r["ref"])] = shown
    return found


def live_from_row(row: dict) -> dict | None:
    """live_out from a row joined with live_sessions as live_status, live_remote_url, live_started_at, live_seen_at."""
    return live_out(row.get("live_status"), row.get("live_remote_url"), row.get("live_started_at"),
                    row.get("live_seen_at"))


# For a query on actions `a`: "SELECT a.*, {LIVE_COLUMNS} FROM actions a ... {LIVE_ACTION_JOIN}".
LIVE_COLUMNS = ("ls.status AS live_status, ls.remote_url AS live_remote_url, ls.started_at AS live_started_at, "
                "ls.seen_at AS live_seen_at")
LIVE_ACTION_JOIN = "LEFT JOIN live_sessions ls ON ls.kind = 'action' AND ls.ref = a.id"


def report_live(conn: sqlite3.Connection, reported: list[dict], at: datetime | None = None) -> dict:
    """PUT /api/sessions/live replaces only the sessions the caller may write. Missing or protected items are
    named in `dropped`. The last report of an item wins.
    `reported`: checked dicts of kind, ref, status, remote_url, started_at."""
    at = at or datetime.now(timezone.utc)
    from .agent import Refused, can_write_id

    protected, replaceable = set(), set()
    for row in conn.execute("SELECT kind, ref, project_id, seen_at FROM live_sessions"):
        key = row["kind"], row["ref"]
        if can_write_id(conn, row["project_id"]):
            replaceable.add(key)
        elif live_out(None, None, None, row["seen_at"], at):
            protected.add(key)
    keep, dropped = {}, []
    refused = False
    for s in reported:
        key = s["kind"], int(s["ref"])
        found = item(conn, *key)
        if not found:
            dropped.append({"kind": key[0], "ref": key[1]})
            continue
        if key in protected or not can_write_id(conn, found["project_id"]):
            refused = True
            replaceable.discard(key)
            dropped.append({"kind": key[0], "ref": key[1]})
            continue
        # An expired row can belong to the previous project after a task transfer.
        replaceable.add(key)
        keep[key] = (found["project_id"], s)
    if refused and not replaceable:
        raise Refused(403, "no reported session is on a writable project")
    conn.executemany("DELETE FROM live_sessions WHERE kind = ? AND ref = ?", replaceable)
    for (kind, ref), (project_id, s) in keep.items():
        url = s.get("remote_url") or ""
        conn.execute("""INSERT INTO live_sessions(kind, ref, project_id, status, remote_url, started_at, seen_at)
                        VALUES(?, ?, ?, ?, ?, ?, ?)""",
                     (kind, ref, project_id, s.get("status") or "", url if REMOTE_URL.fullmatch(url) else "",
                      s.get("started_at") or "", text(at)))
    return {"live": running(conn, now=at), "dropped": dropped}


def running(conn: sqlite3.Connection, project_id: int | None = None, now: datetime | None = None) -> list[dict]:
    """The running sessions with their item's title and project, newest first (the Gaffer card's "Running now")."""
    found = db.rows(conn, """
        SELECT ls.*, p.slug AS project, p.name AS project_name,
               CASE ls.kind WHEN 'task' THEN (SELECT title FROM tasks WHERE id = ls.ref)
                            ELSE (SELECT title FROM actions WHERE id = ls.ref) END AS title
        FROM live_sessions ls LEFT JOIN projects p ON p.id = ls.project_id
        WHERE (:project IS NULL OR ls.project_id = :project)
        ORDER BY ls.started_at DESC, ls.kind, ls.ref DESC""", {"project": project_id})
    out = []
    for r in found:
        shown = live_out(r["status"], r["remote_url"], r["started_at"], r["seen_at"], now)
        if shown:
            out.append({"kind": r["kind"], "ref": r["ref"], "title": r["title"], "project": r["project"],
                        "project_name": r["project_name"], **shown})
    return out


# ---- the item ----

def item(conn: sqlite3.Connection, kind: str, ref: int) -> dict | None:
    """The task or action a session is about, with its project's slug, name, local_path and agent_mode."""
    table = {"task": "tasks", "action": "actions"}[kind]
    return db.row(conn, f"""
        SELECT t.*, p.slug AS project, p.name AS project_name, p.local_path AS project_local_path,
               p.agent_mode AS project_agent_mode
        FROM {table} t LEFT JOIN projects p ON p.id = t.project_id WHERE t.id = ?""", (ref,))


# ---- the log ----

def parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(STAMP)


def week_start(moment: datetime) -> datetime:
    """Monday 00:00 UTC of the week `moment` is in."""
    d = moment.astimezone(timezone.utc)
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def minutes_since_start(conn: sqlite3.Connection, kind: str, ref: int, at: datetime) -> int | None:
    """Minutes from the latest press or start of this item that no ending followed, when that is believable."""
    last_end = db.row(conn, "SELECT MAX(at) AS at FROM sessions WHERE kind = ? AND ref = ? AND event = 'ended'",
                      (kind, ref))["at"]
    found = db.row(conn, """SELECT MAX(at) AS at FROM sessions WHERE kind = ? AND ref = ?
                            AND event IN ('opened', 'started') AND (? IS NULL OR at > ?)""",
                   (kind, ref, last_end, last_end))["at"]
    if not found:
        return None
    spent = (at - parse(found)).total_seconds() / 60
    if spent < 0 or spent > MAX_MINUTES:
        return None
    return max(1, round(spent))


def only_owner(fix: str) -> bool:
    return bool(ONLY_OWNER.search(fix or ""))


def learning_task(conn: sqlite3.Connection, found: dict, kind: str, needed: str, note: str, fix: str,
                  fix_owner: str | None) -> int:
    """The task that turns a session the owner should not have been needed for into work, so the next one goes to an
    agent. An open task with the same title on the project is reused rather than doubled."""
    title = (LEARNING_PREFIX + " ".join(fix.split()))[:300]
    same = db.row(conn, "SELECT id FROM tasks WHERE title = ? AND project_id IS ? AND lane != 'done' ORDER BY id",
                  (title, found["project_id"]))
    if same:
        return same["id"]
    owner = fix_owner or ("owner" if only_owner(fix) or found.get("project_agent_mode") == "off" else "agent")
    label = found.get("title") or ""
    detail = "\n\n".join(part for part in (
        f"{config.OWNER_REF} had to open a Claude Code session on {kind} #{found['id']} (\"{label}\"), and it turned out "
        f"{NEEDED[needed]} (`{needed}`).",
        f"What happened: {note}" if note else "",
        f"The fix, so the next one like it goes to an agent: {fix}",
        "Filed by the session log (`sp work end`, GET /api/sessions).",
    ) if part)
    position = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS p FROM tasks WHERE lane = 'next'").fetchone()["p"]
    return insert(conn, "tasks", {"project_id": found["project_id"], "title": title, "detail": detail, "lane": "next",
                                  "kind": "ops", "owner": owner, "priority": 2, "position": position,
                                  "created_at": db.now()})


def record(conn: sqlite3.Connection, values: dict, at: datetime | None = None) -> dict:
    """Log one event. `values` is a checked POST body: event, kind, ref, where, and for `ended` needed, outcome, note,
    fix, minutes (worked out from the start when absent) and fix_owner. Raises Invalid when the item is not there."""
    at = at or datetime.now(timezone.utc)
    kind, ref = values["kind"], int(values["ref"])
    found = item(conn, kind, ref)
    if not found:
        raise Invalid(f"ref: no {kind} with the id {ref}")
    from .agent import check_write_id
    check_write_id(conn, found["project_id"])
    row = {"kind": kind, "ref": ref, "project_id": found["project_id"], "event": values["event"], "at": text(at),
           "where": values.get("where") or "", "needed": "", "outcome": "", "minutes": None,
           "note": values.get("note") or "", "fix": "", "learning_task_id": None}
    if values["event"] == "ended":
        minutes = values.get("minutes")
        row.update(needed=values["needed"], outcome=values["outcome"], fix=values.get("fix") or "",
                   minutes=minutes if minutes is not None else minutes_since_start(conn, kind, ref, at))
        if row["needed"] in DRIVE_DOWN and row["fix"]:
            row["learning_task_id"] = learning_task(conn, found, kind, row["needed"], row["note"], row["fix"],
                                                    values.get("fix_owner"))
    columns = ", ".join(f'"{c}"' for c in row)            # "where" is an SQL word
    marks = ", ".join("?" for _ in row)
    session_id = conn.execute(f"INSERT INTO sessions({columns}) VALUES({marks})", tuple(row.values())).lastrowid
    return one(conn, session_id)


SELECT_EVENTS = """
    SELECT s.*, p.slug AS project, p.name AS project_name,
           CASE s.kind WHEN 'task' THEN (SELECT title FROM tasks WHERE id = s.ref)
                       ELSE (SELECT title FROM actions WHERE id = s.ref) END AS title,
           lt.title AS learning_title, lt.lane AS learning_lane, lt.owner AS learning_owner
    FROM sessions s LEFT JOIN projects p ON p.id = s.project_id LEFT JOIN tasks lt ON lt.id = s.learning_task_id"""


def rows(conn: sqlite3.Connection, project_id: int | None = None, limit: int | None = None,
         kind: str | None = None, ref: int | None = None, session_id: int | None = None) -> list[dict]:
    """Events newest first, with the item's title and project and the learning task they filed."""
    found = db.rows(conn, f"""{SELECT_EVENTS}
        WHERE (:project IS NULL OR s.project_id = :project) AND (:kind IS NULL OR s.kind = :kind)
          AND (:ref IS NULL OR s.ref = :ref) AND (:id IS NULL OR s.id = :id)
        ORDER BY s.at DESC, s.id DESC LIMIT :limit""",
                    {"project": project_id, "limit": limit or -1, "kind": kind, "ref": ref, "id": session_id})
    return [out(r) for r in found]


def out(r: dict) -> dict:
    shown = {k: v for k, v in r.items() if not k.startswith("learning_")}
    shown["learning_task"] = ({"id": r["learning_task_id"], "title": r.get("learning_title"),
                               "lane": r.get("learning_lane"), "owner": r.get("learning_owner")}
                              if r.get("learning_task_id") else None)
    return shown


def one(conn: sqlite3.Connection, session_id: int) -> dict:
    return rows(conn, session_id=session_id)[0]


# ---- the card ----

def fold(events: list[dict]) -> list[dict]:
    """Events (any order) -> sessions. A press and a start on the same item within FOLD_HOURS are one session; an
    ending closes the latest open session of its item. An ending with no open session repeats the item's last ending
    when that was within FOLD_HOURS (`sp work end` run again, or a queued one flushed late): it joins that session,
    and the later ending is the record (keeping the earlier minutes when it has none). Otherwise it stands as a
    session of its own (run by hand)."""
    sessions: list[dict] = []
    open_by_item: dict[tuple, dict] = {}
    closed_by_item: dict[tuple, dict] = {}
    for e in sorted(events, key=lambda e: (e["at"], e["id"])):
        key = (e["kind"], e["ref"])
        at = parse(e["at"])
        current = open_by_item.get(key)
        if e["event"] in ("opened", "started"):
            if current and at - parse(current["at"]) <= timedelta(hours=FOLD_HOURS):
                current["events"].append(e["event"])
                continue
            current = {"kind": e["kind"], "ref": e["ref"], "project": e.get("project"),
                       "project_name": e.get("project_name"), "title": e.get("title"), "at": e["at"],
                       "events": [e["event"]], "ended": None}
            sessions.append(current)
            open_by_item[key] = current
            continue
        if current is None:
            last = closed_by_item.get(key)
            if last and at - parse(last["ended"]["at"]) <= timedelta(hours=FOLD_HOURS):
                if e.get("minutes") is None:
                    e = {**e, "minutes": last["ended"].get("minutes")}
                last["events"].append("ended")
                last["ended"] = e
                continue
            current = {"kind": e["kind"], "ref": e["ref"], "project": e.get("project"),
                       "project_name": e.get("project_name"), "title": e.get("title"), "at": e["at"],
                       "events": [], "ended": None}
            sessions.append(current)
        current["events"].append("ended")
        current["ended"] = e
        open_by_item.pop(key, None)
        closed_by_item[key] = current
    return sessions


def tally(sessions: list[dict]) -> dict:
    needed = {k: 0 for k in NEEDED}
    minutes = 0
    for s in sessions:
        e = s["ended"]
        if not e:
            continue
        if e["needed"] in needed:
            needed[e["needed"]] += 1
        minutes += int(e["minutes"] or 0)
    return {"sessions": len(sessions), "ended": sum(1 for s in sessions if s["ended"]), "minutes": minutes,
            "needed": needed, "avoidable": sum(needed[k] for k in DRIVE_DOWN)}


def open_learning_tasks(conn: sqlite3.Connection, project_id: int | None = None) -> list[dict]:
    return db.rows(conn, """
        SELECT t.id, t.title, t.lane, t.owner, t.created_at, p.slug AS project, p.name AS project_name
        FROM tasks t LEFT JOIN projects p ON p.id = t.project_id
        WHERE t.lane != 'done' AND t.id IN (SELECT learning_task_id FROM sessions WHERE learning_task_id IS NOT NULL)
          AND (:project IS NULL OR t.project_id = :project)
        ORDER BY t.created_at DESC, t.id DESC""", {"project": project_id})


def summary(conn: sqlite3.Connection, project_id: int | None = None, now: datetime | None = None) -> dict:
    """GET /api/sessions/summary: this week (from Monday 00:00 UTC) against last week: sessions, minutes and what each
    needed from the owner; the latest sessions; the fixes filed; the session-learning tasks still open; and the sessions
    with no ending (one nobody recorded cannot teach anything)."""
    now = now or datetime.now(timezone.utc)
    this0 = week_start(now)
    last0 = this0 - timedelta(days=7)
    events = rows(conn, project_id)
    sessions = fold([e for e in events if e["at"] >= text(last0 - timedelta(hours=FOLD_HOURS))])
    this = [s for s in sessions if parse(s["at"]) >= this0]
    last = [s for s in sessions if last0 <= parse(s["at"]) < this0]
    recent = []
    for s in sorted(this + last, key=lambda s: s["at"], reverse=True)[:RECENT]:
        e = s["ended"] or {}
        recent.append({"kind": s["kind"], "ref": s["ref"], "title": s["title"], "project": s["project"],
                       "project_name": s["project_name"], "at": s["at"], "needed": e.get("needed") or "",
                       "outcome": e.get("outcome") or "", "minutes": e.get("minutes"), "note": e.get("note") or "",
                       "open": not s["ended"]})
    fixes = [{"kind": e["kind"], "ref": e["ref"], "title": e["title"], "project": e["project"], "at": e["at"],
              "needed": e["needed"], "fix": e["fix"], "learning_task": e["learning_task"]}
             for e in filed_fixes(events)][:FIXES]
    stale = text(now - timedelta(hours=STALE_HOURS))
    return {"week_from": this0.date().isoformat(), "last_week_from": last0.date().isoformat(),
            "this_week": tally(this), "last_week": tally(last), "recent": recent, "fixes": fixes,
            "learning_tasks_open": open_learning_tasks(conn, project_id),
            "unrecorded": [{"kind": s["kind"], "ref": s["ref"], "title": s["title"], "project": s["project"],
                            "at": s["at"]} for s in this if not s["ended"] and s["at"] < stale],
            "live": running(conn, project_id, now),
            "labels": NEEDED}


def filed_fixes(events: list[dict]) -> list[dict]:
    """The endings (events newest first) that needed `access` or `agent` and gave a fix, one per learning task: an
    ending repeated, or the same fix from another item, files no second task, so it is not listed twice."""
    found, seen = [], set()
    for e in events:
        if e["event"] != "ended" or e["needed"] not in DRIVE_DOWN or not e["fix"]:
            continue
        task_id = (e.get("learning_task") or {}).get("id")
        if task_id is not None:
            if task_id in seen:
                continue
            seen.add(task_id)
        found.append(e)
    return found


def learnings(conn: sqlite3.Connection, project_id: int, limit: int = LEARNINGS_IN_BRIEF) -> list[dict]:
    """The owner brief's `session_learnings`: the project's latest sessions that ended `access` or `agent`, each with
    its fix and the task it filed (id, lane, owner: its title is the fix again), newest first, so Gaffer reads what to
    change before the owner is needed again. Kept short (the note cut to LEARNING_NOTE_CHARS): the runner cuts the whole
    brief at 12,000 characters, and these sit near its top so Gaffer always sees them."""
    return [{"at": e["at"], "kind": e["kind"], "ref": e["ref"], "title": e["title"], "needed": e["needed"],
             "outcome": e["outcome"], "fix": e["fix"], "note": clip(e["note"], LEARNING_NOTE_CHARS),
             "task": e["learning_task"] and {k: e["learning_task"][k] for k in ("id", "lane", "owner")}}
            for e in filed_fixes(rows(conn, project_id))[:limit]]


def clip(words: str, limit: int) -> str:
    words = (words or "").strip()
    return words if len(words) <= limit else words[: limit - 1].rstrip() + "…"


def brief_line(conn: sqlite3.Connection, project_id: int, now: datetime | None = None) -> dict:
    """The owner brief's `sessions_with_owner`: this site's sessions this week and last."""
    s = summary(conn, project_id, now)
    return {"this_week": s["this_week"]["sessions"], "last_week": s["last_week"]["sessions"],
            "minutes_this_week": s["this_week"]["minutes"], "avoidable_this_week": s["this_week"]["avoidable"],
            "learning_tasks_open": len(s["learning_tasks_open"])}


# ---- the skill's brief (`sp work start`) ----

CHARTER_PARTS = ("Buyer", "Goal", "Channel")
CHARTER_CHARS = 700


def charter_lines(markdown: str) -> dict:
    """The charter's Buyer, Goal and Channel sections (under "## Buyer" and so on, or "Buyer: ..." lines), each as
    plain text cut to CHARTER_CHARS; '' for one the charter does not have."""
    found = {part: "" for part in CHARTER_PARTS}
    current = None
    for line in (markdown or "").splitlines():
        heading = re.match(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            name = heading.group(1).strip().rstrip(":")
            current = next((p for p in CHARTER_PARTS if name.lower() == p.lower()), None)
            continue
        inline = re.match(r"^\s*[-*]?\s*\**\s*(Buyer|Goal|Channel)\s*\**\s*:\s*\**\s*(.+)$", line, re.IGNORECASE)
        if inline and current is None:
            part = next(p for p in CHARTER_PARTS if p.lower() == inline.group(1).lower())
            found[part] = (found[part] + " " + inline.group(2).strip()).strip()
            continue
        if current and line.strip():
            found[current] = (found[current] + "\n" + line.rstrip()).strip()
    return {k.lower(): (v if len(v) <= CHARTER_CHARS else v[: CHARTER_CHARS - 1].rstrip() + "…")
            for k, v in found.items()}


def mentions(kind: str, ref: int) -> re.Pattern:
    """'task 313', 'task #313', 'Task #313' (an item named in a note or an action)."""
    return re.compile(rf"\b{kind}\s*#?\s*{int(ref)}\b", re.IGNORECASE)


def latest_run(conn: sqlite3.Connection, project_id: int | None) -> dict | None:
    """Gaffer's latest run for the project: its owner run, else the latest run that logged an action on it."""
    if project_id is None:
        return None
    return db.row(conn, """
        SELECT r.id, r.started_at, r.finished_at, r.ok, r.summary, r.project_id FROM agent_runs r
        WHERE r.project_id = ? OR r.id IN (SELECT run_id FROM actions WHERE project_id = ? AND run_id IS NOT NULL)
        ORDER BY (r.project_id = ?) DESC, r.started_at DESC, r.id DESC LIMIT 1""", (project_id, project_id, project_id))


def waits_on(kind: str, found: dict, owner_request: dict | None) -> str:
    """What the item waits on, in one line."""
    if kind == "task":
        if found["lane"] == "done":
            return "Nothing: the task is done."
        who = config.OWNER_NAME if found["owner"] == "owner" else "Gaffer"
        due = f", due {found['due']}" if found.get("due") else ""
        return f"{who}: it is in {found['lane'].title()}{due}."
    if found["status"] != "proposed":
        return f"Nothing from you: the action is {found['status']}."
    if owner_request:
        value = owner_request["value"]
        return (f"Your approval of an owner change ({owner_request['field']} -> {'none' if value is None else value}): "
                "Approve or Reject on the Gaffer page; approving makes the change.")
    if found.get("risk") == "approval" or (found.get("author") == "agent" and found.get("project_agent_mode") == "propose"):
        return "Your approval: Approve or Reject on the Gaffer page. Gaffer carries out what you approve on its next run."
    return "Nothing from you: it does not need approval."


def brief(conn: sqlite3.Connection, kind: str, ref: int) -> dict:
    """GET /api/sessions/brief: what `sp work start` prints. The item, its project and folder, the charter's Buyer,
    Goal and Channel, Gaffer's latest run summary for the project, notes and actions that name the item, earlier
    sessions on it, and what it waits on. Raises Invalid when the item is not there."""
    found = item(conn, kind, ref)
    if not found:
        raise Invalid(f"ref: no {kind} with the id {ref}")
    from .agent import can_write_id
    pid = found["project_id"]
    project = db.row(conn, "SELECT id, slug, name, url, repo, local_path, agent_mode, status FROM projects WHERE id = ?",
                     (pid,)) if pid else None
    owner_row = db.row(conn, "SELECT charter_md, charter_path, channel, goal_metric FROM owners WHERE project_id = ?",
                       (pid,)) if pid else None
    named = mentions(kind, ref)
    notes = [n for n in db.rows(conn, """SELECT id, kind, title, body, author, created_at FROM notes
                                         WHERE project_id IS ? ORDER BY created_at DESC, id DESC""", (pid,))
             if named.search(f"{n['title']}\n{n['body']}")][:6]
    related = [a for a in db.rows(conn, """SELECT id, title, kind, status, detail, result, author, created_at FROM actions
                                           WHERE project_id IS ? AND NOT (? = 'action' AND id = ?)
                                           ORDER BY created_at DESC, id DESC LIMIT 300""", (pid, kind, ref))
               if named.search(f"{a['title']}\n{a['detail']}\n{a['result']}")][:6]
    owner_request = None
    shown_item = {k: v for k, v in found.items() if not k.startswith("project_") or k == "project_id"}
    live = live_map(conn).get((kind, ref))
    if kind == "action":
        owner_request = db.row(conn, "SELECT field, value FROM owner_requests WHERE action_id = ?", (ref,))
        if found["author"] == "agent" and found.get("project_agent_mode") == "propose" and found["status"] not in (
                "done", "rejected"):
            shown_item["risk"] = "approval"
        open_link = for_action(shown_item, found.get("project_local_path"), live)
    else:
        open_link = for_task(found, found.get("project_local_path"), live)
    run = latest_run(conn, pid)
    earlier = [e for e in rows(conn, kind=kind, ref=ref) if e["event"] == "ended"][:5]
    return {
        "kind": kind, "ref": ref, "item": shown_item, "can_log": can_write_id(conn, pid),
        "project": project and {k: project[k] for k in ("slug", "name", "url", "repo", "local_path", "agent_mode",
                                                         "status")},
        "folder": folder(found.get("project_local_path")),
        "open_in_claude": open_link,
        "live": live,
        "charter": {**charter_lines(owner_row["charter_md"] if owner_row else ""),
                    "path": owner_row["charter_path"] if owner_row else "",
                    "present": bool(owner_row and owner_row["charter_md"].strip())},
        "latest_run": run and {**run, "ok": None if run["ok"] is None else bool(run["ok"])},
        "notes": notes,
        "related_actions": related,
        "owner_request": owner_request,
        "earlier_sessions": earlier,
        "waits_on": waits_on(kind, found, owner_request),
        "needed_choices": NEEDED,
        "end": (f"sp work end {kind} {ref} --needed <{'|'.join(NEEDED)}> --outcome <{'|'.join(OUTCOMES)}> "
                "--note \"...\" [--fix \"...\"] [--minutes N]"),
    }
