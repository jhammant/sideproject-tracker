"""Request bodies. Every model forbids unknown fields, so a typo is a 422 rather than a silent no-op."""
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .. import access
from ..logic.util import MAX_VALUE, METRIC_RE, SLUG_RE, parse_day

Kind = Literal["product", "site", "game", "api", "oss", "tool", "idea"]
Status = Literal["idea", "building", "live", "paused", "retired"]
RevenueModel = Literal["", "ads", "subscriptions", "one-off", "affiliate", "none"]
AgentMode = Literal["auto", "propose", "off"]
Author = Literal["owner", "agent"]


def _day(value: str) -> str:
    if len(value) != 10 or parse_day(value) is None:
        raise ValueError("must be a date like 2026-11-20")
    return value


def _url(value: str) -> str:
    if value and not value.lower().startswith(("http://", "https://")):
        raise ValueError("must start with http:// or https://")
    return value


def _slug(value: str) -> str:
    if not SLUG_RE.fullmatch(value):
        raise ValueError("must be lowercase letters, digits and dashes")
    return value


def _metric(value: str) -> str:
    if not METRIC_RE.fullmatch(value):
        raise ValueError("must be lowercase letters, digits and underscores, starting with a letter")
    return value


Day = Annotated[str, AfterValidator(_day)]
Url = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(_url)]
Slug = Annotated[str, StringConstraints(strip_whitespace=True, max_length=63), AfterValidator(_slug)]
Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Markdown = Annotated[str, StringConstraints(max_length=50_000)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Score = Annotated[int, Field(ge=1, le=10)]
Priority = Annotated[int, Field(ge=1, le=5)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]
Number = Annotated[float, Field(ge=-MAX_VALUE, le=MAX_VALUE, allow_inf_nan=False)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def credential_author(cls, values):
        author = cls.model_fields.get("author")
        if author and access.actor.get() and isinstance(values, dict):
            # A partial edit that omits the author preserves the original authorship.
            if author.default is not None or "author" in values:
                return {**values, "author": access.domain_author("agent")}
        return values


# ---- projects ----

class ProjectFields(Body):
    kind: Kind = "site"
    category: Category = ""
    status: Status = "live"
    tagline: Line = ""
    description: Markdown = ""
    url: Url = ""
    repo: Line = ""
    local_path: Line = ""
    hosting: Line = ""
    revenue_model: RevenueModel = ""
    north_star: Line = ""
    north_star_target: Number | None = None
    priority: Priority = 3
    agent_mode: AgentMode = "auto"
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    launched_on: Day | None = None


class ProjectCreate(ProjectFields):
    name: Title
    slug: Slug | None = None                       # made from the name when left out
    hosts: list[Line] = Field(default_factory=list, max_length=50)


class ProjectPatch(Body):
    name: Title | None = None
    kind: Kind | None = None
    category: Category | None = None
    status: Status | None = None
    tagline: Line | None = None
    description: Markdown | None = None
    url: Url | None = None
    repo: Line | None = None
    local_path: Line | None = None
    hosting: Line | None = None
    revenue_model: RevenueModel | None = None
    north_star: Line | None = None
    north_star_target: Number | None = None
    priority: Priority | None = None
    agent_mode: AgentMode | None = None
    tags: list[Tag] | None = Field(default=None, max_length=20)
    launched_on: Day | None = None


class HostCreate(Body):
    host: Line
    is_primary: bool = False
    probe: bool = True


class HostPatch(Body):
    is_primary: bool | None = None
    probe: bool | None = None


class MetricPoint(Body):
    metric: Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(_metric)]
    value: Number
    day: Day | None = None                         # today when left out


# ---- planning ----

class GoalCreate(Body):
    project: Slug | None = None
    title: Title
    metric: Line = ""
    baseline: Number | None = None
    target: Number | None = None
    due: Day | None = None
    status: Literal["open", "hit", "missed", "dropped"] = "open"


class GoalPatch(Body):
    project: Slug | None = None
    title: Title | None = None
    metric: Line | None = None
    baseline: Number | None = None
    target: Number | None = None
    due: Day | None = None
    status: Literal["open", "hit", "missed", "dropped"] | None = None


class GoalValue(Body):
    value: Number
    day: Day | None = None                         # today when left out


Lane = Literal["now", "next", "later", "done"]


class TaskCreate(Body):
    project: Slug | None = None
    title: Title
    detail: Markdown = ""
    lane: Lane = "next"
    kind: Literal["build", "growth", "ops", "fix"] = "build"
    owner: Author = "owner"
    priority: Priority = 3
    position: Number | None = None                  # end of its lane when left out
    due: Day | None = None


class TaskPatch(Body):
    project: Slug | None = None
    title: Title | None = None
    detail: Markdown | None = None
    lane: Lane | None = None
    kind: Literal["build", "growth", "ops", "fix"] | None = None
    owner: Author | None = None
    priority: Priority | None = None
    position: Number | None = None
    due: Day | None = None


class NoteCreate(Body):
    project: Slug | None = None
    kind: Literal["note", "decision", "review"] = "note"
    title: Line = ""
    body: Markdown = ""
    author: Author = "owner"

    @model_validator(mode="after")
    def not_empty(self):
        if not self.title and not self.body.strip():
            raise ValueError("a note needs a title or a body")
        return self


class NotePatch(Body):
    project: Slug | None = None
    kind: Literal["note", "decision", "review"] | None = None
    title: Line | None = None
    body: Markdown | None = None
    author: Author | None = None


Channel = Literal["", "seo", "ads", "launch", "content", "product", "pricing", "partnerships", "email"]
ExperimentStatus = Literal["idea", "running", "done", "dropped"]
Verdict = Literal["", "win", "loss", "inconclusive"]


class ExperimentCreate(Body):
    project: Slug                                  # an experiment always belongs to a project
    title: Title
    hypothesis: Markdown = ""
    change: Markdown = ""
    channel: Channel = ""
    metric: Line = ""
    baseline: Number | None = None
    target: Number | None = None
    result: Number | None = None
    status: ExperimentStatus = "idea"
    verdict: Verdict = ""
    impact: Score = 5
    confidence: Score = 5
    ease: Score = 5
    learnings: Markdown = ""
    author: Author = "owner"
    started: Day | None = None
    ended: Day | None = None
    min_count: Annotated[int, Field(ge=1, le=1_000_000_000)] | None = None   # the fewest events worth reading
    read_on: Day | None = None                     # the day it may be read (POST /api/experiments/{id}/read)
    pages: list[Line] = Field(default_factory=list, max_length=200)          # the page group it changes


class ExperimentPatch(Body):
    project: Slug | None = None
    title: Title | None = None
    hypothesis: Markdown | None = None
    change: Markdown | None = None
    channel: Channel | None = None
    metric: Line | None = None
    baseline: Number | None = None
    target: Number | None = None
    result: Number | None = None
    status: ExperimentStatus | None = None
    verdict: Verdict | None = None
    impact: Score | None = None
    confidence: Score | None = None
    ease: Score | None = None
    learnings: Markdown | None = None
    author: Author | None = None
    started: Day | None = None
    ended: Day | None = None
    min_count: Annotated[int, Field(ge=1, le=1_000_000_000)] | None = None
    read_on: Day | None = None
    pages: list[Line] | None = Field(default=None, max_length=200)


class CostCreate(Body):
    project: Slug | None = None                    # null = shared across projects
    item: Title
    amount_gbp: Annotated[float, Field(ge=0, le=MAX_VALUE, allow_inf_nan=False)] = 0
    period: Literal["month", "year", "once"] = "month"
    renews_on: Day | None = None
    note: Markdown = ""


class CostPatch(Body):
    project: Slug | None = None
    item: Title | None = None
    amount_gbp: Annotated[float, Field(ge=0, le=MAX_VALUE, allow_inf_nan=False)] | None = None
    period: Literal["month", "year", "once"] | None = None
    renews_on: Day | None = None
    note: Markdown | None = None


# ---- patterns, inbox ----

class PatternPatch(Body):
    manual_state: Literal["", "yes", "no", "na", "doing"] | None = None
    note: Markdown | None = None
    evidence: Markdown | None = None


class InboxAssign(Body):
    project: Slug | None = None
    create: dict | None = None                     # a ProjectCreate body; name defaults to the item's label

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.project is None) == (self.create is None):
            raise ValueError('give either "project" (a slug) or "create" (a new project), not both')
        return self


