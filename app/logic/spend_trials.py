"""The week a trial runs and what it taught: the owner's change log and daily readings, the review that closes a
trial, the last reviews every owner reads before proposing, the calibration of past plans, and the Monday line.

During the week the owner may, without
asking, pause or resume approved variants, keywords or placements, move the daily budget between approved variants
within the daily cap, and stop early. Every change is logged here. It may not add copy or targeting, raise a cap or
the total, extend the window, or start another trial on the site: the server refuses those (409). While no ad
platform is connected (mode `manual`), each change is also a task for the owner, who makes it on the platform.
"""
import json
import sqlite3
import statistics

from .. import config, db
from . import notify, planning, spend, spend_case
from .agent import Refused
from .util import shift

CHANGES = {
    "pause_variant": "Pause variant", "resume_variant": "Resume variant",
    "pause_target": "Pause keyword or placement", "resume_target": "Resume keyword or placement",
    "shift_budget": "Move the daily budget between variants",
}
MANAGED = ("approved", "live", "paused", "stop_requested")
READING_FIGURES = ("impressions", "clicks", "visits", "signups", "checkouts", "paid")
SEEN = (*READING_FIGURES, "revenue_gbp")


# ---- the week ----

def check_change(found: dict, body: dict) -> tuple[str, dict]:
    """The change in words and as data. Refused (409) when it reaches beyond what the owner approved."""
    creative = spend.loaded(found["creative"], {})
    variants = [v["id"] for v in creative.get("variants") or []]
    change, target = body["change"], (body.get("target") or "").strip()
    if change in ("pause_variant", "resume_variant"):
        if target not in variants:
            raise Refused(409, f"'{target}' is not one of the approved variants ({', '.join(variants) or 'none'}): "
                               "new copy is a new proposal")
        return f"{CHANGES[change]} {target}", {"change": change, "target": target}
    if change in ("pause_target", "resume_target"):
        if not target or target.lower() not in (found["targeting"] or "").lower():
            raise Refused(409, f"'{target}' is not in the approved targeting: new keywords, audiences or placements "
                               "are a new proposal")
        return f"{CHANGES[change]} '{target}'", {"change": change, "target": target}
    split = body.get("split") or {}
    unknown = sorted(set(split) - set(variants))
    if not split or unknown:
        raise Refused(409, f"split must give a daily amount for approved variants only ({', '.join(variants) or 'none'})"
                           + (f"; not approved: {', '.join(unknown)}" if unknown else ""))
    total = sum(split.values())
    cap = found["daily_cap_gbp"] or 0.0
    if total > cap + spend.PENNY:
        raise Refused(409, f"the split adds up to {spend.gbp(total)} a day, more than the approved daily cap of "
                           f"{spend.gbp(cap)}: a higher cap is a new proposal")
    words = ", ".join(f"{key} {spend.gbp(value)}" for key, value in split.items())
    return f"{CHANGES[change]}: {words} a day", {"change": change, "split": split}


def log_entry(conn: sqlite3.Connection, found: dict, body: dict, today: str | None = None) -> tuple[dict, dict | None]:
    """A management change or a daily reading on the item: (entry, the owner's task or None)."""
    today = today or db.today()
    current = spend.status(found)
    author, run_id = body.get("author") or "agent", body.get("run_id")
    if body["kind"] == "change":
        if current not in MANAGED:
            raise Refused(409, f"only an approved trial that is still running can be managed, and this one is "
                               f"{current.replace('_', ' ')}")
        if found["ends_on"] and today > found["ends_on"]:
            raise Refused(409, f"its window ended on {found['ends_on']}: file the review instead")
        what, detail = check_change(found, body)
        task = None
        if found["mode"] == "manual":
            task = planning.create(conn, "tasks", {
                "title": f"On {found['vendor']}: {what[0].lower()}{what[1:]} (trial #{found['id']}, "
                         f"{found['project_name']})",
                "detail": f"The owner asks for this change to trial #{found['id']}, within what you approved. No ad "
                          f"platform is connected, so only you can make it.\n\n**Change:** {what}\n\n**Why:** "
                          f"{body['why']}\n\n{notify.SITE_URL}/#/p/{found['project']}/growth",
                "lane": "now", "kind": "growth", "owner": "owner", "priority": 2, "position": None, "due": today},
                found["project_id"])
        entry = spend.write_log(conn, found["id"], "change", what, body["why"], detail, author, run_id,
                                task["id"] if task else None)
        return entry, task
    if current in ("proposed", "rejected", *spend.PARKED):
        raise Refused(409, "nothing is running on this item yet, so there is nothing to read")
    figures = {key: body[key] for key in READING_FIGURES if body.get(key) is not None}
    day = body.get("day") or today
    what = f"Reading for {day}: " + (", ".join(f"{value:,} {key}" for key, value in figures.items()) or "a note")
    return spend.write_log(conn, found["id"], "reading", what, body.get("note") or "", {"day": day, **figures},
                           author, run_id), None


