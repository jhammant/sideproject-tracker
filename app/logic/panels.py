"""The model panel: one forecasting question put to several engines, each blind to the others, and the record of how
close each one came.

The runner (agent/panel.py) asks the engines and posts what they said; this module stores it, works out the
combined figures itself (so the numbers the owner reads are never the proposer's own arithmetic), scores the views once
the actuals are known, and keeps each engine's track record.

- A view: `engine` (claude, codex, kimi, deepseek, ...), `model`, `role` ("forecast", or "premortem" for the one
  view asked to assume the plan failed), and per line `low`, `expected`, `high` (a line is a number the question
  is about: visits, signups, paid, revenue_90d_gbp, ...), with `key_assumption` and `would_change_mind` for the
  view (or per line).
- Combined, per line, from the forecast views (the pre-mortem is shown beside them, never mixed in): `median` of
  their expected figures, `low` and `high` = the lowest and highest expected figure, `spread` = high / low, and
  `disagree` when two or more views gave the line and high / low is more than 3 ("models disagree"). `range_low`
  and `range_high` are the widest of the views' own ranges.
- Diversity is worked out from the engines that answered: three or more different engines "high", two "medium",
  one (two models of the same engine, say) "low".
- Scoring (`POST /api/panels/{id}/score`): for each view and each line with an actual, the error is the absolute
  log ratio |ln(expected / actual)|. When either figure is 0 both get 1 added first (|ln((e + 1) / (a + 1))|,
  marked `smoothed`), so "expected 5 sign-ups, got none" still counts. A negative figure is not scored. Actuals may
  arrive over time (a six-month forecast is read six months on); the newest figure for a line wins.
- Track record (`GET /api/panels/track-record`): per engine, the mean error over every scored line of its forecast
  views and how many lines that is; the panel's own median is scored the same way, as "panel median".
"""
import json
import math
import re
import sqlite3
import statistics

from .. import access, db
from . import agent
from .agent import Refused
from .util import MAX_VALUE, insert, sum_numbers, update, valid_number

SUBJECT = re.compile(r"^(spend|forecast|decision|demand):[A-Za-z0-9_.:-]{1,120}$")
LINE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
ENGINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
ROLES = ("forecast", "premortem")
ROLE_NAMES = {"forecast": "forecast", "view": "forecast", "blind": "forecast", "premortem": "premortem",
              "pre_mortem": "premortem"}      # agent/panel.py calls a blind view "view"
DISAGREE_RATIO = 3.0                   # high / low above this: "models disagree"
MAX_VIEWS = 12
MAX_LINES = 40
MAX_TEXT = 2000
MAX_PACK = 60_000                      # characters of JSON: the data pack every view was given
PANEL_MEDIAN = "panel median"


class Invalid(Refused):
    """A panel or a score that cannot be stored: 422 naming every problem."""

    def __init__(self, problems: list[str]):
        super().__init__(422, "; ".join(problems))
        self.problems = problems


def loaded(text, default):
    try:
        found = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return found if isinstance(found, type(default)) else default


def check_cost(raw, where: str, problems: list[str]) -> float | None:
    """What a view cost, or None when it gave no price. A price outside the tracker's range is a problem."""
    if type(raw) not in (int, float) or raw < 0:
        return None
    if not valid_number(raw):
        problems.append(f"{where}.cost_usd: at most {MAX_VALUE:,}")
        return None
    return float(raw)


def words(value, limit: int = MAX_TEXT) -> str:
    return str(value).strip()[:limit] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


# ---- reading what the runner sent ----

def line_items(raw) -> list[tuple[str, dict]]:
    """A view's lines as (name, figures), from {"visits": {...}} or [{"line": "visits", ...}]."""
    if isinstance(raw, dict):
        return [(str(name), figures) for name, figures in raw.items()]
    if isinstance(raw, list):
        out = []
        for entry in raw:
            if isinstance(entry, dict):
                out.append((str(entry.get("line") or entry.get("name") or ""), entry))
            else:
                out.append(("", entry))
        return out
    return []


