"""A project's owner: the agent run in charge of growing that one project (growth-agent plan, 22 Nov 2026).

- Settings: one row in `owners` per project (the defaults below when there is none). A project has an owner when
  `owner_enabled` is 1.
- Stage 0-4 (owner_playbook.STAGES), worked out every day by `classify_all` (the `stage` job) from the tracker's
  own numbers: visitors a week, search impressions a month and paying customers (Stripe only). A stage the owner pinned
  wins; the job still records what the numbers say and why.
- Level 1 (propose) or 2 (ship reversible changes within the fence). Three merged pull requests in a row with no
  harm earn level 2; any harm sends it back to level 1. Every level change is logged as an action.
- What waits for the owner: anything that gives the owner more room. Turning an owner on, raising the level to 2 (by
  hand, or by the promotion rule, whose merges the tracker cannot check yet), a stage higher than the one in force
  (pinning above it, or unpinning a lower pin of their: both raise the budget), and moving the kill date later or
  removing it. Each is proposed as an action (risk 'approval') through the same queue as everything else that
  waits for them; only POST /api/actions/{id}/approve makes it (`after_decision`). Taking room away (switching the
  owner off, a lower level or stage, an earlier kill date) needs nothing. The other settings (cadence, channel,
  goal, charter) change at once and are logged as an action, so the owner sees who changed what.
- Budget: an owner's runs may cost owner_playbook.BUDGET_USD[stage] a week, on top of the agent's global caps;
  POST /api/agent/runs with "project" checks it (`check_run`). A run still going holds the per-run cap until it
  reports its cost, so two runs cannot both start on the last dollar.
- Spend trials (the tracker-spend unit's app/logic/spend.py, read through `spend_hook` and None until it exists):
  the brief carries the project's envelope, the last 10 trial reviews from every site and the calibration of past
  plans, and a site with a live trial is due every day whatever its cadence.
- Assigned work (demand radar part 2, 24 Nov 2026): the brief's `assigned` lists the project's open agent-owned
  tasks (Hand to <Site> on the Demand page makes them from a change brief), so the owner works them first: it ships
  them within its level, else proposes them. `radar_outcomes` says what the changes handed to it did.
"""
import difflib
import importlib
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import analytics_store, config, db
from . import agent as agent_logic, funnel, identity, owner_playbook as playbook, panels, portfolio as portfolio_logic
from . import sessions
from .agent import EARNING_MODELS, PAID_MODELS, Refused, week_start
from .growth import experiment_out
from .util import days_between, get_setting, insert, repo_key, span

DEFAULTS = {
    "owner_enabled": 0, "stage": 0, "stage_pinned": 0, "auto_stage": None, "stage_why": "", "stage_checked_at": None,
    "level": 1, "cadence": "weekly", "kill_on": None, "channel": "", "goal_metric": "",
    "charter_md": "", "charter_path": "", "merged_streak": 0, "harm_count": 0, "updated_at": None,
}
FREE_FIELDS = ("cadence", "channel", "goal_metric", "charter_md", "charter_path")   # at once, and logged
REQUESTED = ("owner_enabled", "stage", "level", "kill_on")   # the fields a change of which can wait for the owner
WORKABLE = ("live", "building")        # docs/GROWTH.md: a paused or archived project is not worked on
HOLD_HOURS = 3                         # a run open longer was abandoned (the runner closes it: agent/run.py)
REVIEWS_IN_BRIEF = 10                  # the trial reviews from every site that each brief carries
ASSIGNED_IN_BRIEF = 5                  # the agent-owned tasks the brief lists in full ...
ASSIGNED_DETAIL_CHARS = 1500           # ... each detail cut here (the runner cuts the whole brief at 12,000)
PULL_REQUEST = re.compile(r"https?://(?:www\.)?github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/"
                          r"(?P<number>\d+)(?:[/?#]\S*)?", re.IGNORECASE)


# ---- the row ----

def settings(conn: sqlite3.Connection, project_id: int) -> dict:
    """The project's owner settings exactly as stored, or the defaults when it has never had any."""
    found = db.row(conn, "SELECT * FROM owners WHERE project_id = ?", (project_id,))
    return found or {"project_id": project_id, **DEFAULTS}


def save(conn: sqlite3.Connection, project_id: int, values: dict) -> None:
    conn.execute("INSERT OR IGNORE INTO owners(project_id, updated_at) VALUES(?, ?)", (project_id, db.now()))
    if values:
        assignments = ", ".join(f"{column} = ?" for column in values)
        conn.execute(f"UPDATE owners SET {assignments}, updated_at = ? WHERE project_id = ?",
                     (*values.values(), db.now(), project_id))


def log(conn: sqlite3.Connection, project: dict, title: str, detail: str, author: str) -> int:
    """A finished action in the project's log (the Agent tab), for a change the owner rules made."""
    now = db.now()
    return insert(conn, "actions", {"project_id": project["id"], "title": title, "kind": "ops", "risk": "auto",
                                    "status": "done", "detail": detail, "author": author, "created_at": now,
                                    "done_at": now})


# ---- the spend module (tracker-spend), when it is there ----

def spend_hook(name: str):
    """A function of app/logic/spend.py, or None while that module (or that function) does not exist. The
    integration step makes these return what the spend endpoints answer:
        owner_summary(conn, project)          the project's envelope, as the brief shows it (else project_spend)
        trial_reviews(conn, limit)            GET /api/spend/reviews?limit=N: the newest trial reviews, every site
        calibration(conn)                     GET /api/spend/calibration: how past plans compared with what happened
        live_trial_project_ids(conn)          the ids of the projects with a trial live now"""
    module = f"{__package__}.spend"
    try:
        spend = importlib.import_module(module)
    except ModuleNotFoundError as error:
        if error.name != module:
            raise                         # the spend module is there but broken: say so, do not hide it
        return None
    found = getattr(spend, name, None)
    return found if callable(found) else None


def spend_summary(conn: sqlite3.Connection, project: dict) -> dict | None:
    """The project's real-money envelope once the spend module exists; None until then. `owner_summary` is the
    spend module's own short form for a brief (it settles what the owner decided first); `project_spend` is the whole of
    GET /api/projects/{slug}/spend."""
    read = spend_hook("owner_summary") or spend_hook("project_spend")
    if not read:
        return None
    summary = read(conn, project)
    # The brief carries the learning loop once, at its top level (`trial_reviews`, `calibration`).
    return {k: v for k, v in summary.items() if k not in ("trial_reviews", "calibration")}


