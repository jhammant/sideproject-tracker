"""Real money: each project's launch budget and maximum drawdown, the trials proposed and run against them, and the
freeze when a limit is reached.

Every limit starts at £0, and £0 means spending is off.

Who may do what (docs/GROWTH.md, "Money"):
- Anyone, the owner agent included, may propose a trial, record what was actually spent, log a management change or
  a daily reading, stop, and file the trial's review. The operator can pause a whole item.
- A proposal is a trial with a business case (logic/spend_case.py checks both) and an approval action with the
  exact amount. The owner's approval binds that amount and nothing raises it: a new figure is a new proposal. One open
  trial per site at a time; a trial that ran is closed only by its review.
- Setting a project's envelope, setting the portfolio caps, resuming a paused item and marking a trial live are
  the owner's alone. They take the same step as every other approval: the request becomes an approval action and takes
  effect only when that action is approved. Approving a spend action requires operator access and the separate
  spending approval key (see `owner_refusal`).

The approve endpoint knows nothing about money, so every read and write here starts with `settle`, which applies
what the owner has decided since the last look (in the order they decided it, checking the headroom again before an
amount binds) and checks the freeze rules.

The owner's delegated limits (23 Nov 2026, logic/limits.py): a site's budget request, a trial or an owner for a low-stage
site that is inside the limits the owner set with their key is approved by the tracker itself, through the same approval and
the same effects as their own (approver `limit`); the limits themselves are an owner-only change like the portfolio caps.

Headroom for a project is the smallest of four figures (and nothing at all while spending is off or frozen):
- its launch budget minus what it has spent and committed;
- its maximum drawdown minus its drawdown now minus what it has committed and not yet spent;
- the portfolio's maximum drawdown minus the portfolio's drawdown minus everything committed and not yet spent;
- the portfolio's monthly cap minus what was spent this calendar month (UTC) minus everything committed.
Drawdown is actual spend minus the revenue the collectors attributed to the project after the day its envelope was
first set (complete days only). Unknown revenue counts as £0, the cautious choice, and so does revenue anyone
could have inflated: a figure typed in by hand never counts, and nothing counts once a host or a revenue label was
added to the project after the owner last set its envelope. The portfolio's drawdown adds up only the projects that are
down: one site's earnings never pay for another's losses.
"""
import hmac
import json
import logging
import re
import sqlite3

from .. import access, config, db
from . import campaigns, identity, notify, panels, planning, spend_case
from .agent import Refused, action as action_row, check_new, check_scope, shown
from .util import PROJECT_RANGE_SQL, get_setting, insert, set_setting, shift, update

log = logging.getLogger("sideprojects.spend")

KINDS = ("ads", "listing", "sponsorship", "tool", "other")
ACTION_KIND = "spend"                    # written here only: POST /api/actions does not take this kind
CARRIES_APPROVAL = ("approved", "running", "done")
SETTINGS_KEY = "spend_settings"
FREEZE_KEY = "spend_freeze"
PENNY = 0.005
NEEDS_BUDGET, SUPERSEDED = "needs_budget", "superseded"            # states of a proposal that is not before the owner
PARKED = (NEEDS_BUDGET, SUPERSEDED)
OPEN = ("proposed", "approved", "live", "paused", "stop_requested")   # a trial in any of these blocks another
SPENDING = ("approved", "live", "stop_requested")                    # money may still go out
LOG_SHOWN = 30
CAP_NAMES = {
    "launch_budget": "the launch budget",
    "max_drawdown": "the maximum drawdown",
    "portfolio_drawdown": "the portfolio's maximum drawdown",
    "portfolio_month": "the portfolio's monthly cap",
}
VOID_WHY = {
    "rejected": f"{config.OWNER_REF} rejected it",
    "withdrawn": "its approval request was withdrawn (marked failed)",
    "edited": "its approval request was edited after it was written, so it binds nothing: propose it again",
    "gone": "its approval request no longer exists",
}
# A plain action that reads as spending money (a paying verb and an amount in its title) is sent to the spend
# endpoint instead, so the budget, the drawdown and the freeze apply. A guard rail against honest mistakes only.
SPENDING_WORDS = re.compile(
    r"\b(?:spend(?:s|ing)?|spent|buy(?:s|ing)?|bought|purchas(?:e|es|ed|ing)|pay(?:s|ing)?\s+(?:for\b|[£$€]|\d)|"
    r"ad\s+(?:spend|budget|campaign)s?|run(?:ning)?\s+(?:paid\s+)?ads\b|paid\s+(?:ads|listing|placement|promotion)s?|"
    r"(?:promoted|sponsored)\s+posts?)", re.IGNORECASE)
MONEY = re.compile(r"[£$€]\s?\d|\b\d[\d,.]*\s?(?:gbp|usd|eur|pounds?|dollars?)\b", re.IGNORECASE)


def gbp(value) -> str:
    return f"£{value or 0:,.2f}"


def pounds(value) -> float:
    return round(float(value or 0) + 0.0, 2)


def loaded(text, default):
    try:
        found = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return found if isinstance(found, type(default)) else default


# ---- what the owner has set ----

def settings(conn: sqlite3.Connection) -> dict:
    saved = get_setting(conn, SETTINGS_KEY, {}) or {}

    def figure(key: str) -> float:
        value = saved.get(key) if isinstance(saved, dict) else None
        return pounds(value) if isinstance(value, (int, float)) and value > 0 else 0.0

    return {"portfolio_max_drawdown_gbp": figure("portfolio_max_drawdown_gbp"),
            "portfolio_monthly_cap_gbp": figure("portfolio_monthly_cap_gbp"),
            "changed_at": saved.get("changed_at") if isinstance(saved, dict) else None}


def portfolio_freeze(conn: sqlite3.Connection) -> dict | None:
    saved = get_setting(conn, FREEZE_KEY, None)
    return saved if isinstance(saved, dict) and saved.get("frozen_at") else None


def blank_envelope(project_id: int) -> dict:
    return {"project_id": project_id, "launch_budget_gbp": 0.0, "max_drawdown_gbp": 0.0, "started_at": None,
            "changed_at": None, "frozen_at": None, "frozen_why": "", "attribution": ""}


def envelope(conn: sqlite3.Connection, project_id: int) -> dict:
    found = db.row(conn, "SELECT * FROM spend_envelopes WHERE project_id = ?", (project_id,))
    return found or blank_envelope(project_id)


def save_envelope(conn: sqlite3.Connection, project_id: int, values: dict) -> None:
    conn.execute("INSERT INTO spend_envelopes(project_id) VALUES(?) ON CONFLICT(project_id) DO NOTHING", (project_id,))
    assignments = ", ".join(f"{column} = ?" for column in values)
    conn.execute(f"UPDATE spend_envelopes SET {assignments} WHERE project_id = ?", (*values.values(), project_id))


# ---- items ----

def status(item: dict) -> str:
    """needs_budget (complete, but the budget is short: no approval action until a budget fits) | superseded (a
    newer proposal for the site replaced it while it waited for a budget) | proposed (waiting for the owner) | approved
    (may be set up, up to approved_gbp) | live (the owner set it live) | paused | stop_requested | stopped | closed
    (reviewed) | rejected (refused, withdrawn or edited before the owner approved it, or approved after the limits had
    changed)."""
    if item.get("reviewed_at"):
        return "closed"
    if item["state"] in PARKED:
        return item["state"]
    if item["state"] == "stopped":
        return "stopped"
    if item["approved_gbp"] is None:
        if item["rejected_at"]:
            return "rejected"
        return "paused" if item["state"] == "paused" else "proposed"
    if item["state"] == "open":
        return "live" if item.get("live_at") else "approved"
    return {"paused": "paused", "stop_requested": "stop_requested"}.get(item["state"], "approved")


def ceiling(item: dict) -> float:
    """The most this item may cost: what the owner approved, or while it waits for them, what was asked for."""
    return item["approved_gbp"] if item["approved_gbp"] is not None else item["amount_gbp"]


def committed(item: dict) -> float:
    """What the item still claims and has not spent. A paused item gives its claim back (resuming re-checks it);
    one asked to stop keeps it until it is stopped, because money may still be going out."""
    if status(item) not in ("proposed", *SPENDING):
        return 0.0
    return max(0.0, ceiling(item) - item["actual_gbp"])


def needs_review(item: dict) -> bool:
    """A trial that ran (the owner set it live, or money went out) is closed only by its review."""
    return (item["approved_gbp"] is not None and not item.get("reviewed_at")
            and bool(item.get("live_at") or item["actual_gbp"] > PENNY))


def review_due(item: dict, today: str) -> bool:
    """Day 7 (its last day has come), or it was stopped: the owner must file the review now."""
    return needs_review(item) and (item["state"] == "stopped" or bool(item["ends_on"] and today >= item["ends_on"]))


def item_out(item: dict, entries: list[dict] | None = None, today: str | None = None,
             panel: dict | None = None) -> dict:
    """An item as the API returns it. `panel` is the model panel it rests on (panels.summary), when there is one."""
    today = today or db.today()
    allowed = item["approved_gbp"] if item["approved_gbp"] is not None else 0.0
    creative = loaded(item.get("creative"), {})
    case = loaded(item.get("business_case"), {})
    review = loaded(item.get("review"), {}) or None
    plan = []
    if item.get("hypothesis"):
        plan.append(spend_case.trial_markdown(item, creative))
    if case:
        plan.append(spend_case.case_markdown(case))
    return {
        "id": item["id"], "project": item.get("project"), "kind": item["kind"], "vendor": item["vendor"],
        "what": item["what"], "status": status(item), "amount_gbp": pounds(item["amount_gbp"]),
        "approved_gbp": None if item["approved_gbp"] is None else pounds(item["approved_gbp"]),
        "actual_gbp": pounds(item["actual_gbp"]), "committed_gbp": pounds(committed(item)),
        "over_gbp": pounds(item["actual_gbp"] - allowed) if item["actual_gbp"] > allowed + PENNY else 0.0,
        "starts_on": item["starts_on"], "ends_on": item["ends_on"], "metric": item["metric"],
        "success_threshold": item.get("success_threshold"), "daily_cap_gbp": item.get("daily_cap_gbp"),
        "stop_rule": item["stop_rule"], "hypothesis": item.get("hypothesis", ""), "platform": item.get("platform", ""),
        "creative": creative, "landing_url": item.get("landing_url", ""), "tracked_url": item.get("tracked_url", ""),
        "targeting": item.get("targeting", ""), "mode": item.get("mode", "manual"),
        "business_case": case or None, "plan_md": "\n\n".join(plan),
        "why": item["why"], "note": item["note"], "action_id": item["action_id"],
        "author": item["author"], "run_id": item["run_id"], "approved_at": item["approved_at"],
        "rejected_at": item["rejected_at"], "live_at": item.get("live_at"),
        "needs_review": needs_review(item), "review_due": review_due(item, today),
        "review": review, "reviewed_at": item.get("reviewed_at"),
        "review_md": spend_case.review_markdown(review, item["metric"]) if review else "",
        "log": entries if entries is not None else [],
        "created_at": item["created_at"], "updated_at": item["updated_at"],
        "needs_budget": item["state"] == NEEDS_BUDGET, "budget_short": loaded(item.get("budget_short"), []),
        "window_passed": bool(item["ends_on"] and today > item["ends_on"]),
        "superseded_by": item.get("superseded_by"), "panel_id": item.get("panel_id"), "panel": panel,
        "project_name": item.get("project_name"), "author_name": identity.author_name(item["author"],
                                                                                         item.get("project_name")),
    }


