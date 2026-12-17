"""The shared-patterns grid."""
from fastapi import APIRouter, HTTPException

from .. import db
from ..logic import catalogue, portfolio
from . import schemas
from .common import Conn, project_or_404, sent

router = APIRouter(prefix="/api")
STATES = ("yes", "no", "doing", "unknown", "na")


@router.get("/patterns")
def grid(conn=Conn):
    """The catalogue, every non-retired project's cell for every pattern, and the column totals."""
    cat = catalogue.load(conn)
    rows = portfolio.pattern_rows(conn)
    projects = db.rows(conn, """
        SELECT id, slug, name, kind, status, priority, revenue_model FROM projects WHERE status != 'retired'
        ORDER BY priority, name COLLATE NOCASE""")
    totals = {p["key"]: {**{state: 0 for state in STATES}, "applicable": 0} for p in cat["patterns"]}
    out = []
    for project in projects:
        cells = {}
        for pattern in cat["patterns"]:
            found = catalogue.cell(pattern, project["kind"], rows.get(project["id"], {}).get(pattern["key"]),
                                   project["revenue_model"])
            cells[pattern["key"]] = found
            totals[pattern["key"]][found["state"]] += 1
            totals[pattern["key"]]["applicable"] += found["state"] != "na"
        out.append({"slug": project["slug"], "name": project["name"], "kind": project["kind"],
                    "status": project["status"], "priority": project["priority"], "cells": cells})
    return {"groups": catalogue.GROUPS, "patterns": cat["patterns"], "projects": out, "totals": totals}


@router.patch("/projects/{slug}/patterns/{key}")
def set_pattern(slug: str, key: str, body: schemas.PatternPatch, conn=Conn):
    """Set the owner's or the agent's state for one cell ('' hands it back to the audit), a note, or the evidence."""
    project = project_or_404(conn, slug, write=True)
    pattern = next((p for p in catalogue.load(conn)["patterns"] if p["key"] == key), None)
    if not pattern:
        raise HTTPException(404, f"no pattern with the key '{key}'")
    values = sent(body)
    conn.execute("INSERT OR IGNORE INTO patterns(project_id, key) VALUES(?, ?)", (project["id"], key))
    for column, value in values.items():
        conn.execute(f"UPDATE patterns SET {column} = ? WHERE project_id = ? AND key = ?", (value, project["id"], key))
    conn.execute("UPDATE patterns SET updated_at = ? WHERE project_id = ? AND key = ?", (db.now(), project["id"], key))
    found = db.row(conn, "SELECT * FROM patterns WHERE project_id = ? AND key = ?", (project["id"], key))
    return {"project": slug, "key": key, "label": pattern["label"], "group": pattern["group"],
            **catalogue.cell(pattern, project["kind"], found, project["revenue_model"])}
