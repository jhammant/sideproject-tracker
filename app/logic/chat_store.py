"""Chat conversations, kept in two tables of their own so a reload (or another device) finds them again.

These tables are created from here, not from schema.sql, and they are the only thing the chat ever writes.
"""
import json
import sqlite3

from .. import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_conversations (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
  id INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
  role TEXT NOT NULL,                          -- user | assistant
  content TEXT NOT NULL DEFAULT '',            -- Markdown
  provider TEXT NOT NULL DEFAULT '',           -- which provider answered (assistant rows)
  model TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',           -- JSON: the look-ups made, the providers tried, rounds, capped
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_messages_conversation ON chat_messages(conversation_id, id);
"""
TITLE_CHARS = 80
DETAIL_KEYS = ("tools", "looked_at", "attempts", "rounds", "capped", "grounded_by")


def ensure(conn: sqlite3.Connection) -> None:
    """Create the two tables when they are not there yet. A read of sqlite_master otherwise: no write, no lock."""
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_messages'").fetchone()
    if not found:
        conn.executescript(SCHEMA)


def title_for(text: str) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…"


def message_out(found: dict) -> dict:
    out = {k: found[k] for k in ("id", "conversation_id", "role", "content", "provider", "model", "created_at")}
    try:
        detail = json.loads(found.get("detail") or "{}")
    except ValueError:
        detail = {}
    for key in DETAIL_KEYS:
        out[key] = detail.get(key) if isinstance(detail, dict) else None
    return out


def create(conn: sqlite3.Connection, first_message: str) -> int:
    now = db.now()
    return conn.execute("INSERT INTO chat_conversations(title, created_at, updated_at) VALUES(?,?,?)",
                        (title_for(first_message), now, now)).lastrowid


def add(conn: sqlite3.Connection, conversation_id: int, role: str, content: str, provider: str = "",
        model: str = "", detail: dict | None = None) -> dict:
    now = db.now()
    row_id = conn.execute(
        "INSERT INTO chat_messages(conversation_id, role, content, provider, model, detail, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (conversation_id, role, content, provider, model, json.dumps(detail or {}), now)).lastrowid
    conn.execute("UPDATE chat_conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    return message_out(db.row(conn, "SELECT * FROM chat_messages WHERE id = ?", (row_id,)))


def conversation(conn: sqlite3.Connection, conversation_id: int) -> dict | None:
    return db.row(conn, """
        SELECT c.*, (SELECT COUNT(*) FROM chat_messages m WHERE m.conversation_id = c.id) AS messages
        FROM chat_conversations c WHERE c.id = ?""", (conversation_id,))


def listing(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    return db.rows(conn, """
        SELECT c.*, (SELECT COUNT(*) FROM chat_messages m WHERE m.conversation_id = c.id) AS messages
        FROM chat_conversations c ORDER BY c.updated_at DESC, c.id DESC LIMIT ?""", (limit,))


def messages(conn: sqlite3.Connection, conversation_id: int) -> list[dict]:
    return [message_out(m) for m in db.rows(
        conn, "SELECT * FROM chat_messages WHERE conversation_id = ? ORDER BY id", (conversation_id,))]


def delete(conn: sqlite3.Connection, conversation_id: int) -> None:
    conn.execute("DELETE FROM chat_messages WHERE conversation_id = ?", (conversation_id,))
    conn.execute("DELETE FROM chat_conversations WHERE id = ?", (conversation_id,))


def last_answer(conn: sqlite3.Connection) -> dict | None:
    """Which provider answered most recently: {"provider", "model", "at"}, or None before the first answer."""
    found = db.row(conn, """
        SELECT provider, model, created_at AS at FROM chat_messages
        WHERE role = 'assistant' AND provider != '' ORDER BY id DESC LIMIT 1""")
    return found