def items_out(conn: sqlite3.Connection, rows: list[dict], logs: dict | None = None,
              today: str | None = None, book: dict | None = None) -> list[dict]:
    """Items as the API returns them, each with its log (when `logs` is given) and its model panel. With `book`
    (the ledger), a proposal waiting for a budget shows what is short now (`budget_short`), and what was short when
    it was proposed (`budget_short_then`)."""
    from . import limits
    today = today or db.today()
    out = []
    for found in rows:
        shown = item_out(found, (logs or {}).get(found["id"], []), today, panels.summary(conn, found.get("panel_id")))
        row = book["projects"].get(found["project_id"]) if book and found["state"] == NEEDS_BUDGET else None
        if row is not None:
            shown["budget_short_then"] = shown["budget_short"]
            shown["budget_short"] = shortfall(book, row, found["amount_gbp"])
        shown["limit_why"] = limits.line(conn, found["action_id"]) if shown["status"] == "proposed" else ""
        out.append(shown)
    return out


def item(conn: sqlite3.Connection, item_id: int) -> dict | None:
    return db.row(conn, """SELECT i.*, p.slug AS project, p.name AS project_name FROM spend_items i
                           JOIN projects p ON p.id = i.project_id WHERE i.id = ?""", (item_id,))


def items(conn: sqlite3.Connection, project_id: int | None = None) -> list[dict]:
    return db.rows(conn, """SELECT i.*, p.slug AS project, p.name AS project_name FROM spend_items i
                            JOIN projects p ON p.id = i.project_id
                            WHERE (:project IS NULL OR i.project_id = :project) ORDER BY i.id DESC""",
                   {"project": project_id})


def touch(conn: sqlite3.Connection, item_id: int, values: dict) -> None:
    update(conn, "spend_items", item_id, {**values, "updated_at": db.now()})


def write_log(conn: sqlite3.Connection, item_id: int, kind: str, what: str, why: str = "", detail: dict | None = None,
              author: str = "agent", run_id: int | None = None, task_id: int | None = None) -> dict:
    entry_id = insert(conn, "spend_log", {"item_id": item_id, "kind": kind, "what": what, "why": why,
                                          "detail": json.dumps(detail or {}), "author": author, "run_id": run_id,
                                          "task_id": task_id, "created_at": db.now()})
    return entry_out(db.row(conn, "SELECT * FROM spend_log WHERE id = ?", (entry_id,)))


def entry_out(entry: dict) -> dict:
    return {**entry, "detail": loaded(entry["detail"], {})}


def history(conn: sqlite3.Connection, item_ids: list[int]) -> dict:
    """item id -> its newest log entries, newest first."""
    out: dict = {}
    if not item_ids:
        return out
    marks = ",".join("?" for _ in item_ids)
    for entry in db.rows(conn, f"SELECT * FROM spend_log WHERE item_id IN ({marks}) ORDER BY id DESC",
                         tuple(item_ids)):
        mine = out.setdefault(entry["item_id"], [])
        if len(mine) < LOG_SHOWN:
            mine.append(entry_out(entry))
    return out


def is_open(item: dict) -> bool:
    return status(item) in OPEN or needs_review(item)


def unfinished_trial(conn: sqlite3.Connection, project_id: int) -> bool:
    """Has the site a trial the owner approved that is not over: to be set up, running, paused, stopping, or ran and
    not reviewed? It keeps the site in the agent's scope (logic/agent.py, `in_scope`)."""
    return any(found["approved_gbp"] is not None and is_open(found) for found in items(conn, project_id))


def open_trial(conn: sqlite3.Connection, project_id: int, exclude: int | None = None) -> dict | None:
    """The site's trial that is still open: waiting for the owner, running, paused, stopping, or ran and not reviewed."""
    for found in items(conn, project_id):
        if found["id"] != exclude and is_open(found):
            return found
    return None


def busy_text(project: dict, busy: dict) -> str:
    where = status(busy).replace("_", " ")
    if busy["approved_gbp"] is None:
        then = f"wait for {config.OWNER_REF}'s decision, or stop it (POST /api/spend/{busy['id']}/stop) to propose something else"
    elif status(busy) == "stopped":
        then = f"file its review first (POST /api/spend/{busy['id']}/review)"
    else:
        then = f"finish it (or stop it) and file its review (POST /api/spend/{busy['id']}/review) first"
    return (f"{project['name']} already has trial #{busy['id']} with {busy['vendor']}, which is {where}: one trial per "
            f"site at a time, so {then}")


# ---- the numbers ----

def attribution(conn: sqlite3.Connection, project_id: int) -> dict:
    """What sends revenue to this project: its hosts (ad revenue by host) and the revenue labels mapped to it."""
    slug = db.row(conn, "SELECT slug FROM projects WHERE id = ?", (project_id,))["slug"]
    hosts = sorted(r["host"] for r in db.rows(conn, "SELECT host FROM project_hosts WHERE project_id = ?",
                                               (project_id,)))
    mapped = get_setting(conn, "pulse_revenue_map", {}) or {}
    labels = sorted(label for label, to in mapped.items() if to == slug) if isinstance(mapped, dict) else []
    return {"hosts": hosts, "labels": labels}


def attribution_added(saved: str, now: dict) -> list[str]:
    """What sends revenue here now that did not when the owner last set the envelope."""
    before = loaded(saved, {})
    if not before:
        return ["(its revenue sources were never recorded)"]
    return ([h for h in now["hosts"] if h not in before.get("hosts", [])]
            + [f"revenue label {label}" for label in now["labels"] if label not in before.get("labels", [])])


def revenue_since(conn: sqlite3.Connection, project_id: int, env: dict, today: str) -> dict:
    """Revenue the collectors attributed to the project after the day its envelope was first set, complete days
    only. Unknown is £0; so is a figure typed in by hand, and so is everything once a host or revenue label was added
    to the project after the owner last set the envelope (anyone could have done either)."""
    known = conn.execute("SELECT 1 FROM project_metrics WHERE project_id = ? AND metric = 'revenue_gbp' "
                         f"AND source != 'manual' AND value {PROJECT_RANGE_SQL} LIMIT 1", (project_id,)).fetchone() is not None
    yesterday = shift(today, -1)
    out = {"gbp": 0.0, "known": known, "from": None, "to": yesterday, "counted": False, "why": ""}
    if not env["started_at"]:
        return out
    out["from"] = start = shift(env["started_at"][:10], 1)
    added = attribution_added(env.get("attribution") or "", attribution(conn, project_id))
    if added:
        out["why"] = (f"revenue counts as £0 here: what sends revenue to this project changed after {config.OWNER_REF} last set its "
                      f"budget ({', '.join(added)}). Setting the budget again accepts the change")
        return out
    took = conn.execute(f"""SELECT COALESCE(SUM(value), 0) FROM project_metrics
                           WHERE project_id = ? AND metric = 'revenue_gbp' AND source != 'manual'
                             AND value {PROJECT_RANGE_SQL} AND day BETWEEN ? AND ?""", (project_id, start, yesterday)).fetchone()[0]
    out.update(gbp=pounds(took if start <= yesterday else 0.0), counted=True)
    return out


