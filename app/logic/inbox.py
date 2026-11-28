"""The inbox: things the collectors and the Mac sync found that are not filed under a project yet."""
import json
import sqlite3

from .. import db
from . import projects as project_logic
from .util import clean_host, clean_path, clean_url, repo_key, repo_matches

STATES = ("new", "assigned", "ignored")


def item_out(found: dict) -> dict:
    out = dict(found)
    try:
        out["detail"] = json.loads(out.get("detail") or "{}")
    except ValueError:
        out["detail"] = {}
    if not isinstance(out["detail"], dict):
        out["detail"] = {"value": out["detail"]}
    return out


def items(conn: sqlite3.Connection, state: str | None = "new", kind: str | None = None) -> list[dict]:
    found = db.rows(conn, """
        SELECT d.*, p.slug AS project, p.name AS project_name
        FROM discovered d LEFT JOIN projects p ON p.id = d.project_id
        WHERE (:state IS NULL OR d.state = :state) AND (:kind IS NULL OR d.kind = :kind)
        ORDER BY d.kind, d.last_seen DESC, d.key""", {"state": state, "kind": kind})
    return [item_out(r) for r in found]


def item(conn: sqlite3.Connection, item_id: int) -> dict | None:
    found = db.row(conn, """
        SELECT d.*, p.slug AS project, p.name AS project_name
        FROM discovered d LEFT JOIN projects p ON p.id = d.project_id WHERE d.id = ?""", (item_id,))
    return item_out(found) if found else None


def counts(conn: sqlite3.Connection) -> dict:
    found = {r["state"]: r["n"] for r in db.rows(conn, "SELECT state, COUNT(*) AS n FROM discovered GROUP BY state")}
    return {state: found.get(state, 0) for state in STATES}


def item_url(found: dict) -> str:
    detail = found["detail"]
    if found["kind"] == "host":
        return f"https://{found['key']}"
    if found["kind"] == "hlsite":
        return found["key"] if found["key"].startswith("http") else f"https://{found['key']}"
    hosts = [h for h in detail.get("hosts") or [] if isinstance(h, str) and clean_host(h)]
    for url in (detail.get("public_url"), detail.get("homepage"), f"https://{hosts[0]}" if hosts else "",
                detail.get("url")):
        if isinstance(url, str) and url.startswith("http"):
            return url
    return ""


def new_project_defaults(found: dict) -> dict:
    """What a project made from this item starts with. Anything in the request's `create` overrides it."""
    detail, kind, key = found["detail"], found["kind"], found["key"]
    out = {"name": found["label"] or key, "url": item_url(found)}
    if kind == "repo":
        out.update(name=found["label"] or key.rsplit("/", 1)[-1], kind="oss", repo=key, hosting="github")
        if isinstance(detail.get("description"), str):
            out["tagline"] = detail["description"][:300]
    elif kind == "loom_app":
        described = detail.get("description")
        out.update(hosting="self-hosted", tagline=described[:300] if isinstance(described, str) else "")
    elif kind == "hlsite":
        out.update(name=detail.get("title") or found["label"] or key, hosting="aws")
    elif kind == "railway":
        out.update(hosting="railway")
    elif kind == "local_repo":
        out.update(kind="tool", status="building", local_path=key)
        if "/" in repo_key(detail.get("remote") or ""):
            out["repo"] = repo_key(detail["remote"])
    return out


def file_under(conn: sqlite3.Connection, found: dict, project: dict) -> None:
    """Attach the item to the project: a host joins its hosts, a repo becomes its repo, and so on.

    An item that is already filed under another project is moved: the host, repo or local path is taken off
    that project first, so two projects never end up counting the same thing."""
    kind, key, detail = found["kind"], found["key"], found["detail"]
    pid = project["id"]
    previous = None
    if found["state"] == "assigned" and found["project_id"] not in (None, pid):
        previous = db.row(conn, "SELECT * FROM projects WHERE id = ?", (found["project_id"],))

    def fill(column: str, value: str) -> None:
        if value and not project[column]:
            conn.execute(f"UPDATE projects SET {column} = ? WHERE id = ?", (value, pid))

    def attach(host: str | None, strict: bool) -> None:
        if not host:
            return
        owner = db.project_for_host(conn, host)
        if owner is not None and previous and owner == previous["id"] and strict:      # a move: detach it first
            project_logic.remove_host(conn, db.row(conn, "SELECT * FROM project_hosts WHERE host = ?", (host,)))
            owner = None
        if owner is None:
            project_logic.add_host(conn, pid, host)
        elif owner != pid and strict:
            raise project_logic.Conflict(f"{host} already belongs to another project")

    if kind == "host":
        if not clean_host(key):
            raise project_logic.Invalid(f"'{key}' is not a host name")
        attach(clean_host(key), strict=True)
    elif kind == "repo":
        if previous and repo_matches(previous["repo"], key):
            project_logic.set_repo(conn, previous, "")
        project_logic.set_repo(conn, project, key)
    elif kind == "local_repo":
        if previous and clean_path(previous["local_path"]) == clean_path(key):
            conn.execute("UPDATE projects SET local_path = '', updated_at = ? WHERE id = ?", (db.now(), previous["id"]))
        conn.execute("UPDATE projects SET local_path = ? WHERE id = ?", (key, pid))
        if "/" in repo_key(detail.get("remote") or ""):
            fill("repo", repo_key(detail["remote"]))
    elif kind == "loom_app":
        fill("url", item_url(found))
        fill("hosting", "self-hosted")
        for host in [clean_host(item_url(found))] + [clean_host(h) for h in detail.get("hosts") or []]:
            attach(host, strict=False)
    elif kind == "hlsite":
        fill("url", item_url(found))
        if "/" not in clean_url(key):                 # a page under a shared host is not that project's host
            attach(clean_host(key), strict=False)
    elif kind == "railway":
        fill("hosting", "railway")
    conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now(), pid))
    conn.execute("UPDATE discovered SET state = 'assigned', project_id = ? WHERE id = ?", (pid, found["id"]))


def ignore(conn: sqlite3.Connection, item_id: int) -> None:
    conn.execute("UPDATE discovered SET state = 'ignored', project_id = NULL WHERE id = ?", (item_id,))
