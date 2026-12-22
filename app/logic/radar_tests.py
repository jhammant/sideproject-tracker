"""Validation tests: nothing from the demand radar is built until a cheap test passes.

"Test this" on an opportunity is the owner's alone (the console's own page): no radar write, and nothing Gaffer does,
starts a test, so no money path follows from the radar by itself. It makes
- a `demand_tests` row: the hypothesis, the bar (the default: 3% of visitors join the waiting list, or one
  pre-order), 7 days by default, and its status;
- an idea project (status idea, agent mode 'propose': everything Gaffer files on it waits for the owner, none of it is
  approved under their delegated limits) for the work, and on it a task for the owner, "Build the validation page for
  <need>", in Now, so it carries the Open in Claude Code button (logic/sessions.py). The page (a landing page with a
  waiting list; a pre-order link only once the owner sets a price, since prices are theirs) is built in that session.

The test's life
- building: the page is not live yet. PATCH /api/demand/tests/{id} with `page_url` attaches the page's host to the
  idea project, so the posthog and funnel collectors count its visitors and its `signup` and `paid` events under it;
  `started_on` (today or later; only the owner backdates, from the console) starts the clock (status running, ends_on =
  started_on + days).
- running: `measured` on the test is what the tracker counted for the page from started_on to the day before
  ends_on (cut at the last complete day): visitors, sign-ups, and pre-orders when it has a price. A figure that was
  not measured is None, never 0. A £25 trial for the test goes through the existing spend path (POST
  /api/projects/{slug}/spend on the idea project, with its business case); as the project is 'propose', it waits for
  the owner's approval, and when the portfolio has no room it says so.
- day 7: Gaffer files the review (POST /api/demand/tests/{id}/review): visits, sign-ups, pre-orders (the measured
  figures when it leaves them out), what was spent, and the verdict. build needs the bar met, and from the sign-up
  rate also MIN_VISITS visitors (until the test has been extended MAX_EXTENDS times, or the owner reviews it); kill is
  final unless the owner reopens the opportunity; extend runs the test for another `days` (at most twice). The review is
  written into the test, the opportunity and the idea project after operator approval in propose mode.
- The bar, the price and the length are the owner's to change (from the console's own page).

Radar part 2 (24 Nov 2026): the page task carries the brief's validation spec (headline, subhead, bullets, call to
action, the waiting-list question, the bar, the trial's keywords and ad texts) when the opportunity has a brief, so the
session that builds the page has the copy. After a test passes (verdict build), Plan the build (the owner's, from the
console) makes one build task per MVP feature of the brief on the idea project, the owner's, and sets it to building.
"""
import json
import sqlite3
from datetime import date, timedelta

from .. import config, db
from . import funnel, planning, portfolio, projects as project_logic, sessions, spend
from .agent import Refused, check_scope
from .radar import decide, loaded, scrub
from .util import clean_host, insert, shift, span, update

BAR_SIGNUP_PCT = 3.0
BAR_PREORDERS = 1
DAYS = 7
TRIAL_GBP = 25
MAX_EXTENDS = 2
MIN_VISITS = 100              # a sign-up rate from fewer visitors is not a pass (the runner's rule as well)
LATEST_START_DAYS = 30        # how far ahead the page's first day may be set
CATEGORY = "Demand tests"
VERDICTS = ("build", "kill", "extend")
REVIEW_KIND = "demand_review"
START_KIND = "demand_start"
APPROVAL_KINDS = (START_KIND, REVIEW_KIND)
OWNER_FIELDS = ("bar_signup_pct", "bar_preorders", "price_gbp", "days")
SIGNUP_EVENT = "signup"
PREORDER_EVENT = "paid"


def row(conn: sqlite3.Connection, test_id: int) -> dict | None:
    return db.row(conn, "SELECT * FROM demand_tests WHERE id = ?", (test_id,))


def bar_text(test: dict) -> str:
    preorders = (f", or {test['bar_preorders']} pre-order{'s' if test['bar_preorders'] != 1 else ''} at "
                 f"£{test['price_gbp']:,.2f}" if test["price_gbp"] is not None else
                 f" (pre-orders count too once {config.OWNER_REF} sets a price)")
    return f"at least {test['bar_signup_pct']:g}% of visitors join the waiting list{preorders}"


