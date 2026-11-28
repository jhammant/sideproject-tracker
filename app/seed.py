"""Seeding from seed/*.json at startup.

Idempotent, and it never overwrites what the owner or the agent changed:
- a project is inserted by slug only when it is missing (and not when the owner deleted it);
- a seed host is added only when no project has it (and not when the owner removed it);
- costs come in with a new project only;
- north star, goals, ideas and tasks from growth.json fill a project once, and only what is still empty;
- growth.json's `portfolio.tasks` (tasks that belong to no project) are added once;
- a pattern row (auto 'unknown') exists for every project x pattern that applies to its kind.
Any of the three files may be missing or broken: that is reported in the summary, never raised.
"""
import json
import logging
import sqlite3
from pathlib import Path

from pydantic import ValidationError

from . import db
from .api import schemas
from .logic import catalogue, projects as project_logic
from .logic.util import clean_host, get_setting, insert, set_setting, slugify

log = logging.getLogger("sideprojects.seed")
FILES = ("projects.json", "playbooks.json", "growth.json")
PORTFOLIO = "(portfolio)"            # the marker in settings['growth_seeded'] for growth.json's portfolio tasks


def read_json(path: Path, problems: list[str]):
    """The parsed file, or None when it is missing (silently) or unreadable (with a note in `problems`)."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        problems.append(f"{path.name}: {error}")
        return None
    if not isinstance(data, dict):
        problems.append(f"{path.name}: expected a JSON object")
        return None
    return data


def validated(model, entry: dict, problems: list[str], label: str) -> dict | None:
    """`entry` checked against a request model. Fields the model rejects fall back to their defaults (with a
    note); an entry that still fails is skipped. Unknown fields are dropped."""
    data = {k: v for k, v in entry.items() if k in model.model_fields and v is not None}
    for _ in range(2):
        try:
            return model(**data).model_dump()
        except ValidationError as error:
            bad = {str(e["loc"][0]) for e in error.errors() if e["loc"]}
            details = "; ".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in error.errors())
            problems.append(f"{label}: {details}")
            data = {k: v for k, v in data.items() if k not in bad}
    return None


def seed_projects(conn: sqlite3.Connection, data: dict, summary: dict) -> None:
    problems = summary["problems"]
    deleted_slugs = set(get_setting(conn, "deleted_slugs", []) or [])
    deleted_hosts = set(get_setting(conn, "deleted_hosts", []) or [])
    for entry in data.get("projects") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name") or entry.get("slug"), str):
            problems.append("projects.json: skipped an entry with no name")
            continue
        entry = {**entry, "name": entry.get("name") or entry["slug"]}
        slug = entry.get("slug") or slugify(entry["name"])
        if slug in deleted_slugs:
            continue
        project = project_logic.by_slug(conn, slug)
        if not project:
            fields = validated(schemas.ProjectCreate, {**entry, "slug": slug, "hosts": []}, problems, f"project {slug}")
            if not fields:
                continue
            try:
                project = project_logic.create(conn, fields)
            except (project_logic.Conflict, project_logic.Invalid) as error:
                problems.append(f"project {slug}: {error}")
                continue
            summary["projects_added"] += 1
            for cost in entry.get("costs") or []:
                if not isinstance(cost, dict):
                    continue
                fields = validated(schemas.CostCreate, cost, problems, f"cost for {slug}")
                if fields:
                    fields.pop("project")
                    insert(conn, "costs", {**fields, "project_id": project["id"]})
                    summary["costs_added"] += 1
        elif isinstance(entry.get("category"), str) and entry["category"].strip() and not project["category"]:
            # the family was added to the seed after the first release: file the projects that have none yet
            conn.execute("UPDATE projects SET category = ? WHERE id = ?", (entry["category"].strip()[:60], project["id"]))
            summary["categories_set"] = summary.get("categories_set", 0) + 1
        for host in entry.get("hosts") or []:
            name = clean_host(host)
            if not name:
                problems.append(f"project {slug}: '{host}' is not a host name")
            elif name not in deleted_hosts and db.project_for_host(conn, name) is None:
                project_logic.add_host(conn, project["id"], name)
                summary["hosts_added"] += 1

    for entry in data.get("ignore") or []:
        if not isinstance(entry, dict) or not entry.get("kind") or not entry.get("key"):
            continue
        key = str(entry["key"]).strip()
        if entry["kind"] == "host":
            key = clean_host(key) or key
        now = db.now()
        summary["ignored"] += conn.execute("""
            INSERT INTO discovered(kind, key, label, detail, state, first_seen, last_seen)
            VALUES(?, ?, ?, ?, 'ignored', ?, ?)
            ON CONFLICT(kind, key) DO UPDATE SET state = 'ignored' WHERE discovered.state = 'new'""",
                                           (str(entry["kind"]), key, key, json.dumps({"why": entry.get("why") or ""}),
                                            now, now)).rowcount


def seed_growth(conn: sqlite3.Connection, data: dict, summary: dict) -> None:
    problems = summary["problems"]
    done = get_setting(conn, "growth_seeded", []) or []
    entries = data.get("projects")
    for slug, entry in (entries.items() if isinstance(entries, dict) else []):
        project = project_logic.by_slug(conn, slug)
        if not project or slug in done or not isinstance(entry, dict):
            continue
        pid, now = project["id"], db.now()

        def count(table: str) -> int:
            return conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE project_id = ?", (pid,)).fetchone()["n"]

        if not project["north_star"] and isinstance(entry.get("north_star"), str):
            target = entry.get("north_star_target")
            conn.execute(
                "UPDATE projects SET north_star = ?, north_star_target = COALESCE(north_star_target, ?) WHERE id = ?",
                (entry["north_star"][:300], target if isinstance(target, (int, float)) else None, pid))
        plans = (("goals", "goals", schemas.GoalCreate), ("ideas", "experiments", schemas.ExperimentCreate),
                 ("tasks", "tasks", schemas.TaskCreate))
        for field, table, model in plans:
            if count(table):
                continue
            for position, item in enumerate(entry.get(field) or []):
                if not isinstance(item, dict):
                    continue
                fields = validated(model, {**item, "project": slug}, problems, f"{field} for {slug}")
                if not fields:
                    continue
                fields.pop("project")
                if table == "experiments":
                    fields["status"] = "idea"
                    fields["pages"] = json.dumps(fields.get("pages") or [])
                if table == "tasks":
                    fields["position"] = fields["position"] if fields["position"] is not None else position
                insert(conn, table, {**fields, "project_id": pid, "created_at": now})
                summary[f"{field}_added"] += 1
        done.append(slug)

    # Tasks for the whole portfolio (no project): the questions only the owner can answer. Seeded once.
    portfolio = data.get("portfolio")
    if PORTFOLIO not in done and isinstance(portfolio, dict):
        for position, item in enumerate(portfolio.get("tasks") or []):
            fields = validated(schemas.TaskCreate, item, problems, "portfolio task") if isinstance(item, dict) else None
            if not fields:
                continue
            fields.pop("project")
            fields["position"] = fields["position"] if fields["position"] is not None else position
            insert(conn, "tasks", {**fields, "project_id": None, "created_at": db.now()})
            summary["tasks_added"] += 1
        done.append(PORTFOLIO)
    set_setting(conn, "growth_seeded", done)


def run(conn: sqlite3.Connection, seed_dir: Path | str) -> dict:
    """Load whatever seed files exist. Returns a summary (also kept in settings['seed_last'])."""
    seed_dir = Path(seed_dir)
    summary = {"files": [], "projects_added": 0, "hosts_added": 0, "costs_added": 0, "ignored": 0, "goals_added": 0,
               "ideas_added": 0, "tasks_added": 0, "pattern_rows_added": 0, "problems": []}
    before = conn.execute("SELECT COUNT(*) AS n FROM patterns").fetchone()["n"]
    loaded = {name: read_json(seed_dir / name, summary["problems"]) for name in FILES}
    summary["files"] = [name for name, data in loaded.items() if data is not None]

    if loaded["playbooks.json"] is not None:           # first: new projects get their pattern rows from it
        set_setting(conn, "playbooks", loaded["playbooks.json"])
    if loaded["projects.json"] is not None:
        seed_projects(conn, loaded["projects.json"], summary)
    if loaded["growth.json"] is not None:
        seed_growth(conn, loaded["growth.json"], summary)

    cat = catalogue.load(conn)
    for project in db.rows(conn, "SELECT id, kind FROM projects"):
        catalogue.ensure_rows(conn, project["id"], project["kind"], cat)
    summary["pattern_rows_added"] = conn.execute("SELECT COUNT(*) AS n FROM patterns").fetchone()["n"] - before

    set_setting(conn, "seed_last", {**summary, "at": db.now()})
    conn.commit()
    if summary["problems"]:
        log.warning("seed problems: %s", "; ".join(summary["problems"]))
    return summary
