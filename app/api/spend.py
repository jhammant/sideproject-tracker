"""Real money: launch budgets, the maximum drawdown, and the week-long trials spent against them (rules in
logic/spend.py, logic/spend_case.py and logic/spend_trials.py).

Both roles may propose a trial, record actuals, log a change or a reading, stop and file the review.
The operator can pause a whole item immediately. Setting an
envelope, setting the portfolio caps, setting or raising the delegated limits, resuming an item and marking a trial
live are the owner's: each answers 202 with an approval action, and changes nothing until they approve that action. An
envelope request or a trial inside the limits the owner delegated is approved by the tracker at once (logic/limits.py).
"""
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints, model_validator

from .. import access, config, db
from ..logic import agent, limits, notify, spend, spend_case, spend_trials
from ..logic.agent import shown
from . import schemas
from .common import Conn, project_or_404

router = APIRouter(prefix="/api")

Pounds = Annotated[float, Field(ge=0, le=1_000_000)]
Positive = Annotated[float, Field(gt=0, le=1_000_000)]
Vendor = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Evidence = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
VariantId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_-]{1,20}$")]
Platform = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
Count = Annotated[int, Field(ge=0, le=100_000_000)]
Metric = Literal["cost_per_signup", "cost_per_checkout", "cost_per_paid", "click_through"]


class Variant(schemas.Body):
    id: VariantId
    text: Text                                     # the ad copy exactly as it will run


class Creative(schemas.Body):
    variants: list[Variant] = Field(default_factory=list, max_length=10)
    image: Long = ""                               # what the image shows ('' for text-only ads)


class Proposal(schemas.Body):
    kind: Literal["ads", "listing", "sponsorship", "tool", "other"]
    vendor: Vendor
    what: schemas.Title
    amount_gbp: Positive                           # the trial's total
    daily_cap_gbp: Positive
    starts_on: schemas.Day
    ends_on: schemas.Day                           # at most starts_on + 7
    hypothesis: Text                               # what we will learn
    metric: Metric
    success_threshold: Positive                    # most £ per result, or least click-through % for click_through
    stop_rule: Text
    creative: Creative | None = None               # required for ads, listing and sponsorship
    landing_url: schemas.Url = ""                  # required for ads, listing and sponsorship; tagged for you
    platform: Platform | None = None               # utm_source; made from the vendor when left out
    targeting: Long = ""                           # required for ads, listing and sponsorship
    mode: Literal["manual", "api"] = "manual"
    business_case: dict                            # checked in logic/spend_case.py: 422 names what is missing
    panel_id: int | None = None                    # the model panel the figures rest on (POST /api/panels)
    why: Long = ""
    run_id: int | None = None
    author: schemas.Author = "agent"

    @model_validator(mode="after")
    def a_week_at_most(self):
        if self.ends_on < self.starts_on:
            raise ValueError("ends_on: must be on or after starts_on")
        latest = (date.fromisoformat(self.starts_on) + timedelta(days=spend_case.MAX_DAYS)).isoformat()
        if self.ends_on > latest:
            raise ValueError(f"ends_on: a trial ends at most {spend_case.MAX_DAYS} days after it starts, so on or before "
                             f"{latest}; a longer run is a second trial, proposed after this one's review")
        if self.daily_cap_gbp > self.amount_gbp + spend.PENNY:
            raise ValueError("daily_cap_gbp: must not be more than amount_gbp, the trial's total")
        ids = [v.id for v in (self.creative.variants if self.creative else [])]
        if len(ids) != len(set(ids)):
            raise ValueError("creative.variants: each variant needs its own id")
        return self


class Envelope(schemas.Body):
    launch_budget_gbp: Pounds
    max_drawdown_gbp: Pounds
    note: schemas.Line = ""
    run_id: int | None = None
    author: schemas.Author = "agent"


class Caps(schemas.Body):
    portfolio_max_drawdown_gbp: Pounds
    portfolio_monthly_cap_gbp: Pounds
    note: schemas.Line = ""
    run_id: int | None = None
    author: schemas.Author = "agent"


