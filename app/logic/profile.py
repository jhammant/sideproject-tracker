"""A project's details: which are still empty, and the agent filling them in.

The agent may fill a detail that is empty, or correct one it filled itself. A detail the owner typed is theirs: the agent
cannot change it here (it can propose the change as an action). Every fill is logged as one finished action, so
it shows on the Agent page with where the answer came from.
"""
import json
import sqlite3

from .. import config, db
from . import agent as agent_logic, projects as project_logic
from .util import get_setting, insert, set_setting

FILLABLE = ("tagline", "description", "category", "revenue_model", "url", "repo", "hosting", "launched_on",
            "north_star", "north_star_target", "tags")
HAS_PAGES = ("product", "site", "game", "api")
WHY = {
    "tagline": "one line saying what it is, for the overview",
    "description": "a short paragraph: what it does, who it is for, how it earns or could earn",
    "category": "the family it belongs to; use a name already in use where one fits",
    "revenue_model": "ads, subscriptions, one-off, affiliate, or none when it is not meant to earn",
    "url": "its public address",
    "repo": "owner/name on GitHub",
    "hosting": "self-hosted, aws, railway, vercel, github or none",
    "launched_on": "the day it went public (first release, first deploy or first commit on the live branch)",
    "north_star": "the one number it is judged on, named as a metric the site holds where possible",
}


def is_empty(value) -> bool:
    return value in (None, "", "[]") or value == []


def wanted(project: dict) -> tuple:
    """The details worth having for this kind of project at this stage."""
    fields = ["tagline", "description", "category", "revenue_model"]
    live = project["status"] == "live"
    if project["kind"] in HAS_PAGES and project["status"] in ("live", "building"):
        fields.append("url")
    if project["kind"] == "oss":
        fields.append("repo")
    if live:
        fields += ["launched_on", "hosting"]
    if live and project["kind"] in ("product", "site", "game", "oss"):
        fields.append("north_star")
    return tuple(fields)


def missing(project: dict) -> list[str]:
    return [f for f in wanted(project) if is_empty(project.get(f))]


def filled_by_agent(conn: sqlite3.Connection) -> dict:
    saved = get_setting(conn, "agent_filled", {}) or {}
    return saved if isinstance(saved, dict) else {}


def owner_changed(conn: sqlite3.Connection, slug: str, fields) -> None:
    """the owner edited these details by hand: they are theirs now, and the agent may not overwrite them."""
    saved = filled_by_agent(conn)
    mine = saved.get(slug)
    if not isinstance(mine, dict) or not any(f in mine for f in fields):
        return
    saved[slug] = {f: v for f, v in mine.items() if f not in fields}
    set_setting(conn, "agent_filled", saved)


def gaps(conn: sqlite3.Connection, limit: int = 20, project: str | None = None, earning_only: bool = False) -> dict:
    """The projects with details missing, most important first, with what is already known about each."""
    found = db.rows(conn, "SELECT * FROM projects WHERE status != 'retired' ORDER BY priority, name COLLATE NOCASE")
    hosts: dict = {}
    for r in db.rows(conn, "SELECT project_id, host FROM project_hosts ORDER BY is_primary DESC, host"):
        hosts.setdefault(r["project_id"], []).append(r["host"])
    in_use = sorted({p["category"] for p in found if p["category"]}, key=str.lower)
    rows, complete, off = [], 0, 0
    for p in found:
        if project and p["slug"] != project:
            continue
        if earning_only and not project and p["revenue_model"] not in agent_logic.EARNING_MODELS:
            continue
        lacks = missing(p)
        if not lacks:
            complete += 1
            continue
        if p["agent_mode"] == "off":
            off += 1
            continue
        rows.append({
            "slug": p["slug"], "name": p["name"], "kind": p["kind"], "status": p["status"], "priority": p["priority"],
            "agent_mode": p["agent_mode"], "missing": lacks,
            "known": {k: p[k] for k in ("tagline", "url", "repo", "local_path", "hosting", "category", "revenue_model")
                      if not is_empty(p[k])} | ({"hosts": hosts[p["id"]]} if p["id"] in hosts else {}),
            "fill": f"POST /api/agent/projects/{p['slug']}/fill",
        })
    rows.sort(key=lambda r: (r["priority"], r["status"] != "live", -len(r["missing"]), r["name"].lower()))
    return {"projects_with_gaps": len(rows), "complete": complete, "agent_off": off,
            "missing_total": sum(len(r["missing"]) for r in rows),
            "what_each_is": WHY, "categories_in_use": in_use,
            "suggested_categories": list(project_logic.DEFAULT_CATEGORIES),
            "projects": rows[:limit]}


def fill(conn: sqlite3.Connection, project: dict, fields: dict, evidence: str = "", run_id: int | None = None) -> dict:
    """Write the details the agent may write; say why each of the others was left. Logs one action when anything
    was written."""
    if project["agent_mode"] == "off":
        raise agent_logic.Refused(403, "the agent is switched off for this project (agent_mode is 'off')")
    agent_logic.check_scope(conn, project, "agent")
    if project["agent_mode"] == "propose":
        raise agent_logic.Refused(409, "this project is on 'propose': log the values as a proposed action instead")
    saved = filled_by_agent(conn)
    mine = dict(saved.get(project["slug"]) or {})
    apply, skipped = {}, {}
    for name, value in fields.items():
        if name not in FILLABLE:
            skipped[name] = "not a detail the agent fills in"
        elif is_empty(value):
            skipped[name] = "empty value"
        elif not is_empty(project.get(name)) and name not in mine:
            skipped[name] = f"already set by {config.OWNER_REF}: propose the change as an action instead"
        elif project.get(name) == value or (name == "tags" and json.loads(project.get("tags") or "[]") == value):
            skipped[name] = "already has this value"
        else:
            apply[name] = value
    if not apply:
        return {"project": project["slug"], "filled": {}, "skipped": skipped, "action": None,
                "still_missing": missing(project)}
    after = project_logic.change(conn, project, apply)
    now = db.now()
    for name in apply:
        mine[name] = {"at": now, "run_id": run_id}
    saved[project["slug"]] = mine
    set_setting(conn, "agent_filled", saved)

    def show(value) -> str:
        text = ", ".join(value) if isinstance(value, list) else str(value)
        return text if len(text) <= 160 else text[:159] + "…"

    names = ", ".join(apply)
    action_id = insert(conn, "actions", {
        "run_id": run_id, "project_id": project["id"], "kind": "ops", "risk": "auto", "status": "done",
        "title": f"Filled in {len(apply)} detail{'s' if len(apply) != 1 else ''}: {names}"[:300],
        "detail": "\n".join(f"- **{name}**: {show(value)}" for name, value in apply.items()),
        "result": evidence.strip(), "author": "agent", "created_at": now, "done_at": now,
    })
    return {"project": project["slug"], "filled": apply, "skipped": skipped, "action": action_id,
            "still_missing": missing(after)}
