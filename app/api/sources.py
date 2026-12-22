"""Collectors (last run, next due, run one now), what is not connected, and the Mac ingest."""
import importlib

from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..logic import ingest, radar, sources
from . import schemas
from .common import Conn, project_or_404

router = APIRouter(prefix="/api")


def collectors_module():
    """Imported on first use: the collectors are another agent's code and must not be needed to start the app."""
    return importlib.import_module("..collectors", __package__)


def registered() -> list[str]:
    try:
        return list(collectors_module().COLLECTORS)
    except Exception:                       # a broken collectors package must not take the Sources page down
        return []


def schedule() -> tuple[dict, tuple]:
    """(minutes between runs, names running now), when the collectors package says; the spec's table otherwise."""
    try:
        module = collectors_module()
        seconds = getattr(module, "INTERVALS", None) or {}
        is_running = getattr(module, "is_running", None)
        every = {name: round(value / 60) for name, value in seconds.items() if isinstance(value, (int, float))}
        return every, tuple(n for n in module.COLLECTORS if callable(is_running) and is_running(n))
    except Exception:
        return {}, ()


@router.get("/sources")
def list_sources(request: Request, conn=Conn):
    every, running = schedule()
    return {"now": db.now(), "scheduler_on": bool(request.app.state.collect),
            "collectors": sources.collectors(conn, registered(), every_minutes=every, running=running),
            "not_connected": sources.not_connected(conn),
            "mac_sync": sources.mac_sync(conn),
            "revenue": sources.revenue(conn),
            "demand_sources": radar.sources_view(conn)}


@router.post("/sources/revenue-map")
def map_revenue(body: schemas.RevenueMap, conn=Conn):
    """Put a revenue label the pulse collector could not place on a project (`project: null` undoes it). It takes
    effect on the collector's next run, which re-reads every day file."""
    if body.project:
        project_or_404(conn, body.project, write=True)
    return {"map": sources.map_revenue(conn, body.label, body.project)}


@router.post("/collect/{name}", dependencies=[Conn])
def collect_now(name: str):
    """Run one collector now and return its collector_runs row. It opens its own connection."""
    if name not in registered():
        raise HTTPException(404, f"no collector called '{name}'")
    try:
        result = collectors_module().run_collector(name)
    except KeyError:
        raise HTTPException(404, f"no collector called '{name}'") from None
    result = dict(result or {})
    if "ok" in result and result["ok"] is not None:
        result["ok"] = bool(result["ok"])
    return result


@router.post("/ingest/mac")
def ingest_mac(body: schemas.MacIngest, conn=Conn):
    conn.execute("BEGIN IMMEDIATE")
    return ingest.ingest_mac(conn, body.model_dump())
