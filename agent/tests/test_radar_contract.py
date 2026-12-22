"""The demand radar's requests against the tracker's real demand routes (app/api/radar.py), not a fake: the weekly set
with its scores, the panels under `demand:<key>` and their attachment, the states that close an opportunity, and a
day-7 review. A temporary database; the engines are fakes; nothing leaves the machine.

Test this and a backdated start are the owner's, from the console, so the test sends those two as the console does
(Sec-Fetch-Site: same-origin); the visits and sign-ups are the tracker's own measure of the page's host (host_metrics
and funnel_events), never figures added to its answer.

Skipped where the tracker's routes (app/api/radar.py) or FastAPI are missing. To run it against another checkout, in a
process of its own:

    SP_TRACKER_ROOT=/path/to/checkout python3 -m pytest agent/tests/test_radar_contract.py -q
"""
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

AGENT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("SP_TRACKER_ROOT") or AGENT.parent)
sys.path.insert(0, str(AGENT))
if "app" not in sys.modules:
    sys.path.insert(0, str(ROOT))
import panel  # noqa: E402
import radar  # noqa: E402
import run  # noqa: E402

try:
    from fastapi.testclient import TestClient
    from app import config, db
    from app.main import create_app
    from app.logic import radar as tracker
    import app.api.radar  # noqa: F401  - the routes under test
    MISSING = ""
except ImportError as error:                    # the tracker unit is not here yet, or FastAPI is not installed
    MISSING = str(error)
try:
    from app.logic import radar_briefs  # noqa: F401  - part 2: lanes, the top eight, briefs, Hand to, the outcome
    from app import analytics_store
    MISSING_BRIEFS = ""
except ImportError as error:
    MISSING_BRIEFS = str(error)
try:
    from app.logic import radar_pages     # the radar fix of 25 Nov: a change brief knows the site's existing pages
except ImportError:
    radar_pages = None


CONSOLE = {"Sec-Fetch-Site": "same-origin"}       # what the console's own page sends with the owner's actions
PAGE_HOST = "garden-dates.example.org"


class Chain:
    """The main account alone, ready."""

    def __init__(self):
        self.specs, self.names = run.engines({}), ["claude"]
        self.secrets = {"claude": {"CLAUDE_CODE_OAUTH_TOKEN": "fake-claude-token-123456"}}
        self.probe_cost, self.balance = 0.0, None

    def readiness(self, name):
        return "ready", ""


def asker(answer: dict):
    def ask(view, system, task, timeout):
        if view.role == "radar":
            text = json.dumps(answer)
        elif view.role == "brief":                  # a brief that cites only what the tracker's brief pack allows
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from test_radar_briefs import good_brief
            text = json.dumps(good_brief(task, "modify" if "changing one of the owner's sites" in task else "new"))
        else:
            found = {"lines": {line: {"low": 100, "expected": 600, "high": 900, "key_assumption": "a",
                                      "would_change_mind": "b"} for line in re.findall(r"^- `([a-z0-9_]+)`:", task,
                                                                                         re.M)}}
            if view.role == "premortem":
                found["why_it_failed"] = "nobody came"
            text = json.dumps(found)
        return panel.Reply(run.Outcome(ok=True, returncode=0, final_text=text, seconds=1.0, cost_usd=0.05))
    return ask


