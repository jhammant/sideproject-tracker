#!/usr/bin/env python3
"""item_open: one Claude Code session per tracker item, kept alive in herdr. Standard library only. Optional, Mac only.

Each task or action you open from the tracker gets ONE Claude Code session in the herdr session "sideprojects"
(keep its server up with a launchd job or similar; HERDR_SERVER_JOB names that job so it can be kicked):
- its own herdr workspace, labelled "task-313 <title>", in the item's folder: the tracker's rule (the project's own
  folder under SP_DEV_ROOT, never under an SP_SESSION_EXCLUDE folder, else the tracker's folder), checked again
  here, and it must exist;
- a Claude Code agent named after it (task-313), started with Remote Control on, so the same session is also at
  claude.ai/code and in the Claude app;
- "/sideproject work task 313" typed into its prompt and NOT sent: nothing runs until you press Enter. When Claude
  opens on a question first (trust this folder, new MCP servers), the prompt is typed once its input box shows, and
  only for a few minutes: after that the session is yours, and nothing is typed into what you are writing.
Opening it again finds the live session and brings it forward in iTerm; never a second one. Only a start is logged as
`opened` on the tracker (POST /api/sessions): a click that brings a running session forward is not a new session.

    item_open.py open task|action ID [--no-focus]   start or find the item's session; JSON out
    item_open.py open-url URL                       the Side Project Tracker Item app: sideprojects-item://open?kind=task&id=313
    item_open.py status [--no-push]                 the live item sessions with their claude.ai links, JSON; reported to
                                                    the tracker (run it every few minutes)
    item_open.py finish task|action ID [--delay S] [--force]
                                                    close the item's session S seconds from now (default 20): the last
                                                    step of /sideproject work, after `sp work end`. Run from a herdr
                                                    pane, it closes only the session it runs in (--force: any)

The link names only an item. An item that is not a live item of yours on the tracker (GET /api/sessions/brief must
still give it an Open in Claude Code link) is refused, and so is any link that is not exactly
sideprojects-item://open?kind=task|action&id=<number>. The tracker may run on another machine and cannot see this Mac,
so every command here that changes what runs reports the whole list back to it (PUT /api/sessions/live).
"""
from __future__ import annotations   # the Side Project Tracker Item app may run this with the Mac's own Python 3.9

import argparse
import fcntl
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sp  # noqa: E402  the tracker's client (SP_URL, call, Unreachable, Refused)

HERDR = os.environ.get("HERDR_BIN", "/opt/homebrew/bin/herdr")
OWNER_NAME = os.environ.get("SP_OWNER_NAME", "").strip() or "You"
OWNER_REF = "the owner" if OWNER_NAME == "You" else OWNER_NAME

HERDR_SESSION = "sideprojects"
SERVER_JOB = os.environ.get("HERDR_SERVER_JOB", "")  # launchd label of the job running `herdr server`, if any
SCHEME = "sideprojects-item"
KINDS = ("task", "action")
MAX_ID = 2**63 - 1                              # the tracker's largest id (SQLite's INTEGER)
STATE_DIR = Path.home() / ".sideprojects"
STATE_FILE = STATE_DIR / "item-sessions.json"   # agent name -> what we know of its session (pane, workspace, link)
LOCK_FILE = STATE_DIR / "item-open.lock"        # one open, status or finish at a time: two quick clicks, one session
LOG = Path.home() / "Library" / "Logs" / "sideprojects-item.log"
OSASCRIPT = "/usr/bin/osascript"
LAUNCHCTL = "/bin/launchctl"
PS = "/bin/ps"

# The tracker's folder rule (app/logic/sessions.py folder()), again here: a link must never start a session in an
# excluded folder, whatever the tracker says. The same settings as the server's (see .env.example).
HOME = os.environ.get("SP_HOME", os.path.expanduser("~"))
DEV_ROOT = os.environ.get("SP_DEV_ROOT", f"{HOME}/dev")
EXCLUDED = tuple(p.strip().rstrip("/") for p in os.environ.get("SP_SESSION_EXCLUDE", "").split(",") if p.strip())
TRACKER = os.environ.get("SP_TRACKER_DIR", str(HERE.parents[2]))

