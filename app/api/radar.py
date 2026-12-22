"""The demand radar (logic/radar.py, radar_tests.py, radar_import.py; the sources are collectors/radar.py).

    GET   /api/demand/radar                          the Demand page: this week's eight (top_by_lane: 3 changes, 5 new
                                                      ideas), every opportunity, the tests, the sources and their
                                                      status, the last imports, the seed keywords
    GET   /api/demand/signals?since=&source=&limit=  raw signals seen since a day or time (the radar pass reads these),
                                                      at most `limit` per source
    GET   /api/demand/keywords.csv                   every open opportunity's keywords, one a line (Keyword Planner)
    PUT   /api/demand/opportunities                  the radar pass's weekly set, idempotent by each one's key; each
                                                      item may carry its lane (modify | new) and target_project
    GET   /api/demand/opportunities?state=&week=     ranked, each with its score parts, evidence, panel, test, lane
                                                      and newest brief
    GET   /api/demand/opportunities/{id}
    POST  /api/demand/opportunities/{id}/panel       {panel_id}: the model panel made for it (POST /api/panels, subject
                                                      demand:<its key>)
    GET   /api/demand/opportunities/{id}/brief-pack  what the runner gives the model for its brief: the tracker's
                                                      figures, the evidence to cite, the shape and the rules
    POST  /api/demand/opportunities/{id}/brief       {body, markdown, engine, cost_usd, run_id}: Gaffer's brief, checked
                                                      (422 with the reasons); the next version
    GET   /api/demand/opportunities/{id}/brief       the newest brief (404 when there is none)
    POST  /api/demand/opportunities/{id}/hand        Hand to <Site>, the owner only (the console): a change brief becomes a
                                                      task on the target project; the opportunity is handed
    POST  /api/demand/opportunities/{id}/outcome     four weeks after a handed task is done: the clicks before and after
    POST  /api/demand/opportunities/{id}/test        Test this, the owner only (the console): the test, an idea project and
                                                      the owner's task (with the brief's validation spec)
    POST  /api/demand/opportunities/{id}/dismiss     {reason}: for good (a later pass never puts it back)
    POST  /api/demand/opportunities/{id}/watch       {watch: true|false}
    POST  /api/demand/opportunities/{id}/reopen      the owner only (the console): a dismissed or killed one back on the list
    GET   /api/demand/tests                          every validation test, with what the tracker measured for its page
    GET   /api/demand/tests/{id}
    PATCH /api/demand/tests/{id}                     the page going live (page_url: its host joins the idea project;
                                                      started_on); the bar, price and length are the owner's (the console)
    POST  /api/demand/tests/{id}/review              day 7: the figures (the measured ones when left out) and the
                                                      verdict (build | kill | extend)
    POST  /api/demand/tests/{id}/plan                Plan the build, the owner only (the console), after a pass: one task per
                                                      MVP feature of the brief; the idea project is building
    POST  /api/demand/import                         a Keyword Planner CSV export, as JSON {"csv", "filename"}
    GET   /api/demand/sources                        each source's status, and the setup step for those not connected
    POST  /api/demand/sources/{collector}/collect    collect one source now, even if this week's is done (not twice
                                                      within COLLECT_COOLDOWN_MINUTES)
"""
import importlib
import math
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import ConfigDict, Field, StringConstraints, model_validator

from .. import access, config, db
from ..logic import agent, notify, radar, radar_briefs, radar_import, radar_tests
from ..logic.util import parse_day
from . import schemas
from .common import Conn, authorize_project_id

router = APIRouter(prefix="/api/demand")
COLLECT_COOLDOWN_MINUTES = 15        # "Collect now" again within this is refused: a modest rate for each service

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Count = Annotated[int, Field(ge=0, le=100_000_000)]
Pounds = Annotated[float, Field(ge=0, le=1_000_000)]


class Evidence(schemas.Body):
    title: Short
    url: schemas.Url = ""


