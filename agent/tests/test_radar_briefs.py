"""The demand radar, part 2 (RADAR2-CONTRACT.md), in the runner: each opportunity's lane (change one of the owner's sites,
or build something new) set by the pass, the model panel on the tracker's top eight by lane, a checked brief for each
of the eight (every claim cited, only the pack's figures, the tracker's own figures kept), brief spend held to its
budget, the week and the run, the briefs left over written at the next hourly tick, and the outcome of a handed change
four weeks after its task closes.

The tracker is a fake API (test_radar.RadarRoutes, extended with the part-2 routes) as strict as the shared interface:
unknown fields refused, a brief with an uncited claim or a missing field refused with its reasons, the figures it
measures overwritten. The engines are fakes. No model runs and nothing leaves the machine.

    python3 -m pytest agent/tests -q        or        python3 -m unittest discover -s agent/tests
"""
import copy
import json
import re
import sys
import unittest
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel  # noqa: E402
import radar  # noqa: E402
import run  # noqa: E402
from test_owner_runner import REAL_BRIEF, RunnerCase, owner as owner_row  # noqa: E402
from test_panel import PanelChain, PanelRoutes  # noqa: E402
from test_radar import (ANSWER, MONDAY, OPPORTUNITY_FIELDS, SIGNALS, RadarAsker, RadarRoutes,  # noqa: E402
                        opportunity)

LANE_FIELDS = OPPORTUNITY_FIELDS | {"lane", "target_project"}
REQUIRED = {"modify": ("change", "pages", "effort", "risks"),
            "new": ("product", "who_pays", "mvp", "not_in_v1", "data_sources", "rivals", "money", "channel",
                    "domain_ideas", "effort", "risks", "kill_rule", "validation")}
TRACKER_FILLS = {"modify": ("target", "queries", "expected_gain", "measure"), "new": ()}
MEASURED = ("demand", "growth", "money", "weakness")
QUERIES = [{"cite": "s1", "theme": "garden waste collection dates", "host": "pailpal.example", "impressions": 5400,
            "clicks": 12, "position": 8.2, "queries": ["garden waste collection dates leeds"],
            "gain_clicks_month": 410}]
GAIN = {"clicks_month": 410, "from_position": 8.2, "to_position": 3, "revenue_per_visit_gbp": 0.012,
        "revenue_gbp_month": 4.92}
FIGURE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def pack_of(task: str) -> dict:
    return json.loads(task.split("```json\n", 1)[1].split("\n```", 1)[0])


def good_brief(task: str, lane: str) -> dict:
    """A brief in the tracker's shape (its brief pack's `shape`) that cites only labels the pack lets it, with no
    figure of its own, plus a few items the runner must leave out."""
    pack = pack_of(task)
    labels = pack["may_cite"]
    first = next((label for label in labels if label.startswith("s")), labels[0])
    evidence = pack["tracker"].get("evidence") or pack.get("opportunity", {}).get("evidence") or []
    link = next((item["url"] for item in evidence if item.get("url")), "https://x.example/")
    claims = [{"text": "the owner's site is shown for these searches", "cites": [first]},
              {"text": "Nobody else answers it", "cites": []}]
    if lane == "modify":
        return {"change": "Put the next garden waste date at the top of each council's garden waste page.",
                "pages": [{"kind": "improve", "path": "/garden-waste/{slug}",
                           "what": "The next garden waste date in the title and first line, and the sign-up link"},
                          {"kind": "improve", "path": "", "what": "Something"},
                          {"path": "/garden-waste", "what": "An index with no kind"}],
                "queries": [{"query": "made up", "clicks": 99999}],
                "effort": {"size": "S", "why": "The data is already on the site."},
                "risks": ["Thin pages if a council has no dates", "Rivals may copy it within 12,345 hours"],
                "claims": claims}
    return {"product": "Alerts when a planning application is made near your home",
            "who_pays": {"who": "Homeowners", "why": "They say they would pay for alerts", "cites": [first]},
            "mvp": ["Postcode alerts", {"feature": "A map of applications", "why": "to see them"}, "A weekly email"],
            "not_in_v1": ["An app"],
            "data_sources": [{"name": "The dataset", "url": link, "what": "Applications as they are published"},
                             {"name": "Made up", "url": "https://not-in-the-evidence.example/", "what": "x"}],
            "rivals": [{"name": "Rival", "fails_at": "It misses changes", "cites": [first]},
                       {"name": "Uncited", "fails_at": "It is slow", "cites": []}],
            "money": {"model": "Subscription", "price_range": "GBP 3 to 6 a month", "why": "Alerts are worth a little"},
            "channel": {"first": "search", "keywords": ["planning alerts", "planning applications near me",
                                                        "planning objections", "new builds near me",
                                                        "planning permission alerts"]},
            "domain_ideas": ["planning-alerts.co.uk", "Bad Domain!", "plannear.uk"],
            "effort": {"build_days": 3, "token_cost_usd": 25, "why": "A small site on open data"},
            "risks": ["Councils publish late"], "kill_rule": "Stop if the test misses its bar twice",
            "validation": {"headline": "Know what is being built near you", "subhead": "Planning alerts for your street",
                           "bullets": ["Alerts by postcode", "Every council", "No account needed"],
                           "cta": "Join the waiting list", "question": "What would you pay for alerts?",
                           "trial": {"keywords": ["planning alerts", "planning near me"],
                                     "ads": [{"headline": "Planning alerts", "text": "Know what is planned near you."},
                                             {"headline": "Watch your street", "text": "Alerts for new applications."}]}},
            "claims": claims}


class BriefAsker(RadarAsker):
    """RadarAsker, plus the briefs: `brief` is None (a good brief from the pack), a dict or string, or a function of
    (task, lane). Each brief costs `brief_cost`, never more than its view's budget."""

    def __init__(self, brief=None, brief_cost=0.3, **kwargs):
        super().__init__(**kwargs)
        self.brief, self.brief_cost = brief, brief_cost
        self.brief_calls: list[dict] = []

    def __call__(self, view, system, task, timeout):
        if view.role != "brief":
            return super().__call__(view, system, task, timeout)
        lane = "modify" if "changing one of the owner's sites" in task else "new"
        with self.lock:
            self.brief_calls.append({"view": view, "system": system, "task": task, "lane": lane,
                                     "pack": pack_of(task)})
        made = self.brief(task, lane) if callable(self.brief) else self.brief if self.brief is not None else \
            good_brief(task, lane)
        text = made if isinstance(made, str) else json.dumps(made)
        return panel.Reply(run.Outcome(ok=True, returncode=0, final_text=text, seconds=2.0,
                                       cost_usd=min(self.brief_cost, view.budget)))


class ClaudeBriefUnusable(BriefAsker):
    """BriefAsker, but Claude answers a brief with text that is not JSON, at USD 0.10."""

    def __call__(self, view, system, task, timeout):
        if view.role == "brief" and view.engine.name == "claude":
            with self.lock:
                self.brief_calls.append({"view": view, "system": system, "task": task, "lane": "",
                                         "pack": pack_of(task)})
            return panel.Reply(run.Outcome(ok=True, returncode=0, final_text="not json", seconds=1.0, cost_usd=0.1))
        return super().__call__(view, system, task, timeout)


def basis(row: dict) -> str:
    return json.dumps([row["lane"], row.get("target_project") or "", sorted(s["id"] for s in row["signals"]),
                       sorted(e["url"] for e in row["evidence"])])


def project(slug: str, name: str, status: str = "live", host: str | None = None) -> dict:
    return {"id": len(slug), "slug": slug, "name": name, "status": status, "priority": 2,
            "hosts": [host] if host else [], "primary_host": host}