def ledger(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Every figure the limits need, for every project with an envelope or an item, and for the portfolio."""
    today = today or db.today()
    every = items(conn)
    envelopes = {r["project_id"]: r for r in db.rows(conn, "SELECT * FROM spend_envelopes")}
    names = {r["id"]: r for r in db.rows(conn, "SELECT id, slug, name FROM projects")}
    projects = {}
    for pid in sorted(set(envelopes) | {i["project_id"] for i in every}):
        env = envelopes.get(pid) or blank_envelope(pid)
        mine = [i for i in every if i["project_id"] == pid]
        spent = sum(i["actual_gbp"] for i in mine)
        took = revenue_since(conn, pid, env, today)
        projects[pid] = {"id": pid, "slug": names[pid]["slug"], "name": names[pid]["name"], "envelope": env,
                         "items": mine, "spent": spent, "committed": sum(committed(i) for i in mine),
                         "revenue": took, "drawdown": spent - took["gbp"]}
    month = today[:7]
    spent_month = conn.execute("SELECT COALESCE(SUM(delta_gbp), 0) FROM spend_actuals "
                               "WHERE substr(recorded_at, 1, 7) = ?",
                               (month,)).fetchone()[0]
    return {
        "today": today, "month": month, "settings": settings(conn), "freeze": portfolio_freeze(conn),
        "projects": projects,
        "portfolio": {"spent": sum(p["spent"] for p in projects.values()),
                      "committed": sum(p["committed"] for p in projects.values()),
                      "revenue": sum(p["revenue"]["gbp"] for p in projects.values()),
                      "drawdown": sum(max(0.0, p["drawdown"]) for p in projects.values()),
                      "spent_month": spent_month or 0.0},
    }


def empty_row(conn: sqlite3.Connection, project: dict, today: str) -> dict:
    env = blank_envelope(project["id"])
    return {"id": project["id"], "slug": project["slug"], "name": project["name"], "envelope": env, "items": [],
            "spent": 0.0, "committed": 0.0, "revenue": revenue_since(conn, project["id"], env, today), "drawdown": 0.0}


def headroom(book: dict, row: dict) -> dict:
    """How much more this project may commit now, which limit decides it, and why it is nothing when it is."""
    env, cap, whole = row["envelope"], book["settings"], book["portfolio"]
    terms = {
        "launch_budget": env["launch_budget_gbp"] - row["spent"] - row["committed"],
        "max_drawdown": env["max_drawdown_gbp"] - row["drawdown"] - row["committed"],
        "portfolio_drawdown": cap["portfolio_max_drawdown_gbp"] - whole["drawdown"] - whole["committed"],
        "portfolio_month": cap["portfolio_monthly_cap_gbp"] - whole["spent_month"] - whole["committed"],
    }
    binding = min(terms, key=lambda key: terms[key])
    why = ""
    if env["frozen_at"]:
        why = (f"spending on {row['name']} is frozen: {env['frozen_why']}. Only {config.OWNER_REF} can lift it, by setting its "
               "envelope again")
    elif book["freeze"]:
        why = (f"spending is frozen across the portfolio: {book['freeze'].get('why', '')}. Only {config.OWNER_REF} can lift it, "
               "by setting the portfolio caps again")
    else:
        unset = [label for label, value in (("a launch budget", env["launch_budget_gbp"]),
                                            ("a maximum drawdown", env["max_drawdown_gbp"])) if value <= 0]
        if unset:
            why = (f"spending is off for {row['name']} until {config.OWNER_REF} sets {' and '.join(unset)} for it "
                   "(every budget starts at £0, which means no spending)")
        elif cap["portfolio_max_drawdown_gbp"] <= 0 or cap["portfolio_monthly_cap_gbp"] <= 0:
            missing = [label for label, value in (("maximum drawdown", cap["portfolio_max_drawdown_gbp"]),
                                                  ("monthly cap", cap["portfolio_monthly_cap_gbp"])) if value <= 0]
            why = (f"spending is off until {config.OWNER_REF} sets the portfolio's {' and '.join(missing)} "
                   "(every budget starts at £0, which means no spending)")
    left = 0.0 if why else max(0.0, terms[binding])
    return {"gbp": pounds(left), "binding": binding, "binding_name": CAP_NAMES[binding],
            "terms": {key: pounds(value) for key, value in terms.items()}, "spending_on": not why, "why": why}


def limit_detail(book: dict, row: dict, binding: str) -> str:
    env, cap, whole = row["envelope"], book["settings"], book["portfolio"]
    return {
        "launch_budget": f"launch budget {gbp(env['launch_budget_gbp'])}, spent {gbp(row['spent'])}, "
                         f"committed {gbp(row['committed'])}",
        "max_drawdown": f"maximum drawdown {gbp(env['max_drawdown_gbp'])}, drawdown now {gbp(row['drawdown'])}, "
                        f"committed and not spent {gbp(row['committed'])}",
        "portfolio_drawdown": f"portfolio maximum drawdown {gbp(cap['portfolio_max_drawdown_gbp'])}, portfolio "
                              f"drawdown now {gbp(whole['drawdown'])}, committed across the portfolio "
                              f"{gbp(whole['committed'])}",
        "portfolio_month": f"monthly cap {gbp(cap['portfolio_monthly_cap_gbp'])}, spent in {book['month']} "
                           f"{gbp(whole['spent_month'])}, committed across the portfolio {gbp(whole['committed'])}",
    }[binding]


def project_row(conn: sqlite3.Connection, book: dict, project: dict) -> dict:
    return book["projects"].get(project["id"]) or empty_row(conn, project, book["today"])


# ---- asking the owner ----

def request_text(title: str, detail: str) -> str:
    return f"{title}\n\n{detail}"


def ask_owner(conn: sqlite3.Connection, project_id: int | None, title: str, detail: str, author: str,
            run_id: int | None) -> dict:
    """An approval action: the same queue, the same Approve button and the same rules as every other one."""
    action_id = insert(conn, "actions", {
        "run_id": run_id, "project_id": project_id, "title": title, "kind": ACTION_KIND, "risk": "approval",
        "status": "proposed", "detail": detail, "author": author, "created_at": db.now()})
    return action_row(conn, action_id)


def request_state(conn: sqlite3.Connection, action_id: int | None, asked: str) -> str:
    """waiting | approved | rejected | withdrawn | edited | gone: where the owner's decision on a request stands."""
    found = db.row(conn, "SELECT * FROM actions WHERE id = ?", (action_id,)) if action_id else None
    if not found:
        return "gone"
    if found["status"] == "rejected":
        return "rejected"
    if found["status"] == "failed":
        return "withdrawn"
    if found["kind"] != ACTION_KIND or request_text(found["title"], found["detail"]) != asked:
        return "edited"
    if found["status"] in CARRIES_APPROVAL and found["decided_at"]:
        return "approved"
    return "waiting"


def decided_at(conn: sqlite3.Connection, action_id: int) -> str:
    return db.row(conn, "SELECT decided_at FROM actions WHERE id = ?", (action_id,))["decided_at"]


def void_action(conn: sqlite3.Connection, action_id: int | None, why: str) -> None:
    """Take a request that can no longer bind anything out of the queues (and out of the agent's to-do list)."""
    found = db.row(conn, "SELECT * FROM actions WHERE id = ?", (action_id,)) if action_id else None
    if not found or found["status"] not in ("proposed", "approved", "running"):
        return
    note = (found["result"] + "\n\n" if found["result"] else "") + f"**Void:** {why}"
    update(conn, "actions", action_id, {"status": "failed", "result": note, "done_at": db.now()})


KEY_FIRST = ("Set the owner approval key first: SP_OWNER_KEY is not configured on the server, and until it is no "
             "budget, cap or spending can be approved (the console's own page is not proof enough for money)")


def money_lock(figures: dict) -> None:
    """While SP_OWNER_KEY is not configured, no envelope or portfolio cap may be asked for above £0 (409)."""
    raised = [name for name, value in figures.items() if value > 0]
    if raised and not config.OWNER_KEY:
        raise Refused(409, f"{KEY_FIRST}. Asked for: {', '.join(raised)}")


def owner_refusal(action: dict, headers, owner_request: bool = False) -> dict | None:
    """Why this approval cannot be the owner's, or None: {"why", "key", "status"}. Applies to actions of kind `spend` and
    to owner requests (`owner_request`: turning a site's owner on, level 2, a higher stage, a later kill date;
    app/logic/owner.py).

    The operator credential identifies the approver. Tokenless local installs require the console origin.
    Spending also needs the configured approval key, and owner requests need the key when configured.
    `key` tells the console whether to prompt for it."""
    if action.get("kind") == ACTION_KIND:
        what = "spending"
        if not config.OWNER_KEY:
            return {"why": KEY_FIRST, "key": False, "status": 409}
    elif owner_request:
        what = "a change that gives a site's Gaffer more room"
    else:
        return None
    if not access.operator_request(headers):
        return {"why": f"only {config.OWNER_REF} approves {what}, with the Approve button in the console: this request did not "
                       "come from the console's own page", "key": False, "status": 403}
    key = config.OWNER_KEY
    if key and not hmac.compare_digest((headers.get("x-owner-key") or "").encode(), key.encode()):
        return {"why": f"approving {what} needs {config.OWNER_REF}'s key: the console asks for it once and keeps it in their browser",
                "key": True, "status": 403}
    return None


def plain_spending(title: str) -> bool:
    """Does a plain action's title read as spending money (a paying verb and an amount)?"""
    return bool(SPENDING_WORDS.search(title or "") and MONEY.search(title or ""))


# ---- settling what the owner decided ----

def hold(conn: sqlite3.Connection) -> None:
    """Take the database's write lock before reading the figures a decision rests on, so two requests at once
    cannot both spend the same headroom (or both freeze). Released when the transaction commits or rolls back."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def pending(conn: sqlite3.Connection, today: str) -> bool:
    """Is there anything for `settle` to write? Read-only, so a page that only reads takes no lock when not."""
    for found in db.rows(conn, "SELECT action_id, asked FROM spend_items WHERE approved_gbp IS NULL "
                               "AND rejected_at IS NULL AND state NOT IN ('stopped', 'needs_budget', 'superseded')"):
        if request_state(conn, found["action_id"], found["asked"]) != "waiting":
            return True
    for change in db.rows(conn, "SELECT action_id, asked FROM spend_changes WHERE state = 'waiting'"):
        if request_state(conn, change["action_id"], change["asked"]) != "waiting":
            return True
    if db.row(conn, "SELECT 1 AS yes FROM spend_items i JOIN actions a ON a.id = i.action_id "
                    "WHERE i.approved_gbp IS NOT NULL AND i.state IN ('open', 'paused') AND a.status = 'rejected' "
                    "LIMIT 1"):
        return True
    book = ledger(conn, today)
    projects, portfolio = freezes_due(book)
    if projects or portfolio:
        return True
    if any(not promotion_refusal(conn, book, found, today) for found in items(conn) if found["state"] == NEEDS_BUDGET):
        return True
    from . import limits                             # it reads this module, so it is imported when needed
    return limits.due(conn, today)


def settle(conn: sqlite3.Connection, today: str | None = None) -> list[str]:
    """Apply what the owner decided, in the order they decided it, then check the freeze rules, then check what waits for
    them against the limits they delegated (logic/limits.py: once after they set them, approving what is inside).
    Returns the Discord alerts the caller should send. Takes the write lock before writing anything and reads
    everything again under it, so two requests settling at once never both act (a second freeze, a second alert)."""
    from . import limits
    today = today or db.today()
    if not conn.in_transaction and not pending(conn, today):
        return []
    hold(conn)
    alerts = decide_waiting(conn, today)
    alerts += withdrawn_approvals(conn)
    alerts += check_drawdown(conn, today)
    alerts += promote_waiting(conn, today)
    return alerts + limits.run(conn, today)


def approver(conn: sqlite3.Connection, action_id: int | None) -> str:
    """Who approved a request: 'limit' when the tracker did, inside the owner's delegated limits; otherwise the owner."""
    found = db.row(conn, "SELECT approver FROM actions WHERE id = ?", (action_id,)) if action_id else None
    return "limit" if found and found["approver"] == "limit" else "owner"


def decide_waiting(conn: sqlite3.Connection, today: str) -> list[str]:
    decisions = []
    for found in db.rows(conn, "SELECT * FROM spend_items WHERE approved_gbp IS NULL AND rejected_at IS NULL "
                               "AND state NOT IN ('stopped', 'needs_budget', 'superseded')"):
        state = request_state(conn, found["action_id"], found["asked"])
        if state == "approved":
            decisions.append((decided_at(conn, found["action_id"]), 1, found["id"]))
        elif state != "waiting":
            touch(conn, found["id"], {"rejected_at": db.now(), "note": f"Not approved: {VOID_WHY[state]}."})
            write_log(conn, found["id"], "event", f"Not approved: {VOID_WHY[state]}", author="owner")
            if state == "edited":
                void_action(conn, found["action_id"], "the request was edited after it was written, so it binds no "
                                                      "money. Propose the spending again.")
    for change in db.rows(conn, "SELECT * FROM spend_changes WHERE state = 'waiting' ORDER BY id"):
        state = request_state(conn, change["action_id"], change["asked"])
        if state == "approved":
            decisions.append((decided_at(conn, change["action_id"]), 0, change["id"]))
        elif state != "waiting":
            close_change(conn, change["id"], "dropped", f"Not applied: {VOID_WHY[state]}.")
            if state == "edited":
                void_action(conn, change["action_id"], "the request was edited after it was written, so it changes "
                                                       "nothing. Ask again.")
    alerts = []
    # Oldest decision first; on the same second a change to the limits goes before an amount binds (the cautious
    # order). Each is read again here: an earlier one may have stopped it.
    for decided, order, row_id in sorted(decisions):
        if order == 1:
            alerts += bind_item(conn, item(conn, row_id), decided, today)
        else:
            change = db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (row_id,))
            if change["state"] == "waiting":
                alerts += apply_change(conn, change, decided, today)
    return alerts


