"""The inbox of discovered things: list, file under a project (existing or new), or ignore."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ..logic import inbox, portfolio, projects as project_logic
from . import schemas
from .common import Conn, authorize_project_id, project_or_404

router = APIRouter(prefix="/api")


def item_or_404(conn, item_id: int) -> dict:
    found = inbox.item(conn, item_id)
    if not found:
        raise HTTPException(404, f"no inbox item with the id {item_id}")
    return found


@router.get("/inbox")
def list_inbox(state: Literal["new", "assigned", "ignored", "all"] = "new", kind: str | None = None, conn=Conn):
    return {"items": inbox.items(conn, None if state == "all" else state, kind), "counts": inbox.counts(conn)}


@router.post("/inbox/{item_id}/assign")
def assign(item_id: int, body: schemas.InboxAssign, conn=Conn):
    found = item_or_404(conn, item_id)
    authorize_project_id(conn, found["project_id"])
    if body.project:
        project = project_or_404(conn, body.project, write=True)
    else:
        try:
            fields = schemas.ProjectCreate(**{**inbox.new_project_defaults(found), **body.create})
        except ValidationError as error:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
            raise HTTPException(422, f"create: {problems}") from None
        project = project_logic.create(conn, fields.model_dump(exclude={"hosts"}), fields.hosts)
        authorize_project_id(conn, project["id"])
    inbox.file_under(conn, found, project)
    project = project_logic.by_slug(conn, project["slug"])
    return {"item": inbox.item(conn, item_id), "project": portfolio.project_with_hosts(conn, project)}


@router.post("/inbox/{item_id}/ignore")
def ignore(item_id: int, conn=Conn):
    found = item_or_404(conn, item_id)
    authorize_project_id(conn, found["project_id"])
    inbox.ignore(conn, item_id)
    return {"item": inbox.item(conn, item_id)}
