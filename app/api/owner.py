"""Owners: the agent run in charge of one project, its stage, level, budget and brief; and its experiments' start
and read. The rules live in app/logic/owner.py and app/logic/experiments.py; this module only routes."""
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Response
from pydantic import Field

from .. import db
from ..logic import agent, experiments, limits, notify, owner, planning
from . import schemas
from .common import Conn, authorize_project_id, project_or_404, row_or_404, sent

router = APIRouter(prefix="/api")


# ---- request bodies (unknown fields are a 422, as everywhere) ----

class OwnerPatch(schemas.Body):
    owner_enabled: bool | None = None
    stage: Annotated[int, Field(ge=0, le=4)] | None = None         # pins it; null unpins (higher: waits for the owner)
    level: Literal[1, 2] | None = None                             # 2 always waits for the owner
    cadence: Literal["daily", "weekly"] | None = None
    kill_on: schemas.Day | None = None
    channel: schemas.Line | None = None
    goal_metric: schemas.Line | None = None
    charter_md: schemas.Markdown | None = None
    charter_path: schemas.Line | None = None
    author: schemas.Author = "agent"                               # who asked: written on the actions this logs


class OwnerOutcome(schemas.Body):
    kind: Literal["merged", "harm"]
    ref: schemas.Line = ""                 # merged: the pull request's address; harm: the pull request or page
    detail: schemas.Markdown = ""


class ExperimentStart(schemas.Body):
    """Optional: fill in what the start needs in the same call."""
    metric: schemas.Line | None = None
    min_count: Annotated[int, Field(ge=1, le=1_000_000_000)] | None = None
    read_on: schemas.Day | None = None
    pages: list[schemas.Line] | None = Field(default=None, max_length=200)
    baseline: schemas.Number | None = None


class ExperimentRead(schemas.Body):
    verdict: Literal["win", "loss", "inconclusive"]
    result: schemas.Number | None = None
    learnings: schemas.Markdown = ""
    stopped_for_harm: bool = False


# ---- owners ----

def tell_owner(conn, background: BackgroundTasks, requests) -> None:
    """Post each request this call put in the owner's approval queue to Discord, as POST /api/actions does for every
    other approval, with the line saying which of their delegated limits it exceeds (if they set any). The text is made
    now; the post goes after the answer."""
    for request in requests:
        if request and request.pop("new", False):
            extra = request.pop("limit_line", "")
            background.add_task(notify.post, notify.approval_text(agent.action(conn, request["id"]), extra))


def delegated(conn, background: BackgroundTasks, asked: dict) -> None:
    """A new owner-enable request is checked once against the limits the owner delegated (logic/limits.py): inside them it
    is approved at once (and leaves `asked`), with one Discord line; outside, its post says which limit it exceeds.
    Level 2, a higher stage and a later kill date are never delegated."""
    request = asked.get("owner_enabled")
    if not request or not request.get("new"):
        return
    decided = limits.consider(conn, "owner", request["id"])
    for text in decided["alerts"]:
        background.add_task(notify.post, text)
    if decided["approved"]:
        asked.pop("owner_enabled")
    else:
        request["limit_line"] = decided["line"]


@router.get("/agent/owners")
def list_owners(conn=Conn):
    """The projects that have an owner, most important first, each with its stage, level, budget and whether a
    run is due."""
    return {"owners": owner.owners(conn)}


@router.get("/projects/{slug}/owner")
def owner_brief(slug: str, conn=Conn):
    """The owner brief: charter, stage and its playbook, level and what it may do, budget, running experiment,
    funnel, spend and what is waiting for the owner."""
    return owner.brief(conn, project_or_404(conn, slug))


@router.patch("/projects/{slug}/owner")
def change_owner(slug: str, body: OwnerPatch, response: Response, background: BackgroundTasks, conn=Conn):
    """Change the owner's settings. A change that gives the owner more room (turning it on, level 2, a higher
    stage, a later or removed kill date) is proposed to the owner instead: 202, with the request under
    `{field}_request`, posted to Discord; approving that action makes the change. Turning an owner on for a site
    inside the stage the owner delegated is approved at once (logic/limits.py). The rest is made at once and logged."""
    project = project_or_404(conn, slug)
    values = sent(body, nullable=("stage", "kill_on"))
    values.pop("author", None)
    asked = owner.change(conn, project, values, body.author)
    delegated(conn, background, asked)
    if asked:
        response.status_code = 202
        tell_owner(conn, background, asked.values())
    return owner.settings_out(conn, project)


@router.post("/projects/{slug}/owner/outcome", status_code=201)
def owner_outcome(slug: str, body: OwnerOutcome, background: BackgroundTasks, conn=Conn):
    """What one of the owner's changes did: `merged` (a pull request on the project's repository; the third in a
    row with no harm asks the owner to confirm level 2) or `harm` (back to level 1)."""
    result = owner.record_outcome(conn, project_or_404(conn, slug, write=True), body.kind, body.ref, body.detail)
    tell_owner(conn, background, [result["level_request"]])
    return result


# ---- experiments: start one, read it ----

@router.post("/experiments/{experiment_id}/start")
def start_experiment(experiment_id: int, body: ExperimentStart | None = None, conn=Conn):
    """Start an idea: 409 when the project already has an experiment running; 422 until it has a metric, a
    minimum count and a read-on date after today (send them here or set them first)."""
    found = row_or_404(conn, "experiments", experiment_id, "experiment")
    authorize_project_id(conn, found["project_id"])
    experiments.start(conn, found, sent(body) if body else {}, db.today())
    return planning.one(conn, "experiments", experiment_id)


@router.post("/experiments/{experiment_id}/read")
def read_experiment(experiment_id: int, body: ExperimentRead, conn=Conn):
    """Close a running experiment with its verdict: refused before read_on unless it was stopped for harm."""
    found = row_or_404(conn, "experiments", experiment_id, "experiment")
    authorize_project_id(conn, found["project_id"])
    experiments.read(conn, found, body.model_dump(), db.today())
    return planning.one(conn, "experiments", experiment_id)
