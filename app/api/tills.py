"""The till monitor and the demand list: GET what was last found; the collectors fill them in.

    GET  /api/tills              every earning product's payment path and what the last walk found
    GET  /api/tills/{slug}       one of them (404 for a project with no till in the catalogue)
    GET  /api/demand             this week's Hacker News demand list, the weeks before, and what is searched for
    POST /api/demand/refresh     search again now and replace this week's list (nothing is posted anywhere)

Walk the tills now with POST /api/collect/till.
"""
import importlib

from fastapi import APIRouter, HTTPException

from ..logic import demand, tills
from .common import Conn

router = APIRouter(prefix="/api")


@router.get("/tills")
def till_overview(conn=Conn):
    return tills.overview(conn)


@router.get("/tills/{slug}")
def till_of(slug: str, conn=Conn):
    found = tills.for_project(conn, slug)
    if found is None:
        raise HTTPException(404, f"'{slug}' has no till in the catalogue")
    return found


@router.get("/demand")
def demand_list(conn=Conn):
    return demand.view(conn)


@router.post("/demand/refresh")
def demand_refresh(conn=Conn):
    """Search Hacker News again now and replace this week's list. Takes up to a minute (about 50 searches and one
    model call). 503 when Hacker News's search does not answer."""
    collectors = importlib.import_module("..collectors.demand", __package__)
    common = importlib.import_module("..collectors.common", __package__)
    try:
        made = collectors.make(conn, force=True)
    except common.CollectorError as error:
        raise HTTPException(503, str(error)) from None
    conn.commit()
    return {**demand.view(conn), "made": made.get("made", False)}