def bind_item(conn: sqlite3.Connection, found: dict, decided: str, today: str) -> list[str]:
    """the owner approved the amount: it binds, unless the limits no longer allow it (they may have fallen, or the site may
    have frozen, while the proposal waited). Then the item is refused and the owner is told why."""
    if found["approved_gbp"] is not None or found["rejected_at"] or found["state"] == "stopped":
        return []
    by_limit = approver(conn, found["action_id"]) == "limit"
    who = "limit" if by_limit else "owner"
    book = ledger(conn, today)
    row = book["projects"][found["project_id"]]
    room = headroom(book, row)
    refusal = room["why"]
    short = [key for key, value in room["terms"].items() if value < -PENNY]
    if not refusal and short:
        refusal = (f"the limits changed while it waited, and it no longer fits under {CAP_NAMES[short[0]]} "
                   f"({limit_detail(book, row, short[0])})")
    other = None if refusal else open_trial(conn, found["project_id"], exclude=found["id"])
    if other:
        refusal = f"trial #{other['id']} on this site is still open: one trial per site at a time"
    link = f"{notify.SITE_URL}/#/p/{found['project']}/growth"
    if refusal:
        touch(conn, found["id"], {"rejected_at": db.now(), "note": f"Approved, but not bound: {refusal}. Propose it "
                                                                   "again if it still makes sense."})
        finish_action(conn, found["action_id"], False, f"no money bound: {refusal}.")
        write_log(conn, found["id"], "event", "Approved, but not bound", refusal, author=who)
        return [notify.clip(f"**Spend approval not applied** · {found['project_name']}: #{found['id']} with "
                            f"{found['vendor']} for {gbp(found['amount_gbp'])}: {refusal}.\n{link}", notify.LIMIT)]
    touch(conn, found["id"], {"approved_gbp": found["amount_gbp"], "approved_at": decided})
    by_words = f"under {config.OWNER_REF}'s limit" if by_limit else f"by {config.OWNER_REF}"
    write_log(conn, found["id"], "event", f"Approved {by_words}: up to {gbp(found['amount_gbp'])}", author=who)
    if found.get("mode", "manual") == "manual":
        setup_task(conn, item(conn, found["id"]), by_limit)
    if by_limit:
        return []                                  # logic/limits.py posts the one line for it
    return [notify.clip(f"**Spend approved** · {found['project_name']}: up to {gbp(found['amount_gbp'])} with "
                        f"{found['vendor']} (trial #{found['id']}, {found['starts_on']} to {found['ends_on']}). Not you? "
                        f"Reject action {found['action_id']} now.\n{link}", notify.LIMIT)]


def setup_task(conn: sqlite3.Connection, found: dict, by_limit: bool = False) -> None:
    """No ad platform is connected: the owner sets an approved trial up by hand, from these exact settings. `by_limit`: the
    tracker approved it inside the limits the owner delegated (logic/limits.py), not the owner's own click."""
    creative = loaded(found.get("creative"), {})
    rows = [("Platform", found["vendor"]), ("Total budget (the platform's own limit)", gbp(found["approved_gbp"])),
            ("Daily cap", gbp(found.get("daily_cap_gbp"))), ("Start", found["starts_on"]),
            ("End date", found["ends_on"])]
    if found.get("tracked_url"):
        rows.append(("Landing URL (with the trial's tags)", found["tracked_url"]))
    if found.get("targeting"):
        rows.append(("Targeting", found["targeting"]))
    table = "\n".join(["| Setting | Value |", "|---|---|"]
                      + [f"| {spend_case.cell(a)} | {spend_case.cell(b)} |" for a, b in rows])
    copy = "\n".join(f"- **{v['id']}:** {v['text']}" for v in creative.get("variants") or [])
    detail = "\n\n".join(part for part in (
        (f"Trial #{found['id']} was approved under your limit (the limits you delegated, not your own click). "
         if by_limit else f"{config.OWNER_REF} approved trial #{found['id']}. ")
        + f"Set it up on {found['vendor']} exactly like this, then press **Live** on the Spend panel "
          f"({found['project_name']}'s Growth tab).",
        table,
        f"Ad copy, each variant as approved:\n{copy}" if copy else "",
        f"Image: {creative['image']}" if creative.get("image") else "",
        f"Stop rules the owner applies each day: {found['stop_rule']}",
        "Nothing may be added: new copy or targeting, a higher cap or total, or a later end date is a new proposal.",
        f"{notify.SITE_URL}/#/p/{found['project']}/growth",
    ) if part)
    planning.create(conn, "tasks", {"title": f"Set up trial #{found['id']} on {found['vendor']} for "
                                             f"{found['project_name']}: {gbp(found['approved_gbp'])} total, ends "
                                             f"{found['ends_on']}",
                                    "detail": detail, "lane": "now", "kind": "growth", "owner": "owner", "priority": 1,
                                    "position": None, "due": found["starts_on"]}, found["project_id"])


def withdrawn_approvals(conn: sqlite3.Connection) -> list[str]:
    """the owner may reject an action they approved. A live item is then asked to stop; a paused one is stopped for good (it
    can never be resumed on an approval the owner took back)."""
    for found in db.rows(conn, "SELECT i.*, p.slug AS project, p.name AS project_name FROM spend_items i "
                               "JOIN projects p ON p.id = i.project_id JOIN actions a ON a.id = i.action_id "
                               "WHERE i.approved_gbp IS NOT NULL AND i.state IN ('open', 'paused') "
                               "AND a.status = 'rejected'"):
        why = f"{config.OWNER_REF} withdrew their approval"
        if found["state"] == "paused":
            stop(conn, found, f"{why} while it was paused, so it cannot be resumed.", author="owner")
            continue
        touch(conn, found["id"], {"state": "stop_requested", "note": f"{why}: stop it on the platform."})
        write_log(conn, found["id"], "event", "Stop requested", why, author="owner")
        owner_task(conn, {"id": found["project_id"], "slug": found["project"], "name": found["project_name"]},
                   [found], why)
    return []


def close_change(conn: sqlite3.Connection, change_id: int, state: str, outcome: str) -> None:
    update(conn, "spend_changes", change_id, {"state": state, "outcome": outcome, "settled_at": db.now()})


def finish_action(conn: sqlite3.Connection, action_id: int | None, ok: bool, text: str) -> None:
    """An approved owner-only change was carried out here (or could not be): close its action so it does not sit
    in the agent's list of approved things to do."""
    found = db.row(conn, "SELECT * FROM actions WHERE id = ?", (action_id,)) if action_id else None
    if not found or found["status"] not in CARRIES_APPROVAL or found["status"] == "done":
        return
    note = (found["result"] + "\n\n" if found["result"] else "") + f"**{'Applied' if ok else 'Not applied'}:** {text}"
    update(conn, "actions", action_id, {"status": "done" if ok else "failed", "result": note, "done_at": db.now()})


def apply_change(conn: sqlite3.Connection, change: dict, decided: str, today: str) -> list[str]:
    asked = json.loads(change["payload"] or "{}")
    alert = ""
    by_limit = approver(conn, change["action_id"]) == "limit"
    if not config.OWNER_KEY and (change["kind"] == "limits" or change["kind"] in ("envelope", "settings") and any(
            isinstance(value, (int, float)) and value > 0 for value in asked.values())):
        close_change(conn, change["id"], "refused", f"Not applied: {KEY_FIRST}.")
        finish_action(conn, change["action_id"], False, f"not applied: {KEY_FIRST}.")
        return []
    if change["kind"] == "limits":                  # the owner's delegated approval limits (logic/limits.py)
        from . import limits
        outcome, alert = limits.apply(conn, asked, decided, change["action_id"])
    elif change["kind"] == "envelope":
        env = envelope(conn, change["project_id"])
        project = db.row(conn, "SELECT slug, name FROM projects WHERE id = ?", (change["project_id"],))
        values = {"launch_budget_gbp": asked["launch_budget_gbp"], "max_drawdown_gbp": asked["max_drawdown_gbp"],
                  "changed_at": decided, "frozen_at": None, "frozen_why": "",
                  "attribution": json.dumps(attribution(conn, change["project_id"]))}
        if not env["started_at"] and (asked["launch_budget_gbp"] > 0 or asked["max_drawdown_gbp"] > 0):
            values["started_at"] = decided
        save_envelope(conn, change["project_id"], values)
        outcome = (f"set under {config.OWNER_REF}'s limit ({decided})." if by_limit else
                   f"set when {config.OWNER_REF} approved it ({decided}); any freeze on this project is lifted.")
        if min(asked["launch_budget_gbp"], asked["max_drawdown_gbp"]) <= 0:
            outcome += turn_off(conn, change["project_id"], f"its budget was set to £0 under {config.OWNER_REF}'s limit, which turns "
                                "spending off" if by_limit else f"{config.OWNER_REF} set its budget to £0, which turns spending off")
        alert = "" if by_limit else (                # logic/limits.py posts the one line for it
            f"**Budget set** · {project['name']}: launch budget {gbp(asked['launch_budget_gbp'])}, maximum "
            f"drawdown {gbp(asked['max_drawdown_gbp'])}. Not you? Set it again on its Growth tab.\n"
            f"{notify.SITE_URL}/#/p/{project['slug']}/growth")
    elif change["kind"] == "settings":
        set_setting(conn, SETTINGS_KEY, {"portfolio_max_drawdown_gbp": asked["portfolio_max_drawdown_gbp"],
                                         "portfolio_monthly_cap_gbp": asked["portfolio_monthly_cap_gbp"],
                                         "changed_at": decided})
        set_setting(conn, FREEZE_KEY, {})
        outcome = f"set when {config.OWNER_REF} approved it ({decided}); any portfolio freeze is lifted."
        if min(asked["portfolio_max_drawdown_gbp"], asked["portfolio_monthly_cap_gbp"]) <= 0:
            outcome += turn_off(conn, None, f"{config.OWNER_REF} set a portfolio cap to £0, which turns spending off")
        alert = (f"**Portfolio spending caps set** · maximum drawdown {gbp(asked['portfolio_max_drawdown_gbp'])}, "
                 f"monthly cap {gbp(asked['portfolio_monthly_cap_gbp'])}. Not you? Set them again on the Revenue "
                 f"page.\n{notify.SITE_URL}/#/revenue")
    else:                                          # resume or live: checked again now
        found = item(conn, change["item_id"])
        check = resume_refusal if change["kind"] == "resume" else live_refusal
        refusal = check(conn, found, today) if found else "the item no longer exists"
        verb = "resumed" if change["kind"] == "resume" else "marked live"
        if refusal:
            close_change(conn, change["id"], "refused", f"Not {verb}: {refusal}.")
            finish_action(conn, change["action_id"], False, f"not {verb}: {refusal}.")
            return []
        if change["kind"] == "resume":
            touch(conn, found["id"], {"state": "open", "note": ""})
            write_log(conn, found["id"], "event", f"Resumed by {config.OWNER_REF}", author="owner")
            alert = (f"**Spending resumed** · {found['project_name']}: #{found['id']} with {found['vendor']}, up to "
                     f"{gbp(max(0.0, ceiling(found) - found['actual_gbp']))} more.")
        else:
            touch(conn, found["id"], {"live_at": decided})
            write_log(conn, found["id"], "event", f"Live on {found['vendor']} ({config.OWNER_REF})", author="owner")
            alert = (f"**Trial live** · {found['project_name']}: #{found['id']} with {found['vendor']} until "
                     f"{found['ends_on']}. The owner reads it daily and applies the stop rules.")
        alert += f"\n{notify.SITE_URL}/#/p/{found['project']}/growth"
        outcome = f"{verb} when {config.OWNER_REF} approved it ({decided})."
    close_change(conn, change["id"], "applied", outcome[0].upper() + outcome[1:])
    finish_action(conn, change["action_id"], True, outcome)
    return [notify.clip(alert, notify.LIMIT)] if alert else []


