"""Small shared helpers: dates, host / repo / slug normalising, settings and plain-dict SQL writes."""
import json
import math
import re
import sqlite3
from datetime import date, timedelta

from .. import access

HOST_RE = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
METRIC_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_VALUE = 1_000_000_000_000
MEASUREMENT_RANGE_SQL = f"BETWEEN -{MAX_VALUE} AND {MAX_VALUE}"
# Pulse can combine several checked accounts in one project metric. Manual and legacy rows have one input.
PROJECT_RANGE_SQL = f"BETWEEN -{MAX_VALUE} * input_count AND {MAX_VALUE} * input_count"


def valid_number(value) -> bool:
    """A finite measurement within the same generous bound as the API, excluding booleans and invalid old rows."""
    return type(value) in (int, float) and -MAX_VALUE <= value <= MAX_VALUE


def sum_numbers(values) -> float | None:
    """Sum already validated measurements or subtotals. The measurement ceiling does not apply to totals."""
    found = [value for value in values if value is not None]
    if not found:
        return None
    try:
        total = math.fsum(found)
    except (OverflowError, ValueError):
        return None
    return total if math.isfinite(total) else None


# ---- dates (ISO strings in, ISO strings out) ----

def parse_day(value) -> date | None:
    """The date in an ISO day or timestamp ('2026-11-20', '2026-11-20T07:15:00Z'); None when it is not one."""
    if not isinstance(value, str) or not DAY_RE.fullmatch(value[:10]):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def span(end: str, count: int) -> list[str]:
    """`count` consecutive days ending on `end`, oldest first."""
    last = date.fromisoformat(end)
    return [(last - timedelta(days=n)).isoformat() for n in range(count - 1, -1, -1)]


def days_between(start: str, end: str) -> int | None:
    """Whole days from `start` to `end` (negative when `end` is earlier); None when either is not a date."""
    a, b = parse_day(start), parse_day(end)
    return (b - a).days if a and b else None


# ---- normalising ----

def clean_host(value) -> str | None:
    """'https://WWW.Example.com/x' -> 'example.com'. None when it is not a public-looking host name."""
    if not isinstance(value, str):
        return None
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip().lower())
    host = re.split(r"[/?#]", host, maxsplit=1)[0].rsplit("@", 1)[-1].split(":")[0].rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host if HOST_RE.fullmatch(host) else None


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:63]


def repo_key(value) -> str:
    """'git@github.com:Owner/Name.git', 'https://github.com/owner/name/' and 'owner/name' all -> 'owner/name'."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    text = re.sub(r"^[a-z][a-z0-9+.-]*://[^/]+/", "", text, flags=re.I)   # https://host/, ssh://git@host/
    text = re.sub(r"^[^/@\s]+@[^:/\s]+:", "", text)                       # git@host:
    text = re.sub(r"\.git$", "", text.rstrip("/"), flags=re.I)
    parts = [p for p in text.split("/") if p]
    return "/".join(parts[:2]).lower()


def repo_matches(a: str, b: str) -> bool:
    """Same repository? Compares owner/name, or just the name when one side has no owner."""
    ka, kb = repo_key(a), repo_key(b)
    if not ka or not kb:
        return False
    if "/" in ka and "/" in kb:
        return ka == kb
    return ka.rsplit("/", 1)[-1] == kb.rsplit("/", 1)[-1]


def clean_path(value) -> str:
    return value.strip().rstrip("/") if isinstance(value, str) else ""


def clean_url(value) -> str:
    """A URL reduced to host + path for comparing: no scheme, no 'www.', no trailing slash, lowercase."""
    if not isinstance(value, str):
        return ""
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip().lower())
    text = re.split(r"[?#]", text, maxsplit=1)[0].rstrip("/")
    return text[4:] if text.startswith("www.") else text


# ---- settings (JSON values) ----

def get_setting(conn: sqlite3.Connection, key: str, default=None):
    found = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not found:
        return default
    try:
        return json.loads(found["value"])
    except (TypeError, ValueError):
        return default


def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )


# ---- writes from already-validated dicts. Table and column names come from code, never from a request. ----

def insert(conn: sqlite3.Connection, table: str, values: dict) -> int:
    if table == "actions":
        values = {**values, "actor": access.actor.get()}
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return conn.execute(f"INSERT INTO {table}({columns}) VALUES({marks})", tuple(values.values())).lastrowid


def update(conn: sqlite3.Connection, table: str, row_id: int, values: dict) -> None:
    if not values:
        return
    assignments = ", ".join(f"{column} = ?" for column in values)
    conn.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", (*values.values(), row_id))


def tidy(value):
    """A whole-number float as an int (4417.0 -> 4417), so counts read as counts. Anything else is unchanged."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def pct_change(current, previous) -> float | None:
    """Week-on-week change as a percentage, one decimal. None when there is no previous number to compare with."""
    if current is None or not previous:
        return None
    return round((current - previous) / previous * 100, 1)
