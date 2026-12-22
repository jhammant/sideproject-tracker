"""Gaffer, the growth agent: its brief, its runs, and the action log with the approval rules."""
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request

from .. import access, db
from ..logic import agent, approvals, identity, notify, owner, profile, radar_tests, spend
from ..logic.util import get_setting, insert, set_setting, update
from . import schemas
from .common import Conn, project_or_404, row_or_404, sent

router = APIRouter(prefix="/api")


def action_or_404(conn, action_id: int) -> dict:
    found = agent.action(conn, action_id)
    if not found:
        raise HTTPException(404, f"no action with the id {action_id}")
    return found


def action_out(found: dict) -> dict:
    return agent.shown(found)


def waits(found: dict | None) -> bool:
    """Is this action sitting in the approval queue?"""
    return bool(found) and found["status"] == "proposed" and agent.shown(found)["risk"] == "approval"


def run_shown(conn, run_id: int) -> dict:
    """One run as the API returns it, with its project (an owner run's site) and Gaffer's name for it."""
    found = row_or_404(conn, "agent_runs", run_id, "agent run")
    found["cost_unknown"] = conn.execute(f"SELECT {agent.UNKNOWN_CALL} FROM agent_runs r WHERE r.id=?",
                                         (run_id,)).fetchone()[0]
    site = db.row(conn, "SELECT slug, name FROM projects WHERE id = ?", (found["project_id"],)) if found.get(
        "project_id") else None
    return agent.run_out({**found, "project": site and site["slug"], "project_name": site and site["name"]})


def check_run(conn, run_id: int | None) -> None:
    if run_id is not None and not db.row(conn, "SELECT id FROM agent_runs WHERE id = ?", (run_id,)):
        raise HTTPException(422, f"run_id: no agent run with the id {run_id}")


@router.get("/agent/brief")
def brief(project: str | None = None, status: schemas.Status | None = None, kind: schemas.Kind | None = None,
          priority: int | None = Query(None, ge=1, le=5), limit: int = Query(agent.BRIEF_LIMIT, ge=1, le=50),
          full: bool = False, conn=Conn):
    """The compact brief by default; `project` gives one project in full, `full` everything (see agent.brief)."""
    if project:
        project_or_404(conn, project)
    return agent.brief(conn, project=project, status=status, kind=kind, priority=priority, limit=limit, full=full)


@router.get("/agent/rules")
def rules():
    """The rules the agent works to: the short lists and the whole rule book (docs/GROWTH.md)."""
    return agent.rules()


# ---- filling in a project's details ----

@router.get("/agent/details")
def details_missing(project: str | None = None, limit: int = Query(20, ge=1, le=200), conn=Conn):
    """The projects whose details are incomplete, most important first, with what is already known about each."""
    if project:
        project_or_404(conn, project)
    return profile.gaps(conn, limit=limit, project=project, earning_only=agent.focus(conn) == "earning")


@router.post("/agent/projects/{slug}/fill")
def fill_details(slug: str, body: schemas.AgentFill, conn=Conn):
    """Fill in details that are empty (or that the agent filled before). A detail the owner set is left alone and listed
    under `skipped`. One finished action is logged for what was written."""
    project = project_or_404(conn, slug)
    check_run(conn, body.run_id)
    return profile.fill(conn, project, body.fields.model_dump(exclude_unset=True), body.evidence, body.run_id)


# ---- the switch ----

def state_out(conn) -> dict:
    """Is the agent allowed to start runs, and what its runner last said about itself."""
    saved = get_setting(conn, "agent_state", {}) or {}
    return {"name": identity.NAME, "paused": bool(saved.get("paused")), "note": saved.get("note", ""),
            "changed_at": saved.get("changed_at"),
            "runner": get_setting(conn, "agent_runner", None), "budget": agent.budget(conn), "focus": agent.focus(conn)}


@router.get("/agent/state")
def state(conn=Conn):
    return state_out(conn)