class Opportunity(schemas.Body):
    key: Key = ""                                  # stable across weeks; made from the name when left out
    name: schemas.Title                            # the need, named
    who: Short = ""                                # who has it
    summary: Text = ""
    why_now: Text = ""
    keywords: list[Phrase] = Field(default_factory=list, max_length=radar.MAX_KEYWORDS)
    wiki_article: Short = ""                       # an English Wikipedia article for the interest trend
    evidence: list[Evidence] = Field(default_factory=list, max_length=radar.MAX_EVIDENCE)
    signal_ids: list[int] = Field(default_factory=list, max_length=500)
    parts: dict = Field(default_factory=dict)      # part -> {"value": 0-5 or null, "evidence"}: checked in logic
    lane: Literal["", "modify", "new"] | None = ""  # left out (or null): the tracker's default (radar.default_lane)
    target_project: Annotated[str, StringConstraints(strip_whitespace=True, max_length=63)] | None = ""  # modify


class WeeklySet(schemas.Body):
    opportunities: list[Opportunity] = Field(max_length=100)
    week: schemas.Day | None = None                # the Monday of the pass (this week's when left out)
    run_id: int | None = None
    author: schemas.Author = "agent"


class PanelLink(schemas.Body):
    panel_id: int


class Dismissal(schemas.Body):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
    author: schemas.Author = "owner"


class Watching(schemas.Body):
    watch: bool = True
    author: schemas.Author = "owner"


class TestStart(schemas.Body):
    hypothesis: Text = ""
    bar_signup_pct: Annotated[float, Field(gt=0, le=100)] | None = None
    bar_preorders: Annotated[int, Field(ge=1, le=1000)] | None = None
    days: Annotated[int, Field(ge=3, le=30)] | None = None
    author: schemas.Author = "owner"


class TestChange(schemas.Body):
    page_url: schemas.Url | None = None
    started_on: schemas.Day | None = None
    hypothesis: Text | None = None
    bar_signup_pct: Annotated[float, Field(gt=0, le=100)] | None = None
    bar_preorders: Annotated[int, Field(ge=1, le=1000)] | None = None
    price_gbp: Annotated[float, Field(gt=0, le=100_000)] | None = None
    days: Annotated[int, Field(ge=3, le=30)] | None = None


class TestReview(schemas.Body):
    visits: Count | None = None                    # the tracker's measured figures when left out
    signups: Count | None = None
    preorders: Count | None = None                 # only when the test had a price (a pre-order link); measured
    cost_gbp: Pounds | None = None                 # spent on the test; the trial's actual when left out
    verdict: Literal["build", "kill", "extend"]
    why: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=2000)]
    run_id: int | None = None
    author: schemas.Author = "agent"


class BriefIn(schemas.Body):
    """Gaffer's brief. `body` is checked field by field in logic/radar_briefs.py; `markdown` is accepted but the
    tracker renders its own from the checked body, so every figure in it is the tracker's. Other fields the runner
    sends about itself are ignored."""
    model_config = ConfigDict(extra="ignore")
    body: dict
    markdown: Annotated[str, StringConstraints(max_length=50_000)] = ""
    engine: Short = ""
    cost_usd: Annotated[float, Field(ge=0, le=100)] | None = None
    run_id: int | None = None


class Outcome(schemas.Body):
    clicks_after: Count | None = None              # Search Console clicks for the brief's queries now (measured when
    note: Text = ""                                # left out)
    run_id: int | None = None
    author: schemas.Author = "agent"


class Upload(schemas.Body):
    csv: Annotated[str, StringConstraints(max_length=radar_import.MAX_CHARS)]
    filename: Short = ""

    @model_validator(mode="after")
    def not_empty(self):
        if not self.csv.strip():
            raise ValueError("csv: the file is empty")
        return self


def console(request: Request) -> bool:
    """An authenticated operator, or the local console in tokenless mode."""
    return access.operator_request(request.headers)