def trial_of(conn: sqlite3.Connection, test: dict) -> dict:
    """The £25 trial for the test, through the spend path: the idea project's newest spend item, and what it waits
    for. None proposed yet is said plainly."""
    note_none = (f"No trial proposed yet. Once the page is live, Gaffer proposes a £{TRIAL_GBP} trial on the idea "
                 f"project through the spend path (with its business case); it waits for {config.OWNER_REF}'s approval, as the idea "
                 "project only proposes.")
    if not test["project_id"]:
        return {"item": None, "status": None, "note": note_none}
    newest = db.row(conn, """SELECT i.*, p.slug AS project, p.name AS project_name FROM spend_items i
                             JOIN projects p ON p.id = i.project_id WHERE i.project_id = ? ORDER BY i.id DESC
                             LIMIT 1""", (test["project_id"],))
    if not newest:
        return {"item": None, "status": None, "note": note_none}
    shown = spend.items_out(conn, [newest], book=spend.ledger(conn))[0]
    note = {
        "needs_budget": f"It waits for {config.OWNER_REF}: the portfolio has no room for it now (" +
                        spend.short_text(shown["budget_short"]) + ").",
        "proposed": f"Waiting for {config.OWNER_REF}'s approval." + (f" {shown['limit_why']}" if shown.get("limit_why") else ""),
        "approved": f"Approved: {config.OWNER_REF} sets it up by hand from the settings on the Spend page.",
        "live": "Live.", "paused": "Paused.", "stop_requested": "Asked to stop.", "stopped": "Stopped.",
        "closed": "Reviewed and closed.", "rejected": "Not approved.", "superseded": "Replaced by a newer proposal.",
    }.get(shown["status"], "")
    return {"item": {"id": shown["id"], "amount_gbp": shown["amount_gbp"], "actual_gbp": shown["actual_gbp"],
                     "vendor": shown["vendor"], "status": shown["status"], "budget_short": shown["budget_short"]},
            "status": shown["status"], "note": note}


def hosts_of(conn: sqlite3.Connection, project_id: int | None) -> list[str]:
    if not project_id:
        return []
    return [r["host"] for r in db.rows(conn, "SELECT host FROM project_hosts WHERE project_id = ? ORDER BY host",
                                       (project_id,))]


def window(test: dict, as_of: str) -> tuple[str, str] | None:
    """(first day, last day) of the test counted so far: started_on to the day before ends_on, cut at `as_of` (the
    last complete day of traffic). None before the test has started or before its first day is complete."""
    if not test["started_on"] or not test["ends_on"]:
        return None
    last = min(shift(test["ends_on"], -1), as_of)
    return (test["started_on"], last) if last >= test["started_on"] else None


def event_count(conn: sqlite3.Connection, project_id: int, event: str, start: str, end: str,
                first: dict) -> int | None:
    """How often the project's hosts sent `event` from `start` to `end`; None (not measured, never 0) until the
    first day one of them ever sent it (logic/funnel.py's rule: before that the page simply does not send it)."""
    if first.get(event) is None or first[event] > end:
        return None
    found = db.row(conn, """SELECT COALESCE(SUM(fe.count), 0) AS n FROM funnel_events fe
                            JOIN project_hosts ph ON ph.host = fe.host
                            WHERE ph.project_id = ? AND fe.event = ? AND fe.day BETWEEN ? AND ?""",
                   (project_id, event, start, end))
    return int(found["n"])


def measured(conn: sqlite3.Connection, test: dict, today: str | None = None) -> dict | None:
    """What the tracker counted for the test's page over its days so far: {"from", "to", "days", "complete",
    "visits", "signups", "preorders", "hosts", "missing"}. visits are the page's visitors day by day, summed (as
    `visitors_7d` is everywhere); signups its `signup` events and preorders its `paid` events (only once the owner has set a
    price: there is no pre-order link before). Each is None when it was not measured, never 0, and `missing` says
    why. None as a whole before the page is live or before the test's first day is complete."""
    if test["status"] == "building" or not test["project_id"]:
        return None
    as_of = portfolio.as_of_day(conn, today or db.today())
    days = window(test, as_of)
    if not days:
        return None
    start, end = days
    pid = test["project_id"]
    hosts = hosts_of(conn, pid)
    every_day = span(end, (date.fromisoformat(end) - date.fromisoformat(start)).days + 1)
    visitors = portfolio.traffic_by_project(conn, start, end).get(pid, {}).get("visitors", {})
    visits = portfolio.window_sum(visitors, every_day)
    first = funnel.first_sent(conn, pid)
    signups = event_count(conn, pid, SIGNUP_EVENT, start, end, first)
    priced = test["price_gbp"] is not None
    preorders = event_count(conn, pid, PREORDER_EVENT, start, end, first) if priced else None
    where = ", ".join(hosts) or "the page (no host attached)"
    missing = []
    if visits is None:
        missing.append(f"visits: no visitor numbers for {where} from {start} to {end} (the shared loader on the page "
                       "and the posthog collector count them)")
    if signups is None:
        missing.append(f"sign-ups: {where} has not sent a `{SIGNUP_EVENT}` event yet, so they are not measured (not "
                       f"zero); the waiting-list form sends hl.track('{SIGNUP_EVENT}')")
    if priced and preorders is None:
        missing.append(f"pre-orders: {where} has not sent a `{PREORDER_EVENT}` event yet")
    return {"from": start, "to": end, "days": len(every_day), "complete": end == shift(test["ends_on"], -1),
            "visits": int(visits) if visits is not None else None, "signups": signups, "preorders": preorders,
            "hosts": hosts, "missing": "; ".join(missing)}


