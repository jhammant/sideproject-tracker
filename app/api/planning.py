"""Goals, tasks, notes, experiments and costs. Five resources, one set of routes each, all the same shape:

GET /api/{res}?project={slug}   POST /api/{res}   PATCH /api/{res}/{id}   DELETE /api/{res}/{id}
"""
from fastapi import APIRouter, HTTPException

from .. import db
from ..logic import experiments, planning
from . import schemas
from .common import Conn, authorize_project_id, project_id_for, row_or_404, sent

router = APIRouter(prefix="/api")

MODELS = {
    "goals": (schemas.GoalCreate, schemas.GoalPatch),
    "tasks": (schemas.TaskCreate, schemas.TaskPatch),
    "notes": (schemas.NoteCreate, schemas.NotePatch),
    "experiments": (schemas.ExperimentCreate, schemas.ExperimentPatch),
    "costs": (schemas.CostCreate, schemas.CostPatch),
}


def register(name: str, create_model, patch_model) -> None:
    singular = name.rstrip("s")

    @router.get(f"/{name}", name=f"list_{name}")
    def listing(project: str | None = None, conn=Conn):
        return {"items": planning.listing(conn, name, project_id_for(conn, project))}

    @router.post(f"/{name}", status_code=201, name=f"create_{singular}")
    def create(body: create_model, conn=Conn):
        project_id = project_id_for(conn, body.project, write=True)
        if name == "experiments":              # one running experiment per project (logic/experiments.py)
            experiments.check_create(conn, body.model_dump(), project_id, db.today())
        return planning.create(conn, name, body.model_dump(), project_id)

    @router.patch(f"/{name}/{{row_id}}", name=f"change_{singular}")
    def change(row_id: int, body: patch_model, conn=Conn):
        existing = row_or_404(conn, name, row_id, singular)
        authorize_project_id(conn, existing["project_id"])
        values = sent(body, nullable=planning.RESOURCES[name]["nullable"])
        if "project" in values:
            values["project_id"] = project_id_for(conn, values.pop("project"), write=True)
        if name == "experiments":              # the start and read rules hold here too
            experiments.check_change(conn, existing, values, db.today())
        return planning.change(conn, name, existing, values)

    @router.delete(f"/{name}/{{row_id}}", name=f"delete_{singular}")
    def delete(row_id: int, conn=Conn):
        row_or_404(conn, name, row_id, singular)
        conn.execute(f"DELETE FROM {name} WHERE id = ?", (row_id,))
        return {"deleted": row_id}


for _name, (_create, _patch) in MODELS.items():
    register(_name, _create, _patch)


@router.post("/goals/{goal_id}/value", status_code=201)
def record_goal_value(goal_id: int, body: schemas.GoalValue, conn=Conn):
    """Type in the current value of a goal whose metric no collector measures (subscribers, paying customers).
    It is stored as a manual metric of the goal's project, so the goal shows progress and the project a chart."""
    goal = row_or_404(conn, "goals", goal_id, "goal")
    authorize_project_id(conn, goal["project_id"])
    problem = planning.why_not_recordable(goal)
    if problem:
        raise HTTPException(422, problem)
    return planning.record_goal_value(conn, goal, body.value, body.day)
