"""The Keyword Planner import: a CSV exported from Google Ads' Keyword Planner, uploaded on the Demand page
(POST /api/demand/import, the file's text sent as JSON).

Keyword Planner's own export is UTF-16, tab-separated, with two lines (the title and the date range) before the
header row; a CSV saved from a spreadsheet is comma-separated with the header first. Both are read. The columns used
(matched by name, in any order): Keyword, Avg. monthly searches, Competition, Top of page bid (low range), Top of page
bid (high range), and when present Currency, Three month change, YoY change and the monthly "Searches: <Mon YYYY>"
columns. Without an active campaign Keyword Planner gives volumes as ranges ("1K – 10K"): both ends are kept and the
score counts the low end, so a range is never read as more than it proves.

Each keyword becomes a signal (source keyword_planner, keyed by the keyword), so a later import updates it; the
opportunities it matches get their demand and money parts from it (logic/radar.py, measured_parts).
"""
import csv
import io
import re
import sqlite3

from .. import db
from . import radar
from .agent import Refused
from .util import get_setting, set_setting

MAX_ROWS = 5000
MAX_CHARS = 3_000_000
KEEP_IMPORTS = 10
COLUMNS = {
    "keyword": ("keyword", "keywords", "search term"),
    "searches": ("avg. monthly searches", "avg monthly searches", "average monthly searches", "monthly searches",
                 "search volume", "volume"),
    "competition": ("competition",),
    "bid_low": ("top of page bid (low range)", "top of page bid low", "top-of-page bid (low range)", "bid low"),
    "bid_high": ("top of page bid (high range)", "top of page bid high", "top-of-page bid (high range)", "bid high"),
    "currency": ("currency",),
    "three_month": ("three month change", "3 month change"),
    "yoy": ("yoy change", "year over year change", "year-on-year change"),
}
COMPETITION = {"low", "medium", "high"}
SCALE = {"k": 1_000, "m": 1_000_000}


def decode(raw: str) -> str:
    """The text without a byte-order mark."""
    return raw.lstrip("﻿")


def header_name(cell: str) -> str:
    return " ".join(str(cell or "").strip().strip('"').lower().split())


def find_header(rows: list[list[str]]) -> tuple[int, dict] | None:
    """(row index, column -> position) of the first row that names a keyword and a volume column."""
    for at, cells in enumerate(rows[:20]):
        names = [header_name(c) for c in cells]
        found = {}
        for column, labels in COLUMNS.items():
            for position, name in enumerate(names):
                if name in labels and column not in found:
                    found[column] = position
        months = {position: name.split(":", 1)[1].strip() for position, name in enumerate(names)
                  if name.startswith("searches:")}
        if "keyword" in found and ("searches" in found or months):
            found["months"] = months
            return at, found
    return None


def number(text) -> float | None:
    """'1,234' -> 1234; '1.5K' -> 1500; '£0.85' -> 0.85; '' or '—' -> None."""
    value = str(text or "").strip().replace(",", "").replace("£", "").replace("$", "").replace("€", "")
    if not value or value in ("-", "—", "–", "--"):
        return None
    match = re.fullmatch(r"([0-9]*\.?[0-9]+)\s*([kKmM]?)", value)
    if not match:
        return None
    return float(match.group(1)) * SCALE.get(match.group(2).lower(), 1)


def volume(text) -> tuple[float | None, float | None]:
    """(low, high) from '2,400', '1K – 10K' or '10K-100K'."""
    value = str(text or "").strip()
    parts = re.split(r"\s*[–—-]\s*", value) if re.search(r"\d\s*[kKmM]?\s*[–—-]\s*\d", value) else [value]
    if len(parts) == 2:
        low, high = number(parts[0]), number(parts[1])
        return low, high
    single = number(value)
    return single, single


def percent(text) -> float | None:
    value = str(text or "").strip().rstrip("%").replace(",", "").replace("+", "")
    if not value or value in ("-", "—", "–"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def parse(text: str) -> tuple[list[dict], list[str]]:
    """The keyword rows of an export, and the problems with it (unreadable rows are skipped and counted)."""
    text = decode(text)
    if not text.strip():
        raise Refused(422, "csv: the file is empty")
    sample = text[:5000]
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header = find_header(rows)
    if not header:
        raise Refused(422, "csv: no header row with a Keyword column and an Avg. monthly searches column (export "
                           "the keyword ideas from Keyword Planner as CSV)")
    start, columns = header
    out, problems, skipped = [], [], 0
    for cells in rows[start + 1:]:
        if len(out) >= MAX_ROWS:
            problems.append(f"only the first {MAX_ROWS:,} keywords were read")
            break
        get = (lambda name: cells[columns[name]] if name in columns and columns[name] < len(cells) else "")
        keyword = " ".join(get("keyword").split()).lower()
        if not keyword:
            continue
        low, high = volume(get("searches"))
        monthly = []
        for position, month in sorted(columns["months"].items()):
            if position < len(cells):
                count = number(cells[position])
                if count is not None:
                    monthly.append([month, count])
        if low is None and not monthly:
            skipped += 1
            continue
        if low is None and monthly:
            low = high = round(sum(c for _, c in monthly) / len(monthly))
        competition = get("competition").strip().lower()
        out.append({"keyword": keyword[:120], "searches_low": low, "searches_high": high,
                    "competition": competition if competition in COMPETITION else None,
                    "bid_low": number(get("bid_low")), "bid_high": number(get("bid_high")),
                    "currency": (get("currency").strip().upper() or "GBP")[:3],
                    "three_month_pct": percent(get("three_month")), "yoy_pct": percent(get("yoy")),
                    "monthly": monthly[-24:]})
    if skipped:
        problems.append(f"{skipped} row{'s' if skipped != 1 else ''} without a search volume skipped")
    if not out:
        raise Refused(422, "csv: no keyword with a search volume in the file")
    return out, problems


def run(conn: sqlite3.Connection, text: str, filename: str = "", who: str = "owner") -> dict:
    """Read an export, store each keyword as a signal, and say which opportunities it now measures."""
    if len(text) > MAX_CHARS:
        raise Refused(413, f"csv: at most {MAX_CHARS:,} characters (export fewer keyword ideas)")
    found, problems = parse(text)
    now = db.now()
    new = 0
    for row in found:
        _, made = radar.put_signal(
            conn, "keyword_planner", row["keyword"], "keyword", row["keyword"], count=row["searches_low"],
            detail={k: v for k, v in row.items() if k != "keyword"}, theme=filename[:120], now=now)
        new += made
    keyword_rows = radar.keyword_rows(conn)
    matched = []
    for opportunity in db.rows(conn, "SELECT * FROM opportunities WHERE state IN ('open', 'watching', 'testing')"):
        shaped = {**opportunity, "keywords": radar.loaded(opportunity["keywords"], [])}
        hits = [r for r in radar.matching_keywords(shaped, keyword_rows) if r["last_seen"] == now]
        if hits:
            matched.append({"id": opportunity["id"], "name": opportunity["name"], "keywords": len(hits),
                            "searches": sum(r["count"] or 0 for r in hits)})
    record = {"at": now, "filename": filename[:120], "keywords": len(found), "new": new,
              "updated": len(found) - new, "matched": len(matched), "by": who, "problems": problems[:5]}
    imports = get_setting(conn, radar.IMPORTS_KEY, []) or []
    set_setting(conn, radar.IMPORTS_KEY, [record] + [i for i in imports if isinstance(i, dict)][:KEEP_IMPORTS - 1])
    return {**record, "opportunities": sorted(matched, key=lambda m: -m["searches"])}