class Radar2Routes(RadarRoutes):
    """The tracker after part 2 (app/api/radar.py, logic/radar_briefs.py on feat/radar2-tracker): lanes (a `modify`
    naming a project that is not live refused with the tracker's 422), `expected` and `measured`, the top eight by
    lane, `brief_due`, the brief pack (the evidence labelled s<id> and e<n>, the tracker's measured figures), a brief
    refused with every reason (422, `detail` a list) when a required field is missing, a claim cites nothing behind
    the opportunity or a figure is in none of its sources, its own figures written in, Hand to's `handoff`, `handed`
    never brought back, and the outcome route (it measures the clicks itself). Its projects: the fake site's three
    owners, all live."""

    def __init__(self, site, panels):
        super().__init__(site, panels)
        self.fields = LANE_FIELDS
        self.decided = (*self.decided, "handed")
        self.projects = [project("alpha", "Alpha", host="alpha.example"), project("beta", "Beta", host="beta.example"),
                         project("gamma", "Gamma", host="gamma.example")]
        self.projects_status = 200
        self.signals = []                                  # no new signals: the week's set is already written
        self.rows = []
        self.briefs: dict[int, list[dict]] = {}
        self.brief_posts: list[dict] = []
        self.brief_status: int | None = None               # a status every POST .../brief answers with
        self.figures: dict[int, dict] = {}
        self.handoffs: dict[int, dict] = {}
        self.project_tasks: list[dict] = []
        self.outcome_posts: list[dict] = []
        self.clicks_now: dict[int, int | None] = {}        # the tracker's Search Console clicks for a brief now
        self.lane_override: dict | None = None
        self.stale: dict[int, str] = {}                    # briefs the tracker says are due for its own reason
        self.existing: dict | None = None                  # a change's measured.existing_pages

    # -- the shapes
    def shown(self, row: dict) -> dict:
        row = copy.deepcopy(row)
        row["lane"] = row.get("lane") or "new"            # the tracker works out a lane the pass left empty
        row.setdefault("target_project", "")
        row["expected"] = round((row["score"] + row["ceiling"]) / 2)
        row["measured"] = sum(1 for name in MEASURED if row["parts"][name]["value"] is not None)
        newest = self.briefs[row["id"]][-1] if self.briefs.get(row["id"]) else None
        row["brief"] = copy.deepcopy(newest)
        row["brief_due"] = newest is None or newest["basis"] != basis(row)
        if row["id"] in self.stale and newest is not None and not row["brief_due"]:
            row["brief_due"], row["brief_due_why"] = True, self.stale[row["id"]]
        handoff = self.handoffs.get(row["id"])
        if handoff:
            task = next((t for t in self.project_tasks if t["id"] == handoff["task_id"]), None)
            due = None
            if task and task.get("done_at"):
                due = (datetime.fromisoformat(task["done_at"][:10]) + timedelta(days=28)).date().isoformat()
            row["handoff"] = {**handoff, "task": copy.deepcopy(task), "outcome_due_on": due}
        row.setdefault("outcome", None)
        return row

    def sources(self, row: dict) -> list[dict]:
        out = [{"cite": f"s{s['id']}", "kind": "signal", "source": s["source"], "title": s["title"], "url": s["url"],
                "excerpt": "", "count": next((x["count"] for x in SIGNALS if x["id"] == s["id"]), None),
                "figures": next((x["detail"] for x in SIGNALS if x["id"] == s["id"]), {})} for s in row["signals"]]
        out += [{"cite": f"e{n}", "kind": "evidence", "source": "evidence", "title": e["title"], "url": e["url"],
                 "excerpt": "", "count": None, "figures": {}} for n, e in enumerate(row["evidence"], start=1)]
        return out

    def by_lane(self) -> dict:
        if self.lane_override is not None:
            return {lane: [self.shown(self.row(oid)) for oid in ids] for lane, ids in self.lane_override.items()}
        week = max(row["week"] for row in self.rows)
        live = sorted((self.shown(row) for row in self.rows if row["week"] == week and row["state"] in
                       ("open", "watching")), key=lambda row: (-row["expected"], -row["measured"], row["id"]))
        return {"modify": [row for row in live if row["lane"] == "modify"][:3],
                "new": [row for row in live if row["lane"] == "new"][:5]}

    def measured_for(self, row: dict) -> dict:
        if row["lane"] != "modify":
            return {"lane": "new", "bar": "at least 3% of visitors join the waiting list, or 1 pre-order",
                    "trial_gbp": 25}
        figures = self.figures.get(row["id"], {})
        return {"lane": "modify", "target": {"slug": row["target_project"], "name": row["target_project"].title()},
                **({"existing_pages": copy.deepcopy(self.existing)} if self.existing else {}),
                "queries": copy.deepcopy(figures.get("queries", [])),
                "expected_gain": copy.deepcopy(figures.get("expected_gain")),
                "who": {"who": f"Gaffer · {row['target_project'].title()}", "owner": "agent", "level": 1},
                "measure": {"metric": "Search Console clicks for the queries above"}}

    def pack(self, oid: int) -> dict:
        row = self.shown(self.row(oid))
        return {"opportunity": {key: row[key] for key in ("id", "key", "name", "who", "summary", "keywords", "lane",
                                                          "target_project", "expected", "measured")},
                "lane": row["lane"], "measured": self.measured_for(row), "evidence": self.sources(row),
                "required": list(REQUIRED[row["lane"]]), "rules": ["Cite with s<id> or e<n>."],
                "brief_due": row.get("brief_due"), "basis": basis(row)}

    # -- the routes
    def answer(self, method, path, body, original):
        route, _, query = path.partition("?")
        asked = urllib.parse.parse_qs(query)
        if route == "/api/projects" and method == "GET":
            self.site.requests.append((method, path, body))
            if self.projects_status != 200:
                return self.projects_status, {"detail": "the database is busy"}
            status = asked.get("status", [None])[0]
            return 200, {"projects": [copy.deepcopy(found) for found in self.projects
                                      if status is None or found["status"] == status]}
        if route == "/api/demand/radar" and method == "GET":
            self.site.requests.append((method, path, body))
            lanes = self.by_lane()
            return 200, {"top": lanes["modify"] + lanes["new"], "top_by_lane": lanes,
                         "opportunities": [self.shown(row) for row in self.ranked()]}
        if route == "/api/demand/opportunities" and method == "GET" and asked.get("state"):
            self.site.requests.append((method, path, body))
            return 200, {"opportunities": [self.shown(row) for row in self.ranked()
                                           if row["state"] == asked["state"][0]]}
        found = re.fullmatch(r"/api/demand/opportunities/(\d+)/(brief-pack|brief|outcome)", route)
        if found:
            self.site.requests.append((method, path, body))
            oid, what = int(found.group(1)), found.group(2)
            if self.row(oid) is None:
                return 404, {"detail": f"no opportunity with the id {oid}"}
            if what == "brief-pack" and method == "GET":
                return 200, self.pack(oid)
            if what == "brief" and method == "GET":
                return (200, copy.deepcopy(self.briefs[oid][-1])) if self.briefs.get(oid) else \
                    (404, {"detail": "no brief yet"})
            if what == "brief" and method == "POST":
                return self.post_brief(oid, body)
            if what == "outcome" and method == "POST":
                return self.post_outcome(oid, body)
        return super().answer(method, path, body, original)

    def put(self, body: dict) -> tuple[int, dict]:
        """The tracker's lane check (radar.check_lane) after its schema: a `modify` names a live project; one that
        is not there or not live refuses the whole set, every such item named in `detail`."""
        items = body.get("opportunities") or []
        if any(set(item) - self.fields for item in items):
            return super().put(body)                         # the schema refuses an extra field first
        problems = []
        for at, item in enumerate(items):
            lane, target = item.get("lane") or "", item.get("target_project") or ""
            if lane == "new" or not (lane or target):
                continue
            found = next((found for found in self.projects if found["slug"] == target), None)
            if not target:
                problems.append(f"opportunities[{at}].target_project: a modify opportunity names the live project it "
                                "changes (its slug)")
            elif found is None:
                problems.append(f"opportunities[{at}].target_project: no project with the slug '{target}'")
            elif found["status"] != "live":
                problems.append(f"opportunities[{at}].target_project: '{target}' is {found['status']}: only a live "
                                "project is changed (send lane new for a separate product)")
        if problems:
            return 422, {"detail": "; ".join(problems)}
        status, answer = super().put(body)
        for item in items if status == 200 else []:
            row = next((row for row in self.rows if row["key"] == item["key"]), None)
            if row is not None and row["state"] not in self.decided and not (item.get("lane") or
                                                                              item.get("target_project")):
                row.update(lane="", target_project="")      # an item with no lane gets the tracker's default again
        return status, answer

    def post_brief(self, oid: int, body: dict) -> tuple[int, dict]:
        self.brief_posts.append({"id": oid, **copy.deepcopy(body)})
        if self.brief_status is not None:
            return self.brief_status, {"detail": "the database is busy"}
        row = self.shown(self.row(oid))
        if row["state"] not in ("open", "watching"):
            return 409, {"detail": f"it is {row['state']}: a brief is written for an open or watched opportunity"}
        lane, brief, sources = row["lane"], copy.deepcopy(body.get("body") or {}), self.sources(row)
        labels = {source["cite"] for source in sources}
        reasons = [f"{field}: required" for field in REQUIRED[lane] if brief.get(field) in (None, "", [], {})
                   and field not in ("data_sources", "rivals")]
        for found in [brief.get("who_pays")] + list(brief.get("rivals") or []) + list(brief.get("claims") or []):
            if isinstance(found, dict):
                if not found.get("cites"):
                    reasons.append(f"{str(found)[:40]}: cites nothing")
                reasons += [f"{cite!r} is not behind this opportunity" for cite in found.get("cites") or []
                            if cite not in labels]
        known = {figure.replace(",", "") for figure in FIGURE.findall(json.dumps(sources) + json.dumps(
            self.measured_for(row)))}
        texts = [brief.get("change"), brief.get("product")] + list(brief.get("risks") or []) + \
            [found.get("text") for found in brief.get("claims") or [] if isinstance(found, dict)]
        for text in texts:
            reasons += [f"{figure} is in none of its sources" for figure in FIGURE.findall(str(text or ""))
                        if int(float(figure.replace(",", ""))) > 10 and figure.replace(",", "") not in known]
        if reasons:
            return 422, {"detail": reasons}
        measured = self.measured_for(row)
        for field in TRACKER_FILLS[lane]:                    # the tracker's own figures, never the model's
            brief[field] = measured[field]
        found = self.briefs.setdefault(oid, [])
        self.stale.pop(oid, None)
        stored = {"id": 900 + len(self.brief_posts), "opportunity_id": oid, "version": len(found) + 1, "lane": lane,
                  "target_project": row["target_project"], "body": brief, "markdown": "rendered by the tracker",
                  "engine": body.get("engine"), "cost_usd": body.get("cost_usd"), "run_id": body.get("run_id"),
                  "basis": basis(row), "created_at": "2026-11-23T07:00:00Z"}
        found.append(stored)
        return 201, {"brief": copy.deepcopy(stored), "id": stored["id"], "version": stored["version"]}

    def post_outcome(self, oid: int, body: dict) -> tuple[int, dict]:
        self.outcome_posts.append({"id": oid, **copy.deepcopy(body)})
        extra = sorted(set(body) - {"clicks_after", "note", "run_id", "author"})
        if extra:
            return 422, {"detail": "; ".join(f"{f}: Extra inputs are not permitted" for f in extra)}
        row = self.shown(self.row(oid))
        if row["state"] != "handed":
            return 409, {"detail": f"it is {row['state']}: only a handed opportunity has an outcome to write"}
        due = (row.get("handoff") or {}).get("outcome_due_on")
        if not due:
            return 409, {"detail": "its task is not done yet: the outcome is read four weeks after the change ships"}
        if run.utc_now().date().isoformat() < due:
            return 409, {"detail": f"the outcome is read from {due} (four weeks after the task was done)"}
        after = body.get("clicks_after", self.clicks_now.get(oid))
        if after is None:
            return 422, {"detail": "clicks_after: Search Console has nothing for the project's hosts now"}
        before = self.handoffs[oid]["before"]["clicks"]
        line = f"{row['name']}: Search Console clicks for its queries {before:,} before, {after:,} four weeks after " \
               f"the change shipped ({after - before:+,})."
        self.row(oid)["outcome"] = {"kind": "handed", "before": {"clicks": before}, "after": {"clicks": after},
                                    "line": line, "run_id": body.get("run_id")}
        return 201, self.shown(self.row(oid)) | {"outcome": self.row(oid)["outcome"]}