# ---- review, agent ----

class ReviewSave(Body):
    text: Markdown = ""
    title: Line = ""


class RunCreate(Body):
    engine: Line = ""
    summary: Markdown = ""
    project: Slug | None = None                    # an owner's run: that project's weekly owner budget applies too


class AgentState(Body):
    paused: bool
    note: Line = ""


class AgentRunner(Body):
    schedule: Line = ""
    model: Line = ""
    limits: Line = ""


class RunPatch(Body):
    ok: bool | None = None
    summary: Markdown | None = None
    engine: Line | None = None
    finished: bool | None = None                   # true stamps finished_at; sending `ok` does too
    cost_usd: Annotated[float, Field(ge=0, le=100_000)] | None = None      # what the run cost, as the engine reported it
    turns: Annotated[int, Field(ge=0, le=1_000_000)] | None = None


class AgentBudget(Body):
    weekly_usd: Annotated[float, Field(gt=0, le=100_000)] | None = None    # null = no weekly cap
    per_run_usd: Annotated[float, Field(gt=0, le=100_000)] | None = None   # null = no per-run cap


class UnpricedEngines(Body):
    enabled: bool


class CallReservation(Body):
    engine: Title
    model: Title
    purpose: Title
    estimate_usd: Annotated[float, Field(gt=0, le=100_000)]
    run_limit_usd: Annotated[float, Field(gt=0, le=100_000)] | None = None