class Limits(schemas.Body):
    """the owner's delegated approval limits (logic/limits.py). £0 (or a null stage) delegates nothing of that kind."""
    site_budget_max_gbp: Pounds                    # a site's launch budget and maximum drawdown, each at most
    site_budgets_total_max_gbp: Pounds             # every site's launch budgets together, at most
    trial_max_gbp: Pounds                          # a spend trial's total, at most
    owner_enable_max_stage: Annotated[int, Field(ge=0, le=4)] | None = None   # an owner for a site at most this stage
    expires_on: schemas.Day                        # after it, nothing is approved under the limits
    note: schemas.Line = ""
    run_id: int | None = None
    author: schemas.Author = "agent"


class Actual(schemas.Body):
    actual_gbp: Pounds                             # the total spent on the item so far, as the platform shows it
    evidence: Evidence                             # where the figure was read: a link or the platform's screen
    run_id: int | None = None
    author: schemas.Author = "agent"


class Note(schemas.Body):
    note: schemas.Line = ""
    run_id: int | None = None
    author: schemas.Author = "agent"


class LogEntry(schemas.Body):
    kind: Literal["change", "reading"]
    change: Literal["pause_variant", "resume_variant", "pause_target", "resume_target", "shift_budget"] | None = None
    target: schemas.Line = ""                      # the variant id, keyword or placement
    split: dict[VariantId, Pounds] | None = None   # shift_budget: £ a day per approved variant
    why: Long = ""
    day: schemas.Day | None = None                 # a reading's day (today when left out)
    impressions: Count | None = None
    clicks: Count | None = None
    visits: Count | None = None                    # by the trial's UTM campaign, from the tracker's analytics
    signups: Count | None = None
    checkouts: Count | None = None
    paid: Count | None = None
    note: Long = ""
    run_id: int | None = None
    author: schemas.Author = "agent"

    @model_validator(mode="after")
    def complete(self):
        if self.kind == "change":
            if not self.change:
                raise ValueError("change: say which change (pause_variant, resume_variant, pause_target, "
                                 "resume_target or shift_budget)")
            if not self.why:
                raise ValueError("why: every change says why")
            if self.change == "shift_budget" and not self.split:
                raise ValueError("split: shift_budget gives the new £ a day for each variant")
            if self.change != "shift_budget" and not self.target:
                raise ValueError("target: the variant, keyword or placement")
        elif not self.note and all(getattr(self, key) is None for key in spend_trials.READING_FIGURES):
            raise ValueError("a reading needs at least one figure or a note")
        return self


class Review(schemas.Body):
    impressions: Count | None = None               # where the platform reports them
    clicks: Count | None = None
    visits: Count                                  # by the trial's UTM campaign
    signups: Count | None = None                   # funnel events; null where not measured
    checkouts: Count | None = None
    paid: Count | None = None
    revenue_gbp: Pounds = 0                        # taken from the trial's customers so far
    verdict: Literal["win", "loss", "inconclusive"]
    learnings: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    recommendation: Literal["stop", "repeat", "scale"]   # scaling is a new proposal with a new figure
    run_id: int | None = None
    author: schemas.Author = "agent"


def check_run(conn, run_id: int | None) -> None:
    if run_id is not None and not db.row(conn, "SELECT id FROM agent_runs WHERE id = ?", (run_id,)):
        raise HTTPException(422, f"run_id: no agent run with the id {run_id}")


def settled(conn, background: BackgroundTasks, writing: bool = True) -> None:
    """Apply the owner's decisions since the last look; alerts go to Discord after the response. A request that writes
    takes the write lock first, so its checks and its write see the same figures; a read takes it only when there
    is something to settle (logic/spend.py, `settle`)."""
    if writing:
        spend.hold(conn)
    for text in spend.settle(conn):
        background.add_task(notify.post, text)


def item_or_404(conn, item_id: int) -> dict:
    found = spend.item(conn, item_id)
    if not found:
        raise HTTPException(404, f"no spend item with the id {item_id}")
    return found


