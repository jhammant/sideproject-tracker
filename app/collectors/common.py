"""Small pieces every collector shares: settings as JSON, host and repo lookups, inbox bookkeeping."""
import json
import re
import sqlite3

from .. import config, db


class CollectorError(Exception):
    """A collector could not do its job at all (the run is recorded with ok=0 and this message)."""


def get_setting(conn: sqlite3.Connection, key: str, default=None):
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except (ValueError, TypeError):
        return default


def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value, sort_keys=True)),
    )


def host_projects(conn) -> dict[str, int]:
    """Every tracked host -> its project id."""
    return {r["host"]: r["project_id"] for r in conn.execute("SELECT host, project_id FROM project_hosts")}


def probe_hosts(conn) -> list[dict]:
    """Hosts to check: probe=1 on a project that is not retired."""
    return db.rows(conn, """
        SELECT h.host, h.project_id, h.is_primary FROM project_hosts h
        JOIN projects p ON p.id = h.project_id
        WHERE h.probe = 1 AND p.status != 'retired' ORDER BY h.host""")


_GITHUB_URL = re.compile(r"^(?:https?://|git@|ssh://git@)?(?:www\.)?github\.com[/:]([^/\s]+)/([^/\s#?]+)", re.I)


def repo_key(value) -> tuple[str | None, str] | None:
    """'example-user/Foo', 'https://github.com/example-user/Foo.git' or 'Foo' -> ('example-user', 'foo') / (None, 'foo').
    None for an empty value or a repo that is not on GitHub."""
    v = str(value or "").strip()
    if not v:
        return None
    m = _GITHUB_URL.match(v)
    if m:
        owner, name = m.group(1), m.group(2)
    elif "://" in v or v.startswith("git@"):
        return None
    else:
        parts = [p for p in v.strip("/").split("/") if p]
        if len(parts) == 1:
            owner, name = None, parts[0]
        elif len(parts) == 2:
            owner, name = parts
        else:
            return None
    name = name.removesuffix(".git").lower()
    return ((owner.lower() if owner else None), name) if name else None


def projects_by_repo(conn, owner: str | None = None) -> dict[str, list[dict]]:
    """GitHub repo name (lowercase) -> the projects that point at it, for repos owned by `owner`
    (default: config.GITHUB_USER). A project repo written without an owner is taken to be ours."""
    owner = (owner or config.GITHUB_USER).lower()
    out: dict[str, list[dict]] = {}
    for p in db.rows(conn, "SELECT id, slug, repo FROM projects WHERE repo != ''"):
        key = repo_key(p["repo"])
        if key and key[0] in (None, owner):
            out.setdefault(key[1], []).append(p)
    return out


def settle(conn, kind: str, key: str, project_id: int) -> None:
    """Something in the inbox turned out to belong to a project already: take it out of the inbox."""
    conn.execute(
        "UPDATE discovered SET state = 'assigned', project_id = ?, last_seen = ? "
        "WHERE kind = ? AND key = ? AND state = 'new'",
        (project_id, db.now(), kind, key),
    )


def discover(conn, kind: str, key: str, label: str, detail: dict | None = None) -> bool:
    """db.discover, and whether it now shows in the inbox (False when the owner or the seed already filed or ignored it)."""
    db.discover(conn, kind, key, label, detail)
    r = conn.execute("SELECT state FROM discovered WHERE kind = ? AND key = ?", (kind, key)).fetchone()
    return bool(r) and r["state"] == "new"


def inbox_words(found: int, settled: int) -> str:
    """'3 in the inbox' / '3 in the inbox, 6 already filed or ignored' for a collector's summary line."""
    return f"{found} in the inbox" + (f", {settled} already filed or ignored" if settled else "")


def clip(text, limit: int = 200) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"
