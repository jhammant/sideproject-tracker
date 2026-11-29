"""Shared by every router: the per-request connection, 404 helpers and PATCH handling."""
import sqlite3

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .. import access, db
from ..logic import projects as project_logic


def audit_write(conn, method: str, path: str) -> None:
    who = access.actor.get()
    if who and method in {"POST", "PUT", "PATCH", "DELETE"}:
        conn.execute("INSERT INTO api_audit(at, actor, method, path) VALUES(?,?,?,?)",
                     (db.now(), who, method, path))


def get_conn(request: Request):
    """One connection per request: committed when the handler returns, rolled back when it raises."""
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
        audit_write(conn, request.method, request.url.path)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


Conn = Depends(get_conn)


def project_or_404(conn: sqlite3.Connection, slug: str) -> dict:
    project = project_logic.by_slug(conn, slug)
    if not project:
        raise HTTPException(404, f"no project with the slug '{slug}'")
    return project


def project_id_for(conn: sqlite3.Connection, slug: str | None) -> int | None:
    return project_or_404(conn, slug)["id"] if slug else None


def row_or_404(conn: sqlite3.Connection, table: str, row_id: int, what: str) -> dict:
    found = db.row(conn, f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    if not found:
        raise HTTPException(404, f"no {what} with the id {row_id}")
    return found


def sent(body: BaseModel, nullable: tuple = ()) -> dict:
    """The fields a PATCH actually sent. null is only accepted for fields that may be empty."""
    values = body.model_dump(exclude_unset=True)
    for key, value in values.items():
        if value is None and key not in nullable:
            raise HTTPException(422, f"{key}: cannot be null")
    return values