@router.post("/agent/state")
def set_state(body: schemas.AgentState, conn=Conn):
    """Pause or resume the agent. While paused no run can start; a run already going finishes."""
    set_setting(conn, "agent_state", {"paused": body.paused, "note": body.note, "changed_at": db.now()})
    return state_out(conn)


@router.get("/agent/budget")
def budget(run_id: int | None = None, engine: str | None = None, model: str = "",
           run_limit_usd: float | None = Query(None, gt=0, le=100_000), conn=Conn):
    """What the agent may spend this week and on one run, what it has spent since Monday, and whether a run may
    start."""
    policy = (agent.call_budget(conn, row_or_404(conn, "agent_runs", run_id, "agent run"), run_limit_usd)
              if run_id is not None else agent.budget(conn))
    if engine and policy["allowed"]:
        if why := agent.engine_refusal(conn, policy, engine, model):
            policy.update(allowed=False, why=why)
    return policy


@router.post("/agent/unpriced-engines")
def unpriced_engines(body: schemas.UnpricedEngines, conn=Conn):
    """Allow subscription engines whose usage cannot be priced in dollars."""
    set_setting(conn, "agent_allow_unpriced", body.enabled)
    return agent.budget(conn)


@router.post("/agent/budget")
def set_budget(body: schemas.AgentBudget, conn=Conn):
    """Set the weekly and per-run caps in US dollars as the engines report cost (null removes a cap). Once the
    week's runs have cost the weekly cap, starting a run is a 409 until Monday."""
    set_setting(conn, "agent_budget", {**body.model_dump(), "changed_at": db.now()})
    return agent.budget(conn)


@router.post("/agent/scope")
def set_scope(body: schemas.AgentScope, conn=Conn):
    """'earning': the agent works only on projects that earn or are built to earn. 'all': on every project."""
    set_setting(conn, "agent_scope", body.focus)
    return state_out(conn)


@router.post("/agent/runner")
def runner_report(body: schemas.AgentRunner, conn=Conn):
    """The runner says how it is set up (its schedule, model and limits) each time it wakes, so the Agent page can
    show them. It cannot change the pause switch."""
    set_setting(conn, "agent_runner", {**sent(body), "seen_at": db.now()})
    return state_out(conn)


# ---- runs ----

@router.get("/agent/runs")
def list_runs(limit: int = Query(20, ge=1, le=200), conn=Conn):
    return {"runs": agent.runs(conn, limit)}


@router.post("/agent/runs/skipped", status_code=201)
def skipped_run(body: schemas.SkippedRun, conn=Conn):
    now = db.now()
    run_id = insert(conn, "agent_runs", {"started_at": now, "finished_at": now, "skipped": 1,
                                         "engine": "none", "summary": body.reason, "cost_usd": 0})
    return run_shown(conn, run_id)


@router.post("/agent/runs", status_code=201)
def start_run(body: schemas.RunCreate, conn=Conn):
    """Start a run. With `project` it is that project's owner run: the project's weekly owner budget must also
    have room (see logic/owner.py), and the run's cost counts against it."""
    conn.execute("BEGIN IMMEDIATE")
    if state_out(conn)["paused"]:
        raise HTTPException(409, "the agent is paused: resume it on the Agent page before starting a run")
    spend = agent.budget(conn)
    if not spend["allowed"]:
        raise HTTPException(409, f"no run started: {spend['why']}")
    project = project_or_404(conn, body.project) if body.project else None
    if project:
        owner.check_run(conn, project)
    run_id = insert(conn, "agent_runs", {"started_at": db.now(), "engine": body.engine, "summary": body.summary,
                                         "project_id": project["id"] if project else None})
    return run_shown(conn, run_id)