# ---- freezing ----

def freezes_due(book: dict) -> tuple[list[tuple[dict, str]], str]:
    """The projects whose drawdown has reached their maximum (with why), and why the portfolio must freeze ('' if
    it need not)."""
    projects = []
    for row in book["projects"].values():
        limit = row["envelope"]["max_drawdown_gbp"]
        if not row["envelope"]["frozen_at"] and row["drawdown"] > PENNY and row["drawdown"] >= limit - PENNY:
            projects.append((row, f"its drawdown of {gbp(row['drawdown'])} reached the maximum drawdown of "
                                  f"{gbp(limit)}"))
    limit = book["settings"]["portfolio_max_drawdown_gbp"]
    drawn = book["portfolio"]["drawdown"]
    portfolio = ""
    if not book["freeze"] and drawn > PENNY and drawn >= limit - PENNY:
        portfolio = f"the portfolio's drawdown of {gbp(drawn)} reached its maximum of {gbp(limit)}"
    return projects, portfolio


def check_drawdown(conn: sqlite3.Connection, today: str) -> list[str]:
    """Freeze a project whose drawdown has reached its maximum, and the portfolio when its drawdown has."""
    alerts = []
    projects, portfolio = freezes_due(ledger(conn, today))
    for row, why in projects:
        alerts += freeze_project(conn, row, why)
    if portfolio:
        alerts += freeze_portfolio(conn, portfolio)
    return alerts


def halt(conn: sqlite3.Connection, project_id: int | None, why: str, label: str = "Frozen") -> list[dict]:
    """Ask every item that may still spend to stop (one task per project for its owner, and for the owner where they run it
    by hand), and withdraw every proposal the owner has not approved yet: an approval given after this must not bind
    money. Returns the items asked to stop."""
    stopping = []
    for found in items(conn, project_id):
        current = status(found)
        if current in ("approved", "live"):
            touch(conn, found["id"], {"state": "stop_requested", "note": f"{label}: {why}."})
            write_log(conn, found["id"], "event", "Stop requested", f"{label}: {why}", author="owner")
            stopping.append(found)
        elif current == "proposed" or (current == "paused" and found["approved_gbp"] is None):
            touch(conn, found["id"], {"state": "stopped", "note": f"Withdrawn before approval: {why}."})
            void_action(conn, found["action_id"], f"withdrawn before it was approved: {why}.")
    by_project: dict = {}
    for found in stopping:
        by_project.setdefault(found["project_id"], []).append(found)
    for pid, mine in by_project.items():
        owner_task(conn, {"id": pid, "name": mine[0]["project_name"], "slug": mine[0]["project"]}, mine, why)
    return stopping


def turn_off(conn: sqlite3.Connection, project_id: int | None, why: str) -> str:
    """£0 means spending is off, so what the owner approved earlier must stop too (no freeze: setting a figure again is
    all it takes to start again)."""
    stopping = halt(conn, project_id, why, label="Spending turned off")
    return f" {len(stopping)} live item(s) asked to stop." if stopping else ""


def owner_task(conn: sqlite3.Connection, project: dict, stopping: list[dict], why: str) -> None:
    lines = [f"- #{i['id']} {i['vendor']}: {i['what']} (approved {gbp(i['approved_gbp'])}, spent so far "
             f"{gbp(i['actual_gbp'])})" for i in stopping]
    detail = (f"Why: {why}.\n\nPause each of these on its platform now, then say so here with "
              "`POST /api/spend/{id}/pause` (or `/stop` when it is finished for good), and record the final figure "
              "with `POST /api/spend/{id}/actual`. If you cannot reach the platform, say so in the run summary.\n\n"
              + "\n".join(lines))
    planning.create(conn, "tasks", {"title": f"Pause {project['name']}'s paid spending on the platform now",
                                    "detail": detail, "lane": "now", "kind": "ops", "owner": "agent", "priority": 1,
                                    "position": None, "due": None}, project["id"])
    by_hand = [line for line, found in zip(lines, stopping) if found.get("mode", "manual") == "manual"]
    if by_hand:
        planning.create(conn, "tasks", {
            "title": f"Pause {project['name']}'s paid trial on the platform now",
            "detail": f"Why: {why}.\n\nYou run these by hand (no ad platform is connected), so only you can pause "
                      "them. Pause each one on its platform now:\n\n" + "\n".join(by_hand),
            "lane": "now", "kind": "ops", "owner": "owner", "priority": 1, "position": None, "due": None},
            project["id"])


def freeze_project(conn: sqlite3.Connection, row: dict, why: str) -> list[str]:
    save_envelope(conn, row["id"], {"frozen_at": db.now(), "frozen_why": why})
    stopping = halt(conn, row["id"], why)
    tail = (f" {len(stopping)} live item(s) marked to stop; the owner has a task to pause them on the platform."
            if stopping else " Nothing was live.")
    return [notify.clip(f"**Spending frozen** · {row['name']}: {why}.{tail} New proposals are refused until you set "
                        f"its envelope again.\n{notify.SITE_URL}/#/p/{row['slug']}/growth", notify.LIMIT)]


def freeze_portfolio(conn: sqlite3.Connection, why: str) -> list[str]:
    set_setting(conn, FREEZE_KEY, {"frozen_at": db.now(), "why": why})
    stopping = halt(conn, None, why)
    projects = len({found["project_id"] for found in stopping})
    tail = (f" {len(stopping)} live item(s) on {projects} project(s) marked to stop; each owner has a task to "
            "pause them on the platform." if stopping else " Nothing was live.")
    return [notify.clip(f"**Spending frozen across the portfolio** · {why}.{tail} New proposals are refused until "
                        f"you set the portfolio caps again.\n{notify.SITE_URL}/#/revenue", notify.LIMIT)]


# ---- what anyone may do ----

def frozen(book: dict, row: dict) -> bool:
    return bool(row["envelope"]["frozen_at"] or book["freeze"])


def limit_figure(book: dict, row: dict, key: str) -> float:
    """The figure the owner set for one limit (0 = not set, which means spending is off)."""
    env, cap = row["envelope"], book["settings"]
    return {"launch_budget": env["launch_budget_gbp"], "max_drawdown": env["max_drawdown_gbp"],
            "portfolio_drawdown": cap["portfolio_max_drawdown_gbp"],
            "portfolio_month": cap["portfolio_monthly_cap_gbp"]}[key]


def shortfall(book: dict, row: dict, amount: float) -> list[dict]:
    """Every limit `amount` does not fit under now, and by how much ([] when it fits). A limit the owner has not set is
    short by the whole amount."""
    room = headroom(book, row)
    if not room["why"] and amount <= room["gbp"] + PENNY:
        return []
    out = []
    for key, term in room["terms"].items():
        unset = limit_figure(book, row, key) <= 0
        left = 0.0 if unset else max(0.0, term)
        if amount > left + PENNY:
            out.append({"cap": key, "name": CAP_NAMES[key], "left_gbp": pounds(left),
                        "short_gbp": pounds(amount - left), "set": not unset,
                        "detail": "not set (£0)" if unset else limit_detail(book, row, key)})
    if not out:                                     # off for a reason no single figure shows: all of it is short
        out.append({"cap": "off", "name": "spending", "left_gbp": 0.0, "short_gbp": pounds(amount), "set": False,
                    "detail": room["why"]})
    return out


def short_text(short: list[dict]) -> str:
    """'short by £42.50 under the launch budget (not set (£0)); ...'"""
    return "; ".join(f"short by {gbp(s['short_gbp'])} under {s['name']} ({s['detail']})" for s in short)


def supersede_waiting(conn: sqlite3.Connection, project_id: int, newer: int) -> None:
    """One proposal waiting for a budget per site: a newer proposal replaces it (kept, as superseded)."""
    for found in db.rows(conn, "SELECT id FROM spend_items WHERE project_id = ? AND state = 'needs_budget' AND id != ?",
                         (project_id, newer)):
        touch(conn, found["id"], {"state": SUPERSEDED, "superseded_by": newer,
                                  "note": f"Replaced by a newer proposal, #{newer}."})
        write_log(conn, found["id"], "event", f"Superseded by #{newer}", "a newer proposal for the site replaced it")


def request_approval(conn: sqlite3.Connection, found: dict, project: dict, book: dict, row: dict) -> dict:
    """The approval action for a proposal's exact amount, with everything the owner approves: the trial, the business
    case, the model panel and the room before it. Written when the proposal fits (at once, or when a budget is
    raised for a proposal that waited)."""
    room = headroom(book, row)
    terms = room["terms"]
    amount, item_id = found["amount_gbp"], found["id"]
    creative = loaded(found.get("creative"), {})
    case = loaded(found.get("business_case"), {})
    panel = panels.summary(conn, found.get("panel_id"))
    title = (f"Spend up to {gbp(amount)} with {found['vendor']} on {found['kind']} for {project['name']}: trial "
             f"#{item_id}, {found['starts_on']} to {found['ends_on']}")
    detail = "\n\n".join(line for line in (
        f"**Amount:** {gbp(amount)} in all, at most {gbp(found['daily_cap_gbp'])} a day. Approving binds this as the "
        "most that may ever be spent on this item. Nothing can raise it: a new figure is a new proposal.",
        f"**Proposed by:** {identity.author_name(found['author'], project['name'])}",
        f"**What:** {found['what']}",
        f"**Kind:** {found['kind']} · **Vendor:** {found['vendor']}",
        spend_case.trial_markdown(found, creative),
        f"**Why:** {found['why']}" if found.get("why") else "",
        spend_case.case_markdown(case) if case else "",
        panel["table_md"] if panel else "",
        f"**Room before this:** {gbp(room['gbp'])}, the smallest of: launch budget left "
        f"{gbp(terms['launch_budget'])}, drawdown left {gbp(terms['max_drawdown'])}, portfolio drawdown left "
        f"{gbp(terms['portfolio_drawdown'])}, portfolio month left {gbp(terms['portfolio_month'])}.",
        f"Spend item #{item_id}: {notify.SITE_URL}/#/spend/{item_id}",
    ) if line)
    made = ask_owner(conn, project["id"], title, detail, found["author"], found.get("run_id"))
    update(conn, "spend_items", item_id, {"action_id": made["id"], "asked": request_text(title, detail)})
    return made


