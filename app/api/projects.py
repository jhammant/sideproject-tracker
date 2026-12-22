"""Projects, their hosts and their metrics."""
from fastapi import APIRouter, HTTPException, Query

from .. import db
from ..logic import agent, catalogue, planning, portfolio, profile, projects as project_logic, tills
from ..logic.util import get_setting, tidy
from . import schemas
from .common import Conn, authorize_project_id, project_or_404, row_or_404, sent

router = APIRouter(prefix="/api")

HOST_METRIC_NAMES = portfolio.HOST_METRICS
SUMMARY_FIELDS = tuple(f for f in portfolio.OVERVIEW_FIELDS if f not in project_logic.PROJECT_COLUMNS) + (
    "views_30d", "revenue_7d")


@router.get("/projects")
def list_projects(status: schemas.Status | None = None, kind: schemas.Kind | None = None,
                  category: str | None = None, conn=Conn):
    found = db.rows(conn, """
        SELECT * FROM projects WHERE (:status IS NULL OR status = :status) AND (:kind IS NULL OR kind = :kind)
          AND (:category IS NULL OR category = :category COLLATE NOCASE)
        ORDER BY priority, name COLLATE NOCASE""", {"status": status, "kind": kind, "category": category})
    hosts = portfolio.hosts_by_project(conn)
    out = []
    for project in found:
        mine = hosts.get(project["id"], [])
        out.append({**portfolio.project_out(project), "hosts": [h["host"] for h in mine],
                    "primary_host": next((h["host"] for h in mine if h["is_primary"]), None)})
    return {"projects": out}


@router.post("/projects", status_code=201)
def create_project(body: schemas.ProjectCreate, conn=Conn):
    project = project_logic.create(conn, body.model_dump(exclude={"hosts"}), body.hosts)
    agent.check_write(conn, project)
    return portfolio.project_with_hosts(conn, project)


@router.get("/projects/{slug}")
def project_page(slug: str, conn=Conn):
    """Everything the project page shows, in one response."""
    project = project_or_404(conn, slug)
    pid = project["id"]
    loaded = portfolio.load(conn)
    facts = next(p for p in loaded["projects"] if p["id"] == pid)
    cat = loaded["catalogue"]
    rows = loaded["patterns"].get(pid, {})
    top = get_setting(conn, "posthog_top", {}) or {}
    return {
        "project": portfolio.project_out(project),
        "details_missing": profile.missing(project),
        "filled_by_agent": sorted(profile.filled_by_agent(conn).get(slug) or {}),
        "summary": {key: facts[key] for key in SUMMARY_FIELDS},
        "health": facts["health"],
        "hosts": facts["hosts"],
        "metrics": portfolio.metric_series(conn, pid, 90),
        "patterns": [{**pattern, **catalogue.cell(pattern, project["kind"], rows.get(pattern["key"]),
                                                  project["revenue_model"])}
                     for pattern in cat["patterns"]],
        "playbook": catalogue.playbook_for(cat, project["kind"]),
        "goals": planning.listing(conn, "goals", pid, loaded=loaded),
        "tasks": planning.listing(conn, "tasks", pid),
        "notes": planning.listing(conn, "notes", pid),
        "experiments": planning.listing(conn, "experiments", pid),
        "costs": planning.listing(conn, "costs", pid),
        "actions": agent.actions(conn, project_id=pid, limit=100),
        "top": {h["host"]: top[h["host"]] for h in facts["hosts"] if isinstance(top, dict) and h["host"] in top},
        "till": tills.for_project(conn, slug),          # None when the project has no payment path to walk
    }


@router.patch("/projects/{slug}")
def change_project(slug: str, body: schemas.ProjectPatch, conn=Conn):
    project = project_or_404(conn, slug, write=True)
    values = sent(body, nullable=("north_star_target", "launched_on"))
    profile.owner_changed(conn, slug, values)          # a detail edited here is no longer the agent's to overwrite
    return portfolio.project_with_hosts(conn, project_logic.change(conn, project, values))


@router.delete("/projects/{slug}")
def delete_project(slug: str, conn=Conn):
    project_logic.delete(conn, project_or_404(conn, slug))
    return {"deleted": slug}


# ---- hosts ----

@router.post("/projects/{slug}/hosts", status_code=201)
def add_host(slug: str, body: schemas.HostCreate, conn=Conn):
    project = project_or_404(conn, slug, write=True)
    return project_logic.host_out(project_logic.add_host(conn, project["id"], body.host, body.is_primary, body.probe))


@router.patch("/hosts/{host_id}")
def change_host(host_id: int, body: schemas.HostPatch, conn=Conn):
    host = row_or_404(conn, "project_hosts", host_id, "host")
    authorize_project_id(conn, host["project_id"])
    values = sent(body)
    if "probe" in values:
        conn.execute("UPDATE project_hosts SET probe = ? WHERE id = ?", (int(values["probe"]), host_id))
    if values.get("is_primary"):
        project_logic.make_primary(conn, host["project_id"], host_id)
    elif values.get("is_primary") is False and host["is_primary"]:
        raise HTTPException(409, "a project keeps one primary host: make another host primary instead")
    return project_logic.host_out(row_or_404(conn, "project_hosts", host_id, "host"))


@router.delete("/hosts/{host_id}")
def delete_host(host_id: int, conn=Conn):
    host = row_or_404(conn, "project_hosts", host_id, "host")
    authorize_project_id(conn, host["project_id"])
    project_logic.remove_host(conn, host)
    return {"deleted": host["host"]}


# ---- metrics ----

@router.get("/projects/{slug}/metrics")
def project_metrics(slug: str, days: int = Query(90, ge=1, le=730), conn=Conn):
    project = project_or_404(conn, slug)
    return {"project": slug, **portfolio.metric_series(conn, project["id"], days)}


@router.post("/projects/{slug}/metrics", status_code=201)
def add_metric_point(slug: str, body: schemas.MetricPoint, conn=Conn):
    """A hand-typed number for one day (source 'manual'). Posting the same metric and day again replaces it."""
    project = project_or_404(conn, slug, write=True)
    if body.metric in HOST_METRIC_NAMES:
        raise HTTPException(422, f"metric: '{body.metric}' is measured per host and cannot be typed in for a project")
    day = body.day or db.today()
    db.put_project_metric(conn, project["id"], day, body.metric, body.value, "manual")
    return {"project": slug, "day": day, "metric": body.metric, "value": tidy(body.value), "source": "manual"}