def test_out(conn: sqlite3.Connection, test: dict, today: str | None = None) -> dict:
    today = today or db.today()
    opportunity = db.row(conn, "SELECT id, key, name, state FROM opportunities WHERE id = ?", (test["opportunity_id"],))
    project = db.row(conn, "SELECT id, slug, name, status, local_path FROM projects WHERE id = ?",
                     (test["project_id"],)) if test["project_id"] else None
    task = db.row(conn, "SELECT * FROM tasks WHERE id = ?", (test["task_id"],)) if test["task_id"] else None
    shown_task = None
    if task:
        live = sessions.live_map(conn).get(("task", task["id"]))
        shown_task = {"id": task["id"], "title": task["title"], "lane": task["lane"], "owner": task["owner"],
                      "done_at": task["done_at"],
                      "open_in_claude": sessions.for_task(task, project["local_path"] if project else None, live)}
    reviews = loaded(test["reviews"], [])
    review_request = db.row(conn, """SELECT r.action_id, a.status FROM demand_review_requests r
                                     JOIN actions a ON a.id=r.action_id WHERE r.test_id=?""", (test["id"],))
    build_tasks = []
    if test.get("planned_at") and project:
        live_map = sessions.live_map(conn)
        for t in db.rows(conn, """SELECT * FROM tasks WHERE project_id = ? AND kind = 'build' AND created_at >= ?
                                  AND id != ? ORDER BY id""", (project["id"], test["planned_at"],
                                                               test["task_id"] or 0)):
            build_tasks.append({"id": t["id"], "title": t["title"], "lane": t["lane"], "done_at": t["done_at"],
                                "open_in_claude": sessions.for_task(t, project["local_path"],
                                                                    live_map.get(("task", t["id"])))})
    days_left = None
    if test["status"] == "running" and test["ends_on"]:
        days_left = (date.fromisoformat(test["ends_on"]) - date.fromisoformat(today)).days
    return {
        "id": test["id"], "opportunity": opportunity, "status": test["status"], "hypothesis": test["hypothesis"],
        "bar_signup_pct": test["bar_signup_pct"], "bar_preorders": test["bar_preorders"],
        "price_gbp": test["price_gbp"], "bar": bar_text(test), "days": test["days"], "page_url": test["page_url"],
        "started_on": test["started_on"], "ends_on": test["ends_on"], "days_left": days_left,
        "review_due": test["status"] == "running" and bool(test["ends_on"]) and today >= test["ends_on"],
        "measured": measured(conn, test, today), "min_visits": MIN_VISITS,
        "reviews": reviews, "review": reviews[-1] if reviews else None, "review_request": review_request,
        "project": {k: project[k] for k in ("slug", "name", "status")} if project else None, "task": shown_task,
        "trial": trial_of(conn, test), "trial_gbp": TRIAL_GBP, "author": test["author"],
        "created_at": test["created_at"], "updated_at": test["updated_at"],
        "planned_at": test.get("planned_at"), "build_tasks": build_tasks,
        "can_plan": test["status"] == "build" and not test.get("planned_at"),
    }


def tests(conn: sqlite3.Connection) -> list[dict]:
    """Every test, open ones first, newest first."""
    found = db.rows(conn, "SELECT * FROM demand_tests ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'building' "
                          "THEN 1 ELSE 2 END, id DESC")
    return [test_out(conn, t) for t in found]


def newest_by_opportunity(conn: sqlite3.Connection) -> dict:
    """opportunity id -> a short line about its newest test."""
    out = {}
    for t in db.rows(conn, "SELECT id, opportunity_id, status, ends_on, page_url FROM demand_tests ORDER BY id"):
        out[t["opportunity_id"]] = {"id": t["id"], "status": t["status"], "ends_on": t["ends_on"],
                                    "page_url": t["page_url"]}
    return out


def free_slug(conn: sqlite3.Connection, key: str) -> str:
    """The opportunity's key as a project slug, made unique without ever reusing an existing project."""
    base = key[:50].strip("-") or "demand-test"
    for candidate in [base, f"{base}-idea"] + [f"{base}-idea-{n}" for n in range(2, 50)]:
        if not project_logic.by_slug(conn, candidate):
            return candidate
    raise Refused(409, f"no free project slug for '{key}'")


