"""Goals, tasks, notes, experiments and costs: five tables with the same create / list / change / delete shape."""
import json
import sqlite3

from .. import db
from . import growth, portfolio as portfolio_logic, sessions
from .util import insert, update

# table -> list order, and the PATCH fields that may be set to null.
RESOURCES = {
    "goals": {"order": "t.status != 'open', t.due IS NULL, t.due, t.id",
              "nullable": ("project", "baseline", "target", "due")},
    "tasks": {"order": "CASE t.lane WHEN 'now' THEN 0 WHEN 'next' THEN 1 WHEN 'later' THEN 2 ELSE 3 END, "
                       "t.position, t.priority, t.id",
              "nullable": ("project", "due")},
    "notes": {"order": "t.created_at DESC, t.id DESC", "nullable": ("project",)},
    "experiments": {"order": "t.created_at DESC, t.id DESC",
                    "nullable": ("baseline", "target", "result", "started", "ended", "min_count", "read_on")},
    "costs": {"order": "t.item COLLATE NOCASE, t.id", "nullable": ("project", "renews_on")},
}
HAS_CREATED_AT = ("goals", "tasks", "notes", "experiments")


def listing(conn: sqlite3.Connection, table: str, project_id: int | None = None, row_id: int | None = None,
            loaded: dict | None = None) -> list[dict]:
    """Rows with their project's slug and name, plus the worked-out fields (see `decorate`).
    `loaded` is a portfolio the caller already has, to save loading it again for goal progress."""
    found = db.rows(conn, f"""
        SELECT t.*, p.slug AS project, p.name AS project_name
        FROM {table} t LEFT JOIN projects p ON p.id = t.project_id
        WHERE (:project IS NULL OR t.project_id = :project) AND (:id IS NULL OR t.id = :id)
        ORDER BY {RESOURCES[table]['order']}""", {"project": project_id, "id": row_id})
    return decorate(conn, table, found, loaded)


def one(conn: sqlite3.Connection, table: str, row_id: int) -> dict | None:
    found = listing(conn, table, row_id=row_id)
    return found[0] if found else None


def decorate(conn: sqlite3.Connection, table: str, found: list[dict], loaded: dict | None = None) -> list[dict]:
    """goals get `current` and `progress`; experiments get `score`; costs get `monthly_gbp`; tasks get
    `open_in_claude` (the owner's in Now or Next, with `live` while its session runs: see logic/sessions.py), null for the
    rest."""
    if table == "tasks" and found:
        paths = sessions.local_paths(conn)
        live = sessions.live_map(conn)
        for r in found:
            r["open_in_claude"] = sessions.for_task(r, paths.get(r["project_id"]), live.get(("task", r["id"])))
    elif table == "experiments":
        found[:] = [growth.experiment_out(r) for r in found]
        for r in found:
            r["score"] = growth.idea_score(r)
    elif table == "costs":
        for r in found:
            r["monthly_gbp"] = portfolio_logic.monthly_gbp(r)
    elif table == "goals" and found:
        portfolio = loaded or portfolio_logic.load(conn)
        facts = {p["id"]: p for p in portfolio["projects"]}
        for r in found:
            mine = facts.get(r["project_id"])
            latest = portfolio["latest"].get(r["project_id"], {})
            r["current"] = portfolio_logic.resolve_metric(r["metric"], mine, latest) if mine else None
            r["progress"] = portfolio_logic.progress(r["current"], r["baseline"], r["target"])
            r["recordable"] = not why_not_recordable(r)
    return found


def why_not_recordable(goal: dict) -> str:
    """Why a goal's current value cannot be typed in ('' when it can): see `record_goal_value`."""
    key = portfolio_logic.metric_key(goal["metric"])
    if not goal["project_id"]:
        return "this goal belongs to no project, so there is nowhere to keep its number"
    if not key:
        return "this goal names no metric: edit the goal and give it one first"
    if key in portfolio_logic.METRIC_ALIASES:
        return f"'{goal['metric']}' is worked out from collected numbers and cannot be typed in"
    return ""


def record_goal_value(conn: sqlite3.Connection, goal: dict, value: float, day: str | None = None) -> dict:
    """Keep a hand-typed number for the goal's metric (source 'manual'), under the name the goal reads it by."""
    db.put_project_metric(conn, goal["project_id"], day or db.today(), portfolio_logic.metric_key(goal["metric"]),
                          value, "manual")
    return one(conn, "goals", goal["id"])


def stamps(table: str, values: dict, existing: dict | None = None) -> dict:
    """The fields the server sets for you: when a task was done, a goal closed, an experiment started or ended."""
    existing = existing or {}
    out = dict(values)
    if table == "experiments" and isinstance(values.get("pages"), list):
        out["pages"] = json.dumps(values["pages"])
    if table == "tasks" and "lane" in values:
        if values["lane"] == "done":
            out["done_at"] = existing.get("done_at") or db.now()
        else:
            out["done_at"] = None
    if table == "goals" and "status" in values:
        out["closed_at"] = None if values["status"] == "open" else (existing.get("closed_at") or db.now())
    if table == "experiments" and "status" in values:
        started = values.get("started") or existing.get("started")
        ended = values.get("ended") or existing.get("ended")
        if values["status"] in ("running", "done") and not started:
            out["started"] = db.today()
        if values["status"] in ("done", "dropped") and not ended:
            out["ended"] = db.today()
    return out


def end_of_lane(conn: sqlite3.Connection, lane: str) -> float:
    return conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS position FROM tasks WHERE lane = ?",
                        (lane,)).fetchone()["position"]


def create(conn: sqlite3.Connection, table: str, values: dict, project_id: int | None) -> dict:
    values = {k: v for k, v in values.items() if k != "project"}
    if table == "tasks" and values.get("position") is None:
        values["position"] = end_of_lane(conn, values["lane"])
    values = stamps(table, values)
    values["project_id"] = project_id
    if table in HAS_CREATED_AT:
        values["created_at"] = db.now()
    return one(conn, table, insert(conn, table, values))


def change(conn: sqlite3.Connection, table: str, existing: dict, values: dict) -> dict:
    values = stamps(table, values, existing)
    if table == "tasks" and values.get("lane") and values["lane"] != existing["lane"] and "position" not in values:
        values["position"] = end_of_lane(conn, values["lane"])
    update(conn, table, existing["id"], values)
    return one(conn, table, existing["id"])
