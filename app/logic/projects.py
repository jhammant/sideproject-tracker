"""Creating and changing projects and their hosts. Used by the API, the inbox and the seeding."""
import json
import sqlite3

from .. import db
from . import catalogue
from .util import clean_host, get_setting, insert, repo_key, set_setting, slugify, update

REPO_METRICS = ("stars", "forks", "open_issues")     # what the collectors read off a project's repository

PROJECT_COLUMNS = ("slug", "name", "kind", "category", "status", "tagline", "description", "url", "repo", "local_path", "hosting",
                   "revenue_model", "north_star", "north_star_target", "priority", "agent_mode", "tags", "launched_on")


# Families a project can be filed under. Any short text is accepted; these are the ones offered first.
DEFAULT_CATEGORIES = ("Everyday utilities", "Business tools", "Agent platforms", "Claude Code tools",
                      "Mac and device apps", "AI research", "Security and infrastructure", "Games and kids",
                      "Explainers and data stories")


class Conflict(Exception):
    """The change collides with something that exists (a slug or a host that is already taken)."""


class Invalid(Exception):
    """The value cannot be used (not a host name, an empty slug)."""


def by_slug(conn: sqlite3.Connection, slug: str) -> dict | None:
    return db.row(conn, "SELECT * FROM projects WHERE slug = ?", (slug,))


def create(conn: sqlite3.Connection, fields: dict, hosts: list[str] | None = None) -> dict:
    """Insert a project from validated fields (see schemas.ProjectCreate), its hosts and its pattern rows."""
    values = {k: v for k, v in fields.items() if k in PROJECT_COLUMNS and v is not None}
    values["slug"] = values.get("slug") or slugify(values["name"])
    if not values["slug"]:
        raise Invalid("the name has no letters or digits to make a slug from; give a slug")
    if by_slug(conn, values["slug"]):
        raise Conflict(f"a project with the slug '{values['slug']}' already exists")
    values["tags"] = json.dumps(values.get("tags") or [])
    values["created_at"] = values["updated_at"] = db.now()
    project_id = insert(conn, "projects", values)
    for host in hosts or []:
        add_host(conn, project_id, host)
    catalogue.ensure_rows(conn, project_id, values.get("kind", "site"), catalogue.load(conn))
    return db.row(conn, "SELECT * FROM projects WHERE id = ?", (project_id,))


def change(conn: sqlite3.Connection, project: dict, fields: dict) -> dict:
    values = {k: v for k, v in fields.items() if k in PROJECT_COLUMNS and k != "slug"}
    if "tags" in values:
        values["tags"] = json.dumps(values["tags"] or [])
    values["updated_at"] = db.now()
    update(conn, "projects", project["id"], values)
    if "repo" in values:
        forget_repo_numbers(conn, project, values["repo"])
    if values.get("kind") and values["kind"] != project["kind"]:
        catalogue.ensure_rows(conn, project["id"], values["kind"], catalogue.load(conn))
    return db.row(conn, "SELECT * FROM projects WHERE id = ?", (project["id"],))


def forget_repo_numbers(conn: sqlite3.Connection, project: dict, new_repo: str) -> None:
    """When a project points at a different repository (or none), the stars, forks and issue counts the
    collectors stored were the old repository's: drop them, or they are counted here for ever and again under
    whichever project has that repository now. Hand-typed figures stay."""
    if repo_key(new_repo) == repo_key(project["repo"]):
        return
    marks = ", ".join("?" for _ in REPO_METRICS)
    conn.execute(f"DELETE FROM project_metrics WHERE project_id = ? AND source != 'manual' AND metric IN ({marks})",
                 (project["id"], *REPO_METRICS))


def set_repo(conn: sqlite3.Connection, project: dict, repo: str) -> None:
    conn.execute("UPDATE projects SET repo = ?, updated_at = ? WHERE id = ?", (repo, db.now(), project["id"]))
    forget_repo_numbers(conn, project, repo)


def delete(conn: sqlite3.Connection, project: dict) -> None:
    """Delete a project and everything under it. Its discovered items go back to the inbox, and the slug is
    remembered so the seeding does not bring the project back on the next start."""
    conn.execute("UPDATE discovered SET state = 'new', project_id = NULL WHERE project_id = ?", (project["id"],))
    conn.execute("DELETE FROM projects WHERE id = ?", (project["id"],))
    gone = get_setting(conn, "deleted_slugs", []) or []
    if project["slug"] not in gone:
        set_setting(conn, "deleted_slugs", gone + [project["slug"]])


def add_host(conn: sqlite3.Connection, project_id: int, value: str, is_primary: bool = False,
             probe: bool = True) -> dict:
    """Attach a host. The project's first host becomes its primary one. Raises Invalid or Conflict."""
    host = clean_host(value)
    if not host:
        raise Invalid(f"'{value}' is not a host name (expected something like example.com)")
    taken = db.row(conn, "SELECT ph.project_id, p.slug FROM project_hosts ph JOIN projects p ON p.id = ph.project_id "
                         "WHERE ph.host = ?", (host,))
    if taken:
        where = "this project" if taken["project_id"] == project_id else f"the project '{taken['slug']}'"
        raise Conflict(f"{host} already belongs to {where}")
    has_primary = conn.execute("SELECT 1 FROM project_hosts WHERE project_id = ? AND is_primary = 1",
                               (project_id,)).fetchone()
    host_id = insert(conn, "project_hosts", {"project_id": project_id, "host": host, "probe": int(probe),
                                             "is_primary": 0})
    if is_primary or not has_primary:
        make_primary(conn, project_id, host_id)
    conn.execute("UPDATE discovered SET state = 'assigned', project_id = ? WHERE kind = 'host' AND key = ? "
                 "AND state = 'new'", (project_id, host))
    forgotten = get_setting(conn, "deleted_hosts", []) or []
    if host in forgotten:
        set_setting(conn, "deleted_hosts", [h for h in forgotten if h != host])
    return db.row(conn, "SELECT * FROM project_hosts WHERE id = ?", (host_id,))


def make_primary(conn: sqlite3.Connection, project_id: int, host_id: int) -> None:
    conn.execute("UPDATE project_hosts SET is_primary = (id = ?) WHERE project_id = ?", (host_id, project_id))


def remove_host(conn: sqlite3.Connection, host: dict) -> None:
    """Detach a host. Another host is promoted if it was the primary one; the seeding will not re-add it."""
    conn.execute("DELETE FROM project_hosts WHERE id = ?", (host["id"],))
    if host["is_primary"]:
        heir = conn.execute("SELECT id FROM project_hosts WHERE project_id = ? ORDER BY host LIMIT 1",
                            (host["project_id"],)).fetchone()
        if heir:
            make_primary(conn, host["project_id"], heir["id"])
    conn.execute("UPDATE discovered SET state = 'new', project_id = NULL WHERE kind = 'host' AND key = ? "
                 "AND state = 'assigned'", (host["host"],))
    forgotten = get_setting(conn, "deleted_hosts", []) or []
    if host["host"] not in forgotten:
        set_setting(conn, "deleted_hosts", forgotten + [host["host"]])


def host_out(found: dict) -> dict:
    return {"id": found["id"], "host": found["host"], "is_primary": bool(found["is_primary"]),
            "probe": bool(found["probe"])}