def item_to_manage(conn, item_id: int, run_id: int | None, background: BackgroundTasks, *,
                   stopping: bool = False) -> dict:
    """The item, once the caller may record on it, stop it or review it. In a project in 'propose' mode the owner's
    approval of a trial covers running it, so Gaffer may; an item they have not approved it may only stop, which
    withdraws it. A project that is off refuses both, and so does one out of scope (an approved trial keeps its project
    in scope until it is reviewed: logic/agent.py, `in_scope`)."""
    item_or_404(conn, item_id)
    settled(conn, background)                      # an approval given since the last look counts, for the scope too
    found = spend.item(conn, item_id)
    agent.check_write_id(conn, found["project_id"], proposal=stopping or found["approved_gbp"] is not None)
    check_run(conn, run_id)
    return found


def waiting(change: dict, action: dict, spend_now: dict) -> dict:
    return {"waiting_for_owner": True, "change": change, "action": shown(action),
            "note": f"Nothing changes until {config.OWNER_REF} approves action {action['id']} (the Approve button in the console; "
                    "approving spending is refused from anywhere else).", "spend": spend_now}


def answer(conn, item_id: int, **extra) -> dict:
    found = spend.item(conn, item_id)
    return {"item": spend.items_out(conn, [found], spend.history(conn, [item_id]))[0], **extra,
            "spend": spend.project_spend(conn, project_or_404(conn, found["project"]))}


@router.get("/spend")
def portfolio(background: BackgroundTasks, conn=Conn):
    """Every project with an envelope or an item, the portfolio's totals and caps, what waits for the owner, the last trial
    reviews and the calibration of past plans."""
    settled(conn, background, writing=False)
    return spend.portfolio_spend(conn)


@router.get("/spend/reviews")
def trial_reviews(limit: int = Query(10, ge=1, le=100), conn=Conn):
    """The newest trial reviews across every site, one line each: what owners read before proposing."""
    return {"reviews": spend_trials.reviews(conn, limit)}


@router.get("/spend/calibration")
def calibration(conn=Conn):
    """How far past plans were from what happened, line by line."""
    return spend_trials.calibration(conn)


@router.get("/spend/items")
def spend_items(background: BackgroundTasks, project: str | None = None, conn=Conn):
    """The Spend page: every site's items, newest first, grouped (needs a budget, waiting for approval, live, in
    review, closed), each with its business case, model panel and site figures; the portfolio's totals and caps."""
    project_id = project_or_404(conn, project)["id"] if project else None
    settled(conn, background, writing=False)
    return spend.page(conn, project_id)


@router.get("/spend/limits")
def get_limits(background: BackgroundTasks, conn=Conn):
    """the owner's delegated approval limits: the figures, whether they are in force (and why not), what was approved
    under them, and what waits for the owner outside them with the limit each exceeds."""
    settled(conn, background, writing=False)
    return limits.out(conn)


def limits_author(request: Request, author: str) -> str:
    """Use the authenticated operator, or the existing origin-based author in tokenless local mode."""
    console = access.operator_request(request.headers)
    return access.domain_author("api" if author == "owner" and not console else author)


@router.put("/spend/limits", status_code=202)
def set_limits(body: Limits, request: Request, response: Response, background: BackgroundTasks, conn=Conn):
    """Set the delegated limits. Raising any of them is the owner's alone, like the portfolio caps: `202` with an approval
    action (kind `spend`, which needs their key; `409` while SP_OWNER_KEY is not configured), and every request waiting
    is checked against them once when they approve. Narrowing them (lower figures, an earlier expiry) needs no key:
    `200`, applied at once."""
    check_run(conn, body.run_id)
    settled(conn, background)
    asked = limits.ask(conn, body.model_dump(include=set(limits.FIELDS)), limits_author(request, body.author),
                       body.note, body.run_id)
    if asked["applied"]:
        response.status_code = 200
        for text in asked["alerts"]:
            background.add_task(notify.post, text)
        return {"waiting_for_owner": False, "applied": True, "limits": limits.out(conn)}
    background.add_task(notify.post, notify.approval_text(asked["action"]))
    return {**waiting(asked["change"], asked["action"], spend.portfolio_spend(conn)), "applied": False,
            "raised": asked["raised"], "limits": limits.out(conn)}


