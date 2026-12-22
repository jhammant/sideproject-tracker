"""Is it working? Week by week: what came in, what the agent cost, what was shipped and what is stuck.

Nothing here is an opinion: every figure is a sum over rows that already exist. Weeks run Monday to Sunday
(UTC), newest first; the current week is marked as unfinished and is never compared.
"""
import math
import sqlite3
from datetime import date, timedelta

from .. import db
from . import agent as agent_logic, revenue as revenue_logic
from .util import pct_change, shift, sum_numbers

WEEKS = 8
SHIPPING_KINDS = ("code", "seo", "content", "monetise", "launch", "submit")     # actions that change something public


def week_of(day: str) -> str:
    return agent_logic.week_start(day[:10])


def scorecard(conn: sqlite3.Connection, today: str | None = None, weeks: int = WEEKS) -> dict:
    today = today or db.today()
    this_week = week_of(today)
    starts = [(date.fromisoformat(this_week) - timedelta(days=7 * n)).isoformat() for n in range(weeks)]
    first, yesterday = starts[-1], shift(today, -1)
    money = revenue_logic.by_day(conn, first, yesterday)
    rows = {s: {"week_from": s, "week_to": shift(s, 6), "complete": s != this_week, "days_counted": 0,
                "revenue_gbp": None, "agent_cost_usd": 0.0, "agent_runs": 0, "unpriced_runs": 0, "agent_actions_done": 0,
                "shipped": 0, "proposed": 0, "approved": 0, "rejected": 0, "tasks_done": 0,
                "experiments_read": {"win": 0, "loss": 0, "inconclusive": 0}} for s in starts}

    for day, amount in money.items():
        row = rows.get(week_of(day))
        if row:
            row["revenue_gbp"] = (row["revenue_gbp"] or 0.0) + amount
            row["days_counted"] += 1
    for r in db.rows(conn, f"SELECT started_at, cost_usd, {agent_logic.UNKNOWN_CALL} AS cost_unknown "
                           "FROM agent_runs r WHERE started_at >= ? AND skipped=0", (first,)):
        row = rows.get(week_of(r["started_at"]))
        if row:
            row["agent_runs"] += 1
            if r["cost_usd"] is None or r["cost_unknown"]:
                row["unpriced_runs"] += 1
            row["agent_cost_usd"] += r["cost_usd"] or 0.0
    for a in db.rows(conn, "SELECT kind, status, author, risk, created_at, decided_at, done_at FROM actions "
                           "WHERE created_at >= ? OR done_at >= ? OR decided_at >= ?", (first, first, first)):
        made = rows.get(week_of(a["created_at"]))
        if made and a["author"] == "agent" and a["status"] in ("proposed", "approved", "rejected"):
            made["proposed"] += 1
        if a["decided_at"] and rows.get(week_of(a["decided_at"])):
            rows[week_of(a["decided_at"])]["rejected" if a["status"] == "rejected" else "approved"] += 1
        if a["status"] == "done" and a["done_at"] and rows.get(week_of(a["done_at"])):
            done = rows[week_of(a["done_at"])]
            if a["author"] == "agent":
                done["agent_actions_done"] += 1
            if a["kind"] in SHIPPING_KINDS:
                done["shipped"] += 1
    for t in db.rows(conn, "SELECT done_at FROM tasks WHERE lane = 'done' AND done_at >= ?", (first,)):
        if rows.get(week_of(t["done_at"])):
            rows[week_of(t["done_at"])]["tasks_done"] += 1
    for e in db.rows(conn, "SELECT verdict, ended FROM experiments WHERE status = 'done' AND ended >= ?", (first,)):
        row = rows.get(week_of(e["ended"]))
        if row and e["verdict"] in row["experiments_read"]:
            row["experiments_read"][e["verdict"]] += 1

    ordered = [rows[s] for s in starts]
    # Sum before replacing overflowed weeks with null. Dropping them would understate the period cost.
    spent = sum_numbers(row["agent_cost_usd"] for row in ordered)
    for row in ordered:
        cost = row["agent_cost_usd"]
        row["agent_cost_usd"] = round(cost, 2) if math.isfinite(cost) else None
        if row["revenue_gbp"] is not None:
            row["revenue_gbp"] = round(row["revenue_gbp"], 2)
    for n, row in enumerate(ordered):
        before = ordered[n + 1] if n + 1 < len(ordered) else None
        comparable = (row["complete"] and before is not None and row["days_counted"] == 7
                      and before["days_counted"] == 7)
        row["revenue_change_pct"] = pct_change(row["revenue_gbp"], before["revenue_gbp"]) if comparable else None

    waiting_on_owner = db.row(conn, f"""
        SELECT COUNT(*) AS n, MIN(a.created_at) AS oldest FROM actions a LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.status = 'proposed' AND {agent_logic.NEEDS_APPROVAL_SQL}""")
    proposals = db.row(conn, "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM actions "
                             "WHERE status = 'proposed' AND author = 'agent'")
    his_tasks = db.row(conn, "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM tasks "
                             "WHERE lane = 'now' AND owner = 'owner'")
    running = db.row(conn, "SELECT COUNT(*) AS n FROM experiments WHERE status = 'running'")["n"]
    read = db.row(conn, "SELECT SUM(verdict = 'win') AS wins, SUM(verdict = 'loss') AS losses, "
                        "SUM(verdict = 'inconclusive') AS unclear FROM experiments WHERE status = 'done'")
    shipped = sum(r["shipped"] for r in ordered)
    head = revenue_logic.headline(conn, today)
    return {
        "today": today, "weeks": ordered,
        "revenue": {k: head[k] for k in ("target_gbp", "last_30d", "previous_30d", "pct_of_target", "not_connected", "failing")},
        "agent": {"cost_usd": round(spent, 2) if spent is not None else None, "shipped": shipped, "weeks": len(ordered),
                  "budget": agent_logic.budget(conn, today), "focus": agent_logic.focus(conn)},
        "stuck": {"approvals_waiting": waiting_on_owner["n"], "approvals_oldest": waiting_on_owner["oldest"],
                  "proposals_open": proposals["n"], "proposals_oldest": proposals["oldest"],
                  "your_tasks_now": his_tasks["n"], "your_tasks_oldest": his_tasks["oldest"]},
        "experiments": {"running": running, "wins": read["wins"] or 0, "losses": read["losses"] or 0,
                        "inconclusive": read["unclear"] or 0},
        "verdict": verdict(ordered, shipped, running, read, proposals["n"] + his_tasks["n"]),
    }


def verdict(weeks: list[dict], shipped: int, running: int, read: dict, stuck: int) -> str:
    """One honest sentence. It never credits the agent with a rise it cannot be tied to."""
    if not shipped:
        if stuck:
            return (f"Nothing public has been changed yet, so nothing can have improved because of this. "
                    f"{stuck} proposals and tasks are waiting to be shipped: that is the bottleneck.")
        return "Nothing public has been changed yet, so nothing can have improved because of this."
    wins, losses = read["wins"] or 0, read["losses"] or 0
    if not (wins or losses or read["unclear"]):
        return (f"{shipped} changes have shipped and none has been read against its metric yet"
                + (f" ({running} experiments running)." if running else ": each needs an experiment with a baseline and a date to read it."))
    return f"{shipped} changes shipped; of the experiments read so far, {wins} won and {losses} lost."