@router.post("/agent/runs/{run_id}/calls", status_code=201)
def reserve_call(run_id: int, body: schemas.CallReservation, conn=Conn):
    """Serialize the headroom check with the hold, before any process can start the model."""
    conn.execute("BEGIN IMMEDIATE")
    run = row_or_404(conn, "agent_runs", run_id, "agent run")
    b = agent.call_budget(conn, run, body.run_limit_usd)
    if run["skipped"] or run["started_at"] < b["week_from"]:
        raise HTTPException(409, "a model call needs a run in the current budget week")
    if not b["allowed"]:
        raise HTTPException(409, b["why"])
    if why := agent.engine_refusal(conn, b, body.engine, body.model):
        raise HTTPException(409, why)
    left = b["call_remaining_usd"]
    if left is None or body.estimate_usd > left:
        raise HTTPException(409, f"{body.purpose} needs ${body.estimate_usd:g}, ${left or 0:g} of budget remains")
    if body.engine == "deepseek" and db.row(conn, "SELECT id FROM agent_calls WHERE engine='deepseek' "
                                            "AND settled_at IS NULL"):
        raise HTTPException(409, "another DeepSeek balance measurement is outstanding")
    call_id = insert(conn, "agent_calls", {**body.model_dump(exclude={"run_limit_usd"}), "run_id": run_id})
    return {"id": call_id, "available_usd": left}


@router.get("/agent/runs/{run_id}/calls")
def run_calls(run_id: int, conn=Conn):
    return {"calls": db.rows(conn, "SELECT * FROM agent_calls WHERE run_id=? ORDER BY id", (run_id,))}


@router.patch("/agent/calls/{call_id}")
def settle_call(call_id: int, body: schemas.CallSettlement, conn=Conn):
    """Replace the hold with the measured charge once. A repeated report cannot charge twice."""
    conn.execute("BEGIN IMMEDIATE")
    record = row_or_404(conn, "agent_calls", call_id, "model call")
    if record["settled_at"]:
        if record["cost_usd"] != body.cost_usd:
            raise HTTPException(409, "the call has already been reconciled")
        return record
    update(conn, "agent_calls", call_id, {"cost_usd": body.cost_usd, "settled_at": db.now()})
    if body.cost_usd is not None:
        conn.execute("UPDATE agent_runs SET cost_usd=ROUND(COALESCE(cost_usd,0)+?,6) WHERE id=?",
                     (body.cost_usd, record["run_id"]))
    return row_or_404(conn, "agent_calls", call_id, "model call")


@router.patch("/agent/runs/{run_id}")
def change_run(run_id: int, body: schemas.RunPatch, background: BackgroundTasks, conn=Conn):
    """Sending `ok` (or `finished: true`) closes the run and stamps finished_at. The first time a run closes, its
    summary is posted to Discord (when SP_DISCORD_WEBHOOK is set)."""
    conn.execute("BEGIN IMMEDIATE")
    before = row_or_404(conn, "agent_runs", run_id, "agent run")
    values = sent(body)
    finished = values.pop("finished", False) or "ok" in values
    if "ok" in values:
        values["ok"] = int(values["ok"])
    if finished:
        values["finished_at"] = db.now()
    if access.actor.get() == "gaffer" and "cost_usd" in values:
        if db.row(conn, "SELECT id FROM agent_calls WHERE run_id=? LIMIT 1", (run_id,)):
            raise HTTPException(409, "report the cost against the individual call")
        # Older workers report a run total. They may only increase it.
        cost = values.pop("cost_usd")
        recorded = conn.execute("UPDATE agent_runs SET cost_usd=? WHERE id=? AND (cost_usd IS NULL OR cost_usd<=?)",
                                (cost, run_id, cost))
        if not recorded.rowcount:
            raise HTTPException(403, "only the operator may reduce a recorded run cost")
    update(conn, "agent_runs", run_id, values)
    if finished and not before["finished_at"]:
        background.add_task(notify.post, notify.run_text(agent.run(conn, run_id)))
    return run_shown(conn, run_id)


# ---- actions ----