class TrackerCase(unittest.TestCase):
    """The tracker's real app on a temporary database, the runner's requests sent to it in-process."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        (folder / "seed").mkdir()
        (folder / "state").mkdir()
        self.db = folder / "tracker.db"
        for target, name, value in ((config, "DISCORD_WEBHOOK", ""), (run, "STATE", folder / "state"),
                                    (run, "call", self.call), (run, "say", lambda text: None)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sitemaps: dict[str, list[str]] = {}         # host -> the pages its sitemap lists (none: no sitemap)
        if radar_pages is not None:                       # never the network: each host's sitemap is a fixture
            patcher = mock.patch.object(radar_pages, "reader", self.read_sitemap)
            patcher.start()
            self.addCleanup(patcher.stop)
            radar_pages.clear_cache()
            self.addCleanup(radar_pages.clear_cache)
        self.client = TestClient(create_app(bind_host="127.0.0.1", db_path=self.db, seed_dir=folder / "seed", static_dir=folder / "seed",
                                            collect=False), base_url="http://127.0.0.1:8765")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.now = datetime.now(timezone.utc)
        self.client.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
        self.run_id = self.client.post("/api/agent/runs", json={}).json()["id"]
        self.ids = self.seed_signals()
        self.answer = {"opportunities": [
            {"key": "garden-waste-dates", "name": "Garden waste collection dates", "need": "When is it collected",
             "who": "UK households", "why_now": "spring", "keywords": ["garden waste collection"],
             "wiki_article": "Waste collection", "signal_ids": self.ids[:2],
             "scores": {"demand": {"value": 4, "why": "5,400 impressions", "signal_ids": self.ids[:1]},
                        "weakness": {"value": 3, "why": "ranks 8th", "signal_ids": self.ids[:1]},
                        "test_cost": {"value": 5, "why": "a page and an ad"},
                        "fit": {"value": 4, "why": "PailPal has councils"}}},
            {"key": "planning-alerts", "name": "Planning application alerts", "need": "Alerts near home",
             "who": "Homeowners", "signal_ids": self.ids[2:3],
             "scores": {"demand": {"value": 3, "why": "120 points", "signal_ids": self.ids[2:3]},
                        "money": {"value": 4, "why": "says they would pay", "signal_ids": self.ids[2:3]},
                        "test_cost": {"value": 4, "why": "a page"}, "fit": {"value": 0, "why": "none"}}}]}

    def read_sitemap(self, host, allowed=None):
        if host in self.sitemaps:
            return radar_pages.HostRead(host=host, status="read", paths=list(self.sitemaps[host]),
                                        base=f"https://www.{host}")
        return radar_pages.HostRead(host=host, status="no_sitemap", note="no sitemap in this test")

    def call(self, method, path, body=None):
        response = self.client.request(method, path, json=body) if body is not None else \
            self.client.request(method, path)
        try:
            found = response.json()
        except ValueError:
            found = {}
        return response.status_code, found

    def as_owner(self, method, path, body):
        """A request from the console's own page: Test this and a backdated start are the owner's alone."""
        response = self.client.request(method, path, json=body, headers=CONSOLE)
        return response.status_code, response.json()

    def seed_signals(self) -> list[int]:
        ids = []
        with db.session(self.db) as conn:
            for n, (source, title, count, detail) in enumerate((
                    ("gsc", "garden waste collection dates", 5400, {"position": 8.2, "host": "pailpal.example"}),
                    ("keyword_planner", "garden waste collection", 12100, {"searches_low": 12100, "bid_high": 1.2}),
                    ("hn", "Ask HN: Is there a tool to track planning applications?", 120, {"points": 120}))):
                sid, _ = tracker.put_signal(conn, source, f"k{n}", "x", title, url="https://example.org/x",
                                            excerpt="I'd pay for this", count=count, detail=detail)
                ids.append(sid)
        return ids

    def week(self, ledger=None, now=None) -> dict:
        ledger = ledger or run.Ledger(run.STATE / "schedule.json")
        return radar.weekly(now or self.now, ledger, self.run_id, chain=Chain(), asker=asker(self.answer))

    def opportunities(self) -> dict:
        return {row["key"]: row for row in self.call("GET", "/api/demand/opportunities")[1]["opportunities"]}



@unittest.skipIf(MISSING, f"the radar tracker's routes are not in this tree ({MISSING})")
class AgainstTheTrackersRoutes(TrackerCase):
    def test_the_weekly_set_its_scores_and_its_panels_reach_the_tracker(self):
        # Act
        report = self.week()
        # Assert: written as sent, every score part on the tracker
        self.assertEqual(report["problems"], [])
        self.assertEqual((report["written"], report["new"]), (2, 2))
        rows = self.opportunities()
        garden = rows["garden-waste-dates"]
        said = {name: (found["said"] or {}).get("value") if found["measured"] else found["value"]
                for name, found in garden["parts"].items()}           # the pass's own, beside the tracker's measures
        self.assertEqual(said, {"demand": 4, "growth": None, "money": None, "weakness": 3, "test_cost": 5, "fit": 4})
        self.assertEqual(garden["parts"]["money"]["measured"], "keyword_planner")
        self.assertEqual((garden["summary"], garden["keywords"], garden["wiki_article"]),
                         ("When is it collected", ["garden waste collection"], "Waste collection"))
        self.assertEqual(sorted(signal["id"] for signal in garden["signals"]), self.ids[:2])
        # Assert: each of the top five has its panel, stored under demand:<key> and attached
        for key, row in rows.items():
            with self.subTest(key=key):
                self.assertIsInstance(row["panel_id"], int)
                status, found = self.call("GET", f"/api/panels?subject=demand:{key}")
                self.assertEqual([panel_row["id"] for panel_row in found["panels"]], [row["panel_id"]])
        self.assertEqual(len(report["panels"]), 2)

    def test_what_is_decided_on_the_tracker_is_closed_for_the_runner(self):
        # Arrange
        self.week()
        planning = self.opportunities()["planning-alerts"]
        status, _ = self.call("POST", f"/api/demand/opportunities/{planning['id']}/dismiss",
                              {"reason": "crowded market", "author": "agent"})
        self.assertEqual(status, 200)
        # Act
        rows = self.call("GET", "/api/demand/opportunities")[1]["opportunities"]
        top, _ = radar.tracker_top()
        # Assert
        self.assertEqual(radar.closed_of(rows)["keys"], {"planning-alerts"})
        self.assertEqual([row["key"] for row in radar.ranked(rows)], ["garden-waste-dates"])
        self.assertEqual([row["key"] for row in top], ["garden-waste-dates"])

    def measured_trial(self):
        # Arrange: the owner tests it from the console, its page went live 7 days ago, and the collectors counted the page
        self.week()
        garden = self.opportunities()["garden-waste-dates"]
        status, test = self.as_owner("POST", f"/api/demand/opportunities/{garden['id']}/test", {})
        self.assertEqual(status, 201)
        today = date.fromisoformat(db.today())
        status, _ = self.as_owner("PATCH", f"/api/demand/tests/{test['id']}",
                                {"page_url": f"https://{PAGE_HOST}/", "started_on": (today - timedelta(days=7)).isoformat()})
        self.assertEqual(status, 200)
        with db.session(self.db) as conn:                        # 400 visitors and 20 sign-ups over its 7 days
            for n, (visitors, signups) in enumerate(zip((58, 57, 57, 57, 57, 57, 57), (3, 3, 3, 3, 3, 3, 2)), start=1):
                day = (today - timedelta(days=n)).isoformat()
                conn.execute("INSERT INTO host_metrics(host, day, metric, value, source) VALUES(?,?,?,?,?)",
                             (PAGE_HOST, day, "visitors", visitors, "posthog"))
                conn.execute("INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?)",
                             (PAGE_HOST, day, "signup", signups))
        return test

    def test_a_day_7_review_is_accepted_and_closes_the_test(self):
        test = self.measured_trial()
        # Act
        report = self.week()
        # Assert
        self.assertEqual(report["review_problems"], [])
        self.assertEqual(report["reviews"], ["Garden waste collection dates: build (20 of 400 joined)"])
        status, found = self.call("GET", f"/api/demand/tests/{test['id']}")
        self.assertEqual((found["status"], found["review"]["visits"], found["review"]["signups"]), ("build", 400, 20))
        self.assertEqual(found["review"]["figures"], "measured")
        self.assertEqual(self.opportunities()["garden-waste-dates"]["state"], "passed")

    def test_authenticated_day_7_review_waits_for_the_operator_then_closes_the_test(self):
        owner = {"Authorization": "Bearer example-operator"}
        with mock.patch.object(config, "ACCESS_TOKEN", "example-operator"), \
                mock.patch.object(config, "AGENT_TOKEN", "example-worker"), mock.patch.dict(CONSOLE, owner):
            self.client.headers["Authorization"] = "Bearer example-worker"
            test = self.measured_trial()
            path = f"/api/demand/tests/{test['id']}"

            report = self.week()
            pending = self.call("GET", path)[1]
            [action] = self.call("GET", "/api/actions?status=proposed")[1]["actions"]
            approve = f"/api/actions/{action['id']}/approve"
            refused = self.call("POST", approve, {})
            status, done = self.as_owner("POST", approve, {})
            result = self.call("GET", path)[1]

            self.assertEqual(report["review_problems"], [])
            self.assertIn("build awaits approval", report["reviews"][0])
            self.assertEqual((pending["status"], pending["reviews"]), ("running", []))
            self.assertEqual((action["risk"], action["actor"]), ("approval", "gaffer"))
            self.assertIn("20 of 400", action["detail"])
            self.assertEqual(refused[0], 403)
            self.assertEqual((status, done["status"], done["approver"]), (200, "done", "owner"))
            self.assertEqual((result["status"], result["review"]["author"]), ("build", "agent"))
            self.assertEqual(result["review"]["figures"], "measured")
            self.assertEqual(self.opportunities()["garden-waste-dates"]["state"], "passed")

    def test_a_superseded_verdict_is_reconsidered_but_pending_and_rejected_ones_are_not_repeated(self):
        owner = {"Authorization": "Bearer example-operator"}
        with mock.patch.object(config, "ACCESS_TOKEN", "example-operator"), \
                mock.patch.object(config, "AGENT_TOKEN", "example-worker"), mock.patch.dict(CONSOLE, owner):
            self.client.headers["Authorization"] = "Bearer example-worker"
            trial = self.measured_trial()
            path = f"/api/demand/tests/{trial['id']}"
            first = self.week()
            pending = self.call("GET", path)[1]
            ledger = run.Ledger(run.STATE / "schedule.json")
            self.assertEqual(ledger.radar["reviewed"], [])
            # Simulate an old runner which saved a pending proposal as complete.
            ledger.record_review(f"{trial['id']}:{pending['ends_on']}")

            unchanged = self.week()
            self.assertEqual(self.as_owner("PATCH", path, {"bar_signup_pct": 6})[0], 200)
            revised = self.week()
            [action] = self.call("GET", "/api/actions?status=proposed")[1]["actions"]
            self.assertEqual(self.as_owner("POST", f"/api/actions/{action['id']}/reject", {})[0], 200)
            rejected = self.week()

            self.assertIn("build awaits approval", first["reviews"][0])
            self.assertEqual(pending["review_request"]["status"], "proposed")
            self.assertEqual((unchanged["reviews"], rejected["reviews"]), ([], []))
            self.assertIn("kill awaits approval", revised["reviews"][0])
            self.assertIn("kill", action["title"])
            self.assertNotEqual(pending["review_request"]["action_id"], action["id"])
            self.assertEqual(self.call("GET", path)[1]["reviews"], [])
            self.assertEqual(self.call("GET", "/api/actions?status=proposed")[1]["actions"], [])


@unittest.skipIf(MISSING or MISSING_BRIEFS, "the tracker has no briefs in this tree "
                                            f"({MISSING or MISSING_BRIEFS})")
class PartTwoAgainstTheTrackersRoutes(TrackerCase):
    """RADAR2-CONTRACT.md against the tracker unit's real routes: the lanes, the top eight, a brief for each that the
    tracker takes as it is sent, and the outcome of a handed change four weeks after its task closes."""

    HOST = "pailpal.example"

    def setUp(self):
        super().setUp()
        status, _ = self.call("POST", "/api/projects", {"name": "PailPal", "slug": "pailpal", "status": "live",
                                                        "hosts": [self.HOST]})
        self.assertEqual(status, 201)

    def brief(self, key: str) -> dict:
        status, found = self.call("GET", f"/api/demand/opportunities/{self.opportunities()[key]['id']}/brief")
        self.assertEqual(status, 200, found)
        return found

    def test_each_of_the_eight_gets_a_brief_the_tracker_takes_as_sent(self):
        # Act
        report = self.week()
        # Assert: no problem anywhere, and each lane's member has its brief
        self.assertEqual(report["problems"], [])
        self.assertEqual(sorted(report["briefs"]), ["Garden waste collection dates (change)",
                                                    "Planning application alerts (new)"])
        status, radar_page = self.call("GET", "/api/demand/radar")
        self.assertEqual([[row["key"] for row in radar_page["top_by_lane"][lane]] for lane in ("modify", "new")],
                         [["garden-waste-dates"], ["planning-alerts"]])
        change, new = self.brief("garden-waste-dates"), self.brief("planning-alerts")
        self.assertEqual((change["lane"], change["target_project"], new["lane"]), ("modify", "pailpal", "new"))
        self.assertEqual(change["body"]["claims"][0]["cites"], [f"s{self.ids[0]}"])
        self.assertEqual(change["body"]["queries"][0]["impressions"], 5400)            # the tracker's own figures
        self.assertEqual(new["body"]["who_pays"]["cites"], [f"s{self.ids[2]}"])
        self.assertEqual(new["engine"], "claude (opus)")
        self.assertFalse(any(row["brief_due"] for row in self.opportunities().values()))

    def test_a_second_pass_writes_no_brief_again(self):
        self.week()
        versions = (self.brief("garden-waste-dates")["version"], self.brief("planning-alerts")["version"])

        report = self.week()

        self.assertEqual(report["briefs"], [])
        self.assertEqual((self.brief("garden-waste-dates")["version"], self.brief("planning-alerts")["version"]),
                         versions)

    def building_site_with_its_owner_on(self, slug: str = "answer-audit") -> None:
        """A project whose owner is on while it is still being built (the live tracker's answer-audit)."""
        from app.logic import owner as owner_logic
        status, found = self.call("POST", "/api/projects", {"name": "Answer Audit", "slug": slug,
                                                            "status": "building"})
        self.assertEqual(status, 201, found)
        with db.session(self.db) as conn:
            owner_logic.save(conn, found["id"], {"owner_enabled": 1})

    def test_a_site_with_its_owner_on_that_is_not_live_never_costs_the_weeks_set(self):
        # Arrange: the model names the building site as the one to change
        self.building_site_with_its_owner_on()
        self.answer["opportunities"][1].update(lane="modify", target_project="answer-audit")
        # Act
        report = self.week()
        # Assert: both written, the building site never named to the tracker, which gave its own lane instead
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["written"], 2)
        rows = self.opportunities()
        self.assertEqual((rows["planning-alerts"]["lane"], rows["planning-alerts"]["target_project"]), ("new", ""))
        self.assertEqual((rows["garden-waste-dates"]["lane"], rows["garden-waste-dates"]["target_project"]),
                         ("modify", "pailpal"))
        self.assertIn("answer-audit", [found["slug"] for found in self.call("GET", "/api/agent/owners")[1]
                                               ["owners"]])

    def test_a_lane_the_tracker_refuses_is_sent_again_without_it(self):
        # Arrange: a list of the owner's sites that still has the building site in it (read before it changed, say)
        self.building_site_with_its_owner_on()
        self.answer["opportunities"][1].update(lane="modify", target_project="answer-audit")
        stale = {"pailpal": {"name": "PailPal", "host": self.HOST, "owner": False},
                 "answer-audit": {"name": "Answer Audit", "host": "", "owner": True}}
        patcher = mock.patch.object(radar, "owner_sites", lambda: stale)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Act
        report = self.week()
        # Assert: the tracker's own 422 understood, and the set written with its default for that one
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["written"], 2)
        self.assertIn("the tracker refused the lane of Planning application alerts (opportunities[1].target_project: "
                      "'answer-audit' is building", " ".join(report["log"]))
        self.assertEqual(self.opportunities()["planning-alerts"]["lane"], "new")

    def test_a_lane_the_model_set_is_kept_in_a_later_week_that_gives_none(self):
        # Arrange: week one names PailPal as the site for planning alerts (from the HN thread, not Search Console);
        # week two's answer for it gives no lane
        ledger = run.Ledger(run.STATE / "schedule.json")
        self.answer["opportunities"][1].update(lane="modify", target_project="pailpal")
        self.week(ledger)
        version = self.brief("planning-alerts")["version"]
        self.answer = {"opportunities": [{key: value for key, value in self.answer["opportunities"][1].items()
                                          if key not in ("lane", "target_project")}]}
        # Act
        report = self.week(ledger, now=self.now + timedelta(days=7))
        # Assert: the lane kept, so no new brief is paid for
        self.assertEqual(report["problems"], [])
        planning = self.opportunities()["planning-alerts"]
        self.assertEqual((planning["lane"], planning["target_project"]), ("modify", "pailpal"))
        self.assertEqual(self.brief("planning-alerts")["version"], version)
        self.assertEqual(report["briefs"], [])

    def test_four_weeks_after_a_handed_task_closes_the_outcome_is_written(self):
        # Arrange: the owner hands the change; the task ships 29 days ago; Search Console has the theme's clicks now
        self.week()
        garden = self.opportunities()["garden-waste-dates"]
        status, handed = self.as_owner("POST", f"/api/demand/opportunities/{garden['id']}/hand", {})
        self.assertIn(status, (200, 201), handed)
        task_id = handed["handoff"]["task_id"]
        shipped = (date.fromisoformat(db.today()) - timedelta(days=29)).isoformat()
        with db.session(self.db) as conn:
            conn.execute("UPDATE tasks SET lane = 'done', done_at = ? WHERE id = ?", (f"{shipped}T10:00:00Z", task_id))
            analytics_store.replace(conn, "gsc", shipped, db.today(), {self.HOST: {
                "queries": [{"query": "garden waste collection dates leeds", "clicks": 31, "impressions": 900}],
                "first_day": shipped, "last_day": db.today()}})
        # Act
        report = self.week()
        # Assert: into the opportunity and the project's notes, which its owner brief carries
        self.assertEqual(len(report["outcomes"]), 1, report["problems"])
        self.assertIn("31 four weeks after the change shipped", report["outcomes"][0])
        self.assertEqual(self.opportunities()["garden-waste-dates"]["outcome"]["after"]["clicks"], 31)
        status, notes = self.call("GET", "/api/notes?project=pailpal")
        self.assertTrue(any("Demand radar outcome" in note["title"] for note in notes["items"]))
        # Assert: written once
        self.assertEqual(self.week()["outcomes"], [])

    @unittest.skipIf(radar_pages is None, "the tracker has no existing pages in this tree")
    def test_a_change_that_proposes_a_page_that_exists_is_refused_and_asked_again_with_the_reason(self):
        # Arrange: PailPal already has a garden waste page per council; the model first proposes adding them, then
        # (shown the tracker's refusal) improving them
        self.sitemaps[self.HOST] = ["/", "/what-bin-is-it-this-week"] + [
            f"/garden-waste/council-{n}" for n in range(12)]
        questions = []
        planner = asker(self.answer)

        def ask(view, system, task, timeout):
            if view.role != "brief" or "changing one of the owner's sites" not in task:
                return planner(view, system, task, timeout)
            questions.append(task)
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from test_radar_briefs import good_brief
            body = good_brief(task, "modify")
            kind = "improve" if '"refused"' in task else "add"
            body["pages"] = [{"kind": kind, "path": "/garden-waste/{council}",
                              "what": "The next garden waste date in the title and first line"}]
            return panel.Reply(run.Outcome(ok=True, returncode=0, final_text=json.dumps(body), seconds=1.0,
                                           cost_usd=0.05))
        ledger = run.Ledger(run.STATE / "schedule.json")
        # Act: the Monday pass, then the next hourly tick
        first = radar.weekly(self.now, ledger, self.run_id, chain=Chain(), asker=ask)
        second = radar.catch_up(self.now + timedelta(hours=1), ledger, chain=Chain(), asker=ask, opener=lambda: self.run_id)
        # Assert: the question carried the site's pages and the rule
        pack = json.loads(questions[0].split("```json\n", 1)[1].split("\n```", 1)[0])
        existing = pack["tracker"]["measured"]["existing_pages"]
        self.assertEqual((existing["status"], existing["patterns"][0]["pattern"], existing["patterns"][0]["pages"]),
                         ("read", "/garden-waste/{slug}", 12))
        self.assertIn("Never propose a page that exists", questions[0])
        # Assert: the tracker refused the add, the reason went into the second question, and the improve was stored
        self.assertIn("/garden-waste/{council} already exists on PailPal (/garden-waste/{slug}: 12 pages",
                      " ".join(first["problems"]))
        self.assertIn("already exists on PailPal", questions[1])
        self.assertEqual(second["briefs"], ["Garden waste collection dates (change)"])
        brief = self.brief("garden-waste-dates")
        self.assertEqual(brief["body"]["pages"][0]["kind"], "improve")
        self.assertEqual(brief["body"]["pages"][0]["existing_pages"], 12)
        self.assertFalse(self.opportunities()["garden-waste-dates"]["brief_due"])


if __name__ == "__main__":
    unittest.main()