def who(request: Request, author: str) -> str:
    """'owner' is believed only from the console's own page; anyone else claiming it is 'api'."""
    return access.domain_author("api" if author == "owner" and not console(request) else author)


def opportunity_or_404(conn, opportunity_id: int) -> dict:
    found = radar.by_id(conn, opportunity_id)
    if not found:
        raise HTTPException(404, f"no opportunity with the id {opportunity_id}")
    return found


def test_or_404(conn, test_id: int) -> dict:
    found = radar_tests.row(conn, test_id)
    if not found:
        raise HTTPException(404, f"no validation test with the id {test_id}")
    return found


def since_of(value: str | None) -> str:
    """A day (YYYY-MM-DD) or a time (YYYY-MM-DDTHH:MM:SSZ) as the stored form; 8 days ago when left out."""
    if not value:
        return (datetime.now(timezone.utc) - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if parse_day(value) is None:
        raise HTTPException(422, "since: a day like 2026-11-17 or a time like 2026-11-17T06:30:00Z")
    if len(value) == 10:
        return f"{value}T00:00:00Z"
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "since: a day like 2026-11-17 or a time like 2026-11-17T06:30:00Z") from None
    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_run(conn, run_id: int | None) -> None:
    if run_id is not None and not db.row(conn, "SELECT id FROM agent_runs WHERE id = ?", (run_id,)):
        raise HTTPException(422, f"run_id: no agent run with the id {run_id}")


@router.get("/radar")
def page(conn=Conn):
    return radar.view(conn)


@router.get("/signals")
def signals(since: str | None = None, source: str | None = None, limit: int = Query(500, ge=1, le=5000),
            conn=Conn):
    """Every signal found or found again since `since` (8 days ago by default), at most `limit` from each source,
    the biggest counts first. `by_source` counts them all, and `cut` names each source with more than `limit` (read
    it again with `source=`). Titles, links, counts, short excerpts and figures; never who wrote anything."""
    if source is not None and source not in radar.SOURCE_NAMES:
        raise HTTPException(422, f"source: one of {', '.join(radar.SOURCE_NAMES)}")
    start = since_of(since)
    found = radar.signals(conn, start, source, limit)
    counts = radar.signal_counts(conn, start)
    cut = {name: {"shown": limit, "total": n} for name, n in sorted(counts.items())
           if n > limit and (source is None or name == source)}
    return {"since": start, "count": len(found), "limit": limit, "by_source": counts, "cut": cut, "signals": found,
            "sources": [{k: s[k] for k in ("name", "label", "status", "summary", "collected_at")}
                        for s in radar.sources_view(conn)]}


@router.put("/opportunities")
def put_set(body: WeeklySet, conn=Conn):
    """The radar pass's weekly set. Matched on each one's key: a new key is added, a known one is updated (its state
    is kept), one already tested or dismissed is skipped and named in `skipped`. Sending the same set twice changes
    nothing (`unchanged`). Returns the week's eight as the page ranks them (`top`, and `top_by_lane`: the top 3
    changes and the top 5 new ideas): those are the ones to panel and brief."""
    check_run(conn, body.run_id)
    result = radar.put_opportunities(conn, [o.model_dump() for o in body.opportunities], body.week, body.run_id,
                                     body.author)
    lanes = radar.top_by_lane(conn)
    fields = ("id", "key", "name", "lane", "target_project", "score", "ceiling", "expected", "measured", "panel_id",
              "brief_due", "brief_due_why")
    shown = {lane: [{k: o[k] for k in fields} for o in found] for lane, found in lanes.items()}
    return {**result, "top": [o for lane in radar.LANES for o in shown[lane]], "top_by_lane": shown}


@router.get("/keywords.csv", response_class=PlainTextResponse)
def keywords_csv(conn=Conn):
    """Every open (or watched) opportunity's keywords, best first, one a line, each once, at most 200: paste them into
    Keyword Planner > Discover new keywords, download the ideas and upload them on the Demand page."""
    found = radar.seed_keywords(conn)
    return PlainTextResponse("\n".join(found) + ("\n" if found else ""), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'inline; filename="seed-keywords.csv"'})