def trial_reviews(conn: sqlite3.Connection) -> list | None:
    """The last REVIEWS_IN_BRIEF trial reviews from every site (site, platform, spend, cost per result, verdict,
    one-line learning), so an owner proposing a trial starts from what the others learned. None until the spend
    module exists."""
    read = spend_hook("trial_reviews")
    return read(conn, limit=REVIEWS_IN_BRIEF) if read else None


def calibration(conn: sqlite3.Connection) -> dict | None:
    """How past trials' plans compared with what happened (e.g. "past plans assumed 3x the conversion that
    happened"), so an owner corrects its assumptions. None until the spend module exists."""
    read = spend_hook("calibration")
    return read(conn) if read else None


def live_trials(conn: sqlite3.Connection) -> set:
    """The ids of the projects with a spend trial live now (empty until the spend module exists)."""
    read = spend_hook("live_trial_project_ids")
    return set(read(conn)) if read else set()


# ---- stage ----

def paying_customers(conn: sqlite3.Connection, project: dict) -> tuple[int | None, str]:
    """How many customers pay for the project, and where that came from. (None, why) when nothing says.

    Only Stripe's subscriptions per product count (the traffic update's `pulse_mrr`, when an account is split by
    project). A number typed in by hand does not: anyone can type one, and it would raise the stage, and with it
    the owner's budget, without the owner."""
    mrr = get_setting(conn, "pulse_mrr", None)
    products = mrr.get("products") if isinstance(mrr, dict) else None
    held = [p for p in products if isinstance(p, dict) and p.get("project") == project["slug"]] if isinstance(products, list) else []
    if held:
        return sum(int(p.get("subscriptions") or 0) for p in held), "Stripe subscriptions"
    return None, "no payments feed for it yet"


def classify(*, status: str, launched_on: str | None, today: str, visitors_7d: float | None,
             impressions_30d: float | None, paying: int | None) -> tuple[int, str]:
    """The stage the numbers say, and why in plain words. Unmeasured numbers count as 0 and the why says so."""
    age = days_between(launched_on, today) if launched_on else None
    if status in ("idea", "building") and (age is None or age < 0):
        return 0, f"Not launched yet (status {status}): the launch kit comes first."
    if age is not None and age < 0:
        return 0, f"Launches on {launched_on}: the launch kit comes first."
    if age is not None and age < playbook.LAUNCH_DAYS:
        return 0, (f"Launched on {launched_on}, {age} day{'' if age == 1 else 's'} ago: the first "
                   f"{playbook.LAUNCH_DAYS} days are the launch kit.")
    visitors, impressions, customers = visitors_7d or 0, impressions_30d or 0, paying or 0
    seen = f"{visitors:,.0f} visitors in the last 7 days"
    shown = f"{impressions:,.0f} search impressions in 30 days"
    if customers >= playbook.REVENUE_CUSTOMERS:
        stage, why = 4, f"{customers:,} paying customers ({playbook.REVENUE_CUSTOMERS} or more)."
    elif visitors > playbook.CONVERSION_ABOVE:
        stage, why = 3, f"{seen} (over {playbook.CONVERSION_ABOVE:,})."
    elif visitors >= playbook.FOUND_BELOW:
        stage, why = 2, f"{seen} ({playbook.FOUND_BELOW} to {playbook.CONVERSION_ABOVE:,})."
    elif impressions >= playbook.SEARCH_IMPRESSIONS:
        stage, why = 2, f"{seen}, but {shown} ({playbook.SEARCH_IMPRESSIONS:,} or more)."
    else:
        stage, why = 1, (f"{seen} (under {playbook.FOUND_BELOW}) and {shown} "
                         f"(under {playbook.SEARCH_IMPRESSIONS:,}).")
    unknown = []
    if visitors_7d is None:
        unknown.append("visitors are not measured, so counted as 0")
    if impressions_30d is None:
        unknown.append("no Search Console numbers")
    if paying is None:
        unknown.append("paying customers are not known yet, so counted as 0")
    return stage, why + (f" Note: {'; '.join(unknown)}." if unknown else "")


class Inputs:
    """What the classifier reads, loaded once for every project: visitors, search impressions, hosts."""

    def __init__(self, conn: sqlite3.Connection, today: str):
        self.today = today
        as_of = portfolio_logic.as_of_day(conn, today)
        self.week = span(as_of, 7)
        self.visitors = funnel.visitors_by_day(conn, as_of)
        self.gsc = analytics_store.read(conn, "gsc")
        self.hosts: dict = {}
        for r in db.rows(conn, "SELECT project_id, host FROM project_hosts"):
            self.hosts.setdefault(r["project_id"], []).append(r["host"])

    def impressions(self, project_id: int) -> float | None:
        docs = [self.gsc[h] for h in self.hosts.get(project_id, []) if h in self.gsc]
        return sum(d.get("impressions") or 0 for d in docs) if docs else None

    def stage(self, conn: sqlite3.Connection, project: dict) -> tuple[int, str]:
        paying, _ = paying_customers(conn, project)
        return classify(status=project["status"], launched_on=project["launched_on"], today=self.today,
                        visitors_7d=portfolio_logic.window_sum(self.visitors.get(project["id"], {}), self.week),
                        impressions_30d=self.impressions(project["id"]), paying=paying)


def restage(conn: sqlite3.Connection, project: dict, inputs: Inputs) -> tuple[dict, dict]:
    """Work the project's stage out again and store it (a pinned stage stays). Returns (before, after)."""
    before = settings(conn, project["id"])
    stage, why = inputs.stage(conn, project)
    values = {"auto_stage": stage, "stage_checked_at": db.now()}
    if before["stage_pinned"]:
        values["stage_why"] = (f"Pinned at stage {before['stage']} "
                               f"({playbook.STAGES[before['stage']]['name']}). The numbers say stage {stage}: {why}")
    else:
        values.update(stage=stage, stage_why=why)
    save(conn, project["id"], values)
    return before, settings(conn, project["id"])