def validation_spec(brief: dict | None) -> str:
    """The brief's validation spec, for the session that builds the page: the copy, the bar and the trial."""
    if not brief or brief.get("lane") != "new":
        return ""
    v = (brief.get("body") or {}).get("validation") or {}
    trial = v.get("trial") or {}
    ads = "\n".join(f"  - {a.get('headline') + ': ' if a.get('headline') else ''}{a.get('text', '')}"
                    for a in trial.get("ads") or [])
    return "\n".join([
        f"**From the brief (v{brief['version']}): the page and the trial**",
        f"- Headline: {v.get('headline', '')}", f"- Subhead: {v.get('subhead', '')}",
        *[f"- Bullet: {b}" for b in v.get("bullets") or []],
        f"- Call to action: {v.get('cta', '')}", f"- The one waiting-list question: {v.get('question', '')}",
        f"- The bar: {v.get('bar', '')}",
        f"- The £{trial.get('budget_gbp', TRIAL_GBP)} search trial's keywords: "
        f"{', '.join(trial.get('keywords') or [])}",
        f"- Its two ad texts:\n{ads}" if ads else ""]).rstrip()


def page_brief(opportunity: dict, test: dict, test_id: int, brief: dict | None = None) -> str:
    evidence = loaded(opportunity["evidence"], [])
    lines = [
        f"A validation page for **{opportunity['name']}**, from the demand radar (opportunity #{opportunity['id']}). "
        "Nothing is built for real until this test passes.",
        f"**Who has the need:** {opportunity['who']}" if opportunity["who"] else "",
        f"**Hypothesis:** {test['hypothesis']}",
        f"**The bar:** {bar_text(test)}, within {test['days']} days of the page going live.",
        "**The page:** one landing page that says what it would do, for whom, and a waiting-list sign-up (an email "
        f"field and nothing else). A pre-order link only if {config.OWNER_REF} has set a price on the test: prices are theirs. "
        f"No ads in {config.OWNER_REF}'s name, no posting.",
        "**Counting:** put the page on a host of its own (a new subdomain, not a path on an existing site), with the "
        "sites' shared analytics loader for visits, and have the "
        f"waiting-list form send `hl.track('{SIGNUP_EVENT}')` when someone joins (a paid pre-order sends "
        f"`hl.track('{PREORDER_EVENT}')`). The tracker counts sign-ups only from the first day the page ever sent one, "
        "so join once yourself to check it arrives, and start the test the next day so that sign-up is not counted.",
        f"**When it is live:** `PATCH /api/demand/tests/{test_id}` with `page_url` and `started_on` (today or later). "
        f"If the response is 202, ask the operator to approve the start on the Gaffer page. Approval attaches "
        f"the host and starts the {test['days']} days. Gaffer then proposes a "
        f"£{TRIAL_GBP} trial through the spend path (it waits for {config.OWNER_REF}'s approval) and reviews the test on day "
        f"{test['days']} from the figures the tracker measured.",
    ]
    lines.append(validation_spec(brief))
    if evidence:
        lines.append("**Evidence:**\n" + "\n".join(f"- [{e['title']}]({e['url']})" if e["url"] else f"- {e['title']}"
                                                   for e in evidence[:8]))
    return "\n\n".join(line for line in lines if line)


def start(conn: sqlite3.Connection, opportunity: dict, body: dict, who: str) -> dict:
    """Test this (the owner's, from the console: the API refuses anyone else): the test, the idea project and the owner's task;
    the opportunity is then 'testing' and never repeats. The idea project is 'propose', so nothing Gaffer files on it
    (its trial included) is approved under the owner's delegated limits."""
    if who != "owner":
        raise Refused(403, f"Test this is {config.OWNER_REF}'s: press it on the Demand page")
    if opportunity["state"] not in ("open", "watching"):
        raise Refused(409, f"it is {opportunity['state']}: only an open or watched opportunity can be tested")
    now, days = db.now(), int(body.get("days") or DAYS)
    bar = float(body.get("bar_signup_pct") if body.get("bar_signup_pct") is not None else BAR_SIGNUP_PCT)
    hypothesis = scrub(body.get("hypothesis") or "", 1000) or (
        f"People looking for {opportunity['name'].lower()} will join a waiting list: at least {bar:g}% of the "
        f"visitors to a page offering it sign up within {days} days.")
    test = {"hypothesis": hypothesis, "bar_signup_pct": bar,
            "bar_preorders": int(body.get("bar_preorders") if body.get("bar_preorders") is not None else BAR_PREORDERS),
            "price_gbp": None, "days": days}
    summary = scrub(opportunity["summary"], 300)
    project = project_logic.create(conn, {
        "slug": free_slug(conn, opportunity["key"]), "name": opportunity["name"][:120], "kind": "idea",
        "status": "idea", "category": CATEGORY, "tagline": scrub(opportunity["who"] or summary, 300),
        "description": f"From the demand radar (opportunity #{opportunity['id']}, {notify_link(opportunity['id'])})."
                       + (f"\n\n{opportunity['summary']}" if opportunity["summary"] else ""),
        "tags": ["demand-radar"], "priority": 3, "agent_mode": "propose"})
    test_id = insert(conn, "demand_tests", {
        "opportunity_id": opportunity["id"], "project_id": project["id"], **test, "status": "building",
        "author": who, "created_at": now, "updated_at": now})
    from . import radar_briefs
    task = planning.create(conn, "tasks", {
        "title": f"Build the validation page for {opportunity['name']}"[:300], "lane": "now", "kind": "build",
        "owner": "owner", "priority": 2,
        "detail": page_brief(opportunity, test, test_id, radar_briefs.newest(conn, opportunity["id"]))}, project["id"])
    update(conn, "demand_tests", test_id, {"task_id": task["id"]})
    decide(conn, opportunity["id"], "testing", "", who)
    return test_out(conn, row(conn, test_id))


