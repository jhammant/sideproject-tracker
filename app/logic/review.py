"""The weekly review: the last 7 days' numbers per project and what got done."""
import sqlite3

from .. import db
from . import demand as demand_logic, portfolio as portfolio_logic, tills as till_logic
from .util import insert, pct_change, shift, tidy


def done_this_week(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """Tasks finished, experiments ended and agent actions done from `start` to `end` (days, inclusive)."""
    after = shift(end, 1)            # timestamps on the last day sort below the next day's date
    return {
        "tasks": db.rows(conn, """
            SELECT t.id, t.title, t.kind, t.owner, t.done_at, p.slug AS project, p.name AS project_name
            FROM tasks t LEFT JOIN projects p ON p.id = t.project_id
            WHERE t.lane = 'done' AND t.done_at >= ? AND t.done_at < ? ORDER BY t.done_at""", (start, after)),
        "experiments": db.rows(conn, """
            SELECT e.id, e.title, e.status, e.verdict, e.metric, e.result, e.learnings, e.ended,
                   p.slug AS project, p.name AS project_name
            FROM experiments e JOIN projects p ON p.id = e.project_id
            WHERE e.status IN ('done', 'dropped') AND e.ended >= ? AND e.ended < ? ORDER BY e.ended""", (start, after)),
        "actions": db.rows(conn, """
            SELECT a.id, a.title, a.kind, a.result, a.evidence_url, a.author, a.done_at,
                   p.slug AS project, p.name AS project_name
            FROM actions a LEFT JOIN projects p ON p.id = a.project_id
            WHERE a.status = 'done' AND a.done_at >= ? AND a.done_at < ? ORDER BY a.done_at""", (start, after)),
    }


def weekly(conn: sqlite3.Connection, today: str | None = None) -> dict:
    portfolio = portfolio_logic.load(conn, today)
    today = portfolio["today"]
    start = shift(today, -6)
    done = done_this_week(conn, start, today)
    before = portfolio_logic.latest_project_metrics(conn, shift(start, -1))
    commits = portfolio_logic.latest_project_metrics(conn)

    rows = []
    for p in portfolio["projects"]:
        if p["status"] == "retired":
            continue
        stars_before = before.get(p["id"], {}).get("stars", {}).get("value")
        rows.append({
            "project": p["slug"], "name": p["name"], "status": p["status"], "kind": p["kind"],
            "visitors_7d": p["visitors_7d"], "visitors_prev_7d": p["visitors_prev_7d"],
            "visitors_change_pct": p["visitors_change_pct"], "views_7d": p["views_7d"],
            "revenue_7d": p["revenue_7d"], "stars": p["stars"],
            "stars_change": (None if p["stars"] is None or stars_before is None
                             else p["stars"] - int(stars_before)),
            "commits_7d": tidy(commits.get(p["id"], {}).get("commits", {}).get("value")),
            "uptime_7d": p["uptime_7d"], "health": {k: p["health"][k] for k in ("score", "grade")},
            "tasks_done": sum(1 for t in done["tasks"] if t["project"] == p["slug"]),
            "experiments_ended": sum(1 for e in done["experiments"] if e["project"] == p["slug"]),
            "actions_done": sum(1 for a in done["actions"] if a["project"] == p["slug"]),
        })
    visitors = sum(r["visitors_7d"] or 0 for r in rows)
    previous = sum(r["visitors_prev_7d"] or 0 for r in rows)
    like_for_like = portfolio_logic.compared([p for p in portfolio["projects"] if p["status"] != "retired"])
    return {
        # traffic covers the 7 days to `traffic_as_of`, revenue the 7 complete days to `revenue_to` (yesterday)
        "week": {"from": start, "to": today, "traffic_as_of": portfolio["as_of"], "revenue_to": shift(today, -1)},
        "totals": {"visitors_7d": visitors, "visitors_prev_7d": previous,
                   "visitors_change_pct": pct_change(like_for_like["week"], like_for_like["previous_week"]),
                   "visitors_compared": like_for_like,
                   "revenue_7d": portfolio_logic.revenue_sum(
                       portfolio, [p for p in portfolio["projects"] if p["status"] != "retired"], "revenue_7d"),
                   "tasks_done": len(done["tasks"]), "experiments_ended": len(done["experiments"]),
                   "actions_done": len(done["actions"])},
        "projects": rows,
        "done": done,
        "tills": till_logic.overview(conn),
        "demand": demand_logic.latest(conn),
        "previous_reviews": db.rows(conn, """
            SELECT id, title, body, author, created_at FROM notes
            WHERE kind = 'review' AND project_id IS NULL ORDER BY created_at DESC, id DESC LIMIT 5"""),
    }


def pounds(amount, unknown: str = "not recorded") -> str:
    """None is "nothing has ever been recorded" (AdSense or Stripe not connected), which is not £0.00."""
    return unknown if amount is None else f"£{amount:,.2f}"


def as_markdown(review: dict) -> str:
    """The week's numbers as Markdown, kept under the owner's text so the saved review stands on its own."""
    totals = review["totals"]
    change = totals["visitors_change_pct"]
    lines = [
        f"**Week {review['week']['from']} to {review['week']['to']}**",
        "",
        f"- Visitors: {totals['visitors_7d']:,.0f} (week before: {totals['visitors_prev_7d']:,.0f}"
        + (f", {change:+.1f}%)" if change is not None else ")"),
        f"- Revenue: {pounds(totals['revenue_7d'])}",
        f"- Done: {totals['tasks_done']} tasks, {totals['experiments_ended']} experiments ended, "
        f"{totals['actions_done']} agent actions",
    ]
    busy = [r for r in review["projects"] if r["visitors_7d"] or r["tasks_done"] or r["actions_done"]
            or r["experiments_ended"] or r["revenue_7d"]]
    if busy:
        lines += ["", "| Project | Visitors | Change | Revenue | Tasks done | Agent actions |",
                  "|---|---:|---:|---:|---:|---:|"]
        for r in busy:
            delta = f"{r['visitors_change_pct']:+.1f}%" if r["visitors_change_pct"] is not None else ""
            lines.append(f"| {r['name']} | {r['visitors_7d'] or 0:,.0f} | {delta} | {pounds(r['revenue_7d'], '')} "
                         f"| {r['tasks_done']} | {r['actions_done']} |")
    return "\n".join(lines)


def save(conn: sqlite3.Connection, text: str, title: str = "", today: str | None = None) -> dict:
    review = weekly(conn, today)
    body = (text.strip() + "\n\n---\n\n" if text.strip() else "") + as_markdown(review)
    note_id = insert(conn, "notes", {
        "project_id": None, "kind": "review",
        "title": title or f"Weekly review, {review['week']['from']} to {review['week']['to']}",
        "body": body, "author": "owner", "created_at": db.now()})
    return db.row(conn, "SELECT * FROM notes WHERE id = ?", (note_id,))
