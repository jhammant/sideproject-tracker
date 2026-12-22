"""Gaffer, the growth agent: the rules it works under (enforced here, not just written down), and its brief."""
import math
import re
import sqlite3

from .. import access, config, db
from . import catalogue, growth, identity, portfolio as portfolio_logic, sessions

# What each status may move to through PATCH. Approving and rejecting have their own endpoints.
MOVES = {
    "proposed": {"running", "done", "failed"},
    "approved": {"running", "done", "failed"},
    "running": {"done", "failed"},
    "failed": {"running", "proposed"},
    "done": set(),
    "rejected": set(),
}
NEEDS_APPROVAL_FIRST = {"running", "done"}

# The short form of docs/GROWTH.md, which is the rule book (it is served whole as `rule_book`, see `rules()`).
# tests/test_api_review_fixes.py checks that every heading of its approval list appears in `needs_approval`.
RULES = {
    "mode": "full auto",
    "summary": (f"You may change, merge, deploy and submit on your own. Anything said in {config.OWNER_REF}'s name, money, prices, "
                "deleting or migrating data, new accounts, licences and legal text, making a private repository "
                f"public, and reversing a decision {config.OWNER_REF} made all wait for their approval. Log everything you do or "
                "want to do as an action. When a rule here and a project's own CLAUDE.md, RUNBOOK or STATE.md "
                "disagree, the project's file wins."),
    "may_do_without_asking": [
        "Audit: fetch public pages of tracked hosts, read repositories and the analytics you have access to",
        "Fix the automatic patterns: HTTPS redirects, the a.js tag, favicon, title and description, share image, "
        "canonical tag, JSON-LD, robots.txt, sitemap, ads.txt, cross links, an email form",
        "Fix repository basics: description, topics, Website field, a README's first screen, a tagged release",
        "Submit a site to search engines (Search Console, Bing, IndexNow) and to free directories and registries "
        "where nothing is posted as a comment",
        "Build growth changes, and open and merge your own pull requests when the project's tests and linters pass",
        "Deploy through the project's own documented path, and only that path (see deploys)",
        "Create and move tasks, write notes, log experiments and their results, set pattern states with evidence",
    ],
    "needs_approval": [
        "Anything posted, sent or published in their name: Product Hunt, Hacker News, Reddit, LinkedIn, X, forum "
        "posts, emails, direct messages, an App Store submission, and pull requests, issues or comments on "
        "repositories they do not own",
        "Any mailing to a list of users or subscribers, however small",
        "Spending money: paid listings, ads, a new domain, a paid plan or API tier, anything that raises a bill",
        "Prices: a new or changed price, a new paid plan, a fee shown to users, turning live payments on",
        "Deleting or migrating data: user records, production tables, a repository, a site, DNS records",
        "New accounts in their name, affiliate and ad-network sign-ups, and the AdSense \"I confirm I have fixed "
        "the issues\" box",
        "Licences, legal text and claims: choosing a licence, the first privacy or terms pages, any statement "
        "about users, customers or results that is not measured",
        "Making a private repository public, and any change to a project with agent_mode 'propose'",
        f"Reversing a decision {config.OWNER_REF} made: if their notes or a project's STATE.md record a choice, propose the change",
    ],
    "never": [
        "Touch work that is not a side project (a day job, home infrastructure): it is not tracked here",
        "Mark an approval action running or done before it is approved (the API answers 409)",
        "Change the title, detail or kind of an action after it was approved or rejected (the API answers 409): "
        f"the approval covers the text {config.OWNER_REF} saw. Move it back to 'proposed' to redraft it, or propose a new action",
        "Act on a project whose agent_mode is 'off' (the API answers 403)",
        "Invent a number, or write a secret into a file, an action, a note or a log",
    ],
    "deploys": [
        "Use the path the project documents and nothing else. If there is no documented path, ask",
        "A project with a RUNBOOK or deploy.sh: that, from a clean checkout of main. A schema change that alters "
        f"existing tables is planned with {config.OWNER_REF}, never shipped by the agent",
        "GitHub Pages: merge to the publishing branch",
        "After every deploy: fetch the changed page from outside, check it answers 200 with the change in it, and "
        "check the site's health did not drop. If it did, roll back first and investigate second",
    ],
    "limits_per_run": "Change at most three projects, deploy each at most once, start at most one experiment per "
                      "project. A run that only measures and reports is a good run.",
    "agent_mode": {
        "auto": "The rules above apply.",
        "propose": "Every action needs approval: the API treats your actions as risk 'approval'.",
        "off": "Do nothing here. The API rejects your actions with 403.",
    },
    "protocol": [
        "POST /api/agent/runs when you start; keep the id.",
        "GET /api/agent/brief is the compact brief: the projects to work on next in full, one line for each of the "
        "others. GET /api/agent/brief?project={slug} gives any one project in full; status, kind, priority and "
        "limit narrow the list.",
        "Before acting, POST /api/actions with status 'running' (risk 'auto'), then PATCH it to 'done' or 'failed' "
        "with what happened in `result` and a link in `evidence_url`.",
        "For anything that needs approval, POST /api/actions with risk 'approval' and status 'proposed', with the "
        "full draft in `detail`. Check GET /api/actions?status=approved on your next run and carry those out "
        "exactly as approved.",
        "PATCH /api/agent/runs/{id} with `ok` and a short `summary` when you finish. The site posts that summary "
        "to Discord.",
    ],
}
EARNING_MODELS = ("ads", "subscriptions", "one-off", "affiliate")
PAID_MODELS = ("subscriptions", "one-off")          # a customer pays: listed ahead of ad revenue in the brief
RULE_BOOK = config.ROOT / "docs" / "GROWTH.md"
APPROVED_TEXT = ("title", "detail", "kind")     # what an approval covers