def announce(conn: sqlite3.Connection, item_id: int, limit_line: str = "") -> list[str]:
    """Post a new proposal (waiting for the owner) or a proposal waiting for a budget to Discord once, as Gaffer ·
    <Site>, with the link to it on the Spend page. Each of the two is posted once per item, never again. A proposal
    approved under the owner's delegated limits is not waiting, so it is not posted here (logic/limits.py posts it);
    `limit_line` says which of their limits one that waits exceeds."""
    found = item(conn, item_id)
    now = status(found)
    if now not in (NEEDS_BUDGET, "proposed"):
        return []
    said = [part for part in (found.get("announced") or "").split(",") if part]
    if now in said:
        return []
    touch(conn, item_id, {"announced": ",".join([*said, now])})
    why = ("It waits for a budget: " + short_text(loaded(found.get("budget_short"), [])) + "."
           if now == NEEDS_BUDGET else "Waiting for your approval." + (f" {limit_line}" if limit_line else ""))
    return [notify.spend_text(found, why)]


def propose(conn: sqlite3.Connection, project: dict, body: dict, today: str | None = None) -> tuple[dict, dict | None]:
    """A trial and, when it fits, the approval action for its exact amount: (item, action). 422 when the trial or its
    business case is incomplete (naming every missing field) or its panel does not exist; 409 when spending is
    frozen or the site already has an open trial.

    A complete proposal that does not fit (spending off, or more than the headroom) is kept with status
    `needs_budget` and what is short (`budget_short`), and no approval action (the action is None): the owner sees what
    each site would spend before they choose figures. When a budget or cap they raise makes room, `settle` sends it to
    them for approval (`promote_waiting`). A newer proposal for the site replaces one still waiting for a budget."""
    today = today or db.today()
    author = body.get("author") or "agent"
    check_scope(conn, project, author)
    check_new("approval", "proposed", author, project["agent_mode"])
    amount = pounds(body["amount_gbp"])
    if amount <= 0:
        raise Refused(409, "amount_gbp must be at least £0.01")
    problems = spend_case.trial_problems(body)
    case = None
    try:
        case = spend_case.evaluate(body.get("business_case"), amount, body["metric"], body["success_threshold"])
    except spend_case.Incomplete as error:
        problems += error.problems
    panel_id = body.get("panel_id")
    if panel_id is not None and not panels.row(conn, panel_id):
        problems.append(f"panel_id: no model panel with the id {panel_id} (POST /api/panels first)")
    if problems:
        raise Refused(422, f"this proposal cannot go to {config.OWNER_REF} yet: " + "; ".join(problems))
    book = ledger(conn, today)
    row = project_row(conn, book, project)
    room = headroom(book, row)
    if frozen(book, row):
        raise Refused(409, room["why"])
    busy = open_trial(conn, project["id"])
    if busy:
        raise Refused(409, busy_text(project, busy))
    short = shortfall(book, row, amount)
    now = db.now()
    creative = body.get("creative") or {}
    platform = body.get("platform") or spend_case.platform_slug(body["vendor"])
    item_id = insert(conn, "spend_items", {
        "project_id": project["id"], "kind": body["kind"], "vendor": body["vendor"], "what": body["what"],
        "amount_gbp": amount, "starts_on": body["starts_on"], "ends_on": body["ends_on"], "metric": body["metric"],
        "stop_rule": body["stop_rule"], "why": body.get("why") or "", "hypothesis": body["hypothesis"],
        "platform": platform, "creative": json.dumps(creative), "landing_url": body.get("landing_url") or "",
        "targeting": body.get("targeting") or "", "daily_cap_gbp": pounds(body["daily_cap_gbp"]),
        "success_threshold": body["success_threshold"], "mode": body.get("mode") or "manual",
        "business_case": json.dumps(case), "author": author, "run_id": body.get("run_id"),
        "state": NEEDS_BUDGET if short else "open", "budget_short": json.dumps(short) if short else "",
        "panel_id": panel_id,                      # what is short is read again on every look (`items_out`)
        "created_at": now, "updated_at": now})
    update(conn, "spend_items", item_id,
           {"tracked_url": spend_case.tracked_url(body.get("landing_url") or "", platform, item_id)})
    supersede_waiting(conn, project["id"], item_id)
    if panel_id is not None:
        panels.attach(conn, panel_id, item_id)
    if short:
        write_log(conn, item_id, "event", f"Proposed: {gbp(amount)}, waiting for a budget", short_text(short),
                  author=author, run_id=body.get("run_id"))
        return item(conn, item_id), None
    made = request_approval(conn, item(conn, item_id), project, book, row)
    write_log(conn, item_id, "event", f"Proposed: {gbp(amount)}", author=author, run_id=body.get("run_id"))
    return item(conn, item_id), made


def promotion_refusal(conn: sqlite3.Connection, book: dict, found: dict, today: str) -> str:
    """Why a proposal waiting for a budget cannot go to the owner yet ('' when it can now)."""
    if found["ends_on"] and today > found["ends_on"]:
        return f"its window ended on {found['ends_on']}: propose it again with new dates"
    row = book["projects"].get(found["project_id"])
    if row is None:
        return "its project has no figures"
    if frozen(book, row):
        return headroom(book, row)["why"]
    other = open_trial(conn, found["project_id"], exclude=found["id"])
    if other:
        return f"trial #{other['id']} on this site is still open: one trial per site at a time"
    short = shortfall(book, row, found["amount_gbp"])
    return short_text(short) if short else ""


def promote_waiting(conn: sqlite3.Connection, today: str) -> list[str]:
    """the owner raised a budget or a cap: every proposal waiting for a budget that fits now goes to them for approval
    (oldest first, the figures read again after each, because each one commits its amount). That is a new request,
    so it is checked once against their delegated limits (logic/limits.py) and approved at once when it is inside."""
    from . import limits
    alerts = []
    for waiting in db.rows(conn, "SELECT id FROM spend_items WHERE state = 'needs_budget' ORDER BY id"):
        book = ledger(conn, today)
        found = item(conn, waiting["id"])
        if promotion_refusal(conn, book, found, today):
            continue
        project = db.row(conn, "SELECT * FROM projects WHERE id = ?", (found["project_id"],))
        row = book["projects"][found["project_id"]]
        touch(conn, found["id"], {"state": "open", "budget_short": "", "note": ""})
        request_approval(conn, item(conn, found["id"]), project, book, row)
        write_log(conn, found["id"], "event", f"A budget fits now: {gbp(found['amount_gbp'])} sent to {config.OWNER_REF} for approval",
                  author="owner")
        decided = limits.consider(conn, "trial", found["id"], today)
        alerts += decided["alerts"]
        if not decided["approved"]:
            alerts += announce(conn, found["id"], decided["line"])
    return alerts


def record_actual(conn: sqlite3.Connection, found: dict, total: float, evidence: str,
                  today: str | None = None, author: str = "agent", run_id: int | None = None) -> list[str]:
    """The total spent on an item so far, as the platform shows it. It can only rise. More than the owner approved (or
    anything at all on an item they never approved) freezes the project."""
    total = pounds(total)
    if total + PENNY < found["actual_gbp"]:
        raise Refused(409, f"an actual is the total spent on this item so far, so it can only rise: the last figure "
                           f"was {gbp(found['actual_gbp'])}. Send the platform's total to date")
    now = db.now()
    insert(conn, "spend_actuals", {"item_id": found["id"], "total_gbp": total,
                                   "delta_gbp": pounds(total - found["actual_gbp"]), "evidence": evidence,
                                   "recorded_at": now})
    touch(conn, found["id"], {"actual_gbp": total})
    write_log(conn, found["id"], "event", f"Spent so far: {gbp(total)}", evidence, author=author, run_id=run_id)
    alerts = []
    allowed = found["approved_gbp"]
    if total > (allowed or 0.0) + PENNY:
        why = (f"{gbp(total)} has been spent on #{found['id']} ({found['vendor']}), more than the {gbp(allowed)} {config.OWNER_REF} "
               "approved" if allowed is not None else
               f"{gbp(total)} has been spent on #{found['id']} ({found['vendor']}), which {config.OWNER_REF} never approved")
        book = ledger(conn, today)
        row = book["projects"][found["project_id"]]
        if row["envelope"]["frozen_at"]:
            alerts.append(notify.clip(f"**Over-spend while frozen** · {row['name']}: {why}.\n{notify.SITE_URL}"
                                      f"/#/p/{row['slug']}/growth", notify.LIMIT))
        else:
            alerts += freeze_project(conn, row, why)
    return alerts + check_drawdown(conn, today or db.today())


def pause(conn: sqlite3.Connection, found: dict, note: str, author: str = "agent", run_id: int | None = None) -> None:
    if found["state"] == "stopped":
        raise Refused(409, "this item is stopped: there is nothing to pause")
    if found["state"] in PARKED:
        raise Refused(409, f"this proposal is {found['state'].replace('_', ' ')}: nothing runs, so there is nothing to "
                           f"pause (stop it, POST /api/spend/{found['id']}/stop, to withdraw it)")
    if found["state"] != "paused":
        touch(conn, found["id"], {"state": "paused", "note": note or "Paused."})
        write_log(conn, found["id"], "event", "Paused", note, author=author, run_id=run_id)


def stop(conn: sqlite3.Connection, found: dict, note: str, author: str = "agent", run_id: int | None = None) -> None:
    if found["state"] in ("stopped", SUPERSEDED):
        return
    touch(conn, found["id"], {"state": "stopped", "note": note or "Stopped."})
    write_log(conn, found["id"], "event", "Stopped", note, author=author, run_id=run_id)
    if found["approved_gbp"] is None:
        void_action(conn, found["action_id"], "withdrawn: the item was stopped before it was approved.")
    for change in db.rows(conn, "SELECT * FROM spend_changes WHERE item_id = ? AND state = 'waiting'", (found["id"],)):
        close_change(conn, change["id"], "dropped", "Not applied: the item was stopped.")
        void_action(conn, change["action_id"], "the item was stopped, so there is nothing to resume or set live.")


# ---- what only the owner decides (each is an approval request until they approve it) ----

def supersede(conn: sqlite3.Connection, kind: str, project_id: int | None, newer: int) -> None:
    for change in db.rows(conn, "SELECT * FROM spend_changes WHERE kind = ? AND state = 'waiting' AND "
                                "project_id IS ?", (kind, project_id)):
        close_change(conn, change["id"], "dropped", f"Replaced by a newer request (action {newer}).")
        void_action(conn, change["action_id"], f"replaced by a newer request (action {newer}).")


def record_change(conn: sqlite3.Connection, kind: str, project_id: int | None, item_id: int | None, payload: dict,
                  made: dict, author: str) -> dict:
    change_id = insert(conn, "spend_changes", {
        "kind": kind, "project_id": project_id, "item_id": item_id, "payload": json.dumps(payload),
        "action_id": made["id"], "asked": request_text(made["title"], made["detail"]), "author": author,
        "created_at": db.now()})
    return change_out(db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (change_id,)))