def clean_view(raw, at: int, problems: list[str]) -> dict | None:
    where = f"views[{at}]"
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be an object")
        return None
    engine = words(raw.get("engine"), 40)
    if not ENGINE.fullmatch(engine):
        problems.append(f"{where}.engine: name the engine (claude, codex, kimi, deepseek, ...)")
    role = ROLE_NAMES.get(words(raw.get("role") or "forecast", 20).lower().replace("-", ""), "")
    if role not in ROLES:
        problems.append(f"{where}.role: must be forecast (or view) or premortem")
    lines, notes = {}, []
    items = line_items(raw.get("lines"))
    if not items:
        problems.append(f"{where}.lines: give low, expected and high for at least one line")
    if len(items) > MAX_LINES:
        problems.append(f"{where}.lines: at most {MAX_LINES} lines")
    for name, figures in items[:MAX_LINES]:
        here = f"{where}.lines.{name or '?'}"
        if not LINE.fullmatch(name):
            problems.append(f"{here}: a line's name is letters, digits, '_', '.', ':' or '-' (at most 80)")
            continue
        if not isinstance(figures, dict) or not all(valid_number(figures.get(k)) for k in ("low", "expected", "high")):
            problems.append(f"{here}: needs low, expected and high as numbers (at most {MAX_VALUE:,})")
            continue
        low, expected, high = (float(figures[k]) for k in ("low", "expected", "high"))
        if not low <= expected <= high:
            low, expected, high = sorted((low, expected, high))
            notes.append(f"{name}: low, expected and high were out of order and were sorted")
        line = {"low": low, "expected": expected, "high": high}
        for key in ("key_assumption", "would_change_mind"):
            if words(figures.get(key)):
                line[key] = words(figures.get(key))
        lines[name] = line
    view = {"engine": engine.lower(), "model": words(raw.get("model"), 120), "role": role, "lines": lines,
            "key_assumption": words(raw.get("key_assumption")),
            "would_change_mind": words(raw.get("would_change_mind")),
            "why": words(raw.get("why") or raw.get("why_it_failed") or raw.get("failure_story")),
            "cost_usd": check_cost(raw.get("cost_usd"), where, problems),
            "seconds": float(raw["seconds"]) if valid_number(raw.get("seconds")) and raw["seconds"] >= 0 else None,
            "notes": notes}
    return view


def clean_skipped(raw, dropped=None) -> list[dict]:
    """Engines not asked (`skipped`) or whose answer was dropped (`dropped`: a timeout, bad JSON), as
    [{"engine", "why"}], from objects or plain strings."""
    out = []
    every = [(entry, "") for entry in (raw if isinstance(raw, list) else [])]
    every += [(entry, "dropped") for entry in (dropped if isinstance(dropped, list) else [])]
    for entry, how in every:
        if isinstance(entry, dict):
            engine = words(entry.get("engine"), 40) + (f" ({words(entry.get('model'), 60)})" if entry.get("model")
                                                        else "")
            why = words(entry.get("why") or entry.get("reason"), 300)
            out.append({"engine": engine, "why": f"{how}: {why}" if how and why else (why or how)})
        elif isinstance(entry, str) and entry.strip():
            engine, _, why = entry.partition(":")
            out.append({"engine": engine.strip()[:40], "why": why.strip()[:300]})
    return out[:MAX_VIEWS * 2]


# ---- the combined figures ----

def spread_of(low: float, high: float) -> float | None:
    """high / low; None when it has no meaning (low at or below 0 while high is above it, or a negative)."""
    if low > 0:
        return high / low
    if low == 0 and high == 0:
        return 1.0
    return None


def combine(views: list[dict]) -> dict:
    """line -> {"views", "median", "low", "high", "spread", "disagree", "range_low", "range_high", "premortem"}."""
    out: dict = {}
    names = list(dict.fromkeys(name for view in views for name in view["lines"]))
    for name in names:
        forecasts = [v["lines"][name] for v in views if v["role"] == "forecast" and name in v["lines"]]
        pre = [v["lines"][name]["expected"] for v in views if v["role"] == "premortem" and name in v["lines"]]
        given = forecasts or [v["lines"][name] for v in views if name in v["lines"]]
        expected = [f["expected"] for f in given]
        low, high = min(expected), max(expected)
        spread = spread_of(low, high)
        many = len(forecasts) >= 2
        disagree = many and (spread > DISAGREE_RATIO if spread is not None else low <= 0 < high)
        out[name] = {"views": len(forecasts), "median": statistics.median(expected), "low": low, "high": high,
                     "spread": None if spread is None else round(spread, 3), "disagree": bool(disagree),
                     "range_low": min(f["low"] for f in given), "range_high": max(f["high"] for f in given),
                     "premortem": statistics.median(pre) if pre else None}
    return out