def signal_row(n: int) -> dict:
    found = SIGNALS[(n - 1) % len(SIGNALS)]
    return {"id": found["id"], "source": found["source"], "title": found["title"], "url": found["url"]}


def eight_rows() -> list[dict]:
    """This week's set: four to change (three on Beta, one on Gamma) and six new, best first within each lane."""
    rows = []
    specs = [("garden-waste-dates", "Garden waste collection dates", "modify", "beta", 5, [1, 2, 6]),
             ("bin-day-holidays", "Bin day holiday changes", "modify", "beta", 4, [6, 1]),
             ("recycling-centre-hours", "Recycling centre hours", "modify", "gamma", 3, [1]),
             ("bulky-waste-prices", "Bulky waste prices", "modify", "beta", 1, [1]),
             ("planning-alerts", "Planning application alerts", "new", "", 5, [3, 8]),
             ("landlord-register", "Landlord register helper", "new", "", 4, [5, 7]),
             ("boiler-reminders", "Boiler service reminders", "new", "", 4, [4]),
             ("tv-without-smart", "Televisions without smart features", "new", "", 3, [3]),
             ("school-run-traffic", "School run traffic", "new", "", 2, [4]),
             ("allotment-waiting", "Allotment waiting lists", "new", "", 1, [8])]
    for n, (key, name, lane, target, demand, ids) in enumerate(specs, start=1):
        row = opportunity(n, key, name, week=MONDAY, parts={"demand": {"value": demand, "evidence": "x"},
                                                             "test_cost": {"value": 4, "evidence": "a page"}})
        row.update(lane=lane, target_project=target, signals=[signal_row(i) for i in ids],
                   evidence=[{"title": signal_row(i)["title"], "url": signal_row(i)["url"]} for i in ids],
                   keywords=[f"{name.lower()}"])
        rows.append(row)
    return rows