def classify_all(conn: sqlite3.Connection, today: str | None = None) -> str:
    """The daily `stage` job: every project that is not archived. Returns a one-line summary."""
    inputs = Inputs(conn, today or db.today())
    moved = []
    projects = db.rows(conn, "SELECT * FROM projects WHERE status != 'retired' ORDER BY priority, slug")
    for project in projects:
        before, after = restage(conn, project, inputs)
        if before["owner_enabled"] and before["stage_checked_at"] and before["stage"] != after["stage"]:
            moved.append(f"{project['slug']} {before['stage']} -> {after['stage']}")
    conn.commit()
    owners = sum(1 for r in db.rows(conn, "SELECT owner_enabled FROM owners") if r["owner_enabled"])
    return (f"{len(projects)} projects staged ({owners} with an owner)"
            + (f"; owners that moved: {', '.join(moved)}" if moved else ""))


# ---- budget and runs ----

def held_per_run(conn: sqlite3.Connection, weekly: float) -> float:
    """The per-run allocation to hold against the site, limited to its stage budget."""
    per_run = agent_logic.budget(conn)["per_run_usd"]
    return min(float(per_run), weekly) if per_run is not None else weekly


def budget(conn: sqlite3.Connection, project_id: int, stage: int, today: str | None = None,
           current_run: int | None = None) -> dict:
    """Keep each open owner's allocation for its own calls. Outstanding call holds survive stale-run cleanup."""
    since = week_start(today or db.today())
    weekly = playbook.BUDGET_USD[stage]
    fresh = (datetime.now(timezone.utc) - timedelta(hours=HOLD_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = db.rows(conn, """
        SELECT r.id, r.started_at, r.finished_at, r.cost_usd, COALESCE(SUM(c.estimate_usd),0) AS pending
        FROM agent_runs r LEFT JOIN agent_calls c ON c.run_id=r.id AND c.settled_at IS NULL
        WHERE r.project_id=? AND (r.started_at>=? OR c.id IS NOT NULL)
        GROUP BY r.id""", (project_id, since))
    this_week = [r for r in rows if r["started_at"] >= since]
    spent = round(sum(r["cost_usd"] or 0 for r in this_week), 6)
    held = 0.0
    going = 0
    allocation = None
    for r in rows:
        pending = r["pending"]
        if r["id"] != current_run and (pending or (not r["finished_at"] and r["started_at"] >= fresh)):
            if allocation is None:
                allocation = held_per_run(conn, weekly)
            pending = max(pending, allocation - (r["cost_usd"] or 0))
        if pending:
            held += pending
            going += 1
    held = round(held, 6)
    remaining = round(max(0.0, weekly - spent - held), 6)
    allowed = remaining > 0
    if not math.isfinite(spent) or not math.isfinite(held):
        why = "recorded owner charges or reservations overflowed"
        spent = spent if math.isfinite(spent) else None
        held = held if math.isfinite(held) else None
        remaining, allowed = 0.0, False
    elif allowed:
        why = ""
    elif spent >= weekly:
        why = f"this week's owner budget of ${weekly:,.2f} (stage {stage}) is spent (${spent:,.2f} since {since})"
    else:
        why = (f"{'a run' if going == 1 else f'{going} runs'} for it {'is' if going == 1 else 'are'} still going: "
               f"${held:,.2f} of this week's ${weekly:,.2f} owner budget (stage {stage}) is held until "
               f"{'it reports its' if going == 1 else 'they report their'} cost (${spent:,.2f} spent since {since})")
    return {"weekly_usd": weekly, "spent_week_usd": spent, "held_usd": held, "runs_going": going,
            "remaining_usd": remaining, "week_from": since, "runs_week": len(this_week), "allowed": allowed,
            "why": why}


def check_run(conn: sqlite3.Connection, project: dict, today: str | None = None) -> None:
    """May an owner's run start for this project? Raises Refused (403 or 409) with the reason when it may not."""
    if why := agent_logic.owner_run_refusal(conn, project):
        raise Refused(403, why)
    owner = settings(conn, project["id"])
    if not owner["owner_enabled"]:
        raise Refused(409, f"{project['name']} has no owner: {config.OWNER_REF} gives it one on its project page "
                           f"(PATCH /api/projects/{project['slug']}/owner with owner_enabled true, then their approval)")
    spend = budget(conn, project["id"], owner["stage"], today)
    if not spend["allowed"]:
        if spend["spent_week_usd"] is None or spend["held_usd"] is None:
            raise Refused(409, spend["why"])
        then = "It resets on Monday" if spend["spent_week_usd"] >= spend["weekly_usd"] else "Try again when it has finished"
        raise Refused(409, f"no run started for {project['name']}: {spend['why']}. {then}")


def last_runs(conn: sqlite3.Connection) -> dict:
    """project id -> when its newest owner run started."""
    return {r["project_id"]: r["started_at"] for r in db.rows(
        conn, "SELECT project_id, MAX(started_at) AS started_at FROM agent_runs WHERE project_id IS NOT NULL "
              "GROUP BY project_id")}


def due(owner: dict, project: dict, last_run_at: str | None, spend: dict, today: str,
        live_trial: bool = False, in_scope: bool = True) -> tuple[bool, str]:
    """Is a run owed? Daily (or with a spend trial live, whatever the cadence): none yet today. Weekly: none yet
    this week (from Monday). And the project must be in the agent's scope, and the owner budget must have room."""
    if project["agent_mode"] == "off":
        return False, "the agent is switched off for this project"
    if not in_scope:
        return False, "outside the agent's scope: it only works on projects that earn"
    if project["status"] not in WORKABLE:
        return False, f"the project is {'archived' if project['status'] == 'retired' else project['status']}"
    if not spend["allowed"]:
        return False, spend["why"]
    if not last_run_at:
        return True, ""
    last_day = last_run_at[:10]
    if owner["cadence"] == "daily" or live_trial:
        return (True, "") if last_day < today else (False, "it already ran today")
    return (True, "") if last_day < week_start(today) else (False, "it already ran this week")


# ---- what the API shows ----

ASSIGNED_RULE = ("Work these first, Now before Next: ship each within your level (level 2's fence), else propose it; "
                 "mark the task done (PATCH /api/tasks/{id} with lane done) when it ships.")


def assigned(conn: sqlite3.Connection, project: dict) -> tuple[list[dict], int]:
    """The project's open agent-owned tasks, Now first (at most ASSIGNED_IN_BRIEF, each detail cut), and how many
    there are: work assigned to the owner (Hand to <Site> makes them from a demand radar brief). It works them before
    anything else: it ships within its level, else proposes."""
    found = db.rows(conn, """SELECT id, title, detail, lane, kind, priority, due, created_at FROM tasks
                             WHERE project_id = ? AND owner = 'agent' AND lane != 'done'
                             ORDER BY CASE lane WHEN 'now' THEN 0 WHEN 'next' THEN 1 ELSE 2 END, priority, position,
                             id""", (project["id"],))
    tasks = []
    for t in found[:ASSIGNED_IN_BRIEF]:
        if len(t["detail"]) > ASSIGNED_DETAIL_CHARS:
            t["detail"] = (t["detail"][:ASSIGNED_DETAIL_CHARS].rsplit("\n", 1)[0]
                           + f"\n\n... (cut: the whole task is #{t['id']} in GET /api/tasks?project={project['slug']})")
        tasks.append(t)
    return tasks, len(found)


def pending(conn: sqlite3.Connection, project_id: int) -> dict:
    """What waits for the owner's approval on this owner: field ('owner_enabled', 'stage', 'level' or 'kill_on') ->
    {"id", "title", "status", "created_at", "value"} (the approval action, and the value it asks for; a null stage
    asks to unpin it, a null kill_on to remove the kill date)."""
    return {r["field"]: {k: r[k] for k in ("id", "title", "status", "created_at", "value")} for r in db.rows(conn, """
        SELECT a.id, a.title, a.status, a.created_at, r.field, r.value
        FROM owner_requests r JOIN actions a ON a.id = r.action_id
        WHERE r.project_id = ? AND a.status = 'proposed' ORDER BY a.id""", (project_id,))}


def settings_out(conn: sqlite3.Connection, project: dict, today: str | None = None,
                 worked_out: tuple[int, str] | None = None) -> dict:
    """The owner's settings with what follows from them: where the stage came from, the budget, whether a run is
    due, and the changes waiting for the owner (`{field}_request`). `worked_out` is (stage, why) for a project the daily
    job has not classified yet."""
    today = today or db.today()
    owner = settings(conn, project["id"])
    if worked_out:
        owner["stage"], owner["stage_why"] = worked_out
    spend = budget(conn, project["id"], owner["stage"], today)
    last = last_runs(conn).get(project["id"])
    trial = project["id"] in live_trials(conn)
    owed, why_not = due(owner, project, last, spend, today, trial, agent_logic.in_scope(conn, project))
    waiting = pending(conn, project["id"])
    out = {k: v for k, v in owner.items() if k != "project_id"}
    out.update(
        agent_name=identity.for_site(project["name"]),
        owner_enabled=bool(owner["owner_enabled"]), stage_pinned=bool(owner["stage_pinned"]),
        stage_source="pinned" if owner["stage_pinned"] else "auto", stage_name=playbook.STAGES[owner["stage"]]["name"],
        level_name=playbook.LEVELS[owner["level"]]["name"], charter_present=bool(owner["charter_md"].strip()),
        last_run_at=last, live_trial=trial, due=bool(owner["owner_enabled"]) and owed,
        why_not_due=("no owner" if not owner["owner_enabled"] else why_not),
        days_to_kill=days_between(today, owner["kill_on"]) if owner["kill_on"] else None,
        weekly_budget_usd=spend["weekly_usd"], spent_week_usd=spend["spent_week_usd"],
        remaining_usd=spend["remaining_usd"], **{f"{field}_request": waiting.get(field) for field in REQUESTED})
    return out


def importance(row: dict) -> tuple:
    """Most important first, as docs/GROWTH.md orders work: projects customers pay for, then other earning ones;
    then priority; then the further along (more traffic) first."""
    tags = row.get("tags") or ""
    sells = row["revenue_model"] in PAID_MODELS or '"paid-plan"' in tags
    rank = 0 if sells else 1 if row["revenue_model"] in EARNING_MODELS else 2
    return (rank, row["priority"], -row["stage"], row["name"].lower())


def owners(conn: sqlite3.Connection, today: str | None = None) -> list[dict]:
    """GET /api/agent/owners: the projects with an owner, most important first."""
    today = today or db.today()
    found = db.rows(conn, """
        SELECT o.*, p.slug, p.name, p.priority, p.revenue_model, p.tags, p.agent_mode, p.status
        FROM owners o JOIN projects p ON p.id = o.project_id WHERE o.owner_enabled = 1""")
    last = last_runs(conn)
    trials = live_trials(conn)
    out = []
    for r in sorted(found, key=importance):
        spend = budget(conn, r["project_id"], r["stage"], today)
        trial = r["project_id"] in trials
        in_scope = agent_logic.in_scope(conn, {"id": r["project_id"], "revenue_model": r["revenue_model"]})
        owed, why_not = due(r, r, last.get(r["project_id"]), spend, today, trial, in_scope)
        out.append({"slug": r["slug"], "name": r["name"], "agent_name": identity.for_site(r["name"]),
                    "stage": r["stage"],
                    "stage_source": "pinned" if r["stage_pinned"] else "auto", "level": r["level"],
                    "cadence": r["cadence"], "live_trial": trial, "due": owed, "why_not_due": why_not,
                    "last_run_at": last.get(r["project_id"]), "weekly_budget_usd": spend["weekly_usd"],
                    "spent_week_usd": spend["spent_week_usd"], "remaining_usd": spend["remaining_usd"],
                    "kill_on": r["kill_on"], "charter_present": bool(r["charter_md"].strip())})
    return out


def brief(conn: sqlite3.Connection, project: dict, today: str | None = None) -> dict:
    """GET /api/projects/{slug}/owner: everything one owner run needs about its project, in one read."""
    today = today or db.today()
    owner = settings(conn, project["id"])
    worked_out = None
    if not owner["stage_checked_at"] and not owner["stage_pinned"]:
        worked_out = Inputs(conn, today).stage(conn, project)       # never classified yet: say what it would be
    shown = settings_out(conn, project, today, worked_out)
    stage, stage_why = shown["stage"], shown["stage_why"]
    spend = budget(conn, project["id"], stage, today)
    running = [experiment_out(e) for e in db.rows(
        conn, "SELECT * FROM experiments WHERE project_id = ? AND status = 'running' ORDER BY started, id",
        (project["id"],))]
    for e in running:
        e["days_to_read"] = days_between(today, e["read_on"]) if e["read_on"] else None
    live = sessions.live_map(conn)
    approvals = [{**{k: a[k] for k in ("id", "title", "kind", "detail", "author", "created_at")},
                  "open_in_claude": sessions.for_action(a, project["local_path"], live.get(("action", a["id"])))}
                 for a in portfolio_logic.waiting_actions(conn) if a["project_id"] == project["id"]]
    tasks = db.rows(conn, "SELECT id, title, lane, owner, priority, due FROM tasks WHERE project_id = ? AND owner = 'owner' "
                          "AND lane != 'done' ORDER BY CASE lane WHEN 'now' THEN 0 WHEN 'next' THEN 1 ELSE 2 END, "
                          "priority, position, id", (project["id"],))
    for t in tasks:
        t["open_in_claude"] = sessions.for_task(t, project["local_path"], live.get(("task", t["id"])))
        del t["owner"]
    hosts = [r["host"] for r in db.rows(conn, "SELECT host FROM project_hosts WHERE project_id = ? "
                                              "ORDER BY is_primary DESC, host", (project["id"],))]
    paying, paying_source = paying_customers(conn, project)
    from . import radar_briefs
    assigned_tasks, assigned_total = assigned(conn, project)
    return {
        "generated_at": db.now(),
        "today": today,
        "agent_name": identity.for_site(project["name"]),
        "project": {**{k: project[k] for k in ("slug", "name", "kind", "status", "agent_mode", "url", "repo",
                                                "revenue_model", "launched_on", "north_star")}, "hosts": hosts},
        # Work assigned to this owner (Hand to <Site> on the Demand page): first, near the top, so the runner's cut
        # of the brief never drops it.
        "assigned": assigned_tasks,
        "assigned_total": assigned_total,
        "assigned_rule": ASSIGNED_RULE,
        "owner": shown,
        "charter": {"markdown": owner["charter_md"], "path": owner["charter_path"],
                    "present": bool(owner["charter_md"].strip()), "channel": owner["channel"],
                    "goal_metric": owner["goal_metric"], "kill_on": owner["kill_on"]},
        "stage": {**playbook.stage_text(stage), "source": shown["stage_source"], "why": stage_why,
                  "checked_at": owner["stage_checked_at"], "auto_stage": owner["auto_stage"],
                  "waiting_for_owner": shown["stage_request"]},
        "level": {**playbook.level_text(owner["level"]), "merged_streak": owner["merged_streak"],
                  "promote_after": playbook.PROMOTE_AFTER, "harm_count": owner["harm_count"],
                  "waiting_for_owner": shown["level_request"]},
        "budget": spend,
        # Claude Code sessions the owner had to open on this site (logic/sessions.py): read the learnings before proposing
        # anything like them, so the next one goes to you rather than to them. Near the top on purpose: the runner
        # cuts the brief at 12,000 characters (agent/run.py BRIEF_CHARS), and on a big site the end never reaches
        # Gaffer.
        "sessions_with_owner": sessions.brief_line(conn, project["id"]),
        "session_learnings": sessions.learnings(conn, project["id"]),
        "paying_customers": {"count": paying, "source": paying_source},
        "experiment": running[0] if running else None,
        "experiments_running": len(running),
        "funnel": funnel.project_funnel(conn, project["id"], today),
        "spend": spend_summary(conn, project),
        "live_trial": shown["live_trial"],
        "trial_reviews": trial_reviews(conn),
        "calibration": calibration(conn),
        "panel_track_record": panels.brief_record(conn),
        "radar_outcomes": radar_briefs.project_outcomes(conn, project["slug"]),
        "waiting_for_owner": {"approvals": approvals, "tasks": tasks},
        "rules": "GET /api/agent/rules (the rule book); this brief's stage, level and charter narrow it",
    }


# ---- changes: settings, level, stage, kill date, outcomes ----

# The texts the owner reads in the approval queue. One line per paragraph: the console's Markdown keeps single line breaks.
LEVEL_TWO_POWERS = (
    "At level 2 Gaffer may ship reversible changes on its own, each with an automatic undo if a number drops: "
    "titles, descriptions and internal links; pages built from the site's data; promo-slot offers; free directory "
    "listings; split tests. Anything in your name, mailings, money, prices, deletions, accounts and legal text still "
    "wait for you.")

LEVEL_TWO_DETAIL = "\n\n".join([
    "Raise **Gaffer · {name}** from level 1 (propose) to level 2 (ship within limits).",
    LEVEL_TWO_POWERS,
    "The promotion rule is not met yet ({streak} of {needed} merges in a row with no harm), so this waits for your "
    "approval. Approving it makes the change; any harm reported later sends it back to level 1."])

LEVEL_TWO_EARNED_DETAIL = "\n\n".join([
    "Raise **Gaffer · {name}** from level 1 (propose) to level 2 (ship within limits): the promotion rule is met, "
    "{streak} pull requests merged in a row with no harm reported. Gaffer reported them as:",
    "{refs}",
    "The tracker cannot check merges itself yet (it has no GitHub access), so please check that each one is a real "
    "pull request on {repo} that you merged before approving.",
    LEVEL_TWO_POWERS + " Approving it makes the change; any harm reported later sends it back to level 1."])

STAGE_PIN_DETAIL = "\n\n".join([
    "Pin **{name}** at stage {stage} ({stage_name}). It is at stage {now} ({now_name}) now; the numbers say stage "
    "{auto} ({auto_name}): {why}",
    "A higher stage changes Gaffer's weekly work (see the stage playbook) and {budget}. It stays pinned until it "
    "is unpinned. Approving this makes the change."])

UNPIN_DETAIL = "\n\n".join([
    "Unpin **{name}**'s stage, so it follows the numbers again. It is pinned at stage {now} ({now_name}); the "
    "numbers say stage {auto} ({auto_name}): {why}",
    "Unpinning moves it up to stage {auto}, which changes Gaffer's weekly work (see the stage playbook) and "
    "{budget}. Approving this unpins it; from then on the daily stage job sets the stage."])

ENABLE_DETAIL = "\n\n".join([
    "Give **{name}** an owner, **Gaffer · {name}**: Gaffer (the side-projects growth agent) in charge of growing "
    "this one project, at stage {stage} ({stage_name}), level {level} ({level_name}), running {cadence}.",
    "Its runs may cost up to ${weekly:,.2f} a week of agent cost, inside Gaffer's global "
    "weekly cap; the budget follows the stage ($3 at stages 0-1, $8 at 2, $15 at 3-4). Approving this turns it on; "
    "switching it off later needs nothing."])

KILL_LATER_DETAIL = "\n\n".join([
    "{what} **{name}**'s kill date ({old} -> {new}).",
    "The kill date is the day the site is parked if no customer has paid by then. Moving it later, or removing it, "
    "keeps Gaffer working on the site, and costing, for longer, so it waits for you. Approving this makes the "
    "change."])


def budget_change(stage_now: int, stage_new: int) -> str:
    """How a stage change moves the owner's weekly budget, in words for the request."""
    now, new = playbook.BUDGET_USD[stage_now], playbook.BUDGET_USD[stage_new]
    if new == now:
        return f"keeps its weekly budget at ${now:,.2f} of agent cost"
    return f"raises its weekly budget from ${now:,.2f} to ${new:,.2f} of agent cost"


def is_request(conn: sqlite3.Connection, action_id: int) -> bool:
    """Is this action an owner request still waiting to be carried out (approving it is the owner's alone)?"""
    return db.row(conn, "SELECT 1 AS found FROM owner_requests WHERE action_id = ?", (action_id,)) is not None


def finish_request(conn: sqlite3.Connection, action_id: int, status: str, note: str) -> None:
    """Close an owner request's action ('done' when carried out, 'failed' when withdrawn) with a note, and forget
    the request."""
    found = db.row(conn, "SELECT result FROM actions WHERE id = ?", (action_id,))
    result = (found["result"] + "\n\n" if found and found["result"] else "") + note
    conn.execute("UPDATE actions SET status = ?, done_at = ?, result = ? WHERE id = ?",
                 (status, db.now(), result, action_id))
    conn.execute("DELETE FROM owner_requests WHERE action_id = ?", (action_id,))


def withdraw(conn: sqlite3.Connection, project_id: int, field: str, why: str) -> None:
    """Take a waiting request off the owner's queue because it no longer holds (e.g. a harm ended the merge streak)."""
    waiting = pending(conn, project_id).get(field)
    if waiting:
        finish_request(conn, waiting["id"], "failed", f"**Withdrawn:** {why}")


def asked_text(title: str, detail: str) -> str:
    """What the owner's approval of an owner request covers: its title and detail exactly as the tracker wrote them."""
    return f"{title}\n\n{detail}"


def ask_owner(conn: sqlite3.Connection, project: dict, field: str, value, title: str, detail: str,
            author: str) -> dict:
    """Propose an owner change for the owner's approval, or return the same request already waiting (its text brought up
    to date). A different request for the same field while one waits is a 409: the owner answers the first one first.
    The request comes back with "new": True when this call made it, so the caller can tell the owner."""
    waiting = pending(conn, project["id"]).get(field)
    if waiting and waiting["value"] == value:
        conn.execute("UPDATE actions SET title = ?, detail = ? WHERE id = ? AND status = 'proposed'",
                     (title, detail, waiting["id"]))
        conn.execute("UPDATE owner_requests SET asked = ? WHERE action_id = ?", (asked_text(title, detail), waiting["id"]))
        return {**pending(conn, project["id"])[field], "new": False}
    if waiting:
        shown = "none" if waiting["value"] is None else waiting["value"]
        raise Refused(409, f"a request to set the {field} to {shown} is already waiting for {config.OWNER_REF} (action "
                           f"#{waiting['id']}): it is approved or rejected first")
    now = db.now()
    action_id = insert(conn, "actions", {"project_id": project["id"], "title": title, "kind": "ops", "risk": "approval",
                                         "status": "proposed", "detail": detail, "author": author, "created_at": now})
    insert(conn, "owner_requests", {"action_id": action_id, "project_id": project["id"], "field": field,
                                    "value": value, "asked": asked_text(title, detail), "created_at": now})
    return {**pending(conn, project["id"])[field], "new": True}


def streak_refs(conn: sqlite3.Connection, project_id: int, streak: int) -> list[str]:
    """The pull requests of the current merge streak, oldest first."""
    found = db.rows(conn, "SELECT ref FROM owner_outcomes WHERE project_id = ? AND kind = 'merged' "
                          "ORDER BY id DESC LIMIT ?", (project_id, streak))
    return [r["ref"] for r in reversed(found)]


def ask_for_level_two(conn: sqlite3.Connection, project: dict, author: str) -> dict:
    """Level 2 always waits for the owner. When the promotion rule is met the request lists the merges it rests on: the
    owner reports them itself and the tracker cannot check them yet (no GitHub access), so the owner confirms."""
    owner = settings(conn, project["id"])
    streak, needed = owner["merged_streak"], playbook.PROMOTE_AFTER
    if streak >= needed:
        refs = "\n".join(f"- {ref}" for ref in streak_refs(conn, project["id"], streak))
        detail = LEVEL_TWO_EARNED_DETAIL.format(name=project["name"], streak=streak, refs=refs,
                                                repo=repo_key(project.get("repo") or "") or "its repository")
    else:
        detail = LEVEL_TWO_DETAIL.format(name=project["name"], streak=streak, needed=needed)
    return ask_owner(conn, project, "level", 2, f"Raise {identity.for_site(project['name'])} to level 2 (ship within "
                                              "limits)",
                   detail, author)


def set_level(conn: sqlite3.Connection, project: dict, new_level: int, why: str, author: str) -> bool:
    """Change the level and log it as an action. Going down resets the merge streak. False when nothing changed."""
    owner = settings(conn, project["id"])
    if owner["level"] == new_level:
        return False
    values = {"level": new_level}
    if new_level < owner["level"]:
        values["merged_streak"] = 0
    save(conn, project["id"], values)
    old_name, new_name = playbook.LEVELS[owner["level"]]["name"], playbook.LEVELS[new_level]["name"]
    log(conn, project, f"{identity.for_site(project['name'])} level {owner['level']} -> {new_level} "
                       f"({new_name.lower()})",
        f"{identity.for_site(project['name'])} moved from level {owner['level']} ({old_name.lower()}) to level {new_level} "
        f"({new_name.lower()}): {why}", author)
    return True


def pin_stage(conn: sqlite3.Connection, project: dict, stage: int, today: str) -> None:
    save(conn, project["id"], {"stage": stage, "stage_pinned": 1})
    restage(conn, project, Inputs(conn, today))            # records what the numbers say beside the pin


def unpin_stage(conn: sqlite3.Connection, project: dict, today: str) -> None:
    save(conn, project["id"], {"stage_pinned": 0})
    restage(conn, project, Inputs(conn, today))            # the numbers decide again, at once


LABELS = {"owner_enabled": "owner", "stage": "stage", "cadence": "cadence", "channel": "channel",
          "goal_metric": "goal metric", "charter_md": "charter", "charter_path": "charter file", "kill_on": "kill date"}


def described(field: str, old, new) -> tuple[str, str]:
    """(field label, one line) for the settings-change log."""
    if field == "charter_md":
        if not (old or "").strip():
            return LABELS[field], f"charter written ({len(new):,} characters)"
        return LABELS[field], f"charter rewritten ({len(old):,} -> {len(new):,} characters)"
    return LABELS[field], f"{LABELS[field]}: {old or 'none'} -> {new or 'none'}"


def charter_diff(old: str, new: str, limit: int = 4000) -> str:
    """What changed in the charter, as a unified diff (clipped), so a rewritten "Never" list shows in the log."""
    lines = list(difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), "before", "after",
                                      lineterm="", n=1))
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[:limit].rsplit("\n", 1)[0] + "\n... (clipped)"
    return f"\n\n```diff\n{text}\n```" if text else ""