# ---- the review ----

def review_refusal(found: dict, today: str) -> str:
    if found.get("reviewed_at"):
        return "this trial already has its review"
    if found["approved_gbp"] is None:
        return f"only a trial {config.OWNER_REF} approved can be reviewed"
    if not spend.needs_review(found):
        return f"nothing ran on this trial ({config.OWNER_REF} never set it live and nothing was spent), so there is nothing to review"
    if found["state"] != "stopped" and not (found["ends_on"] and today >= found["ends_on"]):
        return (f"a trial is reviewed on its last day ({found['ends_on']}) or once it is stopped, and this one is "
                f"{spend.status(found).replace('_', ' ')}: stop it first if it is finishing early "
                f"(POST /api/spend/{found['id']}/stop)")
    return ""


def review(conn: sqlite3.Connection, found: dict, body: dict, today: str | None = None) -> tuple[dict, dict, str]:
    """Close the trial with its review: plan against actual on every line, kept on the item and as an experiment
    (channel `paid`). Returns (item, experiment, the Discord text)."""
    today = today or db.today()
    refusal = review_refusal(found, today)
    if refusal:
        raise Refused(409, refusal)
    case = spend.loaded(found["business_case"], {})
    seen = {key: body.get(key) for key in SEEN}
    seen["revenue_gbp"] = spend.pounds(seen["revenue_gbp"])
    spent = spend.pounds(found["actual_gbp"])
    numbers = spend_case.review_numbers(case, found["metric"], found["success_threshold"], spent, seen)
    author, now = body.get("author") or "agent", db.now()
    result = spend_case.result_text(found["metric"], numbers["result"])
    experiment = planning.create(conn, "experiments", {
        "title": f"Paid trial #{found['id']}: {found['vendor']}, {found['what']}", "hypothesis": found["hypothesis"],
        "change": f"{spend.gbp(spent)} on {found['kind']} with {found['vendor']}, {found['starts_on']} to "
                  f"{found['ends_on']}" + (f"; landing {found['tracked_url']}" if found["tracked_url"] else ""),
        "channel": "paid", "metric": found["metric"], "baseline": None, "target": found["success_threshold"],
        "result": numbers["result"], "status": "done", "verdict": body["verdict"], "impact": 5, "confidence": 5,
        "ease": 5, "learnings": f"{body['learnings']}\n\nRecommendation: {body['recommendation']}.",
        "author": author, "started": (found["live_at"] or found["starts_on"] or today)[:10], "ended": today},
        found["project_id"])
    saved = {"verdict": body["verdict"], "learnings": body["learnings"], "recommendation": body["recommendation"],
             "seen": seen, "numbers": numbers, "author": author, "run_id": body.get("run_id"), "reviewed_at": now,
             "experiment_id": experiment["id"]}
    spend.touch(conn, found["id"], {"state": "stopped", "review": json.dumps(saved), "reviewed_at": now,
                                    "note": found["note"] or "Reviewed."})
    spend.write_log(conn, found["id"], "event", f"Reviewed: {body['verdict']}, {result}",
                    first_line(body["learnings"]), author=author, run_id=body.get("run_id"))
    text = notify.clip(
        f"**Trial review** · {found['project_name']}: #{found['id']} with {found['vendor']}, {spend.gbp(spent)} spent, "
        f"{result} against {spend_case.threshold_text(found['metric'], found['success_threshold'])}: "
        f"{body['verdict']}. Learning: {first_line(body['learnings'])} Next: {body['recommendation']}.\n"
        f"{notify.SITE_URL}/#/p/{found['project']}/growth", notify.LIMIT)
    return spend.item(conn, found["id"]), experiment, text


def first_line(text: str, limit: int = 200) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


# ---- the learning loop ----

