"""The model panel (logic/panels.py): several engines' views on one forecast, the combined figures, scoring against
what happened, and each engine's track record. Written by the runner (agent/panel.py); read by owners, the Spend
page and the approval card."""
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import ConfigDict, Field, StringConstraints

from .. import db
from ..logic import panels
from . import schemas
from .common import Conn, project_or_404
from .spend import settled

router = APIRouter(prefix="/api")


class Panel(schemas.Body):
    """The panel as agent/panel.py sends it. Unknown fields are ignored (and named in `ignored_fields`) rather than
    refused, so a richer panel from a newer runner is still stored; the views are checked field by field in
    logic/panels.py, which names every problem."""
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)

    subject: str
    question: str = ""
    project: str | None = None
    views: list = Field(default_factory=list)
    skipped: list = Field(default_factory=list)
    data_pack: dict | list | str | None = None
    cost_usd: schemas.Number | None = None
    run_id: int | None = None
    author: schemas.Author = "agent"


class Score(schemas.Body):
    actuals: dict                                  # line -> what happened (null: not known yet)
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""   # where they came from
    note: schemas.Line = ""
    run_id: int | None = None
    author: schemas.Author = "agent"


def check_run(conn, run_id: int | None) -> None:
    if run_id is not None and not db.row(conn, "SELECT id FROM agent_runs WHERE id = ?", (run_id,)):
        raise HTTPException(422, f"run_id: no agent run with the id {run_id}")


def panel_or_404(conn, panel_id: int) -> dict:
    found = panels.panel(conn, panel_id, full=True)
    if not found:
        raise HTTPException(404, f"no panel with the id {panel_id}")
    return found


@router.post("/panels", status_code=201)
def store(body: Panel, conn=Conn):
    """Store a panel: its views, and the combined median, low, high and spread per line worked out here."""
    check_run(conn, body.run_id)
    extra = sorted((body.model_extra or {}).keys())
    made = panels.store(conn, body.model_dump())
    return {**made, "ignored_fields": [name for name in extra if name not in ("combined", "diversity", "dropped")],
            "recomputed": [name for name in extra if name in ("combined", "diversity")]}


@router.get("/panels")
def listed(subject: str | None = None, project: str | None = None, limit: int = Query(20, ge=1, le=200),
           conn=Conn):
    """Newest first; `subject` spend:<id> also finds the panel attached to that spend item."""
    project_id = project_or_404(conn, project)["id"] if project else None
    return {"panels": panels.panels(conn, subject, project_id, limit)}


@router.get("/panels/track-record")
def track_record(conn=Conn):
    """Per engine: the mean error (absolute log ratio) over every scored line, and how many lines that is."""
    return panels.track_record(conn)


@router.get("/panels/eligibility")
def eligibility(subject: Annotated[str, Query(max_length=130)], project: schemas.Slug | None = None, conn=Conn):
    """May Gaffer store a panel on this subject? The runner asks before it pays for one, on tokenless installs too."""
    why = panels.refusal(conn, subject, project_or_404(conn, project) if project else None)
    return {"allowed": not why, "why": why}


@router.get("/panels/{panel_id}")
def one(panel_id: int, conn=Conn):
    return panel_or_404(conn, panel_id)


@router.post("/panels/{panel_id}/score")
def score(panel_id: int, body: Score, background: BackgroundTasks, conn=Conn):
    """What happened, per line: each view's error on each line with an actual (lines without one are skipped)."""
    panel_or_404(conn, panel_id)
    check_run(conn, body.run_id)
    settled(conn, background)                      # an approval of its trial since the last look counts
    return panels.score(conn, panel_id, body.actuals, body.evidence or body.note)