def change_out(change: dict) -> dict:
    return {**{k: v for k, v in change.items() if k not in ("payload", "asked")},
            "payload": json.loads(change["payload"] or "{}")}


def ask_envelope(conn: sqlite3.Connection, project: dict, launch: float, drawdown: float, author: str,
                 note: str = "", run_id: int | None = None) -> tuple[dict, dict]:
    check_new("approval", "proposed", author, project["agent_mode"])
    launch, drawdown = pounds(launch), pounds(drawdown)
    money_lock({"launch_budget_gbp": launch, "max_drawdown_gbp": drawdown})
    env = envelope(conn, project["id"])
    title = (f"Set {project['name']}'s launch budget to {gbp(launch)} and its maximum drawdown to {gbp(drawdown)}")
    detail = "\n\n".join(line for line in (
        f"**Launch budget:** {gbp(env['launch_budget_gbp'])} now, {gbp(launch)} once approved: the most "
        f"{project['name']} may ever have spent and committed, on ads or anything else.",
        f"**Maximum drawdown:** {gbp(env['max_drawdown_gbp'])} now, {gbp(drawdown)} once approved: spending minus "
        "the revenue it has taken since its budget was first set. Reaching it freezes spending here and asks the "
        "owner to pause everything live.",
        f"This is {config.OWNER_REF}'s decision alone. It takes effect when they approve it, and approving it also lifts a freeze on "
        "this project and accepts where its revenue comes from now. £0 means spending is off.",
        f"**Why:** {note}" if note else "",
    ) if line)
    made = ask_owner(conn, project["id"], title, detail, author, run_id)
    supersede(conn, "envelope", project["id"], made["id"])
    return record_change(conn, "envelope", project["id"], None,
                         {"launch_budget_gbp": launch, "max_drawdown_gbp": drawdown}, made, author), made


def ask_settings(conn: sqlite3.Connection, drawdown: float, monthly: float, author: str, note: str = "",
                 run_id: int | None = None) -> tuple[dict, dict]:
    drawdown, monthly = pounds(drawdown), pounds(monthly)
    money_lock({"portfolio_max_drawdown_gbp": drawdown, "portfolio_monthly_cap_gbp": monthly})
    now = settings(conn)
    title = (f"Set the portfolio's maximum drawdown to {gbp(drawdown)} and its monthly spending cap to {gbp(monthly)}")
    detail = "\n\n".join(line for line in (
        f"**Portfolio maximum drawdown:** {gbp(now['portfolio_max_drawdown_gbp'])} now, {gbp(drawdown)} once "
        "approved: the most all the projects together may be down (only the projects that are down count). "
        "Reaching it freezes all spending.",
        f"**Monthly cap:** {gbp(now['portfolio_monthly_cap_gbp'])} now, {gbp(monthly)} once approved: the most "
        "spent and committed across every project in a calendar month.",
        f"This is {config.OWNER_REF}'s decision alone. It takes effect when they approve it, and approving it also lifts a portfolio "
        "freeze. £0 means spending is off.",
        f"**Why:** {note}" if note else "",
    ) if line)
    made = ask_owner(conn, None, title, detail, author, run_id)
    supersede(conn, "settings", None, made["id"])
    return record_change(conn, "settings", None, None, {"portfolio_max_drawdown_gbp": drawdown,
                                                        "portfolio_monthly_cap_gbp": monthly}, made, author), made


def resume_refusal(conn: sqlite3.Connection, found: dict, today: str | None = None) -> str:
    """Why a paused item cannot carry on now, or '' when it can: what it still claims must fit the headroom."""
    if status(found) != "paused" or found["approved_gbp"] is None:
        return f"only a paused item {config.OWNER_REF} approved can be resumed, and this one is {status(found).replace('_', ' ')}"
    book = ledger(conn, today)
    row = book["projects"][found["project_id"]]
    room = headroom(book, row)
    if room["why"]:
        return room["why"]
    needs = max(0.0, ceiling(found) - found["actual_gbp"])
    if needs > room["gbp"] + PENNY:
        return (f"it still claims {gbp(needs)}, more than the {gbp(room['gbp'])} left under {room['binding_name']} "
                f"({limit_detail(book, row, room['binding'])})")
    return ""


def waiting_change(conn: sqlite3.Connection, kind: str, item_id: int) -> dict | None:
    return db.row(conn, "SELECT * FROM spend_changes WHERE kind = ? AND item_id = ? AND state = 'waiting'",
                  (kind, item_id))


def ask_resume(conn: sqlite3.Connection, found: dict, author: str, note: str = "",
               run_id: int | None = None) -> tuple[dict, dict, bool]:
    """(change, action, new): an existing request for the same item is returned rather than repeated."""
    waiting = waiting_change(conn, "resume", found["id"])
    if waiting:
        return change_out(waiting), shown(action_row(conn, waiting["action_id"])), False
    refusal = resume_refusal(conn, found)
    if refusal:
        raise Refused(409, refusal)
    needs = max(0.0, ceiling(found) - found["actual_gbp"])
    title = (f"Resume #{found['id']} with {found['vendor']} for {found['project_name']}: up to {gbp(needs)} more")
    detail = "\n\n".join(line for line in (
        f"**Item:** #{found['id']} {found['what']} ({found['kind']}, {found['vendor']}).",
        f"**Approved:** {gbp(ceiling(found))}, spent so far {gbp(found['actual_gbp'])}, so resuming lets up to "
        f"{gbp(needs)} more go out. The approved amount does not change.",
        f"**Paused because:** {found['note']}" if found["note"] else "",
        f"Resuming is {config.OWNER_REF}'s decision alone. The headroom is checked again when they approve it.",
        f"**Why:** {note}" if note else "",
    ) if line)
    made = ask_owner(conn, found["project_id"], title, detail, author, run_id)
    return record_change(conn, "resume", found["project_id"], found["id"], {"item_id": found["id"]}, made,
                         author), made, True


def live_refusal(conn: sqlite3.Connection, found: dict, today: str | None = None) -> str:
    """Why a trial cannot be marked live now, or ''."""
    today = today or db.today()
    if status(found) != "approved":
        return (f"only an approved trial that is not live yet can be marked live, and this one is "
                f"{status(found).replace('_', ' ')}")
    if found["ends_on"] and today > found["ends_on"]:
        return f"its window ended on {found['ends_on']}: a new start is a new proposal"
    return ""


def ask_live(conn: sqlite3.Connection, found: dict, author: str, note: str = "",
             run_id: int | None = None) -> tuple[dict, dict, bool]:
    """the owner says they set an approved trial live on the platform: (change, action, new)."""
    waiting = waiting_change(conn, "live", found["id"])
    if waiting:
        return change_out(waiting), shown(action_row(conn, waiting["action_id"])), False
    refusal = live_refusal(conn, found)
    if refusal:
        raise Refused(409, refusal)
    title = (f"Mark trial #{found['id']} live on {found['vendor']} for {found['project_name']}: up to "
             f"{gbp(found['approved_gbp'])}, ending {found['ends_on']}")
    detail = "\n\n".join(line for line in (
        f"**Item:** #{found['id']} {found['what']} ({found['kind']}, {found['vendor']}).",
        f"**Set up as approved:** the platform's own total budget {gbp(found['approved_gbp'])}, daily cap "
        f"{gbp(found.get('daily_cap_gbp'))}, end date {found['ends_on']}"
        + (f", landing URL {found['tracked_url']}" if found.get("tracked_url") else "") + ".",
        f"Only {config.OWNER_REF} marks a trial live. From then on the owner reads it every day and applies the stop rules; each "
        f"change it wants is a task for {config.OWNER_REF}.",
        f"**Note:** {note}" if note else "",
    ) if line)
    made = ask_owner(conn, found["project_id"], title, detail, author, run_id)
    return record_change(conn, "live", found["project_id"], found["id"], {"item_id": found["id"]}, made,
                         author), made, True


# ---- what the pages and the owner read ----

def waiting_for_owner(conn: sqlite3.Connection, project_id: int | None = None, everything: bool = False) -> list[dict]:
    """Spending proposals and owner-only changes whose approval action is still open."""
    out = []
    for found in db.rows(conn, """
            SELECT a.id AS action_id, a.title, a.created_at, a.author, p.slug AS project, s.kind, s.id AS change_id
            FROM spend_changes s JOIN actions a ON a.id = s.action_id LEFT JOIN projects p ON p.id = s.project_id
            WHERE s.state = 'waiting' AND a.status = 'proposed'
              AND (:everything OR (:project IS NULL AND s.project_id IS NULL) OR s.project_id = :project)
            ORDER BY a.id""", {"project": project_id, "everything": int(everything)}):
        out.append({"what": found["kind"], **found})
    for found in db.rows(conn, """
            SELECT a.id AS action_id, a.title, a.created_at, a.author, p.slug AS project, i.id AS item_id
            FROM spend_items i JOIN actions a ON a.id = i.action_id JOIN projects p ON p.id = i.project_id
            WHERE i.approved_gbp IS NULL AND i.rejected_at IS NULL AND i.state != 'stopped' AND a.status = 'proposed'
              AND (:everything OR i.project_id = :project)
            ORDER BY a.id""", {"project": project_id, "everything": int(everything)}):
        out.append({"what": "proposal", **found})
    from . import limits                             # which of the owner's delegated limits each one exceeds
    return sorted(({**r, "limit_why": limits.line(conn, r["action_id"])} for r in out), key=lambda r: r["action_id"])