def diversity(views: list[dict]) -> str:
    engines = {v["engine"] for v in views}
    return "high" if len(engines) >= 3 else "medium" if len(engines) == 2 else "low"


# ---- storing ----

def subject_project(conn: sqlite3.Connection, subject: str) -> dict | None:
    """The project a subject names (forecast:<slug>:..., decision:<slug>...), or a spend item's project."""
    kind, _, rest = subject.partition(":")
    if kind == "demand":                       # a demand radar opportunity: not a project (yet)
        return None
    if kind == "spend":
        found = db.row(conn, "SELECT p.* FROM spend_items i JOIN projects p ON p.id = i.project_id WHERE i.id = ?",
                       (int(rest),)) if rest.isdigit() else None
        return found
    slug = rest.split(":", 1)[0]
    return db.row(conn, "SELECT * FROM projects WHERE slug = ?", (slug,))


def supports_proposal(subject: str) -> bool:
    """A panel asked before a spend proposal is evidence for the operator's decision. A forecast is a record."""
    return subject.startswith(("decision:", "spend:"))


def refusal(conn: sqlite3.Connection, subject: str, project: dict | None) -> str:
    """Why the agent may not store a panel on this subject, or ''. The runner asks before it pays for any answer."""
    try:
        for found in (subject_project(conn, subject), project):
            agent.check_agent(conn, found, proposal=supports_proposal(subject))
    except Refused as refused:
        return refused.message
    return ""


def store(conn: sqlite3.Connection, body: dict) -> dict:
    """POST /api/panels. 422 naming every problem; the combined figures and the diversity are worked out here."""
    problems = []
    subject = words(body.get("subject"), 130)
    if not SUBJECT.fullmatch(subject):
        problems.append("subject: spend:<id>, forecast:<slug>:<YYYY-MM>, decision:<slug> or "
                        "demand:<opportunity key>")
    raw_views = body.get("views")
    if not isinstance(raw_views, list) or not raw_views:
        problems.append("views: at least one view")
        raw_views = []
    if len(raw_views) > MAX_VIEWS:
        problems.append(f"views: at most {MAX_VIEWS}")
    views = [clean_view(raw, at, problems) for at, raw in enumerate(raw_views[:MAX_VIEWS])]
    pack = body.get("data_pack")
    pack_text = json.dumps(pack if pack is not None else {}, sort_keys=True, default=str)
    if len(pack_text) > MAX_PACK:
        problems.append(f"data_pack: at most {MAX_PACK:,} characters of JSON (send the facts, not raw rows)")
    project = None
    if body.get("project"):
        project = db.row(conn, "SELECT * FROM projects WHERE slug = ?", (str(body["project"]),))
        if not project:
            problems.append(f"project: no project with the slug '{body['project']}'")
    views = [v for v in views if v]
    cost, total = body.get("cost_usd"), sum_numbers(v["cost_usd"] for v in views)
    if total is not None and not valid_number(total):          # whatever total the request gives itself
        problems.append(f"cost_usd: the views cost more than {MAX_VALUE:,} in all")
    elif cost is None:
        cost = round(total, 4) if total is not None else None
    elif not valid_number(cost):
        problems.append(f"cost_usd: at most {MAX_VALUE:,}")
    if problems:
        raise Invalid(problems)
    if access.actor.get() == "gaffer" and (why := refusal(conn, subject, project)):
        raise Refused(403, why)
    project = project or subject_project(conn, subject)
    item_id = None
    if subject.startswith("spend:") and subject.split(":", 1)[1].isdigit():
        found = db.row(conn, "SELECT id FROM spend_items WHERE id = ?", (int(subject.split(":", 1)[1]),))
        item_id = found["id"] if found else None
    panel_id = insert(conn, "panels", {
        "subject": subject, "project_id": project["id"] if project else None, "item_id": item_id,
        "question": words(body.get("question"), 4000), "data_pack": pack_text, "views": json.dumps(views),
        "combined": json.dumps(combine(views)), "diversity": diversity(views),
        "skipped": json.dumps(clean_skipped(body.get("skipped"), body.get("dropped"))), "cost_usd": cost,
        "run_id": body.get("run_id"), "author": body.get("author") or "agent", "created_at": db.now()})
    return panel(conn, panel_id)