@router.delete("/spend/limits")
def clear_limits(request: Request, background: BackgroundTasks, author: schemas.Author = "agent", conn=Conn):
    """Clear the delegated limits: from now on everything waits for the owner. No additional approval key: it only takes room away."""
    settled(conn, background)
    for text in limits.clear(conn, limits_author(request, author)):
        background.add_task(notify.post, text)
    return {"cleared": True, "limits": limits.out(conn)}


@router.get("/spend/{item_id}")
def spend_item(item_id: int, background: BackgroundTasks, conn=Conn):
    """One item as the Spend page shows it (the link each Discord post carries: #/spend/<id>)."""
    item_or_404(conn, item_id)
    settled(conn, background, writing=False)
    return spend.one(conn, item_id)


@router.put("/spend/settings", status_code=202)
def set_caps(body: Caps, background: BackgroundTasks, conn=Conn):
    """the owner only: asks for the two portfolio caps. Takes effect when the owner approves the action it creates."""
    check_run(conn, body.run_id)
    settled(conn, background)
    change, made = spend.ask_settings(conn, body.portfolio_max_drawdown_gbp, body.portfolio_monthly_cap_gbp,
                                      body.author, body.note, body.run_id)
    background.add_task(notify.post, notify.approval_text(made))
    return waiting(change, made, spend.portfolio_spend(conn))


@router.get("/projects/{slug}/spend")
def project_spend(slug: str, background: BackgroundTasks, conn=Conn):
    project = project_or_404(conn, slug)
    settled(conn, background, writing=False)
    return spend.project_spend(conn, project)


@router.put("/projects/{slug}/spend/envelope", status_code=202)
def set_envelope(slug: str, body: Envelope, response: Response, background: BackgroundTasks, conn=Conn):
    """the owner only: asks for a launch budget and a maximum drawdown. Takes effect when the owner approves the action, or at
    once (`200`, `approved_under_limit`) when it is inside the limits they delegated (logic/limits.py)."""
    project = project_or_404(conn, slug)
    check_run(conn, body.run_id)
    settled(conn, background)
    change, made = spend.ask_envelope(conn, project, body.launch_budget_gbp, body.max_drawdown_gbp, body.author,
                                      body.note, body.run_id)
    decided = limits.consider(conn, "envelope", change["id"])
    for text in decided["alerts"]:
        background.add_task(notify.post, text)
    if decided["approved"]:
        response.status_code = 200
        return {"waiting_for_owner": False, "approved_under_limit": True,
                "change": spend.change_out(db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (change["id"],))),
                "action": shown(agent.action(conn, made["id"])), "spend": spend.project_spend(conn, project)}
    background.add_task(notify.post, notify.approval_text(made, decided["line"]))
    return {**waiting(change, made, spend.project_spend(conn, project)), "approved_under_limit": False,
            "limit_why": decided["why"]}


@router.post("/projects/{slug}/spend", status_code=201)
def propose(slug: str, body: Proposal, background: BackgroundTasks, conn=Conn):
    """Propose a trial: the item and, when it fits, an approval action for its exact amount. A complete proposal that
    does not fit is kept as `needs_budget` with what is short (`action` null) and goes to the owner when a budget they raise
    makes room. 422 when the trial or its business case is incomplete; 409 when spending is frozen or the site
    already has an open trial. Each new proposal or needs-budget item is posted to Discord once, as Gaffer."""
    project = project_or_404(conn, slug)
    check_run(conn, body.run_id)
    settled(conn, background)
    made_item, made = spend.propose(conn, project, body.model_dump())
    decided = limits.consider(conn, "trial", made_item["id"]) if made else {"approved": False, "alerts": [],
                                                                             "line": "", "why": ""}
    for text in decided["alerts"] + spend.announce(conn, made_item["id"], decided["line"]):
        background.add_task(notify.post, text)
    found = spend.item(conn, made_item["id"])
    out = spend.items_out(conn, [found], spend.history(conn, [found["id"]]))[0]
    return {"item": out, "action": shown(agent.action(conn, made["id"])) if made else None,
            "needs_budget": made is None, "approved_under_limit": decided["approved"], "limit_why": decided["why"],
            "why": f"It waits for a budget: {spend.short_text(out['budget_short'])}." if made is None else "",
            "spend": spend.project_spend(conn, project)}