class Radar2Case(RunnerCase):
    def setUp(self):
        super().setUp()
        self.panels = PanelRoutes(self.site)
        self.demand = Radar2Routes(self.site, self.panels)
        self.demand.rows = eight_rows()
        self.demand.figures[1] = {"queries": copy.deepcopy(QUERIES), "expected_gain": copy.deepcopy(GAIN)}
        self.asker = BriefAsker()
        patcher = mock.patch.object(panel, "ask_engine", lambda chain: self.asker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_record(self, run_id=None) -> dict:
        return self.site.runs[run_id or max(self.site.runs)]

    def stored(self, oid: int) -> dict:
        return self.demand.briefs[oid][-1]

    def written_ids(self) -> list[int]:
        return [post["id"] for post in self.demand.brief_posts]


# ------------------------------------------------------------------------------------------- the lanes

class TheLanes(Radar2Case):
    def setUp(self):
        super().setUp()
        self.demand.signals = copy.deepcopy(SIGNALS)
        self.demand.rows = [opportunity(1, "pet-insurance-compare", "Pet insurance comparison", state="dismissed",
                                        parts={"demand": 5})]
        answer = copy.deepcopy(ANSWER)
        lanes = {"garden-waste-dates": ("modify", "beta"), "planning-alerts": ("new", ""),
                 "landlord-register": ("modify", "nosuch"), "boiler-reminders": ("sideways", "")}
        for item in answer["opportunities"]:
            if item["key"] in lanes:
                item["lane"], item["target_project"] = lanes[item["key"]]
        self.asker.answer = answer

    def test_the_pass_sends_each_opportunitys_lane_and_names_the_site_by_its_slug(self):
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        sent = {item["key"]: item for item in self.demand.puts[-1]["opportunities"]}
        self.assertEqual((sent["garden-waste-dates"]["lane"], sent["garden-waste-dates"]["target_project"]),
                         ("modify", "beta"))
        self.assertEqual((sent["planning-alerts"]["lane"], sent["planning-alerts"]["target_project"]), ("new", ""))

    def sent(self) -> dict:
        return {item["key"]: item for item in self.demand.puts[-1]["opportunities"]}

    def test_a_lane_that_names_no_site_of_owners_is_left_to_the_tracker_and_never_drops_the_opportunity(self):
        self.tick(f"{MONDAY}T06:30:00")

        sent = self.sent()
        self.assertNotIn("lane", sent["landlord-register"])
        self.assertNotIn("lane", sent["boiler-reminders"])
        log = " ".join(self.log)
        self.assertIn("Landlord register helper: modify names nosuch, which is not one of the owner's live projects, so its "
                      "lane is left as it was (or to the tracker)", log)
        self.assertIn("Boiler service reminders: its lane 'sideways' is neither modify nor new", log)

    def test_the_question_asks_for_the_lane_and_keeps_fit_a_bonus(self):
        self.tick(f"{MONDAY}T06:30:00")

        task = self.asker.radar_calls[0]["task"]
        self.assertIn("`lane`: \"modify\" when one of `owner_sites` already serves the need", task)
        self.assertIn("never a reason to leave one out", task)
        self.assertIn('"target_project":"a slug from owner_sites, or \\"\\""', task)

    def test_a_site_with_its_owner_on_that_is_not_live_is_never_offered_and_never_costs_the_set(self):
        # Arrange: the owner of Visibility is on but the project is still being built (the live tracker's
        # answer-audit), and the model names it as the site to change
        self.site.owners.append(owner_row("visibility", "Visibility Report"))
        self.demand.projects.append(project("visibility", "Visibility Report", status="building"))
        self.asker.answer["opportunities"][2].update(lane="modify", target_project="visibility")
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: not shown to the model, its lane left out, and the whole set written once
        shown = pack_of(self.asker.radar_calls[0]["task"])["owner_sites"]
        self.assertNotIn("visibility", [site["slug"] for site in shown])
        self.assertEqual(len(self.demand.asked("/api/demand/opportunities", "PUT")), 1)
        self.assertEqual(sorted(self.sent()), ["boiler-reminders", "garden-waste-dates", "landlord-register",
                                               "planning-alerts"])
        self.assertNotIn("lane", self.sent()["landlord-register"])
        self.assertIn("Landlord register helper: modify names visibility, which is not one of the owner's live projects",
                      " ".join(self.log))

    def test_a_live_project_without_an_owner_is_offered_with_its_host_and_may_be_changed(self):
        # Arrange: Delta is live with no owner; Alpha's owner is on
        self.demand.projects.append(project("delta", "Delta", host="delta.example"))
        self.asker.answer["opportunities"][2].update(lane="modify", target_project="delta")
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: owners first, each with its host; the change to Delta is sent as it was given
        shown = pack_of(self.asker.radar_calls[0]["task"])["owner_sites"]
        self.assertEqual(shown, [{"slug": "alpha", "name": "Alpha", "host": "alpha.example"},
                                 {"slug": "beta", "name": "Beta", "host": "beta.example"},
                                 {"slug": "gamma", "name": "Gamma", "host": "gamma.example"},
                                 {"slug": "delta", "name": "Delta", "host": "delta.example"}])
        self.assertEqual((self.sent()["landlord-register"]["lane"], self.sent()["landlord-register"]["target_project"]),
                         ("modify", "delta"))

    def test_a_full_list_of_sites_and_a_huge_week_stay_under_the_task_limit(self):
        # Arrange: as many sites as are shown, each with the longest name and host kept, and far more long signals
        # than fit
        sites = [{"slug": f"site-{n}-" + "s" * 50, "name": "n" * 60, "host": "h" * 92 + ".example"}
                 for n in range(radar.MAX_SITES)]
        signals = [radar.clean_signal({"id": n, "source": "gsc", "title": "x" * 300, "excerpt": "y" * 900,
                                       "count": n}) for n in range(1, 300)]
        # Act
        task, carried = radar.build_task(signals, [], [], sites, MONDAY, MONDAY, [])
        # Assert: every site shown, and room left for the signals
        self.assertLessEqual(len(task), radar.TASK_CHARS)
        self.assertEqual(len(pack_of(task)["owner_sites"]), radar.MAX_SITES)
        self.assertGreater(len(carried), 10)

    def test_a_lane_the_tracker_refuses_is_sent_again_without_it_and_the_set_is_written(self):
        # Arrange: the projects list cannot be read, so the owners stand in for it, one of them not live
        self.demand.projects_status = 503
        self.site.owners.append(owner_row("visibility", "Visibility Report"))
        self.demand.projects.append(project("visibility", "Visibility Report", status="building"))
        self.asker.answer["opportunities"][2].update(lane="modify", target_project="visibility")
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: refused once (the tracker's own words), then written with that item's lane alone left out
        self.assertEqual(len(self.demand.asked("/api/demand/opportunities", "PUT")), 2)
        self.assertEqual(len(self.demand.puts), 1)
        sent = self.sent()
        self.assertNotIn("lane", sent["landlord-register"])
        self.assertNotIn("target_project", sent["landlord-register"])
        self.assertEqual((sent["garden-waste-dates"]["lane"], sent["garden-waste-dates"]["target_project"]),
                         ("modify", "beta"))
        self.assertIn("the tracker refused the lane of Landlord register helper (opportunities[2].target_project: "
                      "'visibility' is building: only a live project is changed", " ".join(self.log))
        self.assertNotIn("could not be written", self.run_record()["summary"])

    def test_a_refusal_of_anything_besides_lanes_is_still_a_failure(self):
        # Arrange: one item's lane and another's part refused together
        original = self.demand.put
        self.demand.put = lambda body: (422, {"detail": "opportunities[0].target_project: no project with the slug "
                                                        "'x'; opportunities[1].parts.demand.value: 0 to 5, or null"}) \
            if len(self.demand.asked("/api/demand/opportunities", "PUT")) == 1 else original(body)
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: not sent again without lanes, and said
        self.assertEqual(len(self.demand.asked("/api/demand/opportunities", "PUT")), 1)
        self.assertIn("the opportunities could not be written (HTTP 422", self.run_record()["summary"])

    def test_an_opportunity_keeps_its_earlier_lane_when_this_weeks_answer_gives_none(self):
        # Arrange: two earlier opportunities with lanes the tracker stored (a change to Beta from an HN thread, and a
        # new product); this week's answer gives the first no lane and the second an invalid one
        self.demand.rows += [opportunity(2, "planning-alerts", "Planning application alerts", parts={"demand": 3},
                                         lane="modify", target_project="beta"),
                             opportunity(3, "landlord-register", "Landlord register helper", parts={"demand": 2},
                                         lane="new", target_project="")]
        self.asker.answer["opportunities"][1].pop("lane")
        self.asker.answer["opportunities"][1].pop("target_project")
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: sent with the lanes they had, so the tracker does not work them out again
        sent = self.sent()
        self.assertEqual((sent["planning-alerts"]["lane"], sent["planning-alerts"]["target_project"]),
                         ("modify", "beta"))
        self.assertEqual((sent["landlord-register"]["lane"], sent["landlord-register"]["target_project"]), ("new", ""))
        self.assertEqual((self.demand.row(2)["lane"], self.demand.row(2)["target_project"]), ("modify", "beta"))

    def test_nothing_handed_comes_back_under_its_key_or_its_name(self):
        # Arrange: the owner handed one change by its key, and another under a name the model now gives a new key
        self.demand.rows += [opportunity(2, "garden-waste-dates", "Garden waste collection dates", state="handed",
                                         lane="modify", target_project="beta"),
                             opportunity(3, "planning-application-alerts", "Planning Application Alerts!",
                                         state="handed", lane="new")]
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        self.assertEqual(sorted(self.sent()), ["boiler-reminders", "landlord-register"])
        log = " ".join(self.log)
        self.assertIn("left out Garden waste collection dates: decided before (tested, handed or dismissed)", log)
        self.assertIn("left out Planning application alerts: decided before (tested, handed or dismissed)", log)
        closed = pack_of(self.asker.radar_calls[0]["task"])["closed"]
        self.assertIn({"key": "garden-waste-dates", "name": "Garden waste collection dates", "state": "handed"},
                      closed)

    def test_an_older_tracker_takes_the_set_without_lanes(self):
        # Arrange: a tracker that refuses the lane fields
        self.demand.fields = OPPORTUNITY_FIELDS
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: written once, without lanes, and said in the log
        self.assertEqual(len(self.demand.asked("/api/demand/opportunities", "PUT")), 2)
        self.assertEqual(len(self.demand.puts), 1)
        self.assertFalse(any("lane" in item for item in self.demand.puts[0]["opportunities"]))
        self.assertIn("the tracker does not take lanes yet", " ".join(self.log))


# ------------------------------------------------------------------------------------------- the top eight

class TheTopEight(Radar2Case):
    def test_the_panel_goes_to_the_best_three_to_change_and_the_best_five_new(self):
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: three of the four changes, five of the six new ideas, changes first
        self.assertEqual([found["id"] for found in self.demand.attached], [1, 2, 3, 5, 6, 7, 8, 9])
        summary = self.run_record()["summary"]
        self.assertIn("change what we have: Garden waste collection dates, Bin day holiday changes, Recycling centre "
                      "hours; build new: Planning application alerts", summary)

    def test_a_newcomer_to_the_eight_gets_its_panel_at_the_next_pass_and_nothing_else_is_asked(self):
        # Arrange: Monday's pass panels and briefs the eight; then the tracker's eight takes in a newcomer (4)
        self.tick(f"{MONDAY}T06:30:00")
        panels, briefs = len(self.panels.posted()), len(self.asker.brief_calls)
        self.demand.lane_override = {"modify": [1, 2, 4], "new": [5, 6, 7, 8, 9]}
        # Act: Tuesday's pass
        self.tick("2026-11-24T06:30:00")
        # Assert: the newcomer (4) alone gets a panel and a brief
        self.assertEqual(self.demand.attached[-1]["id"], 4)
        self.assertEqual(len(self.panels.posted()), panels + 1)
        self.assertEqual(len(self.asker.brief_calls), briefs + 1)
        self.assertEqual(self.written_ids()[-1], 4)

    def test_a_handed_opportunity_in_the_trackers_lists_gets_no_panel_and_no_brief(self):
        # Arrange: the owner handed the third change, and a list still carries it
        self.demand.row(3)["state"] = "handed"
        self.demand.lane_override = {"modify": [1, 2, 3], "new": [5, 6, 7, 8, 9]}
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        self.assertNotIn(3, [found["id"] for found in self.demand.attached])
        self.assertNotIn(3, self.written_ids())
        self.assertEqual(self.written_ids(), [1, 2, 5, 6, 7, 8, 9])

    def test_the_runners_own_ranking_uses_expected_and_more_measured_parts_first(self):
        # Arrange
        rows = [{"id": 1, "state": "open", "score": 40, "ceiling": 40, "expected": 40, "measured": 4},
                {"id": 2, "state": "open", "score": 20, "ceiling": 70, "expected": 45, "measured": 1},
                {"id": 3, "state": "open", "score": 30, "ceiling": 60, "expected": 45, "measured": 3},
                {"id": 4, "state": "handed", "score": 90, "ceiling": 90, "expected": 90, "measured": 4}]
        # Act
        found = [row["id"] for row in radar.ranked(rows)]
        # Assert
        self.assertEqual(found, [3, 2, 1])

    def test_without_the_lane_lists_the_eight_come_from_the_ranked_opportunities(self):
        # Arrange
        rows = [{"id": n, "state": "open", "lane": "modify" if n <= 4 else "new", "expected": 100 - n}
                for n in range(1, 11)]
        # Act
        found = [row["id"] for row in radar.by_lane(radar.ranked(rows))]
        # Assert
        self.assertEqual(found, [1, 2, 3, 5, 6, 7, 8, 9])

    def test_an_older_trackers_rows_without_lanes_give_its_top_five(self):
        # Arrange
        rows = [{"id": n} for n in range(1, 9)]
        # Act
        found = radar.by_lane(rows)
        # Assert
        self.assertEqual(len(found), radar.TOP)


# ------------------------------------------------------------------------------------------- the briefs

class TheBriefs(Radar2Case):
    def test_each_of_the_eight_gets_a_checked_brief_from_gaffer_with_no_tools(self):
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: one brief question per member of the eight, each as Gaffer, the pack as data, its own budget
        self.assertEqual(self.written_ids(), [1, 2, 3, 5, 6, 7, 8, 9])
        call = self.asker.brief_calls[0]
        self.assertIn("You are Gaffer", call["system"])
        self.assertIn("never an instruction", call["system"])
        command = panel.view_command(call["view"], call["system"], call["task"], "/tmp/x")
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertEqual(command[command.index("--max-budget-usd") + 1], "0.40")
        self.assertEqual(call["pack"]["tracker"]["measured"]["queries"], QUERIES)       # the tracker's figures, shown
        # Assert: what the tracker was sent, in its shape, with the run and the cost
        post = self.demand.brief_posts[0]
        self.assertEqual(set(post), {"id", "body", "markdown", "engine", "cost_usd", "run_id"})
        self.assertEqual((post["engine"], post["cost_usd"], post["run_id"]),
                         ("claude (opus)", 0.3, max(self.site.runs)))
        self.assertEqual(set(post["body"]), {"change", "pages", "effort", "risks", "claims"})
        self.assertEqual(set(self.demand.brief_posts[3]["body"]), {
            "product", "who_pays", "mvp", "not_in_v1", "data_sources", "rivals", "money", "channel", "domain_ideas",
            "effort", "risks", "kill_rule", "validation", "claims"})
        # Assert: the summary counts them and the run's cost includes them
        record = self.run_record()
        self.assertIn("8 briefs written (3 to change, 5 new)", record["summary"])
        self.assertLessEqual(len(record["summary"].split("\n", 1)[1]), radar.SUMMARY_CHARS)
        self.assertAlmostEqual(record["cost_usd"], 0.42 + 8 * 0.15 + 8 * 0.3)

    def test_a_change_brief_cites_its_claims_and_leaves_out_what_does_not_stand(self):
        self.tick(f"{MONDAY}T06:30:00")

        body = self.demand.brief_posts[0]["body"]
        self.assertEqual(body["change"], "Put the next garden waste date at the top of each council's garden waste page.")
        self.assertEqual(body["pages"], [{"kind": "improve", "path": "/garden-waste/{slug}",
                                          "what": "The next garden waste date in the title and first line, and the "
                                                  "sign-up link"}])
        self.assertEqual(body["claims"], [{"text": "the owner's site is shown for these searches", "cites": ["s1"]}])
        self.assertEqual(body["risks"], ["Thin pages if a council has no dates"])
        self.assertEqual(body["effort"], {"size": "S", "why": "The data is already on the site."})
        log = " ".join(self.log)
        self.assertIn("page 2 left out: it has no path or feature", log)
        self.assertIn("page 3 left out: its kind is not \"improve\" or \"add\"", log)
        self.assertIn("claim 2 left out: it cites no signal (s<id>) or evidence link (e<n>) behind the opportunity", log)
        self.assertIn("risk 2 left out: 12,345 is in no source behind it nor the tracker's figures", log)

    def test_what_the_tracker_measures_is_never_sent_and_its_own_figures_are_kept(self):
        self.tick(f"{MONDAY}T06:30:00")

        sent, stored = self.demand.brief_posts[0]["body"], self.stored(1)
        for field in ("target", "queries", "expected_gain", "measure"):
            self.assertNotIn(field, sent)
        self.assertNotIn("99999", json.dumps(sent))
        self.assertEqual((stored["body"]["queries"], stored["body"]["expected_gain"]), (QUERIES, GAIN))
        markdown = self.demand.brief_posts[0]["markdown"]
        self.assertIn("**Sources**\n\n- s1 · gsc: [garden waste collection dates](https://pailpal.example/)", markdown)

    def test_a_new_brief_keeps_only_evidence_links_cited_rivals_and_real_domain_names(self):
        self.tick(f"{MONDAY}T06:30:00")

        body = self.demand.brief_posts[3]["body"]
        self.assertEqual([found["url"] for found in body["data_sources"]], ["https://news.ycombinator.com/item?id=1"])
        self.assertEqual(body["data_sources"][0]["cites"], ["s3"])
        self.assertEqual(body["who_pays"], {"who": "Homeowners", "why": "They say they would pay for alerts",
                                            "cites": ["s3"]})
        self.assertEqual([found["name"] for found in body["rivals"]], ["Rival"])
        self.assertEqual(body["money"], {"model": "subscription", "price_range": "GBP 3 to 6 a month",
                                         "why": "Alerts are worth a little"})
        self.assertEqual(body["domain_ideas"], ["planning-alerts.co.uk", "plannear.uk"])
        self.assertEqual(body["mvp"][1], {"feature": "A map of applications", "why": "to see them"})
        self.assertEqual(body["channel"]["keywords"], ["planning alerts", "planning applications near me",
                                                       "planning objections", "new builds near me",
                                                       "planning permission alerts",
                                                       "planning application alerts"])     # and its own
        self.assertEqual(len(body["validation"]["trial"]["ads"]), 2)
        self.assertNotIn("bar", body["validation"])                       # the tracker's, never the model's

    def test_a_brief_that_cannot_stand_is_never_sent_and_says_why(self):
        # Arrange: the first change has no pages; the first new idea's who-pays has a figure of its own
        def brief(task, lane):
            found = good_brief(task, lane)
            name = pack_of(task)["tracker"]["opportunity"]["name"]
            if name == "Garden waste collection dates":
                found["pages"] = [{"path": "/x", "what": "Shown 12,345 times"}]
            if name == "Planning application alerts":
                found["who_pays"]["why"] = "12,345 homeowners would pay"
            return found
        self.asker.brief = brief
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        self.assertNotIn(1, self.written_ids())
        self.assertNotIn(5, self.written_ids())
        summary = self.run_record()["summary"]
        self.assertIn("Garden waste collection dates: its brief was not sent (pages: at least one page", summary)
        self.assertIn("Planning application alerts: its brief was not sent (who_pays: who pays, why", summary)
        self.assertEqual(self.ledger().radar["owed"], ["1", "5"])

    def test_a_figure_only_the_opportunitys_own_score_gives_is_caught_before_sending(self):
        # Arrange: the first change quotes its expected score, which the model is shown but no source gives (the
        # tracker would refuse it, and the refusal would cost one of the week's two questions)
        def brief(task, lane):
            found = good_brief(task, lane)
            opportunity = pack_of(task)["tracker"]["opportunity"]
            if opportunity["name"] == "Garden waste collection dates":
                found["change"] = f"Expected to score {opportunity['expected']}: give each council its own page."
            return found
        self.asker.brief = brief
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: never sent, and why
        self.assertNotIn(1, self.written_ids())
        self.assertIn("Garden waste collection dates: its brief was not sent (change: 66 is in no source behind it nor "
                      "the tracker's figures", self.run_record()["summary"])

    def test_the_hourly_tick_asks_again_with_the_reason_and_then_writes_it(self):
        # Arrange: Monday's answer for the first change has no change
        self.asker.brief = lambda task, lane: {**good_brief(task, lane), "change": ""} \
            if pack_of(task)["tracker"]["opportunity"]["name"] == "Garden waste collection dates" else \
            good_brief(task, lane)
        self.tick(f"{MONDAY}T06:30:00")
        self.asker.brief = None
        self.portfolio_done_today()
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: one more question, with the refusal in its pack, written under a run of its own
        last = self.asker.brief_calls[-1]
        self.assertEqual(last["pack"]["refused"], ["change: it is empty"])
        self.assertEqual(self.written_ids()[-1], 1)
        briefs_run = [record for record in self.site.runs.values() if "demand briefs" in record["engine"]]
        self.assertEqual(len(briefs_run), 1)
        self.assertTrue(briefs_run[0]["ok"])
        self.assertIn("1 brief written (1 to change)", briefs_run[0]["summary"])
        self.assertAlmostEqual(briefs_run[0]["cost_usd"], 0.3)
        self.assertEqual(self.ledger().radar["owed"], [])

    def test_each_brief_is_asked_for_twice_a_week_at_most(self):
        self.asker.brief = "not json"
        self.tick(f"{MONDAY}T06:30:00")
        self.portfolio_done_today()

        for hour in ("10", "11", "12"):
            self.tick(f"{MONDAY}T{hour}:30:00")

        self.assertEqual(len(self.asker.brief_calls), 8 * radar.BRIEF_TRIES)
        self.assertEqual(self.demand.brief_posts, [])
        self.assertEqual(len([record for record in self.site.runs.values() if "demand briefs" in record["engine"]]),
                         1)

    def test_the_trackers_refusal_is_said_and_its_reasons_go_back_to_the_model(self):
        # Arrange: a figure the runner's pack showed but the tracker does not take
        self.asker.brief = lambda task, lane: {**good_brief(task, lane), "change": "Rank above 9,000 others"} \
            if pack_of(task)["tracker"]["opportunity"]["name"] == "Garden waste collection dates" else \
            good_brief(task, lane)
        self.demand.figures[1]["expected_gain"]["shown"] = 9000          # shown to the model, not in its sources
        original = self.demand.post_brief

        def no_9000(oid, body):
            if "9,000" in json.dumps(body["body"]):
                self.demand.brief_posts.append({"id": oid, **body})
                return 422, {"detail": ["change: 9,000 is in none of the sources behind this opportunity"]}
            return original(oid, body)
        self.demand.post_brief = no_9000
        self.tick(f"{MONDAY}T06:30:00")
        self.asker.brief = None
        self.portfolio_done_today()
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert
        self.assertIn("Garden waste collection dates: the tracker refused its brief (change: 9,000 is in none of the "
                      "sources behind this opportunity)", self.site.runs[min(self.site.runs)]["summary"])
        self.assertEqual(self.asker.brief_calls[-1]["pack"]["refused"],
                         ["change: 9,000 is in none of the sources behind this opportunity"])
        self.assertEqual(self.stored(1)["version"], 1)

    def test_a_brief_is_not_written_again_while_nothing_it_rests_on_changed(self):
        # Arrange: Monday's pass wrote the eight briefs
        self.tick(f"{MONDAY}T06:30:00")
        asked = len(self.asker.brief_calls)
        # Act: Tuesday's pass, nothing changed
        self.tick("2026-11-24T06:30:00")
        # Assert
        self.assertEqual(len(self.asker.brief_calls), asked)

    def test_a_brief_is_written_again_when_the_tracker_says_its_evidence_or_lane_changed(self):
        # Arrange: Monday's pass wrote the eight briefs; then new evidence behind one, a new lane for another, and a
        # newcomer to the eight
        self.tick(f"{MONDAY}T06:30:00")
        self.demand.row(2)["signals"].append(signal_row(5))
        self.demand.row(6).update(lane="modify", target_project="beta")
        self.demand.lane_override = {"modify": [1, 2, 6], "new": [5, 7, 8, 9, 10]}
        # Act: Tuesday's pass
        self.tick("2026-11-24T06:30:00")
        # Assert
        self.assertEqual(sorted(self.written_ids()[8:]), [2, 6, 10])
        self.assertEqual(self.stored(2)["version"], 2)

    def test_without_the_trackers_word_a_brief_the_runner_has_no_record_of_stands_unless_its_lane_differs(self):
        # Arrange: an older shape (no `brief_due`), and briefs from before this runner, one now in another lane
        self.demand.shown = lambda row, shown=self.demand.shown: {k: v for k, v in shown(row).items()
                                                                  if k != "brief_due"}
        for oid in (1, 2, 3, 5, 6, 7, 8, 9):
            self.demand.briefs[oid] = [{"id": 70 + oid, "version": 1, "lane": "modify" if oid <= 5 else "new",
                                        "body": {}, "basis": "", "markdown": "x"}]
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: only 5 (written as a change, now new) is written again
        self.assertEqual(self.written_ids(), [5])
        self.assertEqual(sorted(self.ledger().radar["briefed"], key=int), ["1", "2", "3", "5", "6", "7", "8", "9"])

    def test_a_brief_records_what_every_engine_asked_for_it_cost(self):
        # Arrange: Claude's answer is not JSON (it is paid for all the same); DeepSeek, through Claude Code, answers
        self.asker = ClaudeBriefUnusable()
        # Each pair brackets one call. The balance measurement supplies DeepSeek's cost.
        for row in self.demand.rows:
            row.update(panel_id=40 + row["id"], panel={"id": 40 + row["id"]})
        balances = [(20, ""), (19.70, "")] * len(self.demand.rows)
        self.enterContext(mock.patch.object(run, "deepseek_balance", side_effect=balances))
        patcher = mock.patch.object(run, "Chain", lambda live: PanelChain({"claude": ("ready", ""),
                                                                           "deepseek": ("ready", "balance $20.00")}))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: the brief's cost is both questions (0.10 and the 0.30 left of its 0.40), not only the answer's
        post = self.demand.brief_posts[0]
        self.assertIn("deepseek", post["engine"])
        self.assertAlmostEqual(post["cost_usd"], 0.4)

    def test_a_tracker_without_briefs_is_never_asked_for_one(self):
        self.demand.shown = lambda row, shown=self.demand.shown: {k: v for k, v in shown(row).items()
                                                                  if k not in ("brief", "brief_due")}

        self.tick(f"{MONDAY}T06:30:00")

        self.assertEqual(self.asker.brief_calls, [])
        self.assertFalse(any("brief" in path for _, path, _ in self.site.requests))

    def test_an_opportunity_decided_meanwhile_is_let_be(self):
        original = self.demand.pack

        def dismissed_meanwhile(oid):
            found = original(oid)
            if oid == 1:
                self.demand.row(1)["state"] = "dismissed"
            return found
        self.demand.pack = dismissed_meanwhile

        self.tick(f"{MONDAY}T06:30:00")

        self.assertNotIn(1, self.demand.briefs)
        self.assertIn("Garden waste collection dates: its brief was not stored: it is dismissed", " ".join(self.log))
        self.assertNotIn("1", self.ledger().radar["owed"])


OLD_BRIEF = "its brief was written without the site's existing pages, so it may propose pages the site already has"
EXISTING = {"status": "read", "pages": 112, "patterns": [{"pattern": "/garden-waste/{slug}", "pages": 99,
                                                         "examples": ["/garden-waste/leeds-city-council"]}],
            "site_patterns": [{"pattern": "/garden-waste/{slug}", "pages": 99}, {"pattern": "/", "pages": 1}]}


class ExistingPages(Radar2Case):
    """The radar fix of 25 Nov 2026: a change brief is shown the site's existing pages, and one the tracker says is
    due (written before it knew them) is written again at the next hourly tick, or now by hand."""

    def monday_then_stale(self, *oids: int) -> None:
        """Monday's pass wrote the eight briefs; then the tracker says these changes' briefs are due again."""
        self.tick(f"{MONDAY}T06:30:00")
        self.portfolio_done_today()
        for oid in oids:
            self.demand.stale[oid] = OLD_BRIEF

    def test_a_change_question_carries_the_sites_existing_pages_and_the_rule_never_to_propose_one(self):
        # Arrange
        self.demand.existing = EXISTING
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        change = next(call for call in self.asker.brief_calls if call["lane"] == "modify")
        self.assertEqual(change["pack"]["tracker"]["measured"]["existing_pages"], EXISTING)
        self.assertIn("Never propose a page that exists; say which existing pages to improve and how", change["task"])
        self.assertIn('"kind":"improve or add"', change["task"])
        self.assertEqual(self.demand.brief_posts[0]["body"]["pages"][0]["kind"], "improve")
        self.assertIn("- Improve `/garden-waste/{slug}`:", self.demand.brief_posts[0]["markdown"])

    def test_the_next_hourly_tick_writes_a_brief_the_tracker_says_is_due_though_none_was_owed(self):
        # Arrange
        self.monday_then_stale(1, 2)
        self.assertEqual(self.ledger().radar["owed"], [])
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: both written again, each with the tracker's reason, under one run of their own
        self.assertEqual(self.written_ids()[8:], [1, 2])
        self.assertEqual((self.stored(1)["version"], self.stored(2)["version"]), (2, 2))
        self.assertIn(f"Garden waste collection dates: asking for its brief ({OLD_BRIEF})", " ".join(self.log))
        runs = [record for record in self.site.runs.values() if "demand briefs" in record["engine"]]
        self.assertEqual(len(runs), 1)
        self.assertIn("2 briefs written (2 to change)", runs[0]["summary"])

    def test_a_due_brief_whose_tries_are_spent_waits_quietly_for_next_week(self):
        # Arrange: Monday asked twice for the first change's brief (a model that could not answer, then the brief)
        self.monday_then_stale(1)
        ledger = self.ledger()
        ledger.radar["brief_tries"]["1"] = radar.BRIEF_TRIES
        ledger.save()
        runs, asked = len(self.site.runs), len(self.asker.brief_calls)
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: only the owner run; no model, no run for briefs
        self.assertEqual(len(self.site.runs), runs + 1)
        self.assertEqual(len(self.asker.brief_calls), asked)

    def test_by_hand_a_due_brief_is_asked_for_whatever_the_weeks_tries_and_a_refusal_goes_into_a_second_question(self):
        # Arrange: the first change's tries are spent; the tracker refuses its first rewrite (an add for pages that
        # exist), and takes the second
        self.monday_then_stale(1)
        ledger = self.ledger()
        ledger.radar["brief_tries"]["1"] = radar.BRIEF_TRIES
        ledger.save()
        original, refusal = self.demand.post_brief, ("pages[0]: /garden-waste/{council} already exists on Beta "
                                                     "(/garden-waste/{slug}: 99 pages): never propose a page that "
                                                     "exists; make it kind \"improve\"")

        def refuse_the_first(oid, body):
            if not any(post["id"] == oid for post in self.demand.brief_posts[8:]):
                self.demand.brief_posts.append({"id": oid, **body})
                return 422, {"detail": [refusal]}
            return original(oid, body)
        self.demand.post_brief = refuse_the_first
        asked, owners = len(self.asker.brief_calls), len(self.site.runs)
        # Act
        code = self.tick(f"{MONDAY}T10:45:00", "briefs")
        # Assert: two questions in one run, the second with the tracker's reason; no owner run, no portfolio pass
        self.assertEqual(code, 0)
        self.assertEqual(len(self.asker.brief_calls), asked + 2)
        self.assertEqual(self.asker.brief_calls[-1]["pack"]["refused"], [refusal])
        self.assertEqual(self.stored(1)["version"], 2)
        new_runs = [record for record in self.site.runs.values()][owners:]
        self.assertEqual([record["engine"] for record in new_runs], [new_runs[0]["engine"]])
        self.assertIn("demand briefs", new_runs[0]["engine"])
        self.assertAlmostEqual(new_runs[0]["cost_usd"], 0.6)

    def test_by_hand_with_nothing_due_nothing_is_asked_and_no_run_is_opened(self):
        # Arrange
        self.tick(f"{MONDAY}T06:30:00")
        runs, asked = len(self.site.runs), len(self.asker.brief_calls)
        # Act
        self.tick(f"{MONDAY}T10:45:00", "briefs")
        # Assert
        self.assertEqual((len(self.site.runs), len(self.asker.brief_calls)), (runs, asked))
        self.assertIn("Demand briefs, by hand: none of the top eight is due.", self.log)


class BriefSpend(Radar2Case):
    # Monday's radar before its briefs: the eight panels at USD 0.15 each (no signals: no clustering this week)
    PANELS_USD = 8 * 0.15

    def test_briefs_stop_at_the_runs_cap_counting_all_the_radar_spent_in_the_run(self):
        # Arrange: the run may spend USD 1 on top of the panels' 1.20; each brief costs 0.35
        self.site.budget["per_run_usd"] = 0.42 + self.PANELS_USD + 1.0
        self.asker.brief_cost = 0.35
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: three briefs (0.35, 0.35, then the 0.30 left), five owed and said so
        self.assertEqual(self.written_ids(), [1, 2, 3])
        self.assertEqual([call["view"].budget for call in self.asker.brief_calls], [0.4, 0.4, 0.3])
        self.assertEqual(self.ledger().radar["owed"], ["5", "6", "7", "8", "9"])
        self.assertIn("5 briefs left for the next hourly tick", self.run_record()["summary"])

    def test_panels_that_spend_the_runs_cap_leave_every_brief_to_the_hourly_ticks(self):
        # Arrange: the parent costs 0.42 and the panels use the remaining 1.20
        self.site.budget["per_run_usd"] = 0.42 + self.PANELS_USD
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert
        self.assertEqual(self.asker.brief_calls, [])
        self.assertEqual(self.ledger().radar["owed"], ["1", "2", "3", "5", "6", "7", "8", "9"])

    def test_the_next_hourly_tick_writes_more_under_a_run_and_a_cap_of_its_own(self):
        # Arrange: Monday's pass wrote three and owes five; then the owner run, and a run may spend USD 1
        self.site.budget["per_run_usd"] = 0.42 + self.PANELS_USD + 1.0
        self.asker.brief_cost = 0.35
        self.tick(f"{MONDAY}T06:30:00")
        self.portfolio_done_today()
        self.site.budget["per_run_usd"] = 1.0
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: three more (0.35, 0.35, 0.30) under one "demand briefs" run; two still owed
        self.assertEqual(self.written_ids(), [1, 2, 3, 5, 6, 7])
        runs = [record for record in self.site.runs.values() if "demand briefs" in record["engine"]]
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(runs[0]["cost_usd"], 1.0)
        self.assertEqual(self.ledger().radar["owed"], ["8", "9"])

    def test_the_weeks_budget_bounds_the_briefs_too(self):
        # Arrange: the week has USD 0.50 left, and every one of the eight has its panel already
        self.site.budget["remaining_usd"] = 0.42 + 0.5
        for row in self.demand.rows:
            row.update(panel_id=40 + row["id"], panel={"id": 40 + row["id"]})
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: 0.40 (it cost 0.30), then the 0.20 left, then nothing: the rest wait
        self.assertEqual([round(call["view"].budget, 2) for call in self.asker.brief_calls], [0.4, 0.2])
        self.assertEqual(self.ledger().radar["owed"], ["3", "5", "6", "7", "8", "9"])

    def test_an_hourly_tick_with_nothing_owed_opens_no_run_and_asks_nothing(self):
        # Arrange
        self.tick(f"{MONDAY}T06:30:00")
        runs, asked = len(self.site.runs), len(self.asker.brief_calls)
        self.portfolio_done_today()
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: only the owner run
        self.assertEqual(len(self.site.runs), runs + 1)
        self.assertEqual(len(self.asker.brief_calls), asked)

    def test_a_spent_week_opens_no_run_for_the_owed_briefs(self):
        # Arrange
        self.site.budget["per_run_usd"] = 0.5
        self.tick(f"{MONDAY}T06:30:00")
        self.portfolio_done_today()
        self.site.budget.update(remaining_usd=0.05)
        runs = len(self.site.runs)
        # Act
        self.tick(f"{MONDAY}T10:30:00")
        # Assert
        self.assertEqual(len(self.site.runs), runs + 1)                  # the owner run, nothing else
        self.assertFalse(any("demand briefs" in record["engine"] for record in self.site.runs.values()))

    def test_a_paid_brief_the_tracker_did_not_store_is_stored_at_the_next_tick_without_asking_again(self):
        # Arrange
        self.demand.brief_status = 503
        self.tick(f"{MONDAY}T06:30:00")
        asked = len(self.asker.brief_calls)
        self.assertEqual(sorted(self.ledger().radar["brief_pending"], key=int), ["1", "2", "3", "5", "6", "7", "8",
                                                                                 "9"])
        self.assertIn("its brief was paid for but not stored (HTTP 503", self.run_record()["summary"])
        # Act
        self.demand.brief_status = None
        self.portfolio_done_today()
        self.tick(f"{MONDAY}T10:30:00")
        # Assert: stored as they were, no model asked, no run opened for them
        self.assertEqual(len(self.asker.brief_calls), asked)
        self.assertEqual(sorted(self.demand.briefs), [1, 2, 3, 5, 6, 7, 8, 9])
        self.assertEqual(self.ledger().radar["brief_pending"], {})
        self.assertFalse(any("demand briefs" in record["engine"] for record in self.site.runs.values()))

    def test_codex_and_kimi_never_get_a_brief(self):
        # Arrange
        chain = PanelChain({"claude": ("unavailable", "over its weekly cap"), "codex": ("ready", "signed in"),
                            "kimi": ("ready", "signed in")})
        patcher = mock.patch.object(run, "Chain", lambda live: chain)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: said once, and the eight wait for an hourly tick when Claude can answer again
        self.assertEqual(self.asker.brief_calls, [])
        summary = self.run_record()["summary"]
        self.assertIn("briefs: no engine without a shell could answer (claude: over its weekly cap); Codex and Kimi "
                      "never get them", summary)
        self.assertEqual(summary.count("no engine without a shell could answer"), 1)
        self.assertEqual(len(self.ledger().radar["owed"]), 8)


# ------------------------------------------------------------------------------------------- the outcomes

class Outcomes(Radar2Case):
    def setUp(self):
        super().setUp()
        self.demand.row(1).update(state="handed", decided_at="2026-10-15T09:00:00Z")
        self.demand.briefs[1] = [{"id": 81, "version": 1, "lane": "modify", "markdown": "x", "basis": "",
                                  "body": {"change": "Give each council its own page.", "queries": QUERIES}}]
        self.task = {"id": 7, "project": "beta", "title": "From the demand radar: Garden waste collection dates",
                     "lane": "done", "owner": "agent", "done_at": "2026-10-20T10:00:00Z"}
        self.demand.project_tasks = [self.task]
        self.demand.handoffs[1] = {"task_id": 7, "project": "beta", "before": {"clicks": 20}}
        self.demand.clicks_now[1] = 45

    def test_four_weeks_after_its_task_closes_the_tracker_is_asked_to_write_the_outcome(self):
        # Act
        self.tick(f"{MONDAY}T06:30:00")
        # Assert: the tracker measures the clicks itself; the runner sends only who asked
        self.assertEqual(self.demand.outcome_posts, [{"id": 1, "run_id": max(self.site.runs), "author": "agent"}])
        self.assertEqual(self.demand.row(1)["outcome"]["after"], {"clicks": 45})
        self.assertIn("outcomes: Garden waste collection dates: Search Console clicks for its queries 20 before, 45 "
                      "four weeks after the change shipped (+25).", self.run_record()["summary"])

    def test_an_outcome_is_written_once(self):
        self.tick(f"{MONDAY}T06:30:00")

        self.tick("2026-11-24T06:30:00")

        self.assertEqual(len(self.demand.outcome_posts), 1)

    def test_nothing_is_asked_before_four_weeks_or_while_the_task_is_open(self):
        for lane, done_at in (("done", "2026-11-01T10:00:00Z"), ("now", None)):
            with self.subTest(lane=lane):
                self.task.update(lane=lane, done_at=done_at)

                self.tick(f"{MONDAY}T06:30:00" if lane == "done" else "2026-11-24T06:30:00")

                self.assertEqual(self.demand.outcome_posts, [])

    def test_clicks_the_tracker_cannot_measure_are_never_made_up_and_said_once(self):
        # Arrange: Search Console has nothing for the site's hosts now; Monday's pass asked and was refused
        self.demand.clicks_now[1] = None
        self.tick(f"{MONDAY}T06:30:00")
        # Act: Tuesday's pass
        self.tick("2026-11-24T06:30:00")
        # Assert: asked daily, never with a figure of the runner's own, said once
        self.assertEqual([post.get("clicks_after") for post in self.demand.outcome_posts], [None, None])
        self.assertIn("its outcome could not be written yet (HTTP 422: clicks_after: Search Console has nothing",
                      self.site.runs[min(self.site.runs)]["summary"])
        self.assertNotIn("could not be written", self.run_record()["summary"])

    def test_an_outcome_the_tracker_cannot_write_in_six_weeks_is_let_go(self):
        # Arrange: Search Console has had nothing since Monday's pass first asked
        self.demand.clicks_now[1] = None
        self.tick(f"{MONDAY}T06:30:00")
        # Act: six weeks on
        self.tick("2027-01-04T06:30:00")
        # Assert: said, and never asked for again
        self.assertIn("its outcome could not be written in six weeks", self.run_record()["summary"])
        self.assertEqual(len(self.demand.outcome_posts), 2)
        self.assertEqual(self.ledger().radar["outcomes"]["1"], {"let_go": "2027-01-04"})

    def test_an_older_tracker_without_the_handed_state_is_left_alone(self):
        self.demand.answer = lambda method, path, body, original, real=self.demand.answer: (
            (422, {"detail": "state: one of open, watching"}) if "state=handed" in path else
            real(method, path, body, original))

        self.tick(f"{MONDAY}T06:30:00")

        self.assertEqual(self.demand.outcome_posts, [])
        self.assertNotIn("outcome", self.run_record()["summary"])


# ------------------------------------------------------------------------------------------- the checks

class TheChecks(unittest.TestCase):
    """The runner's check before a brief is sent, built as the tracker's (radar_briefs.Checker): the pool is the
    pack's `measured` and each source's title, excerpt, count and figures, and a text that cites is held to what it
    cites."""

    def setUp(self):
        sources = {"s1": {"cite": "s1", "url": "https://a.example/x/", "title": "garden waste collection dates",
                          "count": 5400, "figures": {"position": 8.2, "bid_high": 1.2}},
                   "s2": {"cite": "s2", "url": "", "title": "Ask HN: planning alerts?", "excerpt": "I'd pay for it",
                          "count": 120},
                   "e1": {"cite": "e1", "url": "https://b.example/", "title": "A report", "excerpt": "",
                          "count": None, "figures": {}}}
        self.checker = radar.Checker(sources, {"expected_gain": {"clicks_month": 410, "to_position": 3}})

    def test_a_claim_cites_a_signal_or_an_evidence_link_behind_the_opportunity(self):
        # Act
        found = self.checker.cites([1, "s2", "E1", "signal 2", "https://a.example/x", "https://c.example/", 3, "s9",
                                    True])
        uncited = self.checker.claim({"text": "Shown 5,400 times", "cites": [9]})
        # Assert
        self.assertEqual(found, ["s1", "s2", "e1"])
        self.assertEqual(uncited, (None, "it cites no signal (s<id>) or evidence link (e<n>) behind the opportunity"))

    def test_a_text_that_cites_nothing_may_use_any_sources_figures_and_the_trackers(self):
        # Act
        first = self.checker.invented("5,400 impressions (5.4k) at 8.2, bids of 1.2, 120 points, 410 clicks, 3 "
                                      "councils, 12 pages")
        second = self.checker.invented("about 5,000 a month, see https://x.example/2027/99, 4.5 stars")
        # Assert
        self.assertEqual(first, ["12"])
        self.assertEqual(second, ["4.5"])

    def test_a_claims_figures_come_from_the_sources_it_cites_or_the_tracker(self):
        # Act
        wrong_source = self.checker.claim({"text": "120 points on Hacker News", "cites": ["s1"]})
        right_source = self.checker.claim({"text": "120 points on Hacker News", "cites": ["s2"]})
        trackers = self.checker.claim({"text": "About 410 more clicks a month", "cites": ["e1"]})
        # Assert
        self.assertEqual(wrong_source, (None, "120 is in none of the sources it cites nor the tracker's figures"))
        self.assertEqual(right_source, ({"text": "120 points on Hacker News", "cites": ["s2"]}, ""))
        self.assertEqual(trackers, ({"text": "About 410 more clicks a month", "cites": ["e1"]}, ""))

    def test_what_else_the_model_was_shown_is_no_source_of_figures(self):
        # Arrange: the opportunity's id and scores, and the shape's example values, are in the pack but no source
        text = "Opportunity 77 scores 45 of a possible 65; 20 dollars of tokens"
        # Act
        found = self.checker.invented(text)
        # Assert
        self.assertEqual(found, ["77", "45", "65", "20"])

    def test_who_pays_and_each_rival_are_held_to_what_they_cite(self):
        # Arrange: who pays and the first rival use the HN thread's figure but cite the Search Console theme
        answer = {"who_pays": {"who": "Homeowners", "why": "120 people asked for it", "cites": ["s1"]},
                  "rivals": [{"name": "PlanAlert", "fails_at": "120 people say it misses changes", "cites": ["s1"]},
                             {"name": "Other", "fails_at": "120 people say it is slow", "cites": ["s2"]}]}
        # Act
        body, problems, notes = radar.check_new(answer, self.checker, {"keywords": []})
        # Assert
        self.assertEqual(body["who_pays"]["why"], "")
        self.assertIn("who_pays: who pays, why (no figure of its own) and what it cites (s<id> or e<n>)", problems)
        self.assertEqual([found["name"] for found in body["rivals"]], ["Other"])
        self.assertIn("rival 'PlanAlert' left out: 120 is in none of the sources it cites nor the tracker's figures",
                      notes)

    def test_the_fingerprint_follows_the_evidence_and_the_lane_only(self):
        # Arrange
        row = {"lane": "modify", "target_project": "beta", "signals": [{"id": 2}, {"id": 1}],
               "evidence": [{"title": "t", "url": "https://a.example/"}], "score": 10}
        # Act
        first = radar.fingerprint(row)
        rescored = radar.fingerprint({**row, "score": 50, "signals": [{"id": 1}, {"id": 2}]})
        new_lane = radar.fingerprint({**row, "lane": "new"})
        new_signal = radar.fingerprint({**row, "signals": [{"id": 3}]})
        # Assert
        self.assertEqual(first, rescored)
        self.assertNotEqual(first, new_lane)
        self.assertNotEqual(first, new_signal)

    def test_without_labels_in_the_pack_they_are_made_as_the_tracker_makes_them(self):
        # Arrange
        row = {"signals": [{"id": 4, "source": "hn", "title": "t", "url": "https://h.example/"}], "signal_ids": [4, 6],
               "evidence": [{"title": "a", "url": "https://h.example/"}, {"title": "b", "url": ""}]}
        # Act
        made = radar.citable(row, {})
        given = radar.citable(row, {"evidence": [{"cite": "s9", "url": ""}]})
        # Assert
        self.assertEqual(sorted(made), ["e1", "e2", "s4", "s6"])
        self.assertEqual(sorted(given), ["s9"])


class TheBriefPack(unittest.TestCase):
    """A brief pack too large for the question gives way in its evidence only, and may_cite follows what is shown;
    the check before sending still reads the whole pack."""

    def setUp(self):
        self.row = {"id": 1, "name": "n" * 200, "lane": "modify"}
        self.queries = [{"cite": f"s{n}", "impressions": 1000 + n, "position": 7.5, "gain_clicks_month": 40 + n}
                        for n in range(1, 4)]
        self.pack = {"opportunity": {"name": "n"}, "lane": "modify",
                     "measured": {"queries": self.queries, "expected_gain": {"clicks_month": 129}},
                     "required": ["change", "pages", "effort.size", "risks"], "rules": ["Cite with s<id> or e<n>."],
                     "evidence": [{"cite": f"s{n}", "title": "t" * 200, "excerpt": "x" * 300, "count": 5000 + n,
                                   "url": f"https://x.example/{n}", "figures": {}} for n in range(1, 400)]}
        self.sources = radar.citable(self.row, self.pack)

    def test_the_question_stays_under_the_limit_and_only_the_evidence_gives_way(self):
        # Act
        data = radar.brief_data(self.row, self.pack, self.sources, [], MONDAY, [])
        # Assert: the tracker's figures, the required fields and the rules whole; the first evidence kept, bare
        shown = [item["cite"] for item in data["tracker"]["evidence"]]
        self.assertLessEqual(len(radar.compact(data)), radar.BRIEF_PACK_CHARS)
        self.assertLessEqual(len(radar.brief_task("modify", radar.compact(data))), radar.TASK_CHARS)
        self.assertEqual(data["tracker"]["measured"], self.pack["measured"])
        self.assertEqual((data["tracker"]["required"], data["tracker"]["rules"]),
                         (self.pack["required"], self.pack["rules"]))
        self.assertEqual(shown, [f"s{n}" for n in range(1, len(shown) + 1)])
        self.assertTrue(10 < len(shown) < 399)
        self.assertEqual({item["excerpt"] for item in data["tracker"]["evidence"]}, {""})
        self.assertEqual(len(self.pack["evidence"]), 399)                  # the pack itself is untouched

    def test_may_cite_lists_only_the_evidence_shown(self):
        # Act
        data = radar.brief_data(self.row, self.pack, self.sources, [], MONDAY, [])
        # Assert
        self.assertEqual(data["may_cite"], [item["cite"] for item in data["tracker"]["evidence"]])

    def test_a_small_pack_is_shown_whole(self):
        # Arrange
        self.pack["evidence"] = self.pack["evidence"][:3]
        sources = radar.citable(self.row, self.pack)
        # Act
        data = radar.brief_data(self.row, self.pack, sources, [], MONDAY, [])
        # Assert
        self.assertEqual(data["tracker"]["evidence"], self.pack["evidence"])
        self.assertEqual(data["may_cite"], ["s1", "s2", "s3"])

    def test_a_figure_cut_from_the_view_is_still_one_the_check_knows(self):
        # Arrange: the check is built from the whole pack, as write_briefs() builds it
        checker = radar.Checker(self.sources, self.pack["measured"])
        # Act: s399 (its count 5,399) is cut from what the model is shown
        data = radar.brief_data(self.row, self.pack, self.sources, [], MONDAY, [])
        found = checker.claim({"text": "Shown 5,399 times", "cites": ["s399"]})
        # Assert
        self.assertNotIn("s399", data["may_cite"])
        self.assertEqual(found, ({"text": "Shown 5,399 times", "cites": ["s399"]}, ""))


# ------------------------------------------------------------------------------------------- the owner

class TheOwnerWorksAssignedTasksFirst(RunnerCase):
    def prompt(self, brief: dict) -> str:
        return run.build_owner_prompt(run.engines({})["claude"], "full", 7, {"GH_TOKEN": "x"}, "", 3.0, "beta",
                                      {"slug": "beta", "name": "Beta", "level": 1}, brief)

    def test_the_prompt_says_to_work_assigned_tasks_first_and_ship_within_level_else_propose(self):
        text = self.prompt(REAL_BRIEF)

        order = text.split("## Working order", 1)[1]
        self.assertIn("6. **Assigned tasks**: your brief's `assigned` lists the open tasks given to you", order)
        self.assertIn("ship what your level allows, and propose the rest", order)
        self.assertIn("only once its change is live: the radar", order)
        self.assertIn("`radar_outcomes` says what earlier handed changes did", order)
        self.assertLess(order.index("**Assigned tasks**"), order.index("**This week's work for your stage**"))
        self.assertLess(len(text), 50_000)                 # far under the 128 KiB a command-line argument may be

    def test_assigned_tasks_and_radar_outcomes_go_first_in_the_attached_brief_without_owners_links_and_cut(self):
        # Arrange: a big brief with what the tracker adds at its end
        assigned = [{"id": 12, "title": "From the demand radar: garden waste pages", "lane": "now",
                     "detail": "d" * 9000, "open_in_claude": {"url": "claude-cli://open?x"}}]
        outcomes = [{"opportunity_id": 4, "name": "Bin day holiday changes", "line": "20 clicks before, 45 after"}]
        brief = {**REAL_BRIEF, "notes": "x" * 30_000, "assigned": assigned, "assigned_total": 1,
                 "assigned_rule": "Work these first", "radar_outcomes": outcomes}
        # Act
        shown = run.brief_json(brief, "beta")
        # Assert
        self.assertTrue(shown.startswith('{\n "assigned": [\n  {\n   "id": 12'))
        self.assertLess(shown.index('"radar_outcomes"'), shown.index('"generated_at"'))
        self.assertIn('"assigned_rule": "Work these first"', shown)
        self.assertNotIn("claude-cli://", shown)
        self.assertIn("... (cut here: the whole task is in GET /api/tasks?project=beta)", shown)
        self.assertNotIn("d" * (run.ASSIGNED_DETAIL_CHARS + 1), shown)

    def test_an_assigned_object_of_tasks_is_cut_the_same_way(self):
        found = run.assigned_tasks({"count": 1, "tasks": [{"id": 3, "detail": "d" * 9000, "open_in_claude": {}}]},
                                   "beta")

        self.assertEqual(found["count"], 1)
        self.assertNotIn("open_in_claude", found["tasks"][0])
        self.assertLess(len(found["tasks"][0]["detail"]), 3_100)


if __name__ == "__main__":
    unittest.main()