def check_panel_write(conn: sqlite3.Connection, found: dict, *, proposal: bool = False,
                      any_scope: bool = False) -> None:
    subjects = [found["subject"]] + ([f"spend:{found['item_id']}"] if found["item_id"] else [])
    for project in (db.row(conn, "SELECT * FROM projects WHERE id = ?", (found["project_id"],)),
                    *(subject_project(conn, subject) for subject in subjects)):
        agent.check_write(conn, project, proposal=proposal, any_scope=any_scope)


def behind_approved_trial(conn: sqlite3.Connection, found: dict) -> bool:
    """Does a trial the operator approved rest on this panel? Scoring it is then part of that trial's review, and it
    comes after the review, when the project may have left the agent's scope."""
    return db.row(conn, "SELECT id FROM spend_items WHERE (panel_id = ? OR id = ?) AND approved_gbp IS NOT NULL",
                  (found["id"], found["item_id"])) is not None


def attach(conn: sqlite3.Connection, panel_id: int, item_id: int) -> None:
    """A spend proposal rests on this panel: it can be found under spend:<item id> from now on."""
    check_panel_write(conn, row(conn, panel_id), proposal=True)
    update(conn, "panels", panel_id, {"item_id": item_id})


def row(conn: sqlite3.Connection, panel_id: int | None) -> dict | None:
    if panel_id is None:
        return None
    return db.row(conn, """SELECT x.*, p.slug AS project, p.name AS project_name FROM panels x
                           LEFT JOIN projects p ON p.id = x.project_id WHERE x.id = ?""", (panel_id,))


def out(found: dict, full: bool = False) -> dict:
    views = loaded(found["views"], [])
    combined = loaded(found["combined"], {})
    scores = loaded(found["scores"], {})
    shown = {
        "id": found["id"], "subject": found["subject"], "project": found.get("project"),
        "project_name": found.get("project_name"), "item_id": found["item_id"], "question": found["question"],
        "views": views, "lines": list(combined), "combined": combined,
        "disagree": [name for name, line in combined.items() if line["disagree"]],
        "diversity": found["diversity"], "engines": sorted({v["engine"] for v in views}),
        "skipped": loaded(found["skipped"], []), "cost_usd": found["cost_usd"], "run_id": found["run_id"],
        "author": found["author"], "created_at": found["created_at"],
        "actuals": loaded(found["actuals"], {}), "scores": scores or None, "scored_at": found["scored_at"],
        "table_md": table_markdown(found["id"], views, combined, found["diversity"], loaded(found["skipped"], []),
                                   found["question"]),
    }
    if full:
        shown["data_pack"] = loaded(found["data_pack"], {}) if found["data_pack"].startswith("{") else found["data_pack"]
    return shown


def panel(conn: sqlite3.Connection, panel_id: int, full: bool = False) -> dict | None:
    found = row(conn, panel_id)
    return out(found, full) if found else None


def panels(conn: sqlite3.Connection, subject: str | None = None, project_id: int | None = None,
           limit: int = 20) -> list[dict]:
    """Newest first. `subject` spend:<id> also finds the panels attached to that spend item."""
    item = int(subject.split(":", 1)[1]) if subject and subject.startswith("spend:") and \
        subject.split(":", 1)[1].isdigit() else None
    found = db.rows(conn, """SELECT x.*, p.slug AS project, p.name AS project_name FROM panels x
                             LEFT JOIN projects p ON p.id = x.project_id
                             WHERE (:subject IS NULL OR x.subject = :subject OR (:item IS NOT NULL AND x.item_id = :item))
                               AND (:project IS NULL OR x.project_id = :project)
                             ORDER BY x.id DESC LIMIT :limit""",
                    {"subject": subject, "item": item, "project": project_id, "limit": limit})
    return [out(f) for f in found]


# ---- what the owner reads ----

def figure(value) -> str:
    if value is None:
        return "-"
    if abs(value) >= 100 or float(value).is_integer():
        return f"{value:,.0f}"
    return f"{value:,.2f}"


def cell(text) -> str:
    return str(text).replace("|", "/").replace("\n", " ").strip()


