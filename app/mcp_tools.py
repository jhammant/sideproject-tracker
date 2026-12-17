"""MCP's fixed tool catalogue. Each tool names the API operation whose authority rules it inherits."""
import sqlite3
from dataclasses import dataclass
from typing import Annotated, Callable

from fastapi import BackgroundTasks, HTTPException, Request
from pydantic import Field, StringConstraints

from . import access, db
from .api import agent as actions, projects, schemas
from .api.common import audit_write, authorize_project_id, project_id_for, project_or_404, row_or_404, sent
from .logic import chat_tools, planning, portfolio, revenue


@dataclass
class Call:
    conn: sqlite3.Connection
    request: Request
    background: BackgroundTasks


@dataclass(frozen=True)
class Tool:
    route: tuple[str, str]
    arguments: type[schemas.Body]
    run: Callable

    def available(self, fields=()):
        return access.actor.get() != "gaffer" or not access.requires_operator(self.route, fields)

    def describe(self):
        return {"name": self.run.__name__, "description": self.run.__doc__,
                "inputSchema": self.arguments.model_json_schema()}


TOOLS: dict[str, Tool] = {}


def tool(method, path, arguments):
    def register(fn):
        TOOLS[fn.__name__] = Tool((method, path), arguments, fn)
        return fn
    return register


class ProjectFilters(schemas.Body):
    status: schemas.Status | None = None
    family: schemas.Category | None = None


class Project(schemas.Body):
    slug: schemas.Slug


class TaskFilters(schemas.Body):
    lane: schemas.Lane | None = None
    project: schemas.Slug | None = None


RowId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class TaskUpdate(schemas.Body):
    task_id: RowId
    lane: schemas.Lane | None = None
    detail: schemas.Markdown | None = None


class Proposal(schemas.Body):
    title: schemas.Title
    detail: schemas.Markdown = ""
    project: schemas.Slug | None = None
    kind: schemas.ActionKind = "ops"


class Log(Proposal):
    evidence: Annotated[schemas.Markdown, StringConstraints(strip_whitespace=True, min_length=1)]
    evidence_url: schemas.Url = ""


class Decision(schemas.Decision):
    action_id: RowId


class Search(schemas.Body):
    query: schemas.Title


@tool("GET", "/api/projects", ProjectFilters)
def list_projects(c, args):
    """List projects with their slugs, optionally filtering by status and exact family (category)."""
    return projects.list_projects(status=args.status, category=args.family, conn=c.conn)


@tool("GET", "/api/projects/{slug}", Project)
def get_project(c, args):
    """Get a project's health, latest metrics, GBP revenue for 7 and 30 days, and open tasks by slug."""
    pid = project_or_404(c.conn, args.slug)["id"]
    loaded = portfolio.load(c.conn)
    p = next(p for p in loaded["projects"] if p["id"] == pid)
    return {"slug": p["slug"], "name": p["name"], "health": p["health"],
            "metrics": loaded["latest"].get(pid, {}),
            "traffic": {k: p[k] for k in ("visitors_7d", "visitors_30d", "views_30d", "uptime_7d")},
            "revenue": {"last_7d": p["revenue_7d"], "last_30d": p["revenue_30d"]},
            "open_tasks": [t for t in loaded["open_tasks"] if t["project_id"] == pid]}


@tool("GET", "/api/overview", schemas.Body)
def portfolio_summary(c, args):
    """Show GBP revenue this month and last 30 days, the monthly target, 30-day target percentage and attention list."""
    return chat_tools.portfolio_summary(chat_tools.Ctx(c.conn, db.today()), {})


@tool("GET", "/api/revenue", schemas.Body)
def revenue_by_project(c, args):
    """Compare projects' month-to-date and trailing 30-day earnings in GBP through the last complete day."""
    snapshot = revenue.summary(c.conn)
    return {k: snapshot[k] for k in ("month", "to", "projects", "not_connected", "failing")}


@tool("GET", "/api/tasks", TaskFilters)
def list_tasks(c, args):
    """List tasks, optionally filtering by lane and project slug. Includes done tasks unless a lane is specified."""
    rows = planning.listing(c.conn, "tasks", project_id_for(c.conn, args.project))
    return {"tasks": [t for t in rows if args.lane is None or t["lane"] == args.lane]}


@tool("POST", "/api/tasks", schemas.TaskCreate)
def add_task(c, args):
    """Create a portfolio or project task. The default lane is next. The owner field assigns the work."""
    return planning.create(c.conn, "tasks", args.model_dump(), project_id_for(c.conn, args.project, write=True))


@tool("PATCH", "/api/tasks/{row_id}", TaskUpdate)
def update_task(c, args):
    """Change a task's lane, detail or both by task_id. Moving to done records its completion time."""
    changes = sent(args)
    row = row_or_404(c.conn, "tasks", changes.pop("task_id"), "task")
    authorize_project_id(c.conn, row["project_id"])
    if not changes:
        raise HTTPException(422, "supply a lane or detail to update")
    return planning.change(c.conn, "tasks", row, changes)


@tool("POST", "/api/actions", Log)
def log_action(c, args):
    """Record completed work and its supporting evidence. Project scope and approval rules apply."""
    values = args.model_dump(exclude={"evidence"})
    body = schemas.ActionCreate(**values, status="done", result=args.evidence)
    return actions.create_action(body, c.background, c.conn)


@tool("POST", "/api/actions", Proposal)
def propose_action(c, args):
    """Submit a change to the approval queue. Give it a title and describe the change in detail."""
    body = schemas.ActionCreate(**args.model_dump(), status="proposed", risk="approval")
    return actions.create_action(body, c.background, c.conn)


@tool("POST", "/api/actions/{action_id}/approve", Decision)
def approve_action(c, args):
    """Approve a proposed action by ID with an optional note. Existing spending and owner-key checks apply."""
    return actions.approve(args.action_id, c.request, args, c.conn)


@tool("POST", "/api/actions/{action_id}/reject", Decision)
def reject_action(c, args):
    """Reject a proposed action by ID and optionally record the reason in a note."""
    return actions.reject(args.action_id, args, c.conn)


@tool("GET", "/api/projects", Search)
def search(c, args):
    """Find projects by slug, name, tagline or description and tasks by title or detail, using a literal substring."""
    query = args.query.casefold()

    def matches(row, fields):
        return any(query in (row[k] or "").casefold() for k in fields)

    projects_found = db.rows(c.conn, "SELECT slug, name, tagline, description FROM projects ORDER BY name")
    tasks = db.rows(c.conn, """SELECT t.id, t.title, t.detail, t.lane, p.slug AS project
                               FROM tasks t LEFT JOIN projects p ON p.id=t.project_id ORDER BY t.id""")
    return {"projects": [p for p in projects_found if matches(p, ("slug", "name", "tagline", "description"))],
            "tasks": [t for t in tasks if matches(t, ("title", "detail"))]}


def execute(entry, args, request, background):
    """Commit the change and audit together. Failed calls cannot commit a partial write."""
    method, path = entry.route
    with db.session(request.app.state.db_path) as conn:
        conn.execute("BEGIN" if method == "GET" else "BEGIN IMMEDIATE")
        result = entry.run(Call(conn, request, background), args)
        if method != "GET":
            audit_write(conn, method, path.format(row_id=result["id"], **args.model_dump()))
        return result