class CallSettlement(Body):
    cost_usd: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)] | None


class SkippedRun(Body):
    reason: Title


class AgentScope(Body):
    focus: Literal["earning", "all"]


ActionKind = Literal["audit", "code", "seo", "submit", "launch", "content", "outreach", "monetise", "ops"]
Risk = Literal["auto", "approval"]


class ActionCreate(Body):
    project: Slug | None = None                    # null = across the portfolio
    run_id: int | None = None
    title: Title
    kind: ActionKind = "ops"
    risk: Risk = "auto"
    status: Literal["proposed", "running", "done", "failed"] = "proposed"
    detail: Markdown = ""
    result: Markdown = ""
    evidence_url: Url = ""
    author: Author = "agent"


class ActionPatch(Body):
    title: Title | None = None
    kind: ActionKind | None = None
    risk: Risk | None = None
    status: Literal["proposed", "running", "done", "failed"] | None = None
    detail: Markdown | None = None
    result: Markdown | None = None
    evidence_url: Url | None = None
    run_id: int | None = None


class Decision(Body):
    note: Markdown = ""


class RevenueTarget(Body):
    monthly_gbp: Annotated[float, Field(ge=0.01, le=10_000_000)] | None


class ProjectDetails(Body):
    """The details the agent may fill in (logic/profile.py FILLABLE). All optional; send the ones you found."""
    tagline: Line | None = None
    description: Markdown | None = None
    category: Category | None = None
    revenue_model: RevenueModel | None = None
    url: Url | None = None
    repo: Line | None = None
    hosting: Line | None = None
    launched_on: Day | None = None
    north_star: Line | None = None
    north_star_target: Number | None = None
    tags: list[Tag] | None = Field(default=None, max_length=20)


class AgentFill(Body):
    fields: ProjectDetails
    evidence: Markdown = ""                        # where each answer came from: the page, the README, the repo
    run_id: int | None = None


class RevenueMap(Body):
    label: Title                                   # as listed under sources.revenue.unattributed
    project: Slug | None = None                    # null stops sending the label anywhere


# ---- ingest ----

class MacRepo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    path: Line
    name: Line = ""
    remote: Line | None = ""
    last_commit: Line | None = None
    commits_7d: Annotated[int, Field(ge=0)] = 0
    commits_30d: Annotated[int, Field(ge=0)] = 0
    dirty: bool | None = None                      # null when git status could not be read


class MacSite(BaseModel):
    model_config = ConfigDict(extra="ignore")
    url: Title
    title: Line | None = ""
    kind: Line | None = ""
    listed: bool | None = None
    updated: Line | None = None


class MacRailway(BaseModel):
    model_config = ConfigDict(extra="ignore")
    project: Title
    services: list = Field(default_factory=list, max_length=200)


class MacDomain(BaseModel):
    model_config = ConfigDict(extra="ignore")
    domain: Line
    expires: Day | None = None
    auto_renew: bool | None = None
    renew_gbp: Annotated[float, Field(ge=0, le=100_000)] | None = None    # a year's renewal, converted by the sync
    price_note: Line | None = ""                   # "US$15.00 a year at Route 53, at 0.79 on 2026-11-20"


class MacIngest(BaseModel):
    model_config = ConfigDict(extra="ignore")          # the sync script may send more than we read
    repos: list[MacRepo] = Field(default_factory=list, max_length=5000)
    hlsites: list[MacSite] = Field(default_factory=list, max_length=5000)
    railway: list[MacRailway] = Field(default_factory=list, max_length=500)
    domains: list[MacDomain] = Field(default_factory=list, max_length=2000)