def view_label(view: dict) -> str:
    name = view["engine"].capitalize() + (f" ({view['model']})" if view["model"] else "")
    return f"Pre-mortem: {name}" if view["role"] == "premortem" else name


def table_markdown(panel_id: int, views: list[dict], combined: dict, diversity_level: str, skipped: list[dict],
                   question: str = "") -> str:
    """The per-model table for the approval card and the Spend page: one row per line, one column per view
    (expected, with its low to high), the panel's median and range, and "models disagree" where high / low > 3."""
    if not views:
        return ""
    left_out = [cell(s["engine"]) + (f" ({cell(s['why'])})" if s.get("why") else "") for s in skipped]
    head = [f"**Model panel #{panel_id}**: {len(views)} view{'s' if len(views) != 1 else ''}, diversity "
            f"{diversity_level}" + (f"; skipped {', '.join(left_out)}" if left_out else "") + "."]
    if question:
        head.append(f"**Question:** {cell(question)}")
    columns = [view_label(v) for v in views]
    rows = ["| Line | " + " | ".join(cell(c) for c in columns) + " | Median | Spread | |",
            "|---|" + "---:|" * len(columns) + "---:|---:|---|"]
    for name, line in combined.items():
        given = []
        for view in views:
            found = view["lines"].get(name)
            given.append(f"{figure(found['expected'])} ({figure(found['low'])}-{figure(found['high'])})" if found
                         else "-")
        spread = "-" if line["spread"] is None else f"{line['spread']:.1f}x"
        flag = "**models disagree**" if line["disagree"] else ""
        rows.append(f"| {cell(name)} | " + " | ".join(given) + f" | {figure(line['median'])} | {spread} | {flag} |")
    said = []
    for view in views:
        parts = [f"assumes {cell(view['key_assumption'])}" if view["key_assumption"] else "",
                 f"would change its mind if {cell(view['would_change_mind'])}" if view["would_change_mind"] else "",
                 f"why it failed: {cell(view['why'])}" if view["why"] else ""]
        parts = [p for p in parts if p]
        if parts:
            said.append(f"- **{cell(view_label(view))}:** " + "; ".join(parts))
    disagree = [name for name, line in combined.items() if line["disagree"]]
    tail = (f"Models disagree (high / low above {DISAGREE_RATIO:g}x) on: {', '.join(disagree)}. A smaller learning "
            "trial fits a wide disagreement better than a big bet." if disagree else "")
    return "\n\n".join(part for part in ("\n\n".join(head), "\n".join(rows), "\n".join(said), tail) if part)


def summary(conn: sqlite3.Connection, panel_id: int | None) -> dict | None:
    """What a spend item shows of its panel: the table, the lines where models disagree, and the figures."""
    found = panel(conn, panel_id) if panel_id else None
    if not found:
        return None
    return {key: found[key] for key in ("id", "subject", "question", "views", "combined", "disagree", "diversity",
                                        "engines", "skipped", "cost_usd", "created_at", "scored_at", "table_md")}


# ---- scoring ----

def error_of(expected: float, actual: float) -> tuple[float | None, bool]:
    """(absolute log ratio, smoothed). None when either is negative."""
    if expected < 0 or actual < 0:
        return None, False
    if expected > 0 and actual > 0:
        return abs(math.log(expected / actual)), False
    return abs(math.log((expected + 1) / (actual + 1))), True


def work_out_scores(views: list[dict], combined: dict, actuals: dict) -> dict:
    scored_views = []
    for view in views:
        lines = {}
        for name, found in view["lines"].items():
            if actuals.get(name) is None:
                continue
            error, smoothed = error_of(found["expected"], actuals[name])
            lines[name] = {"expected": found["expected"], "actual": actuals[name],
                           "error": None if error is None else round(error, 4), "smoothed": smoothed}
        errors = [line["error"] for line in lines.values() if line["error"] is not None]
        scored_views.append({"engine": view["engine"], "model": view["model"], "role": view["role"], "lines": lines,
                             "scored_lines": len(errors),
                             "mean_error": round(statistics.fmean(errors), 4) if errors else None})
    median_lines = {}
    for name, line in combined.items():
        if actuals.get(name) is None:
            continue
        error, smoothed = error_of(line["median"], actuals[name])
        median_lines[name] = {"expected": line["median"], "actual": actuals[name],
                              "error": None if error is None else round(error, 4), "smoothed": smoothed}
    errors = [line["error"] for line in median_lines.values() if line["error"] is not None]
    return {"views": scored_views,
            "median": {"lines": median_lines, "scored_lines": len(errors),
                       "mean_error": round(statistics.fmean(errors), 4) if errors else None}}