def change(conn: sqlite3.Connection, project: dict, values: dict, author: str, today: str | None = None) -> dict:
    """PATCH /api/projects/{slug}/owner. Returns the requests it proposed to the owner instead of making the change
    (field -> the request, see `ask_owner`): turning the owner on, a raise to level 2, a stage higher than the one in
    force (a pin above it, or unpinning a lower pin), and a later or removed kill date. Those stay as they were
    until they approve. Everything else is made at once, and logged as one action."""
    today = today or db.today()
    pid = project["id"]
    before = settings(conn, pid)
    asked: dict = {}
    made: list[tuple[str, str]] = []           # (field label, what changed) for the log
    free = {k: values[k] for k in FREE_FIELDS if k in values and values[k] != before[k]}
    save(conn, pid, free)
    made += [described(k, before[k], v) for k, v in free.items()]
    if not before["stage_checked_at"] and (values.get("owner_enabled") or "stage" in values):
        restage(conn, project, Inputs(conn, today))         # say why at once, rather than at the next daily run

    if "owner_enabled" in values and bool(values["owner_enabled"]) != bool(before["owner_enabled"]):
        if values["owner_enabled"]:
            current = settings(conn, pid)
            asked["owner_enabled"] = ask_owner(
                conn, project, "owner_enabled", 1,
                f"Give {project['name']} an owner ({identity.for_site(project['name'])})",
                ENABLE_DETAIL.format(name=project["name"], stage=current["stage"], cadence=current["cadence"],
                                     stage_name=playbook.STAGES[current["stage"]]["name"], level=current["level"],
                                     level_name=playbook.LEVELS[current["level"]]["name"].lower(),
                                     weekly=playbook.BUDGET_USD[current["stage"]]), author)
        else:
            save(conn, pid, {"owner_enabled": 0})
            made.append((LABELS["owner_enabled"], "owner switched off"))

    if "kill_on" in values and values["kill_on"] != before["kill_on"]:
        new, old = values["kill_on"], before["kill_on"]
        if old and (new is None or new > old):
            asked["kill_on"] = ask_owner(
                conn, project, "kill_on", new,
                f"{'Remove' if new is None else 'Move'} {project['name']}'s kill date"
                + ("" if new is None else f" to {new}"),
                KILL_LATER_DETAIL.format(what="Remove" if new is None else "Move", name=project["name"], old=old,
                                         new=new or "none"), author)
        else:
            save(conn, pid, {"kill_on": new})
            made.append(described("kill_on", old, new))

    if "stage" in values:
        asked_stage = change_stage(conn, project, values["stage"], author, today, made)
        if asked_stage:
            asked["stage"] = asked_stage

    if "level" in values and values["level"] != before["level"]:
        if values["level"] < before["level"]:
            set_level(conn, project, values["level"], "lowered by hand", author)
        else:
            asked["level"] = ask_for_level_two(conn, project, author)

    if made:
        names = list(dict.fromkeys(label for label, _ in made))
        detail = (f"{identity.for_site(project['name'])} settings, changed by "
                  f"{identity.author_name(author)}:\n\n"
                  + "\n".join(f"- {line}" for _, line in made)
                  + (charter_diff(before["charter_md"], free["charter_md"]) if "charter_md" in free else ""))
        log(conn, project, f"{identity.for_site(project['name'])} settings changed: {', '.join(names)}", detail,
            author)
    return asked