@router.get("/opportunities")
def listed(state: str | None = None, week: schemas.Day | None = None, conn=Conn):
    if state is not None and state not in radar.STATES:
        raise HTTPException(422, f"state: one of {', '.join(radar.STATES)}")
    return {"week": radar.latest_week(conn), "opportunities": radar.opportunities(conn, state, week)}


@router.get("/opportunities/{opportunity_id}")
def one(opportunity_id: int, conn=Conn):
    opportunity_or_404(conn, opportunity_id)
    return radar.one(conn, opportunity_id)


@router.post("/opportunities/{opportunity_id}/panel")
def panel(opportunity_id: int, body: PanelLink, conn=Conn):
    """Attach the model panel made for it ("could this make GBP 500 a month within 6 months")."""
    opportunity_or_404(conn, opportunity_id)
    return radar.attach_panel(conn, opportunity_id, body.panel_id)


@router.get("/opportunities/{opportunity_id}/brief-pack")
def brief_pack(opportunity_id: int, conn=Conn):
    """What the runner gives the model for this opportunity's brief: the opportunity, the figures the tracker measured
    (`measured`), the evidence it may cite (`evidence`, each with its `cite`), the required fields, the body's shape for
    its lane and the rules the tracker checks."""
    return radar_briefs.pack(conn, opportunity_or_404(conn, opportunity_id))


@router.post("/opportunities/{opportunity_id}/brief", status_code=201)
def brief_write(opportunity_id: int, body: BriefIn, conn=Conn):
    """Gaffer's brief, checked before it is stored: 422 with every reason (`detail` is the list) when a required field
    is missing, a claim cites nothing behind the opportunity, or a number is in none of its sources nor the tracker's
    figures. The figures the tracker measures replace whatever was sent for them. Returns {"brief"} (the new
    version)."""
    found = opportunity_or_404(conn, opportunity_id)
    check_run(conn, body.run_id)
    try:
        written = radar_briefs.write(conn, found, body.model_dump())
    except radar_briefs.BriefRefused as refused:
        raise HTTPException(422, refused.reasons) from None
    return {"brief": written, "id": written["id"], "version": written["version"]}


@router.get("/opportunities/{opportunity_id}/brief")
def brief_read(opportunity_id: int, conn=Conn):
    opportunity_or_404(conn, opportunity_id)
    found = radar_briefs.newest(conn, opportunity_id)
    if not found:
        raise HTTPException(404, f"opportunity {opportunity_id} has no brief yet")
    return found


@router.post("/opportunities/{opportunity_id}/hand")
def hand(opportunity_id: int, request: Request, conn=Conn):
    """Hand to <Site>, the owner's alone from the console (403 otherwise): the change brief becomes a task in Now on the
    target project (owned by Gaffer · <Site> when its owner is on, else by the owner, with the Open in Claude Code button),
    and the opportunity is handed: never put back by a later pass."""
    found = opportunity_or_404(conn, opportunity_id)
    if not console(request):
        raise HTTPException(403, f"Hand to is {config.OWNER_REF}'s: press it on the Demand page")
    return radar_briefs.hand(conn, found, "owner")


@router.post("/opportunities/{opportunity_id}/outcome", status_code=201)
def outcome(opportunity_id: int, body: Outcome, request: Request, conn=Conn):
    """Four weeks after a handed task is done (409 before), once (409 after): the clicks for the brief's queries now
    (the tracker's Search Console figure when left out) beside those at Hand to, into the opportunity and the
    project's notes. `author` 'owner' counts only from the console (anyone else's note is the agent's)."""
    found = opportunity_or_404(conn, opportunity_id)
    check_run(conn, body.run_id)
    return radar_briefs.record_outcome(conn, found, {**body.model_dump(), "author": who(request, body.author)})