def reviewed(conn: sqlite3.Connection, limit: int | None = None, since: str | None = None) -> list[dict]:
    return db.rows(conn, """SELECT i.*, p.slug AS project, p.name AS project_name FROM spend_items i
                            JOIN projects p ON p.id = i.project_id
                            WHERE i.reviewed_at IS NOT NULL AND (:since IS NULL OR i.reviewed_at >= :since)
                            ORDER BY i.reviewed_at DESC, i.id DESC LIMIT :limit""",
                   {"since": since, "limit": -1 if limit is None else limit})


def reviews(conn: sqlite3.Connection, limit: int = 10) -> list[dict]:
    """The newest trial reviews across every site, one line each (GET /api/spend/reviews)."""
    out = []
    for found in reviewed(conn, limit):
        saved = spend.loaded(found["review"], {})
        numbers = saved.get("numbers") or {}
        out.append({"item_id": found["id"], "project": found["project"], "name": found["project_name"],
                    "platform": found["vendor"], "kind": found["kind"], "spend_gbp": numbers.get("spend_gbp"),
                    "metric": found["metric"], "cost_per_result": numbers.get("result"),
                    "result": spend_case.result_text(found["metric"], numbers.get("result")),
                    "threshold": found["success_threshold"], "verdict": saved.get("verdict"),
                    "recommendation": saved.get("recommendation"),
                    "learning": first_line(saved.get("learnings", "")), "reviewed_at": found["reviewed_at"]})
    return out


def calibration_text(label: str, ratio: float, trials: int) -> str:
    many = f"{trials} trial{'s' if trials != 1 else ''}"
    name = label[0].lower() + label[1:]
    if ratio == 0:
        return f"Past plans expected some {name}; the median trial saw none ({many})"
    if ratio < 0.9:
        return f"Past plans assumed {1 / ratio:.1f}x the {name} that happened ({many})"
    if ratio > 1.1:
        return f"{label} came in at {ratio:.1f}x what past plans assumed ({many})"
    return f"Past plans got the {name} about right ({many})"


def calibration(conn: sqlite3.Connection) -> dict:
    """How far past plans were from what happened, line by line (median of actual / plan over every reviewed
    trial). Owners correct their assumptions with it (GET /api/spend/calibration)."""
    every = reviewed(conn)
    ratios: dict = {}
    verdicts = {"win": 0, "loss": 0, "inconclusive": 0}
    for found in every:
        saved = spend.loaded(found["review"], {})
        if saved.get("verdict") in verdicts:
            verdicts[saved["verdict"]] += 1
        for line in (saved.get("numbers") or {}).get("lines") or []:
            if line.get("ratio") is not None:
                ratios.setdefault(line["line"], []).append(line["ratio"])
    lines = []
    for key, label, _ in spend_case.LINES:
        if key in ratios:
            middle = statistics.median(ratios[key])
            lines.append({"line": key, "label": label, "trials": len(ratios[key]), "median_ratio": round(middle, 3),
                          "text": calibration_text(label, middle, len(ratios[key]))})
    return {"trials": len(every), "wins": verdicts["win"], "losses": verdicts["loss"],
            "inconclusive": verdicts["inconclusive"], "lines": lines,
            "note": "" if every else "No trial has been reviewed yet, so there is nothing to calibrate against."}


def monday_line(conn: sqlite3.Connection, today: str | None = None) -> str | None:
    """One line for the Monday message: the trials reviewed in the last week, and those still running."""
    today = today or db.today()
    parts = [f"{found['project_name']} {found['vendor']} {spend.gbp(found['actual_gbp'])}, "
             f"{spend_case.result_text(found['metric'], (spend.loaded(found['review'], {}).get('numbers') or {}).get('result'))} "
             f"({spend.loaded(found['review'], {}).get('verdict')})"
             for found in reversed(reviewed(conn, since=shift(today, -7)))]
    running = [f"{found['project_name']} {found['vendor']} {spend.status(found).replace('_', ' ')} until "
               f"{found['ends_on']}, {spend.gbp(found['actual_gbp'])} spent"
               for found in reversed(spend.items(conn)) if spend.status(found) in ("live", "paused", "stop_requested")]
    if not parts and not running:
        return None
    line = "Paid trials" + (f" reviewed: {'; '.join(parts)}" if parts else "")
    if running:
        line += ("." if parts else ":") + f" Running: {'; '.join(running)}"
    return line