def change_stage(conn: sqlite3.Connection, project: dict, wanted: int | None, author: str, today: str,
                 made: list[tuple[str, str]]) -> dict | None:
    """Pin the stage (`wanted` 0-4) or unpin it (None). Ending up higher than the stage in force now raises the
    budget, so it waits for the owner (the request is returned); lower or the same is made at once."""
    now = settings(conn, project["id"])
    current = now["stage"]
    names = playbook.STAGES
    if wanted is None and not now["stage_pinned"]:
        drop_other_stage_request(conn, project, wanted, made)
        return None
    auto, why = Inputs(conn, today).stage(conn, project)       # what the numbers say, in their own words
    if wanted is None:
        if auto > current:
            return ask_owner(conn, project, "stage", None, f"Unpin {project['name']}'s stage (stage {current} -> {auto})",
                           UNPIN_DETAIL.format(name=project["name"], now=current, now_name=names[current]["name"],
                                               auto=auto, auto_name=names[auto]["name"], why=why,
                                               budget=budget_change(current, auto)), author)
        drop_other_stage_request(conn, project, wanted, made)
        unpin_stage(conn, project, today)
        made.append((LABELS["stage"], f"stage unpinned: {current} -> {settings(conn, project['id'])['stage']} "
                                      "(the numbers decide)"))
        return None
    if wanted > current:
        return ask_owner(conn, project, "stage", wanted, f"Pin {project['name']} at stage {wanted} ({names[wanted]['name']})",
                       STAGE_PIN_DETAIL.format(name=project["name"], stage=wanted, stage_name=names[wanted]["name"],
                                               now=current, now_name=names[current]["name"], auto=auto,
                                               auto_name=names[auto]["name"], why=why,
                                               budget=budget_change(current, wanted)), author)
    drop_other_stage_request(conn, project, wanted, made)
    if not (now["stage_pinned"] and current == wanted):
        pin_stage(conn, project, wanted, today)
        made.append((LABELS["stage"], f"stage pinned: {current} -> {wanted}"))
    return None