def rules(book: bool = True) -> dict:
    """RULES plus the whole rule book (docs/GROWTH.md) when the file is there. With `book=False` the rule book is
    replaced by where to read it: the compact and one-project briefs, because every run reads GET /api/agent/rules
    first and the book (about 25 kB) would push the compact brief past its 60 kB budget."""
    if not book:
        return {"name": identity.NAME, **RULES, "rule_book": "GET /api/agent/rules"}
    try:
        text = RULE_BOOK.read_text(encoding="utf-8")
    except OSError:
        text = ""
    return {"name": identity.NAME, **RULES, "rule_book": text}


# ---- what the agent may spend, and on which projects ----

def week_start(today: str) -> str:
    """The Monday of the week `today` is in: budgets run Monday to Sunday (UTC)."""
    from datetime import date, timedelta
    day = date.fromisoformat(today)
    return (day - timedelta(days=day.weekday())).isoformat()


# A run's cost_usd is its priced subtotal. Mixed runs keep that subtotal for budgeting.
UNKNOWN_CALL = "EXISTS (SELECT 1 FROM agent_calls c WHERE c.run_id = r.id AND c.cost_usd IS NULL)"


def budget(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Weekly headroom includes priced costs and all outstanding call estimates, even after a crash."""
    from .util import get_setting

    saved = get_setting(conn, "agent_budget", {})
    valid = isinstance(saved, dict) and all(
        value is None or type(value) in (int, float) and 0 < value <= 100_000
        for value in (saved.get("weekly_usd"), saved.get("per_run_usd")))
    weekly = saved.get("weekly_usd") if valid else None
    per_run = saved.get("per_run_usd") if valid else None
    since = week_start(today or db.today())
    found = db.row(conn, f"""
        SELECT COUNT(*) AS runs, COALESCE(SUM(cost_usd), 0) AS spent, COALESCE(SUM(turns), 0) AS turns,
               SUM((cost_usd IS NULL AND finished_at IS NOT NULL) OR {UNKNOWN_CALL}) AS unpriced
        FROM agent_runs r WHERE started_at >= ? AND skipped = 0""", (since,))
    spent = round(found["spent"], 6)
    held = conn.execute("SELECT COALESCE(SUM(estimate_usd),0) FROM agent_calls WHERE settled_at IS NULL").fetchone()[0]
    remaining = None if weekly is None else max(0.0, round(weekly - spent - held, 6))
    why = ""
    if not math.isfinite(spent) or not math.isfinite(held):
        why = "recorded model charges or reservations overflowed"
        remaining = 0.0
        spent = spent if math.isfinite(spent) else None
        held = held if math.isfinite(held) else None
    elif not valid:
        why = "budget policy is unreadable"
    elif weekly is None and per_run is None:
        why = "set a budget on the Gaffer page"
    elif remaining == 0:
        why = f"this week's budget of ${weekly:,.2f} is spent or held (${spent:,.2f} spent, ${held:,.2f} held)"
    return {"weekly_usd": weekly, "per_run_usd": per_run, "week_from": since, "spent_week_usd": spent,
            "runs_week": found["runs"], "turns_week": found["turns"], "unpriced_runs": found["unpriced"] or 0,
            "remaining_usd": remaining, "held_usd": round(held, 6) if held is not None else None, "allowed": not why, "why": why,
            "allow_unpriced": get_setting(conn, "agent_allow_unpriced", False) is True}


def engine_refusal(conn, policy: dict, engine: str, model: str) -> str:
    """A custom model or one that previously returned no price requires the unpriced-engine opt-in."""
    if policy["allow_unpriced"] or engine == "deepseek":
        return ""
    if engine == "claude" and re.fullmatch(r"(?:opus|sonnet|haiku|claude-(?:opus|sonnet|haiku)-[0-9.-]+)", model):
        missing_price = db.row(conn, "SELECT id FROM agent_calls WHERE engine=? AND model=? "
                                     "AND settled_at IS NOT NULL AND cost_usd IS NULL LIMIT 1", (engine, model))
        if not missing_price:
            return ""
    return f"{engine} ({model}) has no known USD price: enable unpriced engines on the Gaffer page"


def call_budget(conn, run: dict, run_limit: float | None = None) -> dict:
    """Headroom for a call in this run. Its site-owner reservation belongs to it."""
    from . import owner
    policy = budget(conn)
    held = conn.execute("SELECT COALESCE(SUM(estimate_usd),0) FROM agent_calls "
                        "WHERE run_id=? AND settled_at IS NULL", (run["id"],)).fetchone()[0]
    caps = [cap for cap in (run_limit, policy["per_run_usd"]) if cap is not None]
    left = [max(0, round(min(caps) - (run["cost_usd"] or 0) - held, 6))] if caps else []
    if policy["remaining_usd"] is not None:
        left.append(policy["remaining_usd"])
    project = None
    if run["project_id"]:
        found = db.row(conn, "SELECT * FROM projects WHERE id=?", (run["project_id"],))
        project = found["slug"]
        if policy["allowed"] and (why := owner_run_refusal(conn, found)):      # switched off or out of scope mid-run
            policy = {**policy, "allowed": False, "why": why}
        stage = owner.settings(conn, run["project_id"])["stage"]
        left.append(owner.budget(conn, run["project_id"], stage, current_run=run["id"])["remaining_usd"])
    return {**policy, "owner_project": project, "call_remaining_usd": min(left) if left else None}



def focus(conn: sqlite3.Connection) -> str:
    """'earning': the agent works only on projects that earn or are built to. 'all': on every project."""
    from .util import get_setting
    return "earning" if get_setting(conn, "agent_scope", "all") == "earning" else "all"


def in_scope(conn: sqlite3.Connection, project: dict | None) -> bool:
    """Every project when the scope is 'all'; otherwise those that earn, and two that need not yet:
    - an idea project while a demand radar validation test that the owner started (Test this is theirs, from the
      console) is open: its £25 trial goes through the spend path before it has a revenue model, which is the owner's
      to choose. The idea project is made with agent mode 'propose', so what Gaffer files there waits for the owner;
    - a project with a spend trial the owner approved, until that trial is reviewed (or stopped before it ran): money
      may be going out, so it is still read, stopped and reviewed when the test closes or the scope narrows first."""
    if project is None or focus(conn) == "all" or project.get("revenue_model") in EARNING_MODELS:
        return True
    if not project.get("id"):
        return False
    if db.row(conn, """SELECT 1 AS open FROM demand_tests WHERE project_id = ? AND author = 'owner'
                       AND status IN ('building', 'running')""", (project["id"],)):
        return True
    from . import spend                              # it reads this module, so it is imported when needed
    return spend.unfinished_trial(conn, project["id"])


def check_scope(conn: sqlite3.Connection, project: dict | None, author: str) -> None:
    if author == "agent" and not in_scope(conn, project):
        raise Refused(403, "outside the agent's scope: it only works on projects that earn (ads, subscriptions, "
                           f"one-off or affiliate). {config.OWNER_REF} can widen the scope on the Agent page")


def owner_run_refusal(conn: sqlite3.Connection, project: dict) -> str:
    """Why no model money may go to this project's own run now, or ''. An owner run is always the agent's work,
    whichever credential asks for it. 'propose' is no reason: such a run can still read and propose."""
    try:
        check_agent(conn, project, proposal=True)
    except Refused as refused:
        return refused.message
    return ""


def check_write_id(conn: sqlite3.Connection, project_id: int | None, *, proposal: bool = False) -> None:
    if project_id is not None and access.actor.get() == "gaffer":
        check_write(conn, db.row(conn, "SELECT * FROM projects WHERE id = ?", (project_id,)), proposal=proposal)


def can_write_id(conn: sqlite3.Connection, project_id: int | None) -> bool:
    """For batch reports, skip only the entries refused by the ordinary project check."""
    try:
        check_write_id(conn, project_id)
    except Refused as error:
        if error.status != 403:
            raise
        return False
    return True


def check_write(conn: sqlite3.Connection, project: dict | None, *, proposal: bool = False,
                any_scope: bool = False) -> None:
    """Apply the current project mode and scope to every ordinary agent write."""
    if access.actor.get() == "gaffer":
        check_agent(conn, project, proposal=proposal, any_scope=any_scope)


def check_agent(conn: sqlite3.Connection, project: dict | None, *, proposal: bool = False,
                any_scope: bool = False) -> None:
    """May the agent write here, whoever is asking? `proposal`: the operator still decides what the write supports,
    or already approved it (running an approved spend trial), so a project in 'propose' mode accepts it. `any_scope`:
    the write closes work the operator approved, so it is accepted after the project has left the scope."""
    if project is None:
        return
    if not any_scope:
        check_scope(conn, project, "agent")
    if project["agent_mode"] == "propose" and not proposal:
        raise Refused(403, "this project requires approval: submit a proposed action instead")
    if project["agent_mode"] == "off":
        raise Refused(403, "the agent is switched off for this project (agent_mode is 'off')")


class Refused(Exception):
    """A rule says no. `status` is the HTTP status to answer with (403 or 409)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def effective_risk(risk: str, author: str, agent_mode: str | None) -> str:
    """In a 'propose' project every agent action needs approval, whatever it asked for."""
    return "approval" if author == "agent" and agent_mode == "propose" else risk


def was_approved(action: dict) -> bool:
    """Only the approve and reject endpoints set decided_at, and a rejection is final."""
    return bool(action.get("decided_at")) and action.get("status") != "rejected"


def check_new(risk: str, status: str, author: str, agent_mode: str | None) -> str:
    """The risk to store for a new action. Raises Refused when the rules forbid creating it."""
    if author == "agent" and agent_mode == "off":
        raise Refused(403, "the agent is switched off for this project (agent_mode is 'off')")
    risk = effective_risk(risk, author, agent_mode)
    if risk == "approval" and status in NEEDS_APPROVAL_FIRST:
        raise Refused(409, f"an action that needs approval cannot start as '{status}': create it as 'proposed'")
    return risk


def check_change(action: dict, new_status: str | None, new_risk: str | None, agent_mode: str | None,
                 edits: dict | None = None) -> str:
    """The risk to store after a PATCH. Raises Refused when the move is not allowed.

    `edits` is what the PATCH sent of APPROVED_TEXT. Once the owner has decided on an action that needs approval, the
    decision covers that text: it can only change again by moving the action back to 'proposed', which also
    drops the approval (see `clears_decision`)."""
    current = action["status"]
    moving = new_status is not None and new_status != current
    risk = effective_risk(action["risk"], action["author"], agent_mode)
    if new_risk is not None and new_risk != action["risk"]:
        if new_risk == "auto":
            raise Refused(409, "risk cannot be lowered from 'approval': approve the action instead")
        if current != "proposed":
            raise Refused(409, "risk can only be raised while the action is still proposed")
        risk = "approval"
    rewritten = sorted(k for k, v in (edits or {}).items() if k in APPROVED_TEXT and v != action.get(k))
    if rewritten and risk == "approval" and action.get("decided_at") and new_status != "proposed":
        decided = "rejected" if current == "rejected" else "approved"
        raise Refused(409, f"this action was {decided} as written, so its {', '.join(rewritten)} cannot change: "
                           "move it back to 'proposed' to redraft it, or propose a new action")
    if not moving:
        return risk
    if new_status not in MOVES[current]:
        raise Refused(409, f"an action that is '{current}' cannot move to '{new_status}'")
    if new_status in NEEDS_APPROVAL_FIRST:
        if action["author"] == "agent" and agent_mode == "off":
            raise Refused(403, "the agent is switched off for this project (agent_mode is 'off')")
        if risk == "approval" and not was_approved(action):
            raise Refused(409, f"this action needs approval before it can be '{new_status}'")
    return risk


def clears_decision(action: dict, new_status: str | None) -> bool:
    """Going back to 'proposed' is asking again: an earlier approval does not carry over."""
    return new_status == "proposed" and action["status"] != "proposed"


def check_decision(action: dict, decision: str) -> None:
    allowed = {"approve": {"proposed"}, "reject": {"proposed", "approved"}}[decision]
    if action["status"] not in allowed:
        raise Refused(409, f"an action that is '{action['status']}' cannot be {decision.rstrip('e')}ed")


# ---- reads ----

# The risk the server enforces, not just the one stored: an agent action in a 'propose' project needs approval.
NEEDS_APPROVAL_SQL = portfolio_logic.NEEDS_APPROVAL_SQL
SETTLED = ("done", "rejected")       # history: shown with the risk it was logged under


def shown(found: dict) -> dict:
    """An action as the API returns it: `risk` is the effective one while the action can still move, and
    `open_in_claude` is the link for one waiting for the owner (logic/sessions.py; null for the rest)."""
    out = {k: v for k, v in found.items() if k not in ("project_agent_mode", "project_local_path")
           and not k.startswith("live_")}
    if found["status"] not in SETTLED:
        out["risk"] = effective_risk(found["risk"], found["author"], found.get("project_agent_mode"))
    out["open_in_claude"] = sessions.for_action(out, found.get("project_local_path"), sessions.live_from_row(found))
    return out


def actions(conn: sqlite3.Connection, status: str | None = None, project_id: int | None = None,
            run_id: int | None = None, limit: int = 200) -> list[dict]:
    found = db.rows(conn, f"""
        SELECT a.*, p.slug AS project, p.name AS project_name, p.agent_mode AS project_agent_mode,
               p.local_path AS project_local_path, {sessions.LIVE_COLUMNS}
        FROM actions a LEFT JOIN projects p ON p.id = a.project_id {sessions.LIVE_ACTION_JOIN}
        WHERE (:status IS NULL OR a.status = :status)
          AND (:project IS NULL OR a.project_id = :project)
          AND (:run IS NULL OR a.run_id = :run)
        ORDER BY a.created_at DESC, a.id DESC LIMIT :limit""",
                    {"status": status, "project": project_id, "run": run_id, "limit": limit})
    return [shown(a) for a in found]


def action(conn: sqlite3.Connection, action_id: int) -> dict | None:
    """One action exactly as stored, with its project's agent_mode (for the rule checks). `shown` is the API form."""
    return db.row(conn, f"""
        SELECT a.*, p.slug AS project, p.name AS project_name, p.agent_mode AS project_agent_mode,
               p.local_path AS project_local_path, {sessions.LIVE_COLUMNS}
        FROM actions a LEFT JOIN projects p ON p.id = a.project_id {sessions.LIVE_ACTION_JOIN}
        WHERE a.id = ?""", (action_id,))


def runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    found = db.rows(conn, f"""
        SELECT r.*, {UNKNOWN_CALL} AS cost_unknown, (SELECT slug FROM projects WHERE id = r.project_id) AS project,
               (SELECT name FROM projects WHERE id = r.project_id) AS project_name, COUNT(a.id) AS actions,
               SUM(CASE WHEN a.status = 'done' THEN 1 ELSE 0 END) AS actions_done,
               SUM(CASE WHEN a.status = 'proposed' AND {NEEDS_APPROVAL_SQL} THEN 1 ELSE 0 END) AS actions_waiting
        FROM agent_runs r LEFT JOIN actions a ON a.run_id = r.id LEFT JOIN projects p ON p.id = a.project_id
        GROUP BY r.id ORDER BY r.started_at DESC, r.id DESC LIMIT ?""", (limit,))
    return [run_out(r) for r in found]


def run(conn: sqlite3.Connection, run_id: int) -> dict | None:
    return next((r for r in runs(conn, 100_000) if r["id"] == run_id), None)


def run_out(found: dict) -> dict:
    """A run as the API returns it, with `agent_name`: "Gaffer", or "Gaffer · <Site>" for a site's owner run."""
    out = dict(found)
    out["skipped"] = bool(out.get("skipped"))
    out["cost_unknown"] = bool(out.get("cost_unknown") or out.get("cost_usd") is None)
    out["ok"] = None if out["ok"] is None else bool(out["ok"])
    if "project_name" not in out and out.get("project_id"):
        out["project_name"] = None
    out["agent_name"] = identity.for_site(out.get("project_name"))
    for key in ("actions_done", "actions_waiting"):
        if key in out:
            out[key] = out[key] or 0
    return out


BRIEF_FIELDS = (
    "slug", "name", "kind", "category", "status", "priority", "agent_mode", "tagline", "description", "url", "repo", "local_path",
    "hosting", "revenue_model", "tags", "launched_on", "north_star", "north_star_target", "north_star_current",
    "primary_host", "hosts_down", "measured", "visitors_source", "traffic_days", "visitors_7d", "visitors_prev_7d", "visitors_change_pct", "visitors_30d",
    "views_7d", "views_30d", "visitors_series", "revenue_30d", "stars", "uptime_7d", "response_ms", "cert_days",
    "last_push", "days_since_push", "monthly_cost",
)


def group(found: list[dict], key: str = "project_id") -> dict:
    out: dict = {}
    for r in found:
        out.setdefault(r[key], []).append(r)
    return out


BRIEF_LIMIT = 12                       # projects given as working rows by default
WORKABLE = ("live", "building")        # docs/GROWTH.md: skip a project that is off, paused or retired
TASK_FIELDS = ("id", "title", "detail", "lane", "kind", "owner", "priority", "due")
EXPERIMENT_FIELDS = ("id", "title", "hypothesis", "change", "channel", "metric", "baseline", "target", "status",
                     "impact", "confidence", "ease", "score", "started")
WORKING_FIELDS = (                     # a project's line of numbers in the compact brief
    "slug", "name", "kind", "category", "status", "priority", "agent_mode", "tagline", "url", "repo", "hosting", "revenue_model",
    "north_star", "north_star_target", "north_star_current", "primary_host", "hosts_down", "measured",
    "visitors_source", "traffic_days", "visitors_7d", "visitors_prev_7d", "visitors_change_pct", "visitors_30d",
    "revenue_30d", "stars", "uptime_7d", "cert_days", "last_push", "days_since_push",
)
TOP_IDEAS = 3
ONE_PROJECT = "/api/agent/brief?project={slug}"


ROLLOUTS_IN_BRIEF = 8                  # patterns listed in the compact brief, each with at most this many projects
ROLLOUT_PROJECTS = 25


def revenue_brief(conn: sqlite3.Connection, today: str) -> dict:
    """The target everything is for: monthly revenue, where it stands, and which money feeds are not answering."""
    from . import revenue
    head = revenue.headline(conn, today)
    return {**head, "page": "GET /api/revenue (by site, family and source)"}


def details_brief(conn: sqlite3.Connection, project: str | None, earning_only: bool = False) -> dict:
    from . import profile
    found = profile.gaps(conn, limit=200 if project else 12, project=project, earning_only=earning_only)
    return {"projects_with_gaps": found["projects_with_gaps"], "missing_total": found["missing_total"],
            "next": [{"slug": r["slug"], "missing": r["missing"]} for r in found["projects"]],
            "more": "GET /api/agent/details?limit=40 (what is known about each, and what each detail means)"}


def rollouts_brief(portfolio: dict, project: str | None, compact: bool, earning_only: bool = False) -> list[dict]:
    """Patterns to roll out across every live project (analytics first). In the compact brief: the first few,
    with the projects still missing each."""
    found = [r for r in growth.rollouts(portfolio, earning_only=earning_only) if r["missing"] or r["not_checked"]]
    if project:
        return [{"key": r["key"], "label": r["label"]} for r in found if any(m["slug"] == project for m in r["missing"])]
    if not compact:
        return found
    return [{"key": r["key"], "label": r["label"], "auto": r["auto"], "applies": r["applies"], "have": r["have"],
             "missing": [m["slug"] for m in r["missing"][:ROLLOUT_PROJECTS]],
             "missing_more": max(0, len(r["missing"]) - ROLLOUT_PROJECTS), "not_checked": len(r["not_checked"])}
            for r in found[:ROLLOUTS_IN_BRIEF]]


def work_order(p: dict) -> tuple:
    """docs/GROWTH.md, "Choosing what to work on": the projects that earn (or are built to) first, because the
    target is revenue; then priority 1 first, then the lowest health score."""
    score = p["health"]["score"]
    # paying customers first, then ad sites, then the rest
    sells = p["revenue_model"] in PAID_MODELS or "paid-plan" in (p.get("tags") or [])
    rank = 0 if sells else 1 if p["revenue_model"] in EARNING_MODELS else 2
    return (rank, p["priority"], score if score is not None else 101, p["name"].lower())


def brief(conn: sqlite3.Connection, today: str | None = None, *, project: str | None = None,
          status: str | None = None, kind: str | None = None, priority: int | None = None,
          limit: int = BRIEF_LIMIT, full: bool = False) -> dict:
    """What the agent needs to decide what to do next, in a size it can read. Three forms, one shape:

    - compact (the default): the rules; the first `limit` projects in working order among those the agent may
      work on (live or building, agent not off) as working rows: numbers, health, pattern gaps by key, goals,
      tasks and the top ideas by title; one short line for every other project it may work on; just the slugs of
      the paused and switched-off ones. `status`, `kind` and `priority` (at most N) narrow all of it.
    - one project (`project=slug`): that project with everything (ideas with their hypothesis and change, each
      gap's label, recent actions), the why and how of the patterns that apply to it, and its playbook.
    - full (`full=true`): every project with everything, as one document of several hundred KB.
    """
    portfolio = portfolio_logic.load(conn, today)
    cat = portfolio["catalogue"]
    by_key = {p["key"]: p for p in cat["patterns"]}
    goals = group(db.rows(conn, "SELECT * FROM goals WHERE status = 'open' ORDER BY due IS NULL, due, id"))
    tasks = group(portfolio["open_tasks"])
    experiments = group(growth.experiments_with_projects(conn, "WHERE e.status IN ('idea', 'running')"))
    recent = group(db.rows(conn, """
        SELECT id, project_id, run_id, title, kind, risk, status, result, evidence_url, author, created_at, done_at
        FROM (SELECT a.*, ROW_NUMBER() OVER (PARTITION BY a.project_id ORDER BY a.created_at DESC, a.id DESC) AS n
              FROM actions a) WHERE n <= 10 ORDER BY created_at DESC, id DESC"""))

    def host_rows(p: dict) -> list[dict]:
        return [{"host": h["host"], "is_primary": h["is_primary"], "probe": h["probe"],
                 "up": h["status"]["ok"] if h["status"] else None,
                 "cert_days": h["status"]["cert_days"] if h["status"] else None} for h in p["hosts"]]

    def goal_rows(p: dict) -> list[dict]:
        return [{k: g[k] for k in ("id", "title", "metric", "baseline", "target", "due")} for g in goals.get(p["id"], [])]

    def in_full(p: dict) -> dict:
        row = {key: p[key] for key in BRIEF_FIELDS}
        row["hosts"] = host_rows(p)
        row["health"] = {key: p["health"][key] for key in ("score", "grade", "reasons")}
        # No `how` here: it is the same text for every project, and repeating it made the brief four times the
        # size (2 MB at 160 projects). Look a gap up by `key` in the top-level `patterns`.
        row["pattern_gaps"] = [{"key": key, "label": by_key[key]["label"], "group": by_key[key]["group"],
                                "state": p["patterns"]["states"][key], "auto": by_key[key]["auto"]}
                               for key in p["patterns"]["gaps"]]
        row["patterns_in_place"] = [k for k, s in p["patterns"]["states"].items() if s == "yes"]
        row["goals"] = goal_rows(p)
        row["tasks"] = [{k: t[k] for k in TASK_FIELDS} for t in tasks.get(p["id"], [])]
        row["experiments"] = [{k: e[k] for k in EXPERIMENT_FIELDS} for e in experiments.get(p["id"], [])]
        row["recent_actions"] = [{k: v for k, v in a.items() if k != "project_id"} for a in recent.get(p["id"], [])]
        row["playbook"] = (catalogue.playbook_for(cat, p["kind"]) or {}).get("title")
        return row

    def working(p: dict) -> dict:
        """Enough to choose what to do; `project=slug` has the rest."""
        states = p["patterns"]["states"]
        mine = experiments.get(p["id"], [])
        ideas = sorted((e for e in mine if e["status"] == "idea"), key=lambda e: (-e["score"], e["id"]))
        row = {key: p[key] for key in WORKING_FIELDS}
        row["hosts"] = [h["host"] for h in p["hosts"]]
        row["health"] = {key: p["health"][key] for key in ("score", "grade", "reasons")}
        row["gaps_missing"] = [k for k in p["patterns"]["gaps"] if states[k] == "no"]
        row["gaps_not_checked"] = [k for k in p["patterns"]["gaps"] if states[k] == "unknown"]
        row["goals"] = goal_rows(p)
        row["tasks"] = [{k: t[k] for k in TASK_FIELDS if k != "detail"} for t in tasks.get(p["id"], [])]
        row["running"] = [{k: e[k] for k in ("id", "title", "metric", "started")} for e in mine if e["status"] == "running"]
        row["top_ideas"] = [{k: e[k] for k in ("id", "title", "channel", "metric", "score")} for e in ideas[:TOP_IDEAS]]
        row["ideas"] = len(ideas)
        row["last_action"] = next(({k: a[k] for k in ("id", "title", "status", "created_at")}
                                   for a in recent.get(p["id"], [])), None)
        row["more"] = ONE_PROJECT.format(slug=p["slug"])
        return row

    def one_line(p: dict) -> dict:
        line = {"slug": p["slug"], "kind": p["kind"], "status": p["status"], "priority": p["priority"],
                "health": p["health"]["score"], "gaps": len(p["patterns"]["gaps"]), "tasks": p["open_tasks"],
                "ideas": sum(1 for e in experiments.get(p["id"], []) if e["status"] == "idea")}
        if p["visitors_7d"] is not None:
            line["visitors_7d"] = p["visitors_7d"]
        return line

    earning_only = focus(conn) == "earning"
    out_of_scope = 0
    matching = [p for p in portfolio["projects"] if p["status"] != "retired" or p["slug"] == project]
    if earning_only and not project:
        kept = [p for p in matching if p["revenue_model"] in EARNING_MODELS]
        out_of_scope, matching = len(matching) - len(kept), kept
    skipped = {"paused": [], "agent_off": []}
    if project:
        chosen, rest = [p for p in matching if p["slug"] == project], []
    else:
        matching = sorted((p for p in matching
                           if (not status or p["status"] == status) and (not kind or p["kind"] == kind)
                           and (priority is None or p["priority"] <= priority)), key=work_order)
        if full:
            chosen, rest = matching, []
        else:
            chosen = [p for p in matching if p["status"] in WORKABLE and p["agent_mode"] != "off"][:limit]
            picked = {p["id"] for p in chosen}
            rest = []
            for p in matching:
                if p["id"] in picked:
                    continue
                if p["agent_mode"] == "off":
                    skipped["agent_off"].append(p["slug"])
                elif p["status"] == "paused":
                    skipped["paused"].append(p["slug"])
                else:
                    rest.append(p)
    compact = not project and not full
    slugs = {p["slug"] for p in chosen}
    kinds = {p["kind"] for p in chosen}

    attention = portfolio_logic.attention_list(portfolio)
    attention_left_out = 0
    if project:
        attention = [i for i in attention if i["project"] == project]
    elif compact:              # everything urgent, and the low-severity reminders of the projects shown
        kept = [i for i in attention if i["severity"] != "low" or i["project"] in slugs]
        attention_left_out, attention = len(attention) - len(kept), kept

    if project:                # the why and how of the patterns that apply to this project
        applies = {k for p in chosen for k, state in p["patterns"]["states"].items() if state != "na"}
        patterns = [p for p in cat["patterns"] if p["key"] in applies]
        playbooks = [b for b in cat["playbooks"] if b.get("kind") in kinds]
    elif compact:              # names only: the how-to comes with the one-project brief
        patterns = [{k: p[k] for k in ("key", "label", "group", "auto")} for p in cat["patterns"]]
        playbooks = [{"kind": b.get("kind"), "title": b.get("title"), "steps": len(b["steps"])}
                     for b in cat["playbooks"] if b.get("kind") in kinds]
    else:
        patterns, playbooks = cat["patterns"], cat["playbooks"]

    portfolio_tasks = [] if project else [{k: t[k] for k in TASK_FIELDS if not (compact and k == "detail")}
                                          for t in tasks.get(None, [])]
    waiting = [a for a in portfolio["waiting_actions"] if not project or a["project"] == project]
    approved = [a for a in actions(conn, status="approved") if not project or a["project"] == project]
    return {
        "generated_at": db.now(),
        "today": portfolio["today"],
        "as_of": portfolio["as_of"],
        "scope": {"form": "project" if project else "full" if full else "compact",
                  "project": project, "status": status, "kind": kind, "priority": priority, "limit": limit,
                  "projects": len(chosen), "others": len(rest),
                  "skipped": {name: len(found) for name, found in skipped.items()},
                  "attention_left_out": attention_left_out, "one_project": ONE_PROJECT,
                  "focus": focus(conn), "out_of_scope": out_of_scope,
                  "note": "`projects` are the ones to work on, in working order. `others` is one line for each "
                          "other project you may work on; `skipped` names the paused and switched-off ones. Ask "
                          "for one project to get its ideas in full, each pattern's why and how, and its playbook."},
        "rules": rules(book=full),            # compact and one-project: the rule book by reference
        "totals": portfolio_logic.totals(conn, portfolio),
        "revenue": revenue_brief(conn, portfolio["today"]),
        "budget": budget(conn, portfolio["today"]),
        "details_missing": details_brief(conn, project, earning_only),
        "rollouts": rollouts_brief(portfolio, project, compact, earning_only),
        "attention": attention,
        "projects": [working(p) if compact else in_full(p) for p in chosen],
        "others": [one_line(p) for p in rest],
        "skipped": skipped,
        "portfolio_tasks": portfolio_tasks,
        "approval_queue": [{k: a[k] for k in ("id", "project", "title", "kind", "detail", "created_at")} for a in waiting],
        "approved_to_do": [{k: a[k] for k in ("id", "project", "title", "kind", "detail", "decided_at")} for a in approved],
        "recent_runs": runs(conn, 5),
        "patterns": patterns,
        "playbooks": playbooks,
    }
