#!/usr/bin/env python3
"""A stand-in for /opt/homebrew/bin/herdr (v0.9.0) in the tests of skills/sideproject/scripts/item_open.py.

It answers the commands item_open.py uses, in herdr's JSON shapes, from a JSON state file named by FAKE_HERDR_STATE,
and records every call with the HERDR_SESSION it was made for. Nothing real is started: no server, no terminal, no
Claude Code.

State keys a test may set: running (false: every command fails as if the server were down), fail_create, fail_start,
fail_send (pane send-text fails, as for a pane that has just closed), start_status, start_screen (what the new agent's terminal shows; default: Claude's input box and a Remote Control
link), start_blocked (Claude opens on a question: as the real herdr 0.9.0 does, `agent start` fails with
agent_not_ready and the agent stays registered with agent_status "blocked"), screens (pane -> text), agents and
workspaces (as below).
"""
import fcntl
import json
import os
import sys
from pathlib import Path

INPUT_BOX = "> \n  ? for shortcuts                                  Remote Control active\n"
TRUST_QUESTION = (" Accessing workspace:\n\n Quick safety check: Is this a project you created or one you trust?\n\n"
                  " ❯ No, exit\n   Yes, I trust this folder\n\n Enter to confirm · Esc to cancel\n")


def fail(message: str, code: int = 1) -> int:
    print(json.dumps({"error": {"code": "fake", "message": message}}), file=sys.stderr)
    return code


def answer(kind: str, **result) -> int:
    print(json.dumps({"id": "1", "result": {"type": kind, **result}}))
    return 0


def handle(st: dict, argv: list[str]) -> int:
    if not st.get("running", True):
        return fail("herdr server is not running")
    workspaces, agents, screens, typed = st["workspaces"], st["agents"], st["screens"], st["typed"]
    head = argv[:2]
    if head == ["workspace", "list"]:
        return answer("workspace_list", workspaces=[
            {"workspace_id": ws, "label": w["label"], "number": n + 1, "pane_count": 1, "tab_count": 1,
             "focused": False, "agent_status": "", "active_tab_id": f"{ws}:t1"}
            for n, (ws, w) in enumerate(sorted(workspaces.items()))])
    if head == ["workspace", "create"]:
        if st.get("fail_create"):
            return fail("could not create the workspace")
        opts = dict(zip(argv[2::2], argv[3::2]))
        ws = f"w{st['next_ws']}"
        st["next_ws"] += 1
        workspaces[ws] = {"label": opts.get("--label", ""), "cwd": opts.get("--cwd", ""), "pane": f"{ws}:p1",
                          "focus": "--focus" in argv}
        return answer("workspace_created", workspace={"workspace_id": ws, "label": workspaces[ws]["label"]},
                      tab={"tab_id": f"{ws}:t1"}, root_pane={"pane_id": f"{ws}:p1"})
    if head == ["workspace", "close"]:
        ws = argv[2]
        if ws not in workspaces:
            return fail(f"no workspace {ws}")
        pane = workspaces.pop(ws)["pane"]
        for name in [n for n, a in agents.items() if a["workspace_id"] == ws]:
            agents.pop(name)
        screens.pop(pane, None)
        st.setdefault("closed", []).append(ws)
        return answer("workspace_closed", workspace_id=ws)
    if head == ["agent", "list"]:
        return answer("agent_list", agents=list(agents.values()))
    if head == ["agent", "start"]:
        name = argv[2]
        split = argv.index("--") if "--" in argv else len(argv)
        opts = dict(zip(argv[3:split:2], argv[4:split:2]))
        pane = opts.get("--pane", "")
        if st.get("fail_start"):
            return fail("agent_not_ready")
        if name in agents:
            return fail(f"agent name {name} is taken")
        ws = next((w for w, v in workspaces.items() if v["pane"] == pane), None)
        if ws is None:
            return fail(f"no pane {pane}")
        st["started"] = st.get("started", 0) + 1
        blocked = bool(st.get("start_blocked"))
        agents[name] = {"name": name, "agent": opts.get("--kind", ""),
                        "agent_status": "blocked" if blocked else st.get("start_status", "idle"),
                        "pane_id": pane, "workspace_id": ws, "tab_id": f"{ws}:t1", "cwd": workspaces[ws]["cwd"],
                        "args": argv[split + 1:], "interactive_ready": not blocked}
        if blocked:
            agents[name]["launch_pending"] = True
            screens[pane] = st.get("start_screen", TRUST_QUESTION)
            print(json.dumps({"error": {"code": "agent_not_ready",
                                        "message": f"agent {name} is blocked during startup and is not ready for "
                                                   "prompts"}, "id": "cli:agent:start"}))
            return 1
        screens[pane] = st.get("start_screen", INPUT_BOX + f"https://claude.ai/code/session_01Fake{st['started']}\n")
        return answer("agent_started", agent=agents[name])
    if head == ["agent", "get"]:
        name = argv[2]
        if name not in agents:
            return fail(f"agent {name} not found")
        return answer("agent_info", agent=agents[name])
    if head == ["agent", "read"]:
        name = argv[2]
        if name not in agents:
            return fail(f"no agent {name}")
        print(screens.get(agents[name]["pane_id"], ""))
        return 0
    if head == ["pane", "send-text"]:
        pane, text = argv[2], argv[3]
        if st.get("fail_send"):
            return fail(f"pane {pane} is closed")
        if not any(v["pane"] == pane for v in workspaces.values()):
            return fail(f"no pane {pane}")
        typed[pane] = typed.get(pane, "") + text
        return answer("pane_text_sent", pane_id=pane)
    return fail(f"fake herdr does not know: {' '.join(argv)}", 2)


def main(argv: list[str]) -> int:
    path = Path(os.environ["FAKE_HERDR_STATE"])
    with open(f"{path}.lock", "a") as lock:            # one command at a time, like the real server
        fcntl.flock(lock, fcntl.LOCK_EX)
        st = json.loads(path.read_text()) if path.exists() else {}
        for key, empty in (("next_ws", 1), ("workspaces", {}), ("agents", {}), ("screens", {}), ("typed", {}),
                           ("calls", [])):
            st.setdefault(key, empty)
        st["calls"].append({"args": argv, "session": os.environ.get("HERDR_SESSION", ""),
                            "socket": os.environ.get("HERDR_SOCKET_PATH", "")})
        try:
            return handle(st, argv)
        finally:
            path.write_text(json.dumps(st))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