def trial_brief(found: dict | None, today: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """The open trial as an owner needs it each day. `due_daily`: the owner runs daily while it is set (whatever
    the project's cadence), to record actuals and a reading and apply the stop rules, or to file the review. With
    `conn`, also `visits`: the visits its campaign (`trial-<id>`) brought, from the tracker's analytics."""
    if not found:
        return None
    current = status(found)
    day = None
    if found["starts_on"] and today >= found["starts_on"]:
        day = spend_case.window_days(found["starts_on"], min(today, found["ends_on"] or today)) + 1
    return {"id": found["id"], "status": current, "vendor": found["vendor"], "platform": found.get("platform", ""),
            "what": found["what"], "starts_on": found["starts_on"], "ends_on": found["ends_on"], "day": day,
            "approved_gbp": found["approved_gbp"], "actual_gbp": pounds(found["actual_gbp"]),
            "daily_cap_gbp": found.get("daily_cap_gbp"), "metric": found["metric"],
            "success_threshold": found.get("success_threshold"), "stop_rule": found["stop_rule"],
            "tracked_url": found.get("tracked_url", ""), "utm_campaign": f"trial-{found['id']}",
            "mode": found.get("mode", "manual"), "review_due": review_due(found, today),
            "due_daily": current in ("live", "paused", "stop_requested") or review_due(found, today),
            **({"visits": campaigns.visits(conn, found["project_id"], f"trial-{found['id']}")} if conn else {})}


def project_spend(conn: sqlite3.Connection, project: dict, today: str | None = None) -> dict:
    """One project's envelope, figures, headroom, items and what waits for the owner (GET /api/projects/{slug}/spend)."""
    today = today or db.today()
    book = ledger(conn, today)
    row = project_row(conn, book, project)
    env = row["envelope"]
    room = headroom(book, row)
    logs = history(conn, [i["id"] for i in row["items"]])
    return {
        "project": project["slug"], "name": project["name"], "currency": "GBP",
        "envelope": {"launch_budget_gbp": pounds(env["launch_budget_gbp"]),
                     "max_drawdown_gbp": pounds(env["max_drawdown_gbp"]),
                     "started_at": env["started_at"], "changed_at": env["changed_at"]},
        "spent_gbp": pounds(row["spent"]), "committed_gbp": pounds(row["committed"]),
        "revenue_since_gbp": row["revenue"]["gbp"], "revenue_known": row["revenue"]["known"],
        "revenue_counted": row["revenue"]["counted"], "revenue_why": row["revenue"]["why"],
        "revenue_from": row["revenue"]["from"], "revenue_to": row["revenue"]["to"],
        "drawdown_gbp": pounds(row["drawdown"]),
        "headroom_gbp": room["gbp"], "headroom": room,
        "spending_on": room["spending_on"], "why_not": room["why"],
        "frozen": bool(env["frozen_at"]), "frozen_at": env["frozen_at"], "frozen_why": env["frozen_why"],
        "portfolio_frozen": bool(book["freeze"]),
        "open_trial": trial_brief(open_trial(conn, project["id"]), today, conn),
        "needs_budget": next((item for item in items_out(conn, [i for i in row["items"] if i["state"] == NEEDS_BUDGET],
                                                         logs, today, book)), None),
        "items": items_out(conn, row["items"], logs, today, book),
        "waiting_for_owner": waiting_for_owner(conn, project["id"]),
        "settings": book["settings"],
    }


def portfolio_spend(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Every project with an envelope or an item, the portfolio's totals and caps (GET /api/spend)."""
    from . import spend_trials                       # it reads this module, so it is imported when needed
    book = ledger(conn, today)
    whole, cap = book["portfolio"], book["settings"]
    rows = []
    for row in book["projects"].values():
        room = headroom(book, row)
        env = row["envelope"]
        rows.append({
            "slug": row["slug"], "name": row["name"],
            "launch_budget_gbp": pounds(env["launch_budget_gbp"]), "max_drawdown_gbp": pounds(env["max_drawdown_gbp"]),
            "started_at": env["started_at"],
            "committed_gbp": pounds(row["committed"]), "actual_gbp": pounds(row["spent"]),
            "revenue_since_gbp": row["revenue"]["gbp"], "revenue_known": row["revenue"]["known"],
            "revenue_counted": row["revenue"]["counted"],
            "drawdown_gbp": pounds(row["drawdown"]), "headroom_gbp": room["gbp"], "binding": room["binding"],
            "why_not": room["why"], "frozen": bool(env["frozen_at"]), "frozen_why": env["frozen_why"],
            "live_items": sum(1 for i in row["items"] if status(i) in SPENDING),
            "waiting_items": sum(1 for i in row["items"] if status(i) == "proposed"),
            "needs_budget_items": sum(1 for i in row["items"] if status(i) == NEEDS_BUDGET),
            "needs_budget_gbp": pounds(sum(i["amount_gbp"] for i in row["items"] if status(i) == NEEDS_BUDGET)),
        })
    rows.sort(key=lambda r: (-r["actual_gbp"], -r["committed_gbp"], r["name"].lower()))
    spending_on = cap["portfolio_max_drawdown_gbp"] > 0 and cap["portfolio_monthly_cap_gbp"] > 0
    return {
        "currency": "GBP", "month": book["month"],
        "settings": cap,
        "spending_on": spending_on and not book["freeze"],
        "frozen": bool(book["freeze"]),
        "frozen_at": (book["freeze"] or {}).get("frozen_at"), "frozen_why": (book["freeze"] or {}).get("why", ""),
        "totals": {
            "launch_budget_gbp": pounds(sum(r["launch_budget_gbp"] for r in rows)),
            "actual_gbp": pounds(whole["spent"]), "committed_gbp": pounds(whole["committed"]),
            "spent_month_gbp": pounds(whole["spent_month"]), "revenue_since_gbp": pounds(whole["revenue"]),
            "drawdown_gbp": pounds(whole["drawdown"]),
            "drawdown_left_gbp": pounds(max(0.0, cap["portfolio_max_drawdown_gbp"] - whole["drawdown"]
                                            - whole["committed"])),
            "month_left_gbp": pounds(max(0.0, cap["portfolio_monthly_cap_gbp"] - whole["spent_month"]
                                         - whole["committed"])),
        },
        "projects": rows,
        "needs_budget_gbp": pounds(sum(r["needs_budget_gbp"] for r in rows)),
        "waiting_for_owner": waiting_for_owner(conn, everything=True),
        "trial_reviews": spend_trials.reviews(conn, 10),
        "calibration": spend_trials.calibration(conn),
    }


def owner_summary(conn: sqlite3.Connection, project: dict) -> dict:
    """The spend figures an owner brief carries, with the learning loop: the last 10 trial reviews from every site
    and the calibration of past plans. Settles first and posts any alert itself, because it is called from outside
    this module's endpoints."""
    from . import limits, spend_trials
    for text in settle(conn):
        notify.post(text)
    full = project_spend(conn, project)
    return {key: full[key] for key in ("envelope", "spent_gbp", "committed_gbp", "drawdown_gbp", "headroom_gbp",
                                       "spending_on", "why_not", "frozen", "frozen_why", "portfolio_frozen")} | {
        "limits": limits.brief(conn),                # what is approved at once, without the owner, and what waits for them
        "needs_budget": brief_waiting(full["needs_budget"]),
        "live_items": [i for i in full["items"] if i["status"] in (*SPENDING, "paused")],
        "live_trial": full["open_trial"],
        "waiting_for_owner": len(full["waiting_for_owner"]),
        "trial_reviews": spend_trials.reviews(conn, 10),
        "calibration": spend_trials.calibration(conn)["lines"],
        "more": f"GET /api/projects/{project['slug']}/spend"}


def brief_waiting(found: dict | None) -> dict | None:
    """The site's proposal waiting for a budget, short, for an owner brief."""
    if not found:
        return None
    return {key: found[key] for key in ("id", "vendor", "what", "amount_gbp", "starts_on", "ends_on", "budget_short",
                                        "window_passed", "panel_id", "created_at")}


# ---- what the owner brief reads (app/logic/owner.py, `spend_hook`) ----

def trial_reviews(conn: sqlite3.Connection, limit: int = 10) -> list[dict]:
    """The newest trial reviews across every site, as GET /api/spend/reviews answers them."""
    from . import spend_trials
    return spend_trials.reviews(conn, limit)


def calibration(conn: sqlite3.Connection) -> dict:
    """How past plans compared with what happened, as GET /api/spend/calibration answers it."""
    from . import spend_trials
    return spend_trials.calibration(conn)


def live_trial_project_ids(conn: sqlite3.Connection) -> set[int]:
    """The projects whose open trial makes the owner due daily, whatever its cadence: live, paused or stopping, or
    its review is due (`trial_brief`'s `due_daily`). Settles first, as `owner_summary` does, so a trial the owner has just
    set live counts at once."""
    today = db.today()
    for text in settle(conn, today):
        notify.post(text)
    out = set()
    for found in db.rows(conn, "SELECT DISTINCT project_id FROM spend_items"):
        brief = trial_brief(open_trial(conn, found["project_id"]), today)
        if brief and brief["due_daily"]:
            out.add(found["project_id"])
    return out


# ---- the Spend page (#/spend) ----

GROUPS = (
    ("needs_budget", "Needs a budget", (NEEDS_BUDGET,)),
    ("waiting", "Waiting for approval", ("proposed",)),
    ("live", "Live", ("approved", "live", "paused", "stop_requested")),
    ("review", "In review", ()),                     # ran, stopped or at its last day, review not filed yet
    ("closed", "Closed", ("closed", "stopped", "rejected", SUPERSEDED)),
)


def group_of(found: dict, today: str) -> str:
    current = status(found)
    if needs_review(found) and (current == "stopped" or review_due(found, today)):
        return "review"
    return next(key for key, _, statuses in GROUPS if current in statuses or key == "closed")


def page(conn: sqlite3.Connection, project_id: int | None = None, today: str | None = None) -> dict:
    """GET /api/spend/items: every site's spend items, newest first, grouped by where they stand (needs a budget,
    waiting for approval, live, in review, closed), each with its business case, its model panel and its site's
    envelope and headroom; plus the portfolio's totals and caps."""
    today = today or db.today()
    whole = portfolio_spend(conn, today)
    book = ledger(conn, today)
    every = items(conn, project_id)
    logs = history(conn, [i["id"] for i in every])
    sites = {}
    for found in every:
        if found["project_id"] in sites:
            continue
        row = book["projects"].get(found["project_id"])
        room = headroom(book, row)
        env = row["envelope"]
        sites[found["project_id"]] = {
            "project": found["project"], "name": found["project_name"], "agent_name": identity.for_site(
                found["project_name"]),
            "launch_budget_gbp": pounds(env["launch_budget_gbp"]), "max_drawdown_gbp": pounds(env["max_drawdown_gbp"]),
            "spent_gbp": pounds(row["spent"]), "committed_gbp": pounds(row["committed"]),
            "drawdown_gbp": pounds(row["drawdown"]), "headroom_gbp": room["gbp"], "binding": room["binding"],
            "binding_name": room["binding_name"], "spending_on": room["spending_on"], "why_not": room["why"],
            "frozen": bool(env["frozen_at"])}
    shown = items_out(conn, every, logs, today, book)
    groups = []
    for key, label, _ in GROUPS:
        mine = [{**out, "site": sites[found["project_id"]]} for found, out in zip(every, shown)
                if group_of(found, today) == key]
        groups.append({"key": key, "label": label, "count": len(mine), "items": mine})
    return {"today": today, "currency": "GBP", "groups": groups, "count": len(every),
            "portfolio": {key: whole[key] for key in ("month", "settings", "spending_on", "frozen", "frozen_why",
                                                      "totals", "needs_budget_gbp", "projects", "waiting_for_owner")},
            "key_configured": bool(config.OWNER_KEY)}


def one(conn: sqlite3.Connection, item_id: int, today: str | None = None) -> dict:
    """GET /api/spend/{id}: one item as the Spend page shows it, with its group and its site's figures."""
    today = today or db.today()
    found = item(conn, item_id)
    whole = page(conn, found["project_id"], today)
    for group in whole["groups"]:
        for entry in group["items"]:
            if entry["id"] == item_id:
                return {**entry, "group": group["key"], "group_label": group["label"],
                        "key_configured": whole["key_configured"]}
    raise LookupError(item_id)