@router.get("/actions")
def list_actions(status: str | None = None, project: str | None = None, run: int | None = None,
                 limit: int = Query(200, ge=1, le=1000), conn=Conn):
    statuses = tuple(agent.MOVES)
    if status and status not in statuses:
        raise HTTPException(422, f"status: must be one of {', '.join(statuses)}")
    project_id = project_or_404(conn, project)["id"] if project else None
    return {"actions": agent.actions(conn, status or None, project_id, run, limit)}


@router.post("/actions", status_code=201)
def create_action(body: schemas.ActionCreate, background: BackgroundTasks, conn=Conn):
    """Log something done, or propose something. The project's agent_mode decides what the agent may log."""
    project = project_or_404(conn, body.project) if body.project else None
    check_run(conn, body.run_id)
    if body.author == "agent" and body.status == "proposed" and spend.plain_spending(body.title):
        raise HTTPException(409, "this reads as spending money, which is never a plain action: propose it with "
                                 "POST /api/projects/{slug}/spend (a trial with its business case), so the budget, "
                                 "the maximum drawdown and the freeze apply")
    agent.check_scope(conn, project, body.author)
    risk = agent.check_new(body.risk, body.status, body.author, project["agent_mode"] if project else None)
    values = body.model_dump(exclude={"project"})
    now = db.now()
    values.update(risk=risk, project_id=project["id"] if project else None, created_at=now,
                  done_at=now if body.status in ("done", "failed") else None)
    made = action_or_404(conn, insert(conn, "actions", values))
    if waits(made):
        background.add_task(notify.post, notify.approval_text(made))
    return action_out(made)


@router.patch("/actions/{action_id}")
def change_action(action_id: int, body: schemas.ActionPatch, background: BackgroundTasks, conn=Conn):
    conn.execute("BEGIN IMMEDIATE")          # a rejection that lands first must be seen here
    found = action_or_404(conn, action_id)
    if found["kind"] in radar_tests.APPROVAL_KINDS:
        raise HTTPException(409, "a demand proposal may only be approved or rejected as proposed")
    values = sent(body, nullable=("run_id",))
    check_run(conn, values.get("run_id"))
    acting = found
    if access.actor.get() == "gaffer" and found["project"]:
        project = project_or_404(conn, found["project"])
        agent.check_scope(conn, project, "agent")
        if project["agent_mode"] == "off":
            raise HTTPException(403, "the agent is switched off for this project")
        acting = {**found, "author": "agent"}
    values["risk"] = agent.check_change(acting, values.get("status"), values.get("risk"), found["project_agent_mode"],
                                        edits=values)
    if agent.clears_decision(found, values.get("status")):
        values["decided_at"] = None
    if values.get("status") in ("done", "failed") and values["status"] != found["status"]:
        values["done_at"] = db.now()
    elif values.get("status") in ("running", "proposed"):
        values["done_at"] = None
    update(conn, "actions", action_id, values)
    after = action_or_404(conn, action_id)
    if waits(after) and not waits(found):
        background.add_task(notify.post, notify.approval_text(after))
    return action_out(after)


def decide(conn, action_id: int, decision: str, note: str, approver: str = "owner") -> dict:
    """The same code path as an approval under the owner's delegated limits (logic/approvals.py)."""
    action_or_404(conn, action_id)
    return action_out(approvals.decide(conn, action_id, decision, note, approver))


@router.post("/actions/{action_id}/approve")
def approve(action_id: int, request: Request, body: schemas.Decision | None = None, conn=Conn):
    """Operator decisions on spend and owner settings also go through the existing approval-key check."""
    refused = spend.owner_refusal(action_or_404(conn, action_id), request.headers,
                                owner_request=owner.is_request(conn, action_id))
    if refused:
        raise HTTPException(refused.get("status", 403), refused["why"],
                            headers={"X-Owner-Key": "needed"} if refused["key"] else None)
    operator = access.operator_request(request.headers)
    return decide(conn, action_id, "approve", body.note if body else "", "owner" if operator else "api")


@router.post("/actions/{action_id}/reject")
def reject(action_id: int, body: schemas.Decision | None = None, conn=Conn):
    return decide(conn, action_id, "reject", body.note if body else "")