def notify_link(opportunity_id: int) -> str:
    from . import notify
    return f"{notify.SITE_URL}/#/demand/{opportunity_id}"


def page_host(conn: sqlite3.Connection, test: dict, url: str, *, attach: bool) -> str:
    """The page's host, attached to the test's idea project so the posthog and funnel collectors count its visitors
    and events under it. Refused when it cannot be counted: not a public host, or another project's (its visits
    could not be told apart from that site's)."""
    from ..collectors import net                    # here, not at the top: the collectors import the logic modules
    host = clean_host(url)
    if not host or not net.trackable(host):
        raise Refused(422, f"page_url: {url} is not on a public host the tracker can count visits for")
    if not test["project_id"]:
        raise Refused(409, "the test has no idea project to count the page under")
    owner = db.row(conn, "SELECT ph.project_id, p.slug FROM project_hosts ph JOIN projects p ON p.id = ph.project_id "
                         "WHERE ph.host = ?", (host,))
    if owner and owner["project_id"] != test["project_id"]:
        raise Refused(409, f"page_url: {host} belongs to the project '{owner['slug']}', so the page's visits and "
                           "sign-ups could not be told apart from that site's; put the page on a host of its own "
                           "(a new subdomain)")
    if attach and not owner:
        project_logic.add_host(conn, test["project_id"], host)
    return host


def check_start(test: dict, page: str, started_on: str, today: str, from_console: bool) -> None:
    if test["status"] != "building":
        raise Refused(409, "started_on: the test has already started")
    if not page:
        raise Refused(422, "page_url: the page has to be live before the test starts")
    latest = shift(today, LATEST_START_DAYS)
    if not from_console and not today <= started_on <= latest:
        raise Refused(422, f"started_on: from today ({today}) to {latest}; only {config.OWNER_REF} sets an earlier day, from "
                           "the console")


def propose_start(conn: sqlite3.Connection, test: dict, project: dict, values: dict) -> tuple[dict, bool]:
    """Validate a launch without attaching its host or starting the clock before approval. Returns the answer and
    whether this made a new proposal (False for a retry)."""
    check_scope(conn, project, "agent")
    if set(values) != {"page_url", "started_on"}:
        raise Refused(403, "propose a start with just page_url and started_on together")
    page, day = values["page_url"], values["started_on"]
    check_start(test, page, day, db.today(), False)
    if not page.isprintable() or "`" in page or any(c.isspace() for c in page):
        raise Refused(422, "page_url: encode spaces and special characters in the URL")
    host = page_host(conn, test, page, attach=False)
    pending = db.row(conn, "SELECT * FROM demand_start_requests WHERE test_id=?", (test["id"],))
    if pending:
        if pending["page_url"] != page or pending["started_on"] != day:
            raise Refused(409, "a different start already awaits approval for this test")
        return {"action_id": pending["action_id"]}, False
    action_id = insert(conn, "actions", {
        "project_id": project["id"], "title": f"Start validation test #{test['id']} on {day} for {host}",
        "detail": f"Attach {host} to this project and count visits for {test['days']} days.\n\nPage URL `{page}`",
        "kind": START_KIND, "author": "agent", "risk": "approval", "status": "proposed", "created_at": db.now()})
    insert(conn, "demand_start_requests", {"action_id": action_id, "test_id": test["id"], **values})
    return {"action_id": action_id}, True