AGENT_RE = re.compile(r"^(task|action)-([1-9][0-9]{0,18})$")    # herdr names: [a-z][a-z0-9_-]{0,31}
WORKSPACE_RE = re.compile(r"^w[0-9]{1,6}$")
REMOTE_RE = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9]{1,120}")
TITLE_DROP = re.compile(r"[^A-Za-z0-9 ,.:()&+-]")              # a label and a session name: no quotes, no escapes
TITLE_CHARS = 60
STAMP = "%Y-%m-%dT%H:%M:%SZ"
PROMPT_WAIT_S = 12          # at the start: how long to wait for Claude's input box before leaving it to a waiter
PENDING_WAIT_S = 180        # the waiter: how long it keeps looking for the input box
PENDING_MARGIN_S = 60       # a held-back prompt is typed only until the waiter's time is up (pending_expired)
REMOTE_WAIT_S = 5           # at the start: how long to wait for the Remote Control link to show
FINISH_DELAY_S = 20         # finish: Claude's last message stays on screen this long
CLOSING_GRACE_S = 60        # after finish's delay: a session still running this much later is reported again

# Claude Code can open on a question before its input box. Typing the prompt then lands in that question, so it is typed
# only once the input box shows and no question does.
DIALOG_MARKS = ("new MCP server", "Select any you wish to enable", "Do you trust", "trust the files", "Esc to reject",
                "Enter to confirm", "Yes, proceed", "Press Enter to continue")
INPUT_MARKS = ("? for shortcuts", "shift+tab to cycle", "bypass permissions", "auto mode", "accept edits on")


class Refusal(ValueError):
    """The link or the item is refused: nothing was started."""


class HerdrError(RuntimeError):
    """herdr failed or is not running."""


# ---- the link and the item ----

def check_ref(kind: str, ref) -> tuple[str, int]:
    text = str(ref)
    if kind not in KINDS:
        raise Refusal(f"not an item kind: {kind!r} (task or action)")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", text) or int(text) > MAX_ID:
        raise Refusal(f"not an item id: {text[:30]!r}")
    return kind, int(text)


def parse_url(url: str) -> tuple[str, int]:
    """(kind, id) from sideprojects-item://open?kind=task&id=313, which carries exactly those two and nothing else."""
    if not isinstance(url, str) or len(url) > 200 or any(ord(c) < 33 or c == "\\" for c in url):
        raise Refusal("not a sideprojects-item link")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != SCHEME or parts.netloc != "open" or parts.path not in ("", "/") or parts.fragment:
        raise Refusal("not a sideprojects-item://open link")
    try:
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise Refusal("the link's query cannot be read") from None
    if set(query) != {"kind", "id"} or any(len(v) != 1 for v in query.values()):
        raise Refusal("the link must carry exactly one kind and one id, and nothing else")
    return check_ref(query["kind"][0], query["id"][0])


def agent_name(kind: str, ref: int) -> str:
    return f"{kind}-{int(ref)}"


def prompt_for(kind: str, ref: int) -> str:
    """What is typed into the session. Built here, never taken from the tracker: only this text reaches the terminal."""
    return f"/sideproject work {kind} {int(ref)}"


def clean_title(title) -> str:
    spaced = re.sub(r"\s+", " ", str(title or ""))
    return re.sub(r" +", " ", TITLE_DROP.sub("", spaced)).strip()[:TITLE_CHARS].strip()


def folder(local_path: str | None) -> str:
    """The tracker's rule: the project's own folder when it is an absolute path under SP_DEV_ROOT and not under an
    excluded folder (compared without case, as the Mac's disk is), else the tracker's folder."""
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


def folder_exists(path: str) -> bool:
    return os.path.isdir(path)


def real_path(path: str) -> str:
    return os.path.realpath(path)


def checked_folder(path: str | None) -> str:
    """Where the session starts: the folder rule applied again, also to where a symlink really leads, and the folder
    must be on this Mac; otherwise the tracker's folder."""
    cwd = folder(path)
    if cwd == TRACKER:
        return TRACKER
    if not folder_exists(cwd) or folder(real_path(cwd)) == TRACKER:
        return TRACKER
    return cwd