@router.post("/opportunities/{opportunity_id}/test", status_code=201)
def test_this(opportunity_id: int, body: TestStart, request: Request, conn=Conn):
    """Test this, the owner's alone from the console (403 otherwise, as reopen): a validation test (the bar: 3% join the
    waiting list or one pre-order, 7 days, by default), an idea project for it (agent mode 'propose') and a task for
    the owner in Now, "Build the validation page for <need>", which carries the Open in Claude Code button. The opportunity
    becomes 'testing' and is never put back by a later pass."""
    found = opportunity_or_404(conn, opportunity_id)
    if not console(request):
        raise HTTPException(403, f"Test this is {config.OWNER_REF}'s: press it on the Demand page")
    return radar_tests.start(conn, found, body.model_dump(), "owner")


@router.post("/opportunities/{opportunity_id}/dismiss")
def dismiss(opportunity_id: int, body: Dismissal, request: Request, conn=Conn):
    found = opportunity_or_404(conn, opportunity_id)
    return radar.dismiss(conn, found, body.reason, who(request, body.author))


@router.post("/opportunities/{opportunity_id}/watch")
def watch(opportunity_id: int, body: Watching, conn=Conn):
    found = opportunity_or_404(conn, opportunity_id)
    return radar.watch(conn, found, body.watch)


@router.post("/opportunities/{opportunity_id}/reopen")
def reopen(opportunity_id: int, request: Request, conn=Conn):
    """the owner's alone, from the console: a kill is final, and a dismissal is for good, unless they reopen it."""
    found = opportunity_or_404(conn, opportunity_id)
    if not console(request):
        raise HTTPException(403, f"reopening is {config.OWNER_REF}'s: press Reopen on the Demand page")
    return radar.reopen(conn, found, "owner")


@router.get("/tests")
def tests(conn=Conn):
    return {"tests": radar_tests.tests(conn), "defaults": {"bar_signup_pct": radar_tests.BAR_SIGNUP_PCT,
                                                           "bar_preorders": radar_tests.BAR_PREORDERS,
                                                           "days": radar_tests.DAYS,
                                                           "trial_gbp": radar_tests.TRIAL_GBP}}


@router.get("/tests/{test_id}")
def test_one(test_id: int, conn=Conn):
    return radar_tests.test_out(conn, test_or_404(conn, test_id))


def proposal_project(conn, test: dict) -> dict | None:
    if access.actor.get() != "gaffer":
        return None
    project = db.row(conn, "SELECT * FROM projects WHERE id=?", (test["project_id"],))
    if not project:
        raise HTTPException(403, "this test has no project for the agent to work on")
    return project if project["agent_mode"] == "propose" else None


def proposed(conn, response: Response, background: BackgroundTasks, answer: dict, created: bool) -> dict:
    """202, with one Discord line when this is a new proposal (a retry of a pending one says nothing)."""
    response.status_code = 202
    if created:
        background.add_task(notify.post, notify.approval_text(agent.action(conn, answer["action_id"])))
    return answer


@router.patch("/tests/{test_id}")
def test_change(test_id: int, body: TestChange, request: Request, response: Response, background: BackgroundTasks,
                conn=Conn):
    """`page_url` and `started_on` when the page is live (starts the clock). The bar, the price and the length are
    the owner's: 403 unless they come from the console's own page."""
    conn.execute("BEGIN IMMEDIATE")
    found = test_or_404(conn, test_id)
    values = body.model_dump(exclude_unset=True)
    nulls = [k for k, v in values.items() if v is None and k != "price_gbp"]
    if nulls:
        raise HTTPException(422, f"{', '.join(nulls)}: cannot be null")
    if project := proposal_project(conn, found):
        return proposed(conn, response, background, *radar_tests.propose_start(conn, found, project, values))
    authorize_project_id(conn, found["project_id"])
    return radar_tests.change(conn, found, values, console(request))


