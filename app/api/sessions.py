"""Claude Code sessions with the owner: the log behind "Open in Claude Code" and the skill's `sp work start|end`. The rules
live in app/logic/sessions.py; this module checks the request and routes."""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field, StringConstraints, model_validator

from ..logic import sessions
from . import schemas
from .common import Conn, project_id_for

router = APIRouter(prefix="/api")

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Fix = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
MAX_ID = 2**63 - 1          # SQLite's largest INTEGER: a bigger id is refused (422), not a 500 from the driver


class SessionEvent(schemas.Body):
    event: Literal["opened", "started", "ended"]
    kind: Literal["task", "action"]
    ref: Annotated[int, Field(ge=1, le=MAX_ID)]
    where: Literal["", "plan", "project", "owner", "gaffer", "link", "cli"] = ""
    needed: Literal["hands", "secret", "judgement", "access", "agent"] | None = None
    outcome: Literal["done", "partial", "parked"] | None = None
    minutes: Annotated[int, Field(ge=0, le=1440)] | None = None   # ended: worked out from the start when left out
    note: Note = ""
    fix: Fix = ""
    fix_owner: Literal["owner", "agent"] | None = None              # who the learning task is for (else worked out)

    @model_validator(mode="after")
    def ending_rules(self):
        if self.event == "ended":
            if not self.needed or not self.outcome:
                raise ValueError("an ended session needs `needed` and `outcome`")
            if self.needed in sessions.DRIVE_DOWN and not self.fix:
                raise ValueError(f"needed '{self.needed}' needs a fix: what would let an agent do it next time")
        elif self.needed or self.outcome or self.minutes is not None or self.fix or self.fix_owner:
            raise ValueError("only an ended session carries needed, outcome, minutes, fix or fix_owner")
        if self.fix_owner and not self.fix:
            raise ValueError("fix_owner says who the fix is for: give the fix too")
        return self


Stamp = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)?$")]
RemoteUrl = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200,
                                             pattern=r"^(https://claude\.ai/code/session_[A-Za-z0-9]{1,120})?$")]


class LiveSession(schemas.Body):
    kind: Literal["task", "action"]
    ref: Annotated[int, Field(ge=1, le=MAX_ID)]
    status: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z_]{0,20}$")] = ""
    remote_url: RemoteUrl = ""
    started_at: Stamp = ""


class LiveReport(schemas.Body):
    sessions: Annotated[list[LiveSession], Field(max_length=sessions.LIVE_MAX)]


@router.put("/sessions/live")
def report_live(body: LiveReport, conn=Conn):
    """The Mac's running item sessions replace its previous report for projects the caller may update.
    Each item's link then carries `live`; the Gaffer card lists them under "Running now"."""
    conn.execute("BEGIN IMMEDIATE")
    return sessions.report_live(conn, [s.model_dump() for s in body.sessions])


@router.get("/sessions/live")
def live(project: str | None = None, conn=Conn):
    """The running sessions the Mac last reported (none older than a day)."""
    return {"live": sessions.running(conn, project_id_for(conn, project))}


@router.post("/sessions", status_code=201)
def record(body: SessionEvent, conn=Conn):
    """Log one event: `opened` from item_open.py when it starts an item's session (or the console's plain link),
    `started` and `ended` from the skill. An ending with
    `needed` access or agent files a "Session learning: <fix>" task on the item's project (`learning_task`)."""
    try:
        return sessions.record(conn, body.model_dump())
    except sessions.Invalid as error:
        raise HTTPException(422, str(error)) from None


@router.get("/sessions")
def listing(project: str | None = None, limit: int = Query(50, ge=1, le=500), conn=Conn):
    """The events, newest first."""
    return {"sessions": sessions.rows(conn, project_id_for(conn, project), limit)}


@router.get("/sessions/summary")
def summary(project: str | None = None, conn=Conn):
    """The Gaffer page's card: this week (from Monday, UTC) against last week."""
    return sessions.summary(conn, project_id_for(conn, project))


@router.get("/sessions/brief")
def brief(kind: Literal["task", "action"], ref: int = Query(..., ge=1, le=MAX_ID), conn=Conn):
    """What `sp work start` prints for one task or action."""
    try:
        return sessions.brief(conn, kind, ref)
    except sessions.Invalid as error:
        raise HTTPException(404, str(error).removeprefix("ref: ")) from None