def drop_other_stage_request(conn: sqlite3.Connection, project: dict, wanted: int | None,
                             made: list[tuple[str, str]]) -> None:
    """A stage change made at once (unpinning, or a pin no higher than the stage in force) replaces a different
    stage request still waiting for the owner: approving that later would undo the newer choice."""
    waiting = pending(conn, project["id"]).get("stage")
    if not waiting or waiting["value"] == wanted:
        return
    instead = "unpinned" if wanted is None else f"pinned at {wanted}"
    withdraw(conn, project["id"], "stage", f"the stage was {instead} instead, so this request no longer holds")
    made.append((LABELS["stage"], f"request #{waiting['id']} withdrawn (the stage was {instead} instead)"))


def after_decision(conn: sqlite3.Connection, action: dict) -> None:
    """Called when the owner approves or rejects an action. When it was an owner request, an approval makes the change
    (and the action is done) unless the request's text was edited after the tracker wrote it (then the action
    fails and nothing changes: the owner approved words, not the change behind them); a rejection drops the request."""
    found = db.row(conn, "SELECT * FROM owner_requests WHERE action_id = ?", (action["id"],))
    if not found:
        return
    if action["status"] != "approved":
        conn.execute("DELETE FROM owner_requests WHERE action_id = ?", (action["id"],))
        return
    project = db.row(conn, "SELECT * FROM projects WHERE id = ?", (found["project_id"],))
    if found["asked"] != asked_text(action["title"], action["detail"]):
        finish_request(conn, action["id"], "failed",
                       "**Not applied:** the request's title or text was changed after the tracker wrote it, so this "
                       "approval does not cover the change it stands for. Ask again (PATCH "
                       f"/api/projects/{project['slug']}/owner).")
        return
    field, value, today = found["field"], found["value"], db.today()
    if field == "level":
        changed = set_level(conn, project, value, f"{config.OWNER_REF} approved it (action #{action['id']})", "owner")
        note = (f"Done: the owner is now at level {value}." if changed
                else f"Nothing to do: the owner was already at level {value}.")
    elif field == "stage" and value is None:
        unpin_stage(conn, project, today)
        note = f"Done: {project['name']}'s stage follows the numbers again (stage {settings(conn, project['id'])['stage']})."
    elif field == "stage":
        pin_stage(conn, project, value, today)
        note = f"Done: {project['name']} is pinned at stage {value}."
    elif field == "owner_enabled":
        save(conn, project["id"], {"owner_enabled": 1})
        if not settings(conn, project["id"])["stage_checked_at"]:
            restage(conn, project, Inputs(conn, today))
        note = f"Done: {project['name']} has an owner."
    else:
        save(conn, project["id"], {"kill_on": value})
        note = f"Done: {project['name']}'s kill date is {value or 'removed'}."
    finish_request(conn, action["id"], "done", note)