@router.post("/spend/{item_id}/actual")
def record_actual(item_id: int, body: Actual, background: BackgroundTasks, conn=Conn):
    """The total spent on the item so far. More than the owner approved freezes the project."""
    found = item_to_manage(conn, item_id, body.run_id, background)
    for text in spend.record_actual(conn, found, body.actual_gbp, body.evidence,
                                    author=body.author, run_id=body.run_id):
        background.add_task(notify.post, text)
    return answer(conn, item_id)


@router.post("/spend/{item_id}/log", status_code=201)
def log_entry(item_id: int, body: LogEntry, background: BackgroundTasks, conn=Conn):
    """A management change within what the owner approved (409 beyond it), or a daily reading."""
    found = item_to_manage(conn, item_id, body.run_id, background)
    entry, task = spend_trials.log_entry(conn, found, body.model_dump())
    return answer(conn, item_id, entry=entry, task_for_owner=task)


@router.post("/spend/{item_id}/review", status_code=201)
def review(item_id: int, body: Review, background: BackgroundTasks, conn=Conn):
    """Close a trial that ran (on its last day, or once stopped) with its review."""
    found = item_to_manage(conn, item_id, body.run_id, background)
    _, experiment, text = spend_trials.review(conn, found, body.model_dump())
    background.add_task(notify.post, text)
    return answer(conn, item_id, experiment=experiment)


@router.post("/spend/{item_id}/pause")
def pause(item_id: int, background: BackgroundTasks, body: Note | None = None, conn=Conn):
    """The operator can pause a whole item immediately."""
    item_or_404(conn, item_id)
    settled(conn, background)
    spend.pause(conn, spend.item(conn, item_id), body.note if body else "",
                body.author if body else access.domain_author("agent"), body.run_id if body else None)
    return answer(conn, item_id)


@router.post("/spend/{item_id}/stop")
def stop(item_id: int, background: BackgroundTasks, body: Note | None = None, conn=Conn):
    """Stopped is final. A new start is a new proposal."""
    found = item_to_manage(conn, item_id, body.run_id if body else None, background, stopping=True)
    spend.stop(conn, found, body.note if body else "", body.author if body else access.domain_author("agent"),
               body.run_id if body else None)
    return answer(conn, item_id)


def owner_request(conn, item_id: int, background: BackgroundTasks, body: Note | None, ask) -> dict:
    item_or_404(conn, item_id)
    if body:
        check_run(conn, body.run_id)
    settled(conn, background)
    change, made, new = ask(conn, spend.item(conn, item_id), body.author if body else access.domain_author("agent"),
                            body.note if body else "", body.run_id if body else None)
    if new:
        background.add_task(notify.post, notify.approval_text(made))
    found = spend.item(conn, item_id)
    return waiting(change, made, spend.project_spend(conn, project_or_404(conn, found["project"])))


@router.post("/spend/{item_id}/resume", status_code=202)
def resume(item_id: int, background: BackgroundTasks, body: Note | None = None, conn=Conn):
    """the owner only: asks to resume a paused item. Headroom is checked now and again when the owner approves."""
    return owner_request(conn, item_id, background, body, spend.ask_resume)


@router.post("/spend/{item_id}/live", status_code=202)
def live(item_id: int, background: BackgroundTasks, body: Note | None = None, conn=Conn):
    """the owner only: says an approved trial is set up and live on the platform. Takes effect when the owner approves."""
    return owner_request(conn, item_id, background, body, spend.ask_live)