def tracker_item(kind: str, ref: int) -> dict:
    """The item's brief from the tracker. Refuses an item that is not there or no longer carries a link (not the owner's,
    not in Now or Next, decided, a money approval), and refuses when the tracker cannot be asked."""
    try:
        found = sp.call("GET", f"/api/sessions/brief?kind={kind}&ref={int(ref)}", timeout=15)
    except sp.Refused as e:
        if e.status == 404:
            raise Refusal(f"{kind} {ref} is not on the tracker") from None
        raise Refusal(f"the tracker refused {kind} {ref} ({e.status}: {str(e.detail)[:200]})") from None
    except sp.Unreachable as e:
        raise Refusal(f"cannot check {kind} {ref} with the tracker: {e}") from None
    if not isinstance(found, dict) or not found.get("open_in_claude"):
        why = (found.get("waits_on") if isinstance(found, dict) else "") or "it has no Open in Claude Code link"
        raise Refusal(f"{kind} {ref} is not waiting for {OWNER_REF}: {str(why)[:200]}")
    return found


# ---- herdr ----

def herdr_env() -> dict:
    env = {**os.environ, "HERDR_SESSION": HERDR_SESSION}
    env.pop("HERDR_SOCKET_PATH", None)          # run from inside a herdr pane, it would point at that pane's server
    return env