def merged_ref(project: dict, ref: str) -> str:
    """The merged pull request a `merged` outcome names, as https://github.com/owner/name/pull/N. Raises Refused
    (422) unless `ref` is a pull request on the project's own repository."""
    repo = repo_key(project.get("repo") or "")
    if "/" not in repo:
        raise Refused(422, f"{project['name']} has no GitHub repository on file (its `repo`), so a merge cannot be "
                           "counted: set the repository on the project first")
    found = PULL_REQUEST.fullmatch(ref.strip())
    if not found:
        raise Refused(422, f"ref: name the merged pull request by its address, https://github.com/{repo}/pull/<number>, "
                           f"so each merge is counted once and {config.OWNER_REF} can check it")
    if found["repo"].lower() != repo:
        raise Refused(422, f"ref: {ref.strip()} is not a pull request on {project['name']}'s repository ({repo})")
    return f"https://github.com/{repo}/pull/{int(found['number'])}"


def record_outcome(conn: sqlite3.Connection, project: dict, kind: str, ref: str, detail: str) -> dict:
    """POST /api/projects/{slug}/owner/outcome. A merge (a pull request on the project's repository, counted once)
    lengthens the streak; the one that meets the promotion rule asks the owner to confirm level 2 (`level_request`),
    because the tracker cannot check the merges yet. A harm ends the streak, withdraws a waiting raise and sends a
    level-2 owner back to level 1."""
    owner = settings(conn, project["id"])
    if not owner["owner_enabled"]:
        raise Refused(409, f"{project['name']} has no owner, so there is no streak to count: enable one first")
    request = None
    if kind == "merged":
        ref = merged_ref(project, ref)
        seen = db.row(conn, "SELECT created_at FROM owner_outcomes WHERE project_id = ? AND kind = 'merged' AND ref = ?",
                      (project["id"], ref))
        if seen:
            raise Refused(409, f"the merge {ref} was already counted on {seen['created_at'][:10]}")
        streak = owner["merged_streak"] + 1
        save(conn, project["id"], {"merged_streak": streak})
        outcome_id = insert(conn, "owner_outcomes", {
            "project_id": project["id"], "kind": kind, "ref": ref, "detail": detail.strip(),
            "level_before": owner["level"], "level_after": owner["level"], "created_at": db.now()})
        if owner["level"] == 1 and streak >= playbook.PROMOTE_AFTER:
            request = ask_for_level_two(conn, project, "agent")
    else:
        ref = ref.strip()
        what = detail.strip() or ref or "no detail given"
        save(conn, project["id"], {"harm_count": owner["harm_count"] + 1, "merged_streak": 0})
        withdraw(conn, project["id"], "level", f"harm was reported ({what}), which ends the run of merges")
        if owner["level"] == 2:
            set_level(conn, project, 1, f"harm reported: {what}", "agent")
        outcome_id = insert(conn, "owner_outcomes", {
            "project_id": project["id"], "kind": kind, "ref": ref, "detail": detail.strip(),
            "level_before": owner["level"], "level_after": settings(conn, project["id"])["level"],
            "created_at": db.now()})
    after = settings(conn, project["id"])
    return {"outcome": db.row(conn, "SELECT * FROM owner_outcomes WHERE id = ?", (outcome_id,)),
            "level_changed": after["level"] != owner["level"], "level_request": request,
            "owner": settings_out(conn, project)}