@router.post("/tests/{test_id}/review", status_code=201)
def test_review(test_id: int, body: TestReview, request: Request, response: Response, background: BackgroundTasks,
                conn=Conn):
    """Day 7 (on or after ends_on): visits, sign-ups, pre-orders (the tracker's measured figures for any left out),
    what was spent and the verdict. build needs the bar met (409 otherwise), and from the sign-up rate alone at least
    MIN_VISITS visitors until the test has been extended twice; kill closes the opportunity for good unless the owner
    reopens it; extend runs it another `days`. Gaffer's reviews in propose mode return 202 pending approval."""
    conn.execute("BEGIN IMMEDIATE")
    found = test_or_404(conn, test_id)
    check_run(conn, body.run_id)
    values = {**body.model_dump(), "author": who(request, body.author)}
    if project := proposal_project(conn, found):
        return proposed(conn, response, background, *radar_tests.propose_review(conn, found, project, values))
    authorize_project_id(conn, found["project_id"])
    return radar_tests.review(conn, found, values)


@router.post("/tests/{test_id}/plan", status_code=201)
def test_plan(test_id: int, request: Request, conn=Conn):
    """Plan the build, the owner's alone from the console (403 otherwise), once the test passed (409 before): one build task
    per MVP feature of the brief, on the idea project, the owner's; the idea project becomes building."""
    found = test_or_404(conn, test_id)
    if not console(request):
        raise HTTPException(403, f"Plan the build is {config.OWNER_REF}'s: press it on the Demand page")
    return radar_tests.plan_build(conn, found, "owner")


@router.post("/import", status_code=201)
def import_csv(body: Upload, request: Request, conn=Conn):
    """A Keyword Planner export (the file's text; the Demand page reads the file and sends it). Each keyword is
    stored as a signal and measures the demand and money parts of the opportunities it matches."""
    return radar_import.run(conn, body.csv, body.filename, who(request, "owner"))


@router.get("/sources")
def sources(conn=Conn):
    return {"sources": radar.sources_view(conn)}


def last_collected(conn, collector: str) -> datetime | None:
    """When the source last really asked its service: the time its state records (written by every collection that
    ran, failing ones included; not by the scheduler's looks that find this week's collection done), or a run that
    crashed."""
    name = next((s["name"] for s in radar.SOURCES if s["collector"] == collector), "")
    stamps = [(radar.source_states(conn).get(name) or {}).get("collected_at")]
    run = db.row(conn, "SELECT started_at FROM collector_runs WHERE collector = ? AND ok = 0 ORDER BY id DESC LIMIT 1",
                 (collector,))
    stamps.append(run["started_at"] if run else None)
    found = [datetime.fromisoformat(s.replace("Z", "+00:00")) for s in stamps if isinstance(s, str) and s]
    return max(found) if found else None


@router.post("/sources/{collector}/collect")
def collect(collector: str, conn=Conn):
    """Collect one source now (this week's collection again), recorded like any collector run. 429 within
    COLLECT_COOLDOWN_MINUTES of its last collection, so pressing it again does not repeat every request."""
    module = importlib.import_module("..collectors", __package__)
    radar_collectors = importlib.import_module("..collectors.radar", __package__)
    if collector not in radar_collectors.SOURCES:
        raise HTTPException(404, f"no radar source called '{collector}'")
    last = last_collected(conn, collector)
    if last is not None:
        wait = last + timedelta(minutes=COLLECT_COOLDOWN_MINUTES) - datetime.now(timezone.utc)
        if wait.total_seconds() > 0:
            minutes = max(1, math.ceil(wait.total_seconds() / 60))
            raise HTTPException(429, f"collected {last.strftime('%H:%M')} UTC: collect it again in {minutes} "
                                     f"minute{'s' if minutes != 1 else ''} (at most once every "
                                     f"{COLLECT_COOLDOWN_MINUTES} minutes)",
                                headers={"Retry-After": str(int(wait.total_seconds()) + 1)})
    result = dict(module.run_collector(collector, radar_collectors.forced(collector)) or {})
    if result.get("ok") is not None:
        result["ok"] = bool(result["ok"])
    return result