def change(conn: sqlite3.Connection, test: dict, values: dict, from_console: bool, today: str | None = None) -> dict:
    """The page going live (after approval in propose mode), or the owner's own changes (the
    bar, the price, the length: only from the console's own page). The page's host is attached to the idea project.
    started_on is today or later (at most LATEST_START_DAYS ahead) unless the owner sets it from the console: a test is
    never started and reviewed on the same day by backdating it."""
    today = today or db.today()
    if test["status"] in ("build", "kill"):
        raise Refused(409, f"the test is closed ({test['status']}): nothing about it changes now")
    owner_only = [k for k in OWNER_FIELDS if k in values]
    if owner_only and not from_console:
        raise Refused(403, f"{', '.join(owner_only)}: {config.OWNER_REF}'s to change, from the console (the bar decides the verdict, "
                           "so the one reviewing the test does not set it)")
    out = {}
    for key in ("hypothesis", "bar_signup_pct", "bar_preorders", "price_gbp", "days", "page_url"):
        if key in values:
            out[key] = scrub(values[key], 1000) if key == "hypothesis" else values[key]
    if "started_on" in values:
        page = values.get("page_url") or test["page_url"]
        check_start(test, page, values["started_on"], today, from_console)
        out["started_on"] = values["started_on"]
        out["status"] = "running"
    if out.get("page_url"):
        page_host(conn, test, out["page_url"], attach=True)
        project = db.row(conn, "SELECT id, url FROM projects WHERE id = ?", (test["project_id"],))
        if project and not project["url"]:
            update(conn, "projects", project["id"], {"url": out["page_url"], "updated_at": db.now()})
    days = out.get("days", test["days"])
    started = out.get("started_on", test["started_on"])
    if started and ("days" in out or "started_on" in out):
        extends = sum(1 for r in loaded(test["reviews"], []) if r.get("verdict") == "extend")
        out["ends_on"] = (date.fromisoformat(started) + timedelta(days=days * (1 + extends))).isoformat()
    if any(test[k] != v for k, v in out.items()):
        supersede_requests(conn, test["id"])
    out["updated_at"] = db.now()
    update(conn, "demand_tests", test["id"], out)
    return test_out(conn, row(conn, test["id"]))


def prepare_review(conn: sqlite3.Connection, test: dict, body: dict, today: str) -> dict:
    """Day 7: validate the figures and verdict before proposing or filing them. A figure
    left out is the tracker's measured one (422 when that was not measured either). `build` needs the bar met; met by
    the sign-up rate alone it also needs MIN_VISITS visitors, until the test has been extended MAX_EXTENDS times or
    the owner reviews it from the console (`author` 'owner' is only ever the console's: the API turns anyone else's into
    'api')."""
    if test["status"] != "running":
        raise Refused(409, f"the test is {test['status']}: only a running test is reviewed"
                      + (" (set page_url and started_on when the page is live)" if test["status"] == "building"
                         else ""))
    if today < test["ends_on"]:
        raise Refused(409, f"the test runs until {test['ends_on']}: review it then")
    counted = measured(conn, test, today) or {}
    priced = test["price_gbp"] is not None

    def figure(name: str):
        given = body.get(name)
        return int(given) if given is not None else counted.get(name)

    visits, signups = figure("visits"), figure("signups")
    unmeasured = [name for name, value in (("visits", visits), ("signups", signups)) if value is None]
    if unmeasured:
        raise Refused(422, f"{', '.join(unmeasured)}: not measured for this test"
                           + (f" ({counted['missing']})" if counted.get("missing") else
                              " (its first day is not complete yet)" if not counted else "")
                           + "; send the figures")
    preorders = figure("preorders") if body.get("preorders") is not None or priced else None
    if preorders and not priced:
        raise Refused(422, "preorders: the test has no price, so there was no pre-order link")
    if signups > visits:
        raise Refused(422, "signups: more sign-ups than visits; check the figures")
    cost = body.get("cost_gbp")
    if cost is None:
        trial = trial_of(conn, test)["item"]
        cost = (trial["actual_gbp"] if trial else 0.0) or 0.0
    rate = round(signups / visits * 100, 2) if visits else None
    by_rate = rate is not None and rate >= test["bar_signup_pct"]
    by_preorders = priced and (preorders or 0) >= test["bar_preorders"]
    met = by_rate or by_preorders
    verdict = body["verdict"]
    author = body.get("author") or "agent"
    extends = sum(1 for r in loaded(test["reviews"], []) if r.get("verdict") == "extend")
    if verdict == "build" and not met:
        raise Refused(409, f"the bar was not met ({rate if rate is not None else 0:g}% joined; the bar is "
                           f"{bar_text(test)}): the verdict is kill or extend")
    if verdict == "build" and not by_preorders and visits < MIN_VISITS and extends < MAX_EXTENDS and author != "owner":
        raise Refused(409, f"{visits} visitors are too few to pass on the sign-up rate (at least {MIN_VISITS}): the "
                           "verdict is extend (or kill)")
    if verdict == "extend" and extends >= MAX_EXTENDS:
        raise Refused(409, f"already extended {extends} times: the verdict is build or kill")
    filed = {"on": today, "visits": visits, "signups": signups, "preorders": preorders,
             "signup_pct": rate, "cost_gbp": round(float(cost or 0), 2),
             "cost_per_signup_gbp": round(float(cost) / signups, 2) if signups and cost else None,
             "bar_met": met, "verdict": verdict, "why": scrub(body["why"], 2000),
             "figures": "measured" if (counted.get("visits"), counted.get("signups")) == (visits, signups) else "given",
             "measured": {k: counted.get(k) for k in ("from", "to", "visits", "signups", "preorders")}
             if counted else None,
             "author": author, "run_id": body.get("run_id")}
    return filed