def score(conn: sqlite3.Connection, panel_id: int, actuals: dict, evidence: str = "") -> dict:
    """POST /api/panels/{id}/score: what happened, per line. Merged with earlier actuals (the newest figure for a
    line wins); every view is scored again. Lines the panel does not have are listed in `unknown_lines`."""
    found = row(conn, panel_id)
    approved = behind_approved_trial(conn, found)
    check_panel_write(conn, found, proposal=approved, any_scope=approved)
    combined = loaded(found["combined"], {})
    problems, known, unknown = [], {}, []
    if not isinstance(actuals, dict) or not actuals:
        raise Invalid(["actuals: give what happened for at least one line, as {\"line\": number}"])
    for name, value in actuals.items():
        if name not in combined:
            unknown.append(str(name))
        elif value is None:
            continue
        elif not valid_number(value):
            problems.append(f"actuals.{name}: must be a number, at most {MAX_VALUE:,} (or null when not known yet)")
        else:
            known[name] = float(value)
    if problems:
        raise Invalid(problems)
    if not known:
        raise Invalid([f"actuals: none of these lines is on panel #{panel_id} ({', '.join(combined) or 'none'})"])
    merged = {**loaded(found["actuals"], {}), **known}
    scores = work_out_scores(loaded(found["views"], []), combined, merged)
    said = [*((loaded(found["scores"], {}) or {}).get("evidence") or []),
            *([{"lines": sorted(known), "evidence": evidence[:MAX_TEXT], "at": db.now()}] if evidence else [])]
    scores["evidence"] = said[-20:]                 # where each batch of actuals came from
    update(conn, "panels", panel_id, {"actuals": json.dumps(merged), "scores": json.dumps(scores),
                                      "scored_at": db.now()})
    return {"panel": panel(conn, panel_id), "scored": sorted(known), "unknown_lines": unknown}


def track_record(conn: sqlite3.Connection) -> dict:
    """GET /api/panels/track-record: per engine, the mean error of its forecast views over every scored line, and
    how many lines that is; the pre-mortem views the same way; and the panel's own median."""
    engines: dict = {}
    premortem: dict = {}
    median: list[float] = []
    panels_scored = 0
    for found in db.rows(conn, "SELECT id, scores FROM panels WHERE scored_at IS NOT NULL ORDER BY id"):
        scores = loaded(found["scores"], {})
        if not scores:
            continue
        panels_scored += 1
        for view in scores.get("views") or []:
            errors = [line["error"] for line in view["lines"].values() if line.get("error") is not None]
            if not errors:
                continue
            into = premortem if view["role"] == "premortem" else engines
            entry = into.setdefault(view["engine"], {"errors": [], "panels": set()})
            entry["errors"] += errors
            entry["panels"].add(found["id"])
        median += [line["error"] for line in ((scores.get("median") or {}).get("lines") or {}).values()
                   if line.get("error") is not None]

    def listed(table: dict) -> list[dict]:
        rows = [{"engine": name, "mean_error": round(statistics.fmean(entry["errors"]), 4),
                 "count": len(entry["errors"]), "panels": len(entry["panels"])} for name, entry in table.items()]
        return sorted(rows, key=lambda r: (r["mean_error"], -r["count"], r["engine"]))

    return {"engines": listed(engines), "premortem": listed(premortem),
            "panel_median": {"engine": PANEL_MEDIAN, "mean_error": round(statistics.fmean(median), 4) if median else None,
                             "count": len(median)},
            "panels_scored": panels_scored,
            "how": "mean absolute log ratio |ln(expected / actual)| over every scored line (0 = exact; 0.69 = out by "
                   "a factor of 2); when either figure is 0 both get 1 added first",
            "note": "" if panels_scored else "No panel has been scored yet: a track record starts with the first "
                                             "trial review or month-end forecast that is scored."}


def brief_record(conn: sqlite3.Connection) -> dict:
    """The track record as an owner brief carries it (short)."""
    record = track_record(conn)
    return {key: record[key] for key in ("engines", "panel_median", "panels_scored", "how", "note")}
