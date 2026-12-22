"""SQLite access. One file, WAL, plain sqlite3. Every module gets connections from here."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = Path(__file__).with_name("schema.sql")
# Columns added after the first release: CREATE TABLE IF NOT EXISTS leaves an existing table as it was.
ADDED_COLUMNS = (("projects", "category", "TEXT NOT NULL DEFAULT ''"),
                 ("project_metrics", "input_count", "INTEGER NOT NULL DEFAULT 1"),
                 ("agent_runs", "skipped", "INTEGER NOT NULL DEFAULT 0"),
                 ("agent_runs", "cost_usd", "REAL"), ("agent_runs", "turns", "INTEGER"),
                 # owners (22 Nov 2026): an owner's run is for one project; an owner's tests are read on a date
                 ("agent_runs", "project_id", "INTEGER REFERENCES projects(id) ON DELETE SET NULL"),
                 ("experiments", "min_count", "INTEGER"), ("experiments", "read_on", "TEXT"),
                 ("experiments", "pages", "TEXT NOT NULL DEFAULT '[]'"),
                 ("experiments", "stopped_for_harm", "INTEGER NOT NULL DEFAULT 0"),
                 # the follow-up build (22 Nov 2026): proposals waiting for a budget, the model panel, Discord once
                 ("spend_items", "budget_short", "TEXT NOT NULL DEFAULT ''"),
                 ("spend_items", "superseded_by", "INTEGER"), ("spend_items", "panel_id", "INTEGER"),
                 ("spend_items", "announced", "TEXT NOT NULL DEFAULT ''"),
                 # delegated limits (23 Nov 2026): who approved an action (owner, api, or limit)
                 ("actions", "actor", "TEXT"),
                 ("actions", "approver", "TEXT NOT NULL DEFAULT ''"),
                 # demand radar part 2 (24 Nov 2026): two lanes, Hand to <Site>, Plan the build
                 ("opportunities", "lane", "TEXT NOT NULL DEFAULT ''"),
                 ("opportunities", "target_project", "TEXT NOT NULL DEFAULT ''"),
                 ("opportunities", "handoff", "TEXT NOT NULL DEFAULT ''"),
                 ("demand_tests", "planned_at", "TEXT"))


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """A new connection with rows as sqlite3.Row and foreign keys on. Caller closes it."""
    target = Path(path) if path else config.DB_PATH
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


# Before the public release the operator's personal name was used as an actor ID.
LEGACY_OWNER = "jon"
ACTOR_COLUMNS = {
    "tasks": ("owner",), "notes": ("author",), "experiments": ("author",),
    "spend_items": ("author",), "spend_log": ("author",), "spend_changes": ("author",),
    "actions": ("author", "approver"), "panels": ("author",),
    "opportunities": ("author", "decided_by"), "demand_tests": ("author",),
}


def migrate_owner(conn: sqlite3.Connection) -> None:
    """Upgrade actor values, including the column defaults that would otherwise reintroduce them."""
    # Replacing a parent table with foreign keys enabled would cascade deletes to its children.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rebuilt = False
            columns_by_table = {table: [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
                                for table in ACTOR_COLUMNS}
            for table, actors in ACTOR_COLUMNS.items():
                columns = columns_by_table[table]
                ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
                old_literal = f"'{LEGACY_OWNER}'"
                if old_literal in ddl:
                    # Keep the installed column order, constraints, custom indexes and triggers.
                    definitions = ddl[ddl.index("("):].replace(old_literal, "'owner'")
                    objects = conn.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? "
                                           "AND type IN ('index','trigger') AND sql IS NOT NULL", (table,)).fetchall()
                    select = [f"CASE WHEN {c} = {old_literal} THEN 'owner' ELSE {c} END" if c in actors else
                              '"' + c.replace('"', '""') + '"' for c in columns]
                    conn.execute(f"CREATE TABLE _owner_migration {definitions}")
                    conn.execute(f"INSERT INTO _owner_migration SELECT {', '.join(select)} FROM {table}")
                    conn.execute(f"DROP TABLE {table}")
                    conn.execute(f"ALTER TABLE _owner_migration RENAME TO {table}")
                    for obj in objects:
                        conn.execute(obj[0])
                    rebuilt = True
                else:
                    for column in actors:
                        if column not in columns:
                            continue
                        conn.execute(f"UPDATE {table} SET {column}='owner' WHERE {column}=?", (LEGACY_OWNER,))

            # Only structured actor fields are migrated. Notes, evidence and approval text are historical records.
            for table, column, path, condition in (
                ("settings", "value", "$.changed_by", "key='spend_limits'"),
                ("opportunities", "handoff", "$.owner", "1"),
                ("opportunities", "outcome", "$.author", "1"),
            ):
                if table in columns_by_table and column not in columns_by_table[table]:
                    continue
                conn.execute(f"UPDATE {table} SET {column}=json_set({column}, ?, 'owner') WHERE {condition} "
                             f"AND json_extract(CASE WHEN json_valid({column}) THEN {column} END, ?) = ?",
                             (path, path, LEGACY_OWNER))
            if "reviews" in columns_by_table["demand_tests"]:
                for row in conn.execute("SELECT id, reviews FROM demand_tests WHERE reviews LIKE ? AND json_valid(reviews)",
                                        (f'%"{LEGACY_OWNER}"%',)):
                    reviews = json.loads(row["reviews"])
                    if not isinstance(reviews, list):
                        continue
                    changed = False
                    for review in reviews:
                        if isinstance(review, dict) and review.get("author") == LEGACY_OWNER:
                            review["author"] = "owner"
                            changed = True
                    if changed:
                        conn.execute("UPDATE demand_tests SET reviews=? WHERE id=?", (json.dumps(reviews), row["id"]))
            if rebuilt and conn.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("Foreign key check failed during operator identity migration")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init(conn: sqlite3.Connection) -> None:
    """Create every table (idempotent)."""
    conn.executescript(SCHEMA.read_text())
    for table, column, definition in ADDED_COLUMNS:
        if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.commit()
    migrate_owner(conn)


@contextmanager
def session(path: Path | str | None = None):
    """`with db.session() as conn:` commits on success, rolls back on error, always closes."""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, params: tuple | dict = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple | dict = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def put_host_metric(conn, host: str, day: str, metric: str, value: float, source: str) -> None:
    conn.execute(
        "INSERT INTO host_metrics(host, day, metric, value, source) VALUES(?,?,?,?,?) "
        "ON CONFLICT(host, day, metric) DO UPDATE SET value=excluded.value, source=excluded.source",
        (host.lower(), day, metric, float(value), source),
    )


def put_project_metric(conn, project_id: int, day: str, metric: str, value: float, source: str, *,
                       input_count: int = 1) -> None:
    conn.execute(
        "INSERT INTO project_metrics(project_id, day, metric, value, source, input_count) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(project_id, day, metric) DO UPDATE SET value=excluded.value, source=excluded.source, "
        "input_count=excluded.input_count",
        (project_id, day, metric, float(value), source, input_count),
    )


def discover(conn, kind: str, key: str, label: str, detail: dict | None = None) -> None:
    """Record something found in the wild (a host, repo, loom app, hlsite). Never resets its state, and keeps
    the reason it was ignored (`detail.why`, written by the seed) when the fresh detail replaces the old."""
    conn.execute(
        "INSERT INTO discovered(kind, key, label, detail, first_seen, last_seen) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(kind, key) DO UPDATE SET label=excluded.label, last_seen=excluded.last_seen, "
        "detail=CASE WHEN json_valid(discovered.detail) AND json_extract(discovered.detail, '$.why') IS NOT NULL "
        "THEN json_set(excluded.detail, '$.why', json_extract(discovered.detail, '$.why')) ELSE excluded.detail END",
        (kind, key, label, json.dumps(detail or {}), now(), now()),
    )


def project_for_host(conn, host: str) -> int | None:
    r = conn.execute("SELECT project_id FROM project_hosts WHERE host = ?", (host.lower(),)).fetchone()
    return r["project_id"] if r else None