def propose_review(conn: sqlite3.Connection, test: dict, project: dict, body: dict) -> tuple[dict, bool]:
    """Keep the validated figures separate from the approval text. A retry cannot replace a pending verdict. Returns
    the answer and whether this made a new proposal."""
    check_scope(conn, project, "agent")
    filed = prepare_review(conn, test, body, db.today())
    # A new explicit submission may replace a rejected verdict. The runner waits for changed terms.
    conn.execute("""DELETE FROM demand_review_requests WHERE test_id=? AND action_id IN
                    (SELECT id FROM actions WHERE status='rejected')""", (test["id"],))
    pending = db.row(conn, "SELECT * FROM demand_review_requests WHERE test_id = ?", (test["id"],))
    if pending:
        previous = json.loads(pending["review"])
        if any(previous[k] != filed[k] for k in ("verdict", "visits", "signups", "preorders", "cost_gbp", "why")):
            raise Refused(409, "a different review already awaits approval for this test")
        return {"action_id": pending["action_id"], "verdict": filed["verdict"]}, False
    title = f"Record {filed['verdict']} for validation test #{test['id']} ending {test['ends_on']}"
    detail = (f"{filed['signups']} of {filed['visits']} visitors joined ({filed['figures']}). "
              + (f"{filed['preorders']} pre-orders. " if filed["preorders"] is not None else "")
              + f"£{filed['cost_gbp']:,.2f} spent. The bar is {bar_text(test)}.\n\n{filed['why']}")
    action_id = insert(conn, "actions", {"project_id": project["id"], "run_id": filed["run_id"],
                       "title": title, "detail": detail, "kind": REVIEW_KIND, "author": "agent",
                       "risk": "approval", "status": "proposed", "created_at": db.now()})
    insert(conn, "demand_review_requests", {"action_id": action_id, "test_id": test["id"], "review": json.dumps(filed)})
    return {"action_id": action_id, "verdict": filed["verdict"]}, True


def supersede_requests(conn: sqlite3.Connection, test_id: int) -> None:
    """Changing the test or reviewing it directly cancels a pending decision on the old terms."""
    for table in ("demand_start_requests", "demand_review_requests"):
        conn.execute(f"""UPDATE actions SET status='failed', done_at=?, result='Superseded by a change to the test'
                         WHERE status='proposed' AND id IN (SELECT action_id FROM {table} WHERE test_id=?)""",
                     (db.now(), test_id))
        conn.execute(f"DELETE FROM {table} WHERE test_id=?", (test_id,))


def after_decision(conn: sqlite3.Connection, action: dict) -> None:
    starting = action["kind"] == START_KIND
    table = "demand_start_requests" if starting else "demand_review_requests"
    pending = db.row(conn, f"SELECT * FROM {table} WHERE action_id=?", (action["id"],))
    if not pending:
        raise Refused(409, "this proposal is no longer pending")
    if action["status"] == "rejected":
        if starting:
            conn.execute("DELETE FROM demand_start_requests WHERE action_id=?", (action["id"],))
        return
    test = row(conn, pending["test_id"])
    if action["approver"] != "owner" or action["project_agent_mode"] == "off":
        raise Refused(403, "only the operator may approve a proposal on an enabled project")
    expected_status = "building" if starting else "running"
    if not test["project_id"] or test["project_id"] != action["project_id"] or test["status"] != expected_status:
        raise Refused(409, "this test has changed")
    project = db.row(conn, "SELECT * FROM projects WHERE id=?", (test["project_id"],))
    check_scope(conn, project, "agent")
    conn.execute(f"DELETE FROM {table} WHERE action_id=?", (action["id"],))
    if starting:
        # Recheck the host and date. An approval cannot turn yesterday's proposal into a backdated start.
        change(conn, test, {k: pending[k] for k in ("page_url", "started_on")}, from_console=False)
    else:
        # The approval covers the proposed figures, including any that were still unmeasured.
        file_review(conn, test, json.loads(pending["review"]))
    update(conn, "actions", action["id"], {"status": "done", "done_at": db.now()})


def review(conn: sqlite3.Connection, test: dict, body: dict, today: str | None = None) -> dict:
    """A direct review takes precedence over a pending proposal."""
    today = today or db.today()
    filed = prepare_review(conn, test, body, today)
    supersede_requests(conn, test["id"])
    return file_review(conn, test, filed, today)