def herdr_raw(*args: str, timeout: int = 90) -> str:
    try:
        r = subprocess.run([HERDR, *args], capture_output=True, text=True, timeout=timeout, env=herdr_env(),
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HerdrError(f"herdr {' '.join(args[:2])}: {e}") from None
    if r.returncode != 0:
        raise HerdrError(f"herdr {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout or ""


def herdr(*args: str, timeout: int = 90) -> dict:
    """A herdr control command's JSON `result`."""
    try:
        return json.loads(herdr_raw(*args, timeout=timeout) or "{}").get("result") or {}
    except (ValueError, AttributeError):
        return {}


def kickstart() -> None:
    if SERVER_JOB:
        subprocess.run([LAUNCHCTL, "kickstart", f"gui/{os.getuid()}/{SERVER_JOB}"], capture_output=True, timeout=10)


def ensure_server(tries: int = 20, pause: float = 0.5) -> None:
    """A launchd job (HERDR_SERVER_JOB) keeps the server up; ask launchd to start it if it is down, and wait briefly."""
    for n in range(tries):
        try:
            herdr("workspace", "list", timeout=10)
            return
        except HerdrError:
            if n % 10 == 0:
                kickstart()
            time.sleep(pause)
    raise HerdrError(f"the herdr '{HERDR_SESSION}' server is not running: start it with "
                     f"`HERDR_SESSION={HERDR_SESSION} herdr server`" + (f" (job {SERVER_JOB})" if SERVER_JOB else ""))


def live_agents() -> dict:
    """{agent name: herdr's row} for every live item agent in the sideprojects session. Raises HerdrError."""
    found = {}
    for a in herdr("agent", "list", timeout=15).get("agents") or []:
        name = str(a.get("name") or "")
        if AGENT_RE.match(name):
            found[name] = a
    return found


def workspaces() -> list[dict]:
    return herdr("workspace", "list", timeout=15).get("workspaces") or []


def ours(workspace: dict, name: str) -> bool:
    """Is this the item's own workspace (labelled "task-313 <title>")?"""
    label = str(workspace.get("label") or "")
    return label == name or label.startswith(name + " ")


def close_workspace(ws_id: str) -> None:
    if WORKSPACE_RE.match(ws_id or ""):
        try:
            herdr("workspace", "close", ws_id, timeout=15)
        except HerdrError as e:
            print(f"could not close {ws_id}: {e}", file=sys.stderr)


def close_leftovers(name: str) -> list[str]:
    """Workspaces of this item whose Claude has gone (it was quit; the shell is left): closed before a new start, so an
    item never has two."""
    closed = []
    for w in workspaces():
        ws_id = str(w.get("workspace_id") or "")
        if ours(w, name) and WORKSPACE_RE.match(ws_id):
            close_workspace(ws_id)
            closed.append(ws_id)
    return closed


def blocked_start(name: str, pane: str, error: HerdrError) -> dict | None:
    """herdr (0.9.0) fails `agent start` with agent_not_ready when Claude opens on a question (trust this folder, new
    MCP servers): the agent is there, blocked, waiting for the owner's answer. That is a start, with the prompt held back
    until the input box shows. Its herdr row when the agent runs in our new pane; None when it is not there (Claude
    did not start), which stays a failed start."""
    if "agent_not_ready" not in str(error):
        return None
    try:
        a = herdr("agent", "get", name, timeout=15).get("agent") or {}
    except HerdrError:
        return None
    return a if str(a.get("pane_id") or "") == pane and str(a.get("name") or "") == name else None


def screen(name: str, source: str = "recent-unwrapped", lines: int = 200) -> str:
    try:
        return herdr_raw("agent", "read", name, "--source", source, "--lines", str(lines), timeout=15)
    except HerdrError:
        return ""


def remote_url(name: str) -> str:
    found = REMOTE_RE.findall(screen(name))
    return found[-1] if found else ""


def at_input_box(name: str) -> bool:
    shown = screen(name, "visible", 60)
    return any(m in shown for m in INPUT_MARKS) and not any(m in shown for m in DIALOG_MARKS)


def send_prompt(pane: str, prompt: str) -> bool:
    """Type the prompt into the pane (text only, no Enter). False when herdr could not (the pane has just closed)."""
    try:
        herdr("pane", "send-text", pane, prompt, timeout=15)
        return True
    except HerdrError as e:
        print(f"could not type the prompt into {pane}: {e}", file=sys.stderr)
        return False


def type_prompt(name: str, pane: str, prompt: str, wait_s: float) -> bool:
    """Type the prompt (not sent: no Enter) once Claude shows its input box; False if a question is still in the way
    (or herdr could not type it), and the waiter tries again."""
    deadline = time.monotonic() + wait_s
    while True:
        if at_input_box(name):
            return send_prompt(pane, prompt)
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def pending_expired(s: dict) -> bool:
    """Is it too late to type this session's held-back prompt? It is typed only while open's own wait and the waiter's
    could still be running; after that the owner has the session to themselves (they may be typing or working in it), so a late
    status run must not add "/sideproject work ..." to their input box."""
    try:
        started = datetime.strptime(s.get("started_at") or "", STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    window = PROMPT_WAIT_S + REMOTE_WAIT_S + PENDING_WAIT_S + PENDING_MARGIN_S
    return (datetime.now(timezone.utc) - started).total_seconds() > window


def type_if_ready(st: dict, name: str) -> bool:
    """Under the lock: type a prompt still pending, if the input box shows now. True when it was typed. A prompt held
    back past pending_expired is dropped (prompt_pending cleared), never typed."""
    s = st.get(name) or {}
    if not s.get("prompt_pending"):
        return False
    if pending_expired(s):
        s["prompt_pending"] = False
        return False
    if not s.get("pane") or not at_input_box(name):
        return False
    if not send_prompt(s["pane"], prompt_for(s["kind"], s["ref"])):
        return False
    s["prompt_pending"] = False
    return True


# ---- on this Mac ----

def stamp() -> str:
    return datetime.now(timezone.utc).strftime(STAMP)


def load_state() -> dict:
    try:
        found = json.loads(STATE_FILE.read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(STATE_FILE)


@contextmanager
def locked():
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def spawn(args: list[str], env: dict | None = None) -> None:
    """A detached process that outlives this one (the closing timer, the prompt waiter)."""
    subprocess.Popen(args, env=env, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def run_osascript(script: str) -> None:
    """Never raises: a window or a notification must not stop the session being logged and reported. The first time,
    macOS holds osascript on its question "Side Project Tracker Item wants to control iTerm" until the owner answers it."""
    try:
        r = subprocess.run([OSASCRIPT, "-e", script], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        print("osascript did not finish in 20 s (is macOS asking whether Side Project Tracker Item may control iTerm?)",
              file=sys.stderr)
        return
    except OSError as e:
        print(f"osascript could not run: {e}", file=sys.stderr)
        return
    if r.returncode:
        print(f"osascript rc={r.returncode}: {r.stderr.strip()[:300]}", file=sys.stderr)


def notify(message: str) -> None:
    """A Mac notification: a refused link otherwise does nothing the owner can see."""
    run_osascript(f"display notification {applescript_string(message[:200])} with title \"Side Project Tracker\"")


def processes() -> list[str]:
    try:
        r = subprocess.run([PS, "-axo", "command="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []                               # then a new window is opened; it takes the session over
    return r.stdout.splitlines()


def attached_in_terminal(name: str) -> bool:
    """Is a window already showing this item's session (a direct attach to its agent)?"""
    pattern = re.compile(rf"\bherdr\b.*\bagent attach {re.escape(name)}(\s|$)")
    return any(pattern.search(line) for line in processes())


def bring_forward(name: str) -> None:
    """Show the session in iTerm as plain Claude Code: a window attached straight to the item's agent (herdr only keeps
    it alive). Closing the window leaves Claude running. If a window already shows it, iTerm comes to the front. One
    window types at a time: the newest takes over, and the older one waits for Enter to take it back."""
    if attached_in_terminal(name):
        run_osascript('tell application "iTerm" to activate')
        return
    attach = (f"HERDR_SESSION={HERDR_SESSION} {shlex.quote(HERDR)} agent attach {name} --takeover "
              f"2>>{shlex.quote(str(LOG))}")
    ask = shlex.quote(f"{name} is open in another window. Enter brings it back here; or close this window. ")
    cmd = (f"while {attach}; do printf '%s' {ask}; read -r _; done; "
           f"echo {shlex.quote(f'The {name} session has ended.')}; sleep 10; exit")
    run_osascript('tell application "iTerm"\n  activate\n  create window with default profile\n'
                  f"  tell current session of current window to write text {applescript_string(cmd)}\nend tell")


# ---- the commands ----

def report(found: dict) -> bool:
    """Tell the tracker which item sessions run (the whole list replaces the last). False when it could not be told."""
    body = {"sessions": [{"kind": s["kind"], "ref": s["ref"],
                          "status": re.sub(r"[^a-z_]", "_", str(s.get("status") or "").lower())[:20],
                          "remote_url": s.get("remote_url") if REMOTE_RE.fullmatch(s.get("remote_url") or "") else "",
                          "started_at": s.get("started_at") if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
                                                                            s.get("started_at") or "") else ""}
                         for s in found.values()][:100]}
    try:
        sp.call("PUT", "/api/sessions/live", body, timeout=15)
        return True
    except (sp.Unreachable, sp.Refused) as e:
        print(f"could not tell the tracker which sessions run: {e}", file=sys.stderr)
        return False


def log_opened(kind: str, ref: int, where: str) -> None:
    """Log on the tracker that a session was started for the item (event `opened`). Only a start is logged, never a
    click that finds the live session: a session lives for days, and the log would read a second press as a second
    session. Queued like every `sp` write when the tracker cannot be reached; never stands between the owner and the
    session, and never writes to this command's JSON output."""
    try:
        with redirect_stdout(sys.stderr):
            sp.write("POST", "/api/sessions", {"event": "opened", "kind": kind, "ref": int(ref), "where": where},
                     f"session opened on {kind} {ref}")
    except sp.Refused as e:
        print(f"the tracker did not log the session as opened: {e}", file=sys.stderr)


def closing(s: dict) -> bool:
    """finish was asked for this session and its time has not run out (it is about to close: not reported, not
    reopened)."""
    when = s.get("closing_at") or ""
    try:
        asked = datetime.strptime(when, STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    waited = (datetime.now(timezone.utc) - asked).total_seconds()
    return waited < int(s.get("closing_delay") or FINISH_DELAY_S) + CLOSING_GRACE_S


def open_item(kind: str, ref, focus: bool = True, where: str = "cli") -> dict:
    """Start the item's session, or find the live one; bring it forward unless `focus` is False. A start is logged as
    `opened` (`where`: "link" from the Side Project Tracker Item app, "cli" by hand); finding the live one logs nothing."""
    kind, ref = check_ref(kind, ref)
    brief = tracker_item(kind, ref)             # refused before herdr is touched
    name = agent_name(kind, ref)
    title = clean_title((brief.get("item") or {}).get("title"))
    label = f"{name} {title}".strip()
    cwd = checked_folder(brief.get("folder"))
    if not folder_exists(cwd):
        raise Refusal(f"the folder {cwd} is not on this Mac")
    ensure_server()
    created = False
    with locked():
        st = load_state()
        live = live_agents()
        if name in live and closing(st.get(name) or {}):
            raise Refusal(f"the {name} session is closing; open it again in a minute")
        if name in live:
            a = live[name]
            entry = st.setdefault(name, {"kind": kind, "ref": ref, "agent": name, "cwd": a.get("cwd") or "",
                                         "title": title, "started_at": "", "remote_url": "", "prompt_pending": False})
            entry.update(pane=a.get("pane_id") or entry.get("pane"),
                         workspace=a.get("workspace_id") or entry.get("workspace"))
        else:
            close_leftovers(name)
            made = herdr("workspace", "create", "--cwd", cwd, "--label", label, "--no-focus")
            ws_id = str((made.get("workspace") or {}).get("workspace_id") or "")
            pane = str((made.get("root_pane") or {}).get("pane_id") or "")
            if not pane:
                close_workspace(ws_id)
                raise HerdrError("herdr gave no pane for the new workspace")
            try:
                started = herdr("agent", "start", name, "--kind", "claude", "--pane", pane, "--timeout", "60000",
                                "--", "--remote-control", label, timeout=90)
            except HerdrError as e:
                blocked = blocked_start(name, pane, e)
                if blocked is None:
                    close_workspace(ws_id)      # no empty workspace left behind
                    raise
                started = {"agent": blocked}    # on a startup question: the prompt waits for the input box
            a = started.get("agent") or {"name": name, "pane_id": pane, "workspace_id": ws_id}
            entry = st[name] = {"kind": kind, "ref": ref, "agent": name, "pane": pane,
                                "workspace": a.get("workspace_id") or ws_id, "cwd": cwd, "title": title,
                                "started_at": stamp(), "remote_url": "", "prompt_pending": False}
            entry["prompt_pending"] = not type_prompt(name, pane, prompt_for(kind, ref), PROMPT_WAIT_S)
            created = True
        for n in range(REMOTE_WAIT_S * 2 if created else 1):
            if entry.get("remote_url"):
                break
            entry["remote_url"] = remote_url(name)
            if not entry["remote_url"] and n + 1 < REMOTE_WAIT_S * 2:
                time.sleep(0.5)
        save_state(st)
    if entry.get("prompt_pending"):
        spawn([sys.executable, str(Path(__file__).resolve()), "type-prompt", name])
    if focus:
        bring_forward(name)                     # first: the tracker calls below must not hold up the window
    if created:
        log_opened(kind, ref, where)
    status(push=True)
    return {"at": stamp(), "kind": kind, "ref": ref, "agent": name, "created": created,
            "status": a.get("agent_status") or "", "pane": entry.get("pane"), "workspace": entry.get("workspace"),
            "cwd": entry.get("cwd"), "remote_url": entry.get("remote_url") or "",
            "prompt_pending": bool(entry.get("prompt_pending"))}


def wait_for_prompt(name: str, wait_s: float = PENDING_WAIT_S) -> bool:
    """The detached waiter: type a pending prompt as soon as Claude's input box shows (the owner answered its question)."""
    deadline = time.monotonic() + wait_s
    while True:
        with locked():
            st = load_state()
            if not (st.get(name) or {}).get("prompt_pending"):
                return False
            typed = type_if_ready(st, name)
            if not st[name].get("prompt_pending"):         # typed, or too late and dropped
                save_state(st)
                return typed
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)


def status(push: bool = True) -> dict:
    """{agent name: {kind, ref, status, remote_url, started_at, title, workspace, prompt_pending}} for the live item
    sessions; forgets ended ones; types a prompt still pending (within pending_expired's window; a pane that will not
    take it is left for the next run); reports the list to the tracker. When herdr does not answer nothing is known, so
    nothing is reported (the tracker shows its last report as "last seen")."""
    with locked():
        st = load_state()
        try:
            live = live_agents()
        except HerdrError as e:
            print(f"herdr is not answering, nothing reported: {e}", file=sys.stderr)
            return {}
        found = {}
        for name, a in live.items():
            kind, ref = AGENT_RE.match(name).group(1), int(AGENT_RE.match(name).group(2))
            s = st.setdefault(name, {"kind": kind, "ref": ref, "agent": name, "title": "", "started_at": "",
                                     "remote_url": "", "prompt_pending": False})
            s.update(kind=kind, ref=ref, pane=a.get("pane_id") or s.get("pane"),
                     workspace=a.get("workspace_id") or s.get("workspace"))
            if not s.get("remote_url"):
                s["remote_url"] = remote_url(name)
            type_if_ready(st, name)
            if closing(s):
                continue
            found[name] = {"kind": kind, "ref": ref, "status": a.get("agent_status") or "",
                           "remote_url": s.get("remote_url") or "", "started_at": s.get("started_at") or "",
                           "title": s.get("title") or "", "workspace": s.get("workspace") or "",
                           "prompt_pending": bool(s.get("prompt_pending"))}
        for gone in [n for n in st if n not in live]:
            st.pop(gone)
        save_state(st)
    if push:
        report(found)
    return found


def caller_is(a: dict) -> bool | None:
    """Does this command run in the agent's own pane? herdr gives every pane HERDR_SESSION and HERDR_PANE_ID, and the
    item's Claude Code (and so its `finish`) runs in its pane. None when not run from a herdr pane (the owner by hand, a
    session opened by the plain link): nothing to compare."""
    pane = os.environ.get("HERDR_PANE_ID", "")
    if not pane:
        return None
    return os.environ.get("HERDR_SESSION", "") == HERDR_SESSION and pane == str(a.get("pane_id") or "")


def finish(kind: str, ref, delay: int = FINISH_DELAY_S, force: bool = False) -> dict:
    """Close the item's session `delay` seconds from now (its last message stays on screen until then). Only the item's
    own workspace in the sideprojects session is ever closed, and, run from a herdr pane, only when that pane is the
    item's own: a session that names the wrong id must not close another item's live session (`force` skips this)."""
    kind, ref = check_ref(kind, ref)
    delay = max(0, min(int(delay), 600))
    name = agent_name(kind, ref)
    with locked():
        st = load_state()
        try:
            a = live_agents().get(name)
        except HerdrError:
            a = None
        if not a:
            st.pop(name, None)
            save_state(st)
            done = {"kind": kind, "ref": ref, "closed": False, "message": f"No session is running for {kind} {ref}."}
        else:
            if caller_is(a) is False and not force:
                raise Refusal(f"this is not the {name} session (it runs in herdr pane {a.get('pane_id') or '?'} of "
                              f"'{HERDR_SESSION}'; this command in {os.environ.get('HERDR_PANE_ID')} of "
                              f"'{os.environ.get('HERDR_SESSION', '')}'): left open. Check the id; --force closes it "
                              "from elsewhere")
            ws_id = str(a.get("workspace_id") or "")
            shown = next((w for w in workspaces() if str(w.get("workspace_id") or "") == ws_id), None)
            if not WORKSPACE_RE.match(ws_id) or not shown or not ours(shown, name):
                raise HerdrError(f"the {name} session's workspace ({ws_id or 'none'}) is not labelled as its own: "
                                 "left open")
            spawn(["/bin/sh", "-c", 'sleep "$1"; exec "$2" workspace close "$3"', "sh", str(delay), HERDR, ws_id],
                  env=herdr_env())
            st.setdefault(name, {"kind": kind, "ref": ref, "agent": name}).update(closing_at=stamp(),
                                                                                  closing_delay=delay)
            save_state(st)
            done = {"kind": kind, "ref": ref, "closed": True, "workspace": ws_id,
                    "message": f"The {name} session closes in {delay} seconds."}
    status(push=True)
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="item_open.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("open")
    c.add_argument("kind", choices=KINDS)
    c.add_argument("ref")
    c.add_argument("--no-focus", dest="focus", action="store_false")
    c = sub.add_parser("open-url")
    c.add_argument("url")
    c = sub.add_parser("status")
    c.add_argument("--no-push", dest="push", action="store_false")
    c = sub.add_parser("finish")
    c.add_argument("kind", choices=KINDS)
    c.add_argument("ref")
    c.add_argument("--delay", type=int, default=FINISH_DELAY_S)
    c.add_argument("--force", action="store_true", help="close it even from another herdr pane")
    c = sub.add_parser("type-prompt", help=argparse.SUPPRESS)     # the detached waiter open starts
    c.add_argument("name")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "open":
            result = open_item(a.kind, a.ref, focus=a.focus, where="cli")
        elif a.cmd == "open-url":
            try:
                result = open_item(*parse_url(a.url), focus=True, where="link")
            except (Refusal, HerdrError) as e:
                notify(f"Not opened: {e}")
                raise
        elif a.cmd == "status":
            result = status(push=a.push)
        elif a.cmd == "finish":
            result = finish(a.kind, a.ref, a.delay, force=a.force)
        else:
            if not AGENT_RE.match(a.name):
                raise Refusal("not an item session name")
            result = {"typed": wait_for_prompt(a.name)}
    except Refusal as e:
        print(json.dumps({"at": stamp(), "error": str(e), "refused": True}))
        return 1
    except HerdrError as e:
        print(json.dumps({"at": stamp(), "error": str(e)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