def file_review(conn: sqlite3.Connection, test: dict, filed: dict, today: str | None = None) -> dict:
    """Write a validated review into the test, the opportunity and the project notes."""
    verdict, visits, signups = filed["verdict"], filed["visits"], filed["signups"]
    preorders, rate = filed["preorders"], filed["signup_pct"]
    previous = loaded(test["reviews"], [])
    extends = sum(1 for r in previous if r.get("verdict") == "extend")
    reviews = previous + [filed]
    values = {"reviews": json.dumps(reviews), "updated_at": db.now()}
    if verdict == "extend":
        values["ends_on"] = (date.fromisoformat(test["ends_on"]) + timedelta(days=test["days"])).isoformat()
    else:
        values["status"] = verdict
    update(conn, "demand_tests", test["id"], values)
    line = (f"{verdict.capitalize()} on day {test['days'] * (extends + 1)}: {signups} of {visits} visitors joined"
            f" ({rate if rate is not None else 0:g}%; the bar is {test['bar_signup_pct']:g}%)"
            + (f", {preorders} pre-order{'s' if preorders != 1 else ''}" if preorders is not None else "")
            + (f", £{filed['cost_gbp']:,.2f} spent" if filed["cost_gbp"] else "") + f". {filed['why']}")
    outcome = json.dumps({**filed, "test_id": test["id"], "line": line})
    if verdict == "kill":
        update(conn, "opportunities", test["opportunity_id"], {"state": "killed", "reason": line[:500],
                                                               "outcome": outcome, "decided_at": db.now(),
                                                               "decided_by": filed["author"],
                                                               "updated_at": db.now()})
    elif verdict == "build":
        update(conn, "opportunities", test["opportunity_id"], {"state": "passed", "reason": line[:500],
                                                               "outcome": outcome, "decided_at": db.now(),
                                                               "decided_by": filed["author"],
                                                               "updated_at": db.now()})
    else:
        update(conn, "opportunities", test["opportunity_id"], {"outcome": outcome, "updated_at": db.now()})
    if test["project_id"]:
        insert(conn, "notes", {"project_id": test["project_id"], "kind": "review",
                               "title": f"Validation test #{test['id']}: {verdict}", "body": line,
                               "author": filed["author"], "created_at": db.now()})
    return test_out(conn, row(conn, test["id"]), today)


def plan_build(conn: sqlite3.Connection, test: dict, who: str) -> dict:
    """Plan the build (the owner's, from the console), once a test has passed: one build task per MVP feature of the
    opportunity's brief, on the idea project, the owner's (the first in Now, so it has the Open in Claude Code button; the
    rest in Next), and the idea project set to building."""
    from . import radar_briefs
    if who != "owner":
        raise Refused(403, f"Plan the build is {config.OWNER_REF}'s: press it on the Demand page")
    if test["status"] != "build":
        raise Refused(409, f"the test is {test['status']}: the build is planned once a test passes (verdict build)")
    if test.get("planned_at"):
        raise Refused(409, f"the build was planned on {test['planned_at'][:10]}")
    project = db.row(conn, "SELECT * FROM projects WHERE id = ?", (test["project_id"],)) if test["project_id"] else None
    if not project:
        raise Refused(409, "the test has no idea project to plan the build on")
    brief = radar_briefs.newest(conn, test["opportunity_id"])
    body = (brief or {}).get("body") or {}
    features = [m for m in body.get("mvp") or [] if m.get("feature")]
    if not brief or brief["lane"] != "new" or not features:
        raise Refused(409, "the opportunity has no brief with an MVP: Gaffer writes one for each new idea in the top "
                           "eight")
    now = db.now()
    sources = "\n".join(f"- [{d['name']}]({d['url']})" for d in body.get("data_sources") or [] if d.get("url"))
    for at, feature in enumerate(features):
        detail = "\n\n".join(part for part in [
            f"MVP feature {at + 1} of {len(features)} for **{project['name']}**: {body.get('product', '')}",
            f"**{feature['feature']}**" + (f": {feature['why']}" if feature.get("why") else ""),
            "**Not in v1:** " + "; ".join(body.get("not_in_v1") or []) if body.get("not_in_v1") else "",
            f"**Data sources:**\n{sources}" if sources else "",
            f"From the demand radar: the validation test #{test['id']} passed; the whole brief "
            f"(v{brief['version']}) is on the Demand page ({notify_link(test['opportunity_id'])})."] if part)
        planning.create(conn, "tasks", {"title": f"Build: {feature['feature']}"[:300],
                                        "lane": "now" if at == 0 else "next", "kind": "build", "owner": "owner",
                                        "priority": 2, "detail": detail}, project["id"])
    project_logic.change(conn, project, {"status": "building"})
    update(conn, "demand_tests", test["id"], {"planned_at": now, "updated_at": now})
    return test_out(conn, row(conn, test["id"]))
