"""The hourly tick and the site owners: which run a tick starts, the daily maximum, refusals (409), the pause
switch, and what an owner is handed. The tracker is a fake API on a local port; no model and no engine runs.

    python3 -m pytest agent/tests -q        or        python3 -m unittest discover -s agent/tests
"""
import json
import os
import re
import socket
import string
import sys
import tempfile
import threading
import unittest
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # noqa: E402

TODAY = "2026-11-23"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def owner(slug, name, due=True, **fields):
    return {"slug": slug, "name": name, "stage": 1, "stage_source": "auto", "level": 1, "cadence": "weekly",
            "due": due, "last_run_at": None, "weekly_budget_usd": 3, "spent_week_usd": 0, "remaining_usd": 3,
            "kill_on": None, "charter_present": True, **fields}


BRIEF = {
    "slug": "beta", "name": "Beta",
    "charter_md": "## Buyer\nParents checking term dates.\n\n## Never\nNo ads on pages for children.",
    "stage": {"stage": 2, "name": "Search tests", "source": "auto",
              "playbook": "Split-test page groups on titles; read Search Console after 14 days."},
    "level": {"level": 1, "name": "Propose", "may": "Open pull requests for the owner; merge nothing."},
    "budget": {"weekly_usd": 8, "spent_week_usd": 1.5, "remaining_usd": 6.5},
    "experiment": None,
    "funnel": {"visit": {"7d": 120, "28d": 400}, "signup": None, "checkout": None, "paid": None},
    "spend": None,
    "waiting_for_owner": [],
}


# The brief exactly as tracker-owner's app/logic/owner.py brief() builds it (feat/tracker-owner, 22 Nov 2026), with
# the spend summary from tracker-spend's owner_summary(): the charter under charter.markdown and again under
# owner.charter_md, the stage as `number` with a `work` list, the level with a `may` list.
CHARTER = ("# Beta charter\n\n## Buyer\nParents checking term dates.\n\n## Never\nNo ads on pages for children.\n\n"
           "```text\n# not a heading: inside a code block\n```")
REAL_BRIEF = {
    "generated_at": "2026-11-23T10:30:00Z", "today": TODAY,
    "project": {"slug": "beta", "name": "Beta", "kind": "web", "status": "launched", "agent_mode": "auto",
                "url": "https://beta.example", "repo": "example-user/beta", "revenue_model": "subscription",
                "launched_on": "2026-11-01", "north_star": "paying parents", "hosts": ["beta.example"]},
    "owner": {"owner_enabled": True, "stage": 2, "stage_pinned": False, "stage_source": "auto",
              "stage_name": "Search tests", "stage_why": "112 visitors last week (PostHog)", "level": 1,
              "level_name": "Propose", "cadence": "weekly", "kill_on": "2027-03-01", "channel": "search",
              "goal_metric": "signups", "charter_md": CHARTER, "charter_path": "", "charter_present": True,
              "last_run_at": None, "due": True, "why_not_due": "", "weekly_budget_usd": 8.0, "spent_week_usd": 1.5,
              "remaining_usd": 6.5, "merged_streak": 0, "harm_count": 0, "level_request": None,
              "stage_request": None},
    "charter": {"markdown": CHARTER, "path": "", "present": True, "channel": "search", "goal_metric": "signups",
                "kill_on": "2027-03-01"},
    "stage": {"number": 2, "name": "Search tests",
              "when": "100 to 1,000 visitors a week, or 10,000+ search impressions a month",
              "work": ["Run split tests on page groups (titles, descriptions, internal links), read from Search "
                       "Console", "Keep working the channel between tests"],
              "tests": "One experiment at a time: POST /api/experiments/{id}/start, then /read on or after read_on.",
              "always": ["No page without data behind it: every page answers a real question from data the site "
                         "holds", "One channel per site (the charter names it); the others are only tested cheaply"],
              "source": "auto", "why": "112 visitors last week (PostHog)", "checked_at": "2026-11-23T05:00:00Z",
              "auto_stage": 2, "waiting_for_owner": None},
    "level": {"number": 1, "name": "Propose",
              "may": ["Read everything: the site, its repository, the tracker and its analytics",
                      "Open pull requests and propose actions; the owner merges and approves"],
              "moves": "Up to level 2 after 3 changes in a row are merged and none did harm "
                       "(POST /api/projects/{slug}/owner/outcome). The owner can also raise it by hand.",
              "never": ["Anything in the owner's name (posts, emails, messages, submissions)"], "merged_streak": 0,
              "promote_after": 3, "harm_count": 0, "waiting_for_owner": None},
    "budget": {"weekly_usd": 8.0, "spent_week_usd": 1.5, "remaining_usd": 6.5, "week_from": "2026-11-23",
               "runs_week": 1, "allowed": True, "why": ""},
    "paying_customers": {"count": None, "source": "no till"},
    "experiment": None, "experiments_running": 0,
    "funnel": {"visit": {"7d": 112, "28d": 390}, "signup": {"7d": None, "28d": None}, "checkout": None,
               "paid": None},
    "spend": {"envelope": {"launch_budget_gbp": 50.0, "max_drawdown_gbp": 20.0, "started_at": None,
                           "changed_at": None},
              "spent_gbp": 0.0, "committed_gbp": 0.0, "drawdown_gbp": 0.0, "headroom_gbp": 0.0,
              "spending_on": False,
              "why_not": "spending is off until the owner sets the portfolio's maximum drawdown and monthly cap (every "
                         "budget starts at £0, which means no spending)",
              "frozen": False, "frozen_why": "", "portfolio_frozen": False, "live_items": [], "waiting_for_owner": 0,
              "more": "GET /api/projects/beta/spend"},
    "waiting_for_owner": {"approvals": [], "tasks": []},
    "rules": "GET /api/agent/rules (the rule book); this brief's stage, level and charter narrow it",
}


class FakeSite:
    """The tracker's API as far as the runner uses it: canned answers, and a record of every request."""

    def __init__(self):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.paused = False
        self.calls = {}
        self.budget = {"allow_unpriced": True, "allowed": True, "weekly_usd": 60, "per_run_usd": 5, "remaining_usd": 40, "why": ""}
        self.owners: list | None = [owner("alpha", "Alpha", due=False), owner("beta", "Beta"),
                                    owner("gamma", "Gamma")]
        self.briefs = {"alpha": {**BRIEF, "slug": "alpha", "name": "Alpha"}, "beta": dict(BRIEF),
                       "gamma": {**BRIEF, "slug": "gamma", "name": "Gamma"}}
        self.refuse: dict[str, str] = {}          # project slug ("" for the portfolio pass) -> why the run is refused
        self.runs: dict[int, dict] = {}
        self.next_id = 100
        self.tasks: list[dict] = []

    def answer(self, method: str, path: str, body: dict | None) -> tuple[int, dict]:
        self.requests.append((method, path, body))
        route = path.split("?", 1)[0]
        if route == "/health":
            return 200, {"ok": True}
        if route == "/api/agent/budget":
            if "run_id=" in path and self.budget and self.budget.get("allowed"):
                rid = int(urllib.parse.parse_qs(path.partition("?")[2])["run_id"][0])
                return 200, {**self.budget, "call_remaining_usd": self.headroom(rid),
                             "owner_project": self.runs.get(rid, {}).get("project")}
            return 200, self.budget
        if route == "/api/agent/runs/skipped":
            self.next_id += 1
            self.runs[self.next_id] = {"id": self.next_id, "skipped": True, "engine": "none",
                                       "finished_at": time_now(), "summary": body["reason"]}
            return 201, self.runs[self.next_id]
        found = re.fullmatch(r"/api/agent/runs/(\d+)/calls", route)
        if found:
            rid = int(found[1])
            left = self.headroom(rid)
            if body["estimate_usd"] > left:
                return 409, {"detail": "not enough budget for this call"}
            cid = len(self.calls) + 1
            self.calls[cid] = {**body, "run_id": rid}
            return 201, {"id": cid, "available_usd": left}
        found = re.fullmatch(r"/api/agent/calls/(\d+)", route)
        if found:
            charge = self.calls[int(found[1])]
            if "cost_usd" not in charge:
                charge.update(body)
                amount = body["cost_usd"]
                record = self.runs.get(charge["run_id"], {})
                if amount is None:
                    record["cost_unknown"] = True
                else:
                    record["cost_usd"] = round((record.get("cost_usd") or 0) + amount, 6)
                    if self.budget["remaining_usd"] is not None:
                        self.budget["remaining_usd"] = round(max(0, self.budget["remaining_usd"] - amount), 6)
            return 200, charge
        if route == "/api/agent/runner":
            return 200, {}
        if route == "/api/agent/state":
            return 200, {"paused": self.paused}
        if route == "/api/agent/owners":
            return (404, {"detail": "Not Found"}) if self.owners is None else (200, {"owners": self.owners})
        found = re.fullmatch(r"/api/projects/([a-z0-9-]+)/owner", route)
        if found:
            brief = self.briefs.get(found.group(1))
            return (200, brief) if brief is not None else (404, {"detail": "no such project"})
        if route == "/api/agent/runs" and method == "POST":
            project = (body or {}).get("project") or ""
            if self.paused:
                return 409, {"detail": "the agent is paused"}
            if project in self.refuse:
                return 409, {"detail": self.refuse[project]}
            self.next_id += 1
            self.runs[self.next_id] = {"id": self.next_id, "engine": body.get("engine", ""), "project": project or None,
                                       "started_at": time_now(), "finished_at": None, "ok": None, "summary": ""}
            return 201, self.runs[self.next_id]
        if route == "/api/agent/runs" and method == "GET":
            return 200, {"runs": sorted(self.runs.values(), key=lambda r: -r["id"])}
        found = re.fullmatch(r"/api/agent/runs/(\d+)", route)
        if found and method == "PATCH":
            mine = self.runs[int(found.group(1))]
            mine.update(body or {})
            if "ok" in (body or {}):
                mine["finished_at"] = time_now()
            return 200, mine
        if route == "/api/actions":
            return 200, {"actions": []}
        if route == "/api/tasks" and method == "POST":
            self.tasks.append(body)
            return 201, {"id": len(self.tasks), **(body or {})}
        return 404, {"detail": f"the fake site has no {method} {route}"}

    def headroom(self, rid):
        pending = [c for c in self.calls.values() if "cost_usd" not in c]
        limits = []
        if self.budget["remaining_usd"] is not None:
            limits.append(self.budget["remaining_usd"] - sum(c["estimate_usd"] for c in pending))
        if self.budget["per_run_usd"] is not None:
            run_used = sum((c.get("cost_usd", c["estimate_usd"]) or 0) for c in self.calls.values()
                           if c["run_id"] == rid)
            limits.append(self.budget["per_run_usd"] - run_used)
        return max(0, round(min(limits), 6))

    def posted_runs(self) -> list[dict]:
        return [body for method, path, body in self.requests if method == "POST" and path == "/api/agent/runs"]

    def asked(self, route: str) -> bool:
        return any(path.split("?", 1)[0] == route for _, path, _ in self.requests)


def time_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def serve(site: FakeSite):
    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, payload = site.answer(self.command, self.path, body)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_PUT = _answer

        def log_message(self, *args):
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except PermissionError:
        # Some offline test environments forbid listening ports. Exercise the same HTTP client and handler
        # over a connected socket pair, including request parsing, headers, JSON and error responses.
        address = ("127.0.0.1", 8765)

        def connect_to_fake(connection):
            assert (connection.host, connection.port) == address
            client, peer = socket.socketpair()
            client.settimeout(connection.timeout)

            def answer():
                with peer:
                    Handler(peer, address, None)

            threading.Thread(target=answer, daemon=True).start()
            connection.sock = client

        with mock.patch.object(HTTPConnection, "connect", connect_to_fake):
            yield address[1]
        return

    with server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()


class FakeChain:
    """Only the main account, signed in and ready. No probe, no model."""

    def __init__(self, live: bool):
        self.live = live
        self.specs = run.engines({})
        self.names = ["claude"]
        self.secrets = {"claude": {"CLAUDE_CODE_OAUTH_TOKEN": "fake-work-token-123456"}}
        self.probe_cost = 0.0
        self.balance = None

    def has_credential(self, name):
        return name in self.secrets

    def readiness(self, name):
        return ("ready", "") if name in self.secrets else ("no credential", "")


class RunnerCase(unittest.TestCase):
    """A fake site on a local port, a temporary /state, /work and secrets folder, and an engine that records what it
    was handed. `self.closes_itself` makes the engine close its run the way the agent is told to."""

    def setUp(self):
        self.site = FakeSite()
        port = self.enterContext(serve(self.site))
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        self.state, self.secrets = folder / "state", folder / "secrets"
        self.secrets.mkdir()
        self.log: list[str] = []
        self.engine_calls: list[dict] = []
        self.closes_itself: str | None = None
        self.commands: list[str] = []
        self.final_text = "Beta: 120 visitors this week vs 98 last (PostHog); proposed 3 titles; 1 approval waiting."
        for target, value in (("API", f"http://127.0.0.1:{port}"), ("STATE", self.state),
                              ("WORK", folder / "work"), ("SECRETS", self.secrets), ("Chain", FakeChain),
                              ("say", self.log.append), ("deepseek_balance", lambda key: (20, "")), ("run_engine", self.fake_engine), ("SCHEDULE", "")):
            patcher = mock.patch.object(run, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = mock.patch.dict(os.environ, {"HOME": str(folder / "home")})
        environment.start()
        self.addCleanup(environment.stop)

    def fake_engine(self, engine, command, env, stem, timeout):
        run_id = int(stem.name.split("-")[1])
        self.engine_calls.append({"engine": engine.name, "command": command, "prompt": command[2], "run_id": run_id})
        stem.parent.mkdir(parents=True, exist_ok=True)
        stem.with_suffix(".jsonl").write_text("\n".join(json.dumps(
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                            "input": {"command": text}}]}})
            for text in self.commands))
        if self.closes_itself is not None:
            self.site.runs[run_id].update(ok=True, summary=self.closes_itself, finished_at=time_now())
        return run.Outcome(ok=True, returncode=0, tool_calls=4, turns=6, cost_usd=0.42, final_text=self.final_text)

    def tick(self, when=f"{TODAY}T10:30:00", mode="tick", *extra) -> int:
        with mock.patch.object(run, "utc_now", return_value=at(when)):
            return run.main(["run.py", mode, *extra])

    def ledger(self) -> run.Ledger:
        return run.Ledger(self.state / "schedule.json")

    def portfolio_done_today(self):
        ledger = self.ledger()
        ledger.record_portfolio(TODAY)


# ------------------------------------------------------------------------------------------- tick selection

class TickSelection(RunnerCase):
    def test_the_first_due_owner_gets_the_tick(self):
        # Arrange
        self.portfolio_done_today()
        # Act
        code = self.tick()
        # Assert
        self.assertEqual(code, 0)
        self.assertEqual([body["project"] for body in self.site.posted_runs()], ["beta"])
        self.assertEqual(len(self.engine_calls), 1)
        self.assertIn("You are **Gaffer · Beta**, the owner of **Beta** (`beta`)", self.engine_calls[0]["prompt"])

    def test_only_one_owner_run_is_opened_a_tick_even_with_several_due(self):
        self.portfolio_done_today()

        self.tick()

        self.assertEqual(len(self.site.posted_runs()), 1)
        self.assertEqual(self.ledger().owner_runs_on(TODAY), 1)

    def test_the_first_tick_from_0630_utc_does_the_portfolio_pass(self):
        code = self.tick(f"{TODAY}T06:30:04")

        self.assertEqual(code, 0)
        self.assertEqual(len(self.site.posted_runs()), 1)
        self.assertNotIn("project", self.site.posted_runs()[0])
        self.assertFalse(self.site.asked("/api/agent/owners"))
        self.assertIn("daily portfolio pass", self.engine_calls[0]["prompt"])
        self.assertEqual(self.ledger().portfolio_on, TODAY)

    def test_the_tick_after_the_portfolio_pass_goes_to_an_owner(self):
        self.tick(f"{TODAY}T06:30:00")

        self.tick(f"{TODAY}T07:30:00")

        self.assertEqual([body.get("project") for body in self.site.posted_runs()], [None, "beta"])

    def test_a_missed_portfolio_pass_is_done_at_the_next_tick(self):
        self.tick(f"{TODAY}T13:30:00")

        self.assertNotIn("project", self.site.posted_runs()[0])

    def test_ticks_before_0630_go_to_owners(self):
        self.tick(f"{TODAY}T05:30:00")

        self.assertEqual(self.site.posted_runs()[0]["project"], "beta")
        self.assertIsNone(self.ledger().portfolio_on)

    def test_a_site_still_marked_due_gets_one_scheduled_run_a_day(self):
        # Arrange: the site keeps saying beta is due (its `due` lags behind the run already opened)
        self.portfolio_done_today()
        self.site.owners = [owner("beta", "Beta")]
        # Act
        first, second = self.tick(f"{TODAY}T10:30:00"), self.tick(f"{TODAY}T11:30:00")
        self.tick("2026-11-24T05:30:00")
        # Assert
        self.assertEqual((first, second), (0, 0))
        self.assertEqual([body["project"] for body in self.site.posted_runs()], ["beta", "beta"])
        self.assertIn("owner beta: already had a run today: passed over", self.log)

    def test_no_owner_due_means_no_run(self):
        self.portfolio_done_today()
        self.site.owners = [owner("alpha", "Alpha", due=False), owner("beta", "Beta", due=False)]

        code = self.tick()

        self.assertEqual(code, 0)
        self.assertEqual(self.site.posted_runs(), [])
        self.assertTrue(any("no site owner is due" in line for line in self.log))

    def test_a_site_without_the_owners_endpoint_does_nothing_quietly(self):
        self.portfolio_done_today()
        self.site.owners = None

        code = self.tick()

        self.assertEqual(code, 0)
        self.assertEqual(self.site.posted_runs(), [])

    def test_owner_by_hand_runs_the_named_site_whether_due_or_not(self):
        code = self.tick(f"{TODAY}T10:30:00", "owner", "alpha")

        self.assertEqual(code, 0)
        self.assertEqual(self.site.posted_runs()[0]["project"], "alpha")

    def test_a_slug_that_is_not_one_is_refused_before_the_site_is_asked(self):
        code = self.tick(f"{TODAY}T10:30:00", "owner", "../etc")

        self.assertEqual(code, 2)
        self.assertEqual(self.site.requests, [])

    def test_the_old_run_job_ticks_so_its_1430_slot_is_an_owner_run(self):
        # Arrange: the old 06:30 job (`run.sh run`) has done the day's portfolio pass
        self.tick(f"{TODAY}T06:30:00", "run")
        # Act: the old 14:30 job, which may win the lock from the 14:30 tick
        code = self.tick(f"{TODAY}T14:30:00", "run")
        # Assert: one portfolio pass a day, and the 14:30 slot still runs an owner
        self.assertEqual(code, 0)
        self.assertEqual([body.get("project") for body in self.site.posted_runs()], [None, "beta"])


class TickRules(unittest.TestCase):
    def test_portfolio_pass_is_due_from_its_time_until_it_has_run_that_day(self):
        cases = [("2026-11-23T06:29:59", None, False), ("2026-11-23T06:30:00", None, True),
                 ("2026-11-23T22:30:00", None, True), ("2026-11-23T08:30:00", "2026-11-23", False),
                 ("2026-11-24T06:30:00", "2026-11-23", True), ("2026-11-24T05:30:00", "2026-11-23", False)]
        for when, last_on, expected in cases:
            with self.subTest(when=when, last_on=last_on):
                self.assertEqual(run.portfolio_due(at(when), last_on, "06:30"), expected)

    def test_a_bad_time_setting_falls_back_to_0630(self):
        self.assertFalse(run.portfolio_due(at("2026-11-23T06:00:00"), None, "half past six"))
        self.assertTrue(run.portfolio_due(at("2026-11-23T06:31:00"), None, "half past six"))

    def test_due_owners_keeps_the_sites_order_and_only_strict_trues(self):
        owners = [owner("a", "A", due=False), owner("b", "B"), owner("c", "C", due="true"), owner("../d", "D"),
                  "not an owner", owner("e", "E")]

        found = run.due_owners(owners)

        self.assertEqual([o["slug"] for o in found], ["b", "e"])


# --------------------------------------------------------------------------------------------- daily maximum

class DailyMaximum(RunnerCase):
    def test_the_daily_maximum_stops_owner_runs_for_the_rest_of_the_day(self):
        # Arrange
        self.portfolio_done_today()
        # Act
        with mock.patch.object(run, "OWNER_DAILY_MAX", 2):
            codes = [self.tick(f"{TODAY}T{hour:02d}:30:00") for hour in (9, 10, 11)]
        # Assert
        self.assertEqual(codes, [0, 0, 0])
        self.assertEqual(len(self.site.posted_runs()), 2)
        self.assertIn("2 owner runs today, the daily maximum is 2: nothing done", self.log)

    def test_the_maximum_is_checked_before_the_site_is_asked_for_owners(self):
        self.portfolio_done_today()
        ledger = self.ledger()
        for number in range(8):
            ledger.record_owner(TODAY, "beta", number, at(f"{TODAY}T0{number}:30:00"))
        self.site.requests.clear()

        self.tick()

        self.assertFalse(self.site.asked("/api/agent/owners"))
        self.assertEqual(self.site.posted_runs(), [])

    def test_the_count_starts_again_each_day(self):
        ledger = self.ledger()
        for number in range(8):
            ledger.record_owner("2026-11-22", "beta", number, at(f"2026-11-22T0{number}:30:00"))
        self.portfolio_done_today()

        self.tick()

        self.assertEqual(len(self.site.posted_runs()), 1)

    def test_a_named_owner_by_hand_is_not_held_by_the_maximum(self):
        ledger = self.ledger()
        for number in range(8):
            ledger.record_owner(TODAY, "beta", number, at(f"{TODAY}T0{number}:30:00"))

        self.tick(f"{TODAY}T10:30:00", "owner", "gamma")

        self.assertEqual(self.site.posted_runs()[0]["project"], "gamma")

    def test_a_refused_run_does_not_count_toward_the_maximum(self):
        self.portfolio_done_today()
        self.site.refuse = {"beta": "beta's weekly owner budget is spent", "gamma": "gamma's too"}

        self.tick()

        self.assertEqual(self.ledger().owner_runs_on(TODAY), 0)

    def test_the_default_maximum_is_eight(self):
        if "AGENT_OWNER_DAILY_MAX" in os.environ:
            self.skipTest("AGENT_OWNER_DAILY_MAX is set in this environment")
        self.assertEqual(run.OWNER_DAILY_MAX, 8)

    def test_the_ledger_keeps_two_weeks_and_survives_a_bad_file(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "schedule.json"
        ledger = run.Ledger(path)
        for day in range(1, 21):
            ledger.record_owner(f"2026-11-{day:02d}", "beta", day, at(f"2026-11-{day:02d}T10:30:00"))

        kept = run.Ledger(path)
        path.write_text("{not json")
        broken = run.Ledger(path)

        self.assertEqual(len(kept.owner_runs), 14)
        self.assertEqual(min(kept.owner_runs), "2026-11-07")
        self.assertEqual((broken.owner_runs, broken.portfolio_on), ({}, None))


# ------------------------------------------------------------------------------------------- refusals (409)

class Refusals(RunnerCase):
    def test_a_409_passes_that_owner_over_quietly_and_the_next_due_one_runs(self):
        # Arrange
        self.portfolio_done_today()
        self.site.refuse = {"beta": "beta's weekly owner budget of $3.00 is spent"}
        # Act
        code = self.tick()
        # Assert
        self.assertEqual(code, 0)
        self.assertEqual([body["project"] for body in self.site.posted_runs()], ["beta", "gamma"])
        self.assertEqual([call["run_id"] for call in self.engine_calls], [101])
        self.assertIn("owner beta: the site refused a run (beta's weekly owner budget of $3.00 is spent): passed over",
                      self.log)

    def test_when_every_due_owner_is_refused_nothing_runs_and_the_exit_is_clean(self):
        self.portfolio_done_today()
        self.site.refuse = {"beta": "budget spent", "gamma": "budget spent"}

        code = self.tick()

        self.assertEqual(code, 0)
        self.assertEqual(self.engine_calls, [])
        self.assertFalse(any(method == "PATCH" for method, _, _ in self.site.requests))

    def test_a_spent_portfolio_budget_stops_the_tick_before_any_owner_is_asked(self):
        self.portfolio_done_today()
        self.site.budget = {**self.site.budget, "allowed": False, "why": "this week's budget of $60.00 is spent"}

        code = self.tick()

        self.assertEqual(code, 0)
        self.assertFalse(self.site.asked("/api/agent/owners"))
        self.assertEqual(self.site.posted_runs(), [])

    def test_an_owner_with_nothing_left_is_passed_over_without_opening_a_run(self):
        self.portfolio_done_today()
        self.site.owners = [owner("beta", "Beta", remaining_usd=0), owner("gamma", "Gamma")]

        self.tick()

        self.assertEqual([body["project"] for body in self.site.posted_runs()], ["gamma"])

    def test_a_refused_portfolio_pass_is_quiet_and_tried_again_next_tick(self):
        self.site.refuse = {"": "this week's budget is spent"}

        code = self.tick(f"{TODAY}T06:30:00")

        self.assertEqual(code, 0)
        self.assertEqual(self.engine_calls, [])
        self.assertIsNone(self.ledger().portfolio_on)


# ------------------------------------------------------------------------------------------------- paused

class Paused(RunnerCase):
    def test_a_paused_agent_starts_no_owner_run(self):
        # Arrange
        self.portfolio_done_today()
        self.site.paused = True
        # Act
        code = self.tick()
        # Assert
        self.assertEqual(code, 0)
        self.assertFalse(self.site.asked("/api/agent/owners"))
        self.assertEqual(self.site.posted_runs(), [])
        self.assertIn("the agent is paused on the site: nothing done", self.log)

    def test_a_paused_agent_skips_the_portfolio_pass_and_does_it_after_resuming(self):
        self.site.paused = True
        self.tick(f"{TODAY}T06:30:00")
        self.site.paused = False

        self.tick(f"{TODAY}T07:30:00")

        self.assertEqual(len(self.site.posted_runs()), 1)
        self.assertNotIn("project", self.site.posted_runs()[0])


# ---------------------------------------------------------------------------------------------- the prompt

class OwnerPrompt(unittest.TestCase):
    ENGINE = run.engines({})["claude"]

    def prompt(self, brief=None, owner_row=None, github=None, mode="full", line="", budget=1.5):
        brief = dict(BRIEF) if brief is None else brief
        owner_row = owner("beta", "Beta", stage=2, remaining_usd=6.5) if owner_row is None else owner_row
        engine = self.ENGINE if mode == "full" else run.engines({})["codex"]
        return run.build_owner_prompt(engine, mode, 7, github or {}, line, budget, "beta", owner_row, brief)

    def test_prompts_name_the_operator_and_assign_tasks_to_the_stable_actor(self):
        with mock.patch.multiple(run, OWNER_NAME="Alex Rivera", OWNER_REF="Alex Rivera"):
            portfolio = run.build_prompt(self.ENGINE, "full", 7, {}, "", 1.5)
            site = self.prompt()
        for prompt in (portfolio, site):
            self.assertIn('"Alex Rivera"', prompt)
            self.assertIn('"owner": "owner"', prompt)
            self.assertNotIn('"owner": "Alex Rivera"', prompt)

    def test_it_carries_the_charter_stage_and_level_from_the_brief(self):
        # Arrange, Act
        text = self.prompt()
        # Assert
        self.assertIn("You are **Gaffer · Beta**, the owner of **Beta** (`beta`)", text)
        self.assertIn("run id 7", text)
        self.assertIn("Parents checking term dates.", text)
        self.assertIn("**Stage 2: Search tests** (classified from the site's own numbers).", text)
        self.assertIn("Split-test page groups on titles", text)
        self.assertIn("**Level 1: Propose**.", text)
        self.assertIn("Open pull requests for the owner; merge nothing.", text)
        self.assertIn("about $1.5 of model spend", text)

    def test_the_plans_playbook_and_level_text_stand_in_when_the_brief_has_only_numbers(self):
        text = self.prompt(brief={"slug": "beta", "name": "Beta", "stage": 3, "level": 2, "charter_md": "x"})

        self.assertIn("**Stage 3: Conversion tests**", text)
        self.assertIn(run.STAGES[3][1], text)
        self.assertIn("**Level 2: Ship within limits**", text)
        self.assertIn(run.LEVELS[2][1], text)

    def test_an_unknown_level_is_treated_as_level_1(self):
        text = self.prompt(brief={"slug": "beta", "stage": 1, "level": 7}, owner_row=owner("beta", "Beta", level=7))

        self.assertIn("**Level 1: Propose**", text)

    def test_no_charter_makes_drafting_it_the_first_job(self):
        text = self.prompt(brief={**BRIEF, "charter_md": ""})

        self.assertIn("**No charter yet.**", text)
        self.assertIn("the complete charter in `detail`", text)

    def test_no_github_token_makes_the_run_propose_only_whatever_the_level(self):
        text = self.prompt(brief={**BRIEF, "level": 2})

        self.assertIn("No GitHub write access", text)
        self.assertIn("This run is propose-only, whatever your level.", text)

    def test_a_token_at_level_1_opens_pull_requests_and_never_merges(self):
        text = self.prompt(github={"GH_TOKEN": "gh-token"})

        self.assertIn("GitHub as the owner", text)
        self.assertIn("push and open pull requests on their own repositories. Never merge: at level 1 the owner merges", text)
        self.assertIn("Never merge your own pull request and never deploy.", text)
        self.assertNotIn("open and merge pull requests", text)
        self.assertNotIn("edit repository settings", text)
        self.assertNotIn("propose-only, whatever your level", text)

    def test_a_token_at_level_2_may_ship_the_reversible_changes(self):
        text = self.prompt(brief={**BRIEF, "level": {"level": 2}}, github={"GH_TOKEN": "gh-token"})

        self.assertIn("You may ship the reversible changes your level lists", text)
        self.assertIn("merge one only to ship a change your level lets you ship", text)
        self.assertNotIn("open and merge pull requests", text)
        self.assertNotIn("edit repository settings", text)

    def test_the_portfolio_pass_keeps_the_rule_books_github_reach(self):
        text = run.build_prompt(self.ENGINE, "full", 7, {"GH_TOKEN": "gh-token"}, "", 5.0)

        self.assertIn("open and merge pull requests on their own repositories, edit repository settings", text)

    def test_a_fallback_engine_gets_the_reduced_rules_and_no_token(self):
        line = run.engine_line(run.engines({})["codex"], "reduced", [("claude", "weekly usage is 87%")])

        text = self.prompt(github={"GH_TOKEN": "gh-token"}, mode="reduced", line=line, budget=None)

        self.assertIn("This is a fallback run: audit and propose only", text)
        self.assertIn("No GitHub write access", text)
        self.assertNotIn("GitHub as the owner", text)
        self.assertIn(line, text)
        self.assertNotIn("of model spend", text)

    def test_spending_is_off_without_an_envelope_or_at_gbp_0(self):
        for spend in (None, {"envelope": {"launch_budget_gbp": 0, "max_drawdown_gbp": 0}},
                      {"envelope": {"launch_budget_gbp": 50, "max_drawdown_gbp": 0}}):
            with self.subTest(spend=spend):
                text = run.spend_text({"spend": spend})

                self.assertIn("**Spending is off**", text)
                self.assertIn("`needs_budget`, with no approval and nothing spent", text)
                self.assertNotIn("Spending is on", text)

    def test_an_envelope_with_spending_on_shows_owners_figures_and_the_headroom(self):
        spend = {"envelope": {"launch_budget_gbp": 200, "max_drawdown_gbp": 50}, "headroom_gbp": 35.5,
                 "spending_on": True, "why_not": "", "frozen": False, "portfolio_frozen": False}

        text = self.prompt(brief={**BRIEF, "spend": spend})

        self.assertIn("GBP 200, with a maximum drawdown of GBP 50. **Spending is on**: headroom now GBP 35.50", text)

    def test_the_servers_spending_on_false_wins_and_its_reason_is_quoted(self):
        # Arrange: the owner set GBP 50 and GBP 20 for the site, but the portfolio caps are still GBP 0
        why = "spending is off until the owner sets the portfolio's maximum drawdown and monthly cap"
        spend = {"envelope": {"launch_budget_gbp": 50, "max_drawdown_gbp": 20}, "headroom_gbp": 0,
                 "spending_on": False, "why_not": why, "frozen": False, "portfolio_frozen": False}
        # Act
        text = run.spend_text({"spend": spend})
        # Assert
        self.assertIn("**Spending is off** until the owner sets the portfolio's maximum drawdown and monthly cap.", text)
        self.assertNotIn("headroom", text)

    def test_a_drawdown_of_gbp_0_says_spending_is_off_not_headroom_0(self):
        spend = {"envelope": {"launch_budget_gbp": 50, "max_drawdown_gbp": 0}, "headroom_gbp": 0}

        text = run.spend_text({"spend": spend})

        self.assertIn("maximum drawdown of GBP 0. **Spending is off**", text)
        self.assertNotIn("headroom now", text)

    def test_a_frozen_envelope_or_portfolio_stops_proposals(self):
        envelope = {"launch_budget_gbp": 200, "max_drawdown_gbp": 50}
        cases = [({"frozen": True, "frozen_why": "drawdown reached GBP 50"}, "drawdown reached GBP 50"),
                 ({"frozen": False, "portfolio_frozen": True}, "the portfolio's caps")]
        for flags, named in cases:
            with self.subTest(flags=flags):
                text = run.spend_text({"spend": {"envelope": envelope, "spending_on": True, "headroom_gbp": 10,
                                                 **flags}})

                self.assertIn("**Spending is frozen**", text)
                self.assertIn(named, text)
                self.assertIn("Propose nothing. Ask the operator to pause every live item first.", text)
                self.assertNotIn("Spending is on", text)

    def test_at_gbp_0_a_complete_proposal_may_still_be_made_and_waits_as_needs_budget(self):
        # Arrange: the owner has chosen no figures yet (follow-up contract, section 2)
        spend = {"envelope": {"launch_budget_gbp": 0, "max_drawdown_gbp": 0}, "spending_on": False,
                 "why_not": "spending is off until the owner sets figures", "frozen": False, "portfolio_frozen": False}
        # Act
        text = self.prompt(brief={**BRIEF, "spend": spend})
        # Assert
        for words in ("you may still propose one trial with its full business case and model panel",
                      "so the owner sees what this site would spend before they choose figures",
                      "keeps it with `status: needs_budget` and what is short in `budget_short`",
                      "A `needs_budget` item is not a trial yet: a newer proposal replaces it",
                      "(the older one is kept as `superseded`)",
                      "When the site has no trial and no\n   `needs_budget` proposal, proposing one"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_a_frozen_envelope_still_allows_no_proposal_at_all(self):
        spend = {"envelope": {"launch_budget_gbp": 200, "max_drawdown_gbp": 50}, "spending_on": False,
                 "frozen": True, "frozen_why": "drawdown reached GBP 50"}

        text = run.spend_text({"spend": spend})

        self.assertIn("**Spending is frozen**", text)
        self.assertIn("Propose nothing", text)
        self.assertNotIn("needs_budget", text)

    def test_items_marked_stop_requested_are_named_first(self):
        spend = {"envelope": {"launch_budget_gbp": 200, "max_drawdown_gbp": 50}, "spending_on": False,
                 "why_not": "spending on Beta is frozen", "frozen": True,
                 "live_items": [{"id": 4, "status": "stop_requested"}, {"id": 5, "status": "approved"}]}

        text = run.spend_text({"spend": spend})

        self.assertIn("**1 item(s) marked stop_requested** (#4): ask the operator to pause them before anything else.", text)

    def test_the_standing_rules_are_always_there(self):
        text = self.prompt()

        for words in ("## The Never list", "any mailing to users or subscribers",
                      "never while spending is frozen), only through the API, one item at a time",
                      "**Never** create an ad account", "enter or ask for payment details", "buy anything, raise an",
                      "## No page without data behind it", "scaled content abuse",
                      "A project with a RUNBOOK or `deploy.sh`", "After every deploy",
                      "**Line 1 is Beta's line in the Monday report**", "beginning with `Beta:`",
                      "Never change your own settings"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_no_placeholder_is_left_unfilled_and_the_brief_is_attached(self):
        text = self.prompt()

        self.assertEqual(re.findall(r"\{[a-z_]+\}", text), [])
        self.assertIn('"funnel"', text)
        self.assertNotIn('"charter_md"', text)

    def test_a_huge_brief_is_cut(self):
        # Arrange
        ordinary = self.prompt()

        # Act
        text = self.prompt(brief={**BRIEF, "notes": "x" * 50_000})

        # Assert: the attached brief is cut to BRIEF_CHARS, so the prompt grows by no more than that
        cut = "\n... (cut here: read the rest with GET /api/projects/beta/owner)"
        self.assertIn(cut, text)
        attached = text.rsplit("```json\n", 1)[1].rsplit("\n```", 1)[0]
        self.assertEqual(len(attached), run.BRIEF_CHARS + len(cut))
        self.assertLess(len(text), len(ordinary) + run.BRIEF_CHARS)

    def test_owners_open_in_claude_links_are_left_out_of_the_attached_brief(self):
        # Arrange
        link = {"url": "claude-cli://open?cwd=%2FUsers&q=%2Fsideproject%20work%20task%202", "cwd": "/Users",
                "prompt": "/sideproject work task 2"}
        waiting = {"approvals": [{"id": 1, "title": "Post it", "open_in_claude": {**link, "prompt": "action 1"}}],
                   "tasks": [{"id": 2, "title": "Connect Stripe", "lane": "now", "open_in_claude": link},
                             {"id": 3, "title": "Someday", "lane": "later", "open_in_claude": None}]}

        # Act
        shown = json.loads(run.brief_json({**BRIEF, "waiting_for_owner": waiting}, "beta"))

        # Assert
        self.assertEqual(shown["waiting_for_owner"], {
            "approvals": [{"id": 1, "title": "Post it"}],
            "tasks": [{"id": 2, "title": "Connect Stripe", "lane": "now"},
                      {"id": 3, "title": "Someday", "lane": "later"}]})

    def test_a_brief_of_another_shape_passes_through(self):
        # Act: the older test brief's list, and a dict with a non-list value
        old = json.loads(run.brief_json(dict(BRIEF), "beta"))
        odd = json.loads(run.brief_json({**BRIEF, "waiting_for_owner": {"approvals": None, "tasks": ["x"]}}, "beta"))

        # Assert
        self.assertEqual(old["waiting_for_owner"], [])
        self.assertEqual(odd["waiting_for_owner"], {"approvals": None, "tasks": ["x"]})

    def test_the_working_order_starts_with_the_session_learnings(self):
        # Act
        text = self.prompt()

        # Assert
        order = text.split("## Working order", 1)[1].split("\n2. ", 1)[0]
        self.assertIn("`session_learnings`", order)
        self.assertIn('Do the open ones that are yours\n   (`"owner": "agent"`) before new work', order)
        self.assertIn(f"PATCH {run.API}/api/tasks/ID", order)

    def test_the_portfolio_prompt_covers_revenue_attention_and_tills(self):
        text = run.build_prompt(self.ENGINE, "full", 7, {}, "", 5.0)

        for words in ("daily portfolio pass", "**Revenue.**", "**Attention.**", "**Tills.**", "/api/agent/owners",
                      "with no owner"):
            with self.subTest(words=words):
                self.assertIn(words, text)


class SpendTrialsInThePrompt(unittest.TestCase):
    """Each proposed spend is a one-week trial with a business case and a review on day 7."""

    def prompt(self, mode="full"):
        engine = run.engines({})["claude" if mode == "full" else "codex"]
        return run.build_owner_prompt(engine, mode, 7, {}, "", 1.5, "beta", owner("beta", "Beta"), dict(BRIEF))

    def test_a_proposal_carries_the_whole_trial(self):
        # Arrange, Act
        text = self.prompt()
        # Assert
        for words in ("`hypothesis`", '`creative`: `{"variants": [{"id": "A", "text": "..."}], "image":',
                      "every ad copy variant\n  word for word", "`landing_url`", "`tracked_url`",
                      "utm_source=<platform>&utm_medium=paid&utm_campaign=trial-<item id>", "`targeting`",
                      "`daily_cap_gbp`", "`ends_on` at most 7 days after `starts_on`", "`success_threshold`",
                      "`stop_rule`", "`mode`: `manual`", "`business_case`", "A 422 names the fields",
                      "These are the server's exact field names"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_business_case_has_every_field_and_says_measured_or_assumed(self):
        text = self.prompt()

        for words in ("**Value of a customer**", "revenue per 1,000 visitors", "**Cost of a visit**",
                      "cost-per-click estimate, naming where it came from", "**Conversion at each step**",
                      "visit to signup, signup to checkout, checkout to paid", "**Expected result**",
                      "within 90 days and over a customer's lifetime",
                      "**ROI** = (expected lifetime gross revenue - spend) / spend", "**payback** in months",
                      "**break-even conversion", "**break-even cost per visit**", "**Three cases**",
                      "worst (the whole amount is lost)", "`return`", "`learning`", "names the decision its result",
                      "**Is it big enough to tell?**", "**measured**, with its source and dates",
                      "**assumed**, with the reason", '"basis": "measured"', '"basis": "assumed"'):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_owners_learn_from_past_trials_before_proposing(self):
        text = self.prompt()

        self.assertIn("**One trial per site at a time.**", text)
        self.assertIn("the last 10 trial reviews from every site and the calibration", text)
        self.assertIn("/api/spend/reviews?limit=10", text)
        self.assertIn("/api/spend/calibration", text)
        self.assertIn("assumed number by the calibration", text)

    def test_the_week_is_managed_logged_and_reviewed(self):
        text = self.prompt()

        for words in ("**set-up sheet**", "the\nplatform's own total budget = the approved amount and its end date = "
                      "`ends_on`", "the owner sets it live and marks the item live\nhimself",
                      "Record one **daily reading** with `POST", "/api/spend/ID/log",
                      "**Apply the stop rules.**", "the daily cap times the days it has been live",
                      "pause or resume an approved variant", "move daily budget between\n  approved variants",
                      "add copy or targeting, raise a cap or the total, extend the window, or start another trial",
                      "/api/spend/ID/review", "(the item cannot close without it)", "win, loss or inconclusive",
                      "stop, repeat, or scale", "plan with the actual on every line of the business case",
                      "how far each assumption was out", "4. **The spend trial**"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_a_fallback_run_keeps_the_trial_measured_but_proposes_and_reviews_nothing(self):
        text = self.prompt(mode="reduced")

        self.assertIn("propose no spend, run no model panel, move no\n  budget between variants and file no trial review", text)
        self.assertIn("live trial's daily reading, applying its stop rules", text)


class OwnerSwitches(unittest.TestCase):
    """The approve, reject, live, resume, envelope and caps endpoints are the owner's alone, in every prompt."""

    ENDPOINTS = ("POST /api/actions/ID/approve", "/api/spend/ID/live", "/resume`",
                 "PUT /api/projects/SLUG/spend/envelope", "PUT /api/spend/settings", "PUT /api/spend/limits")

    def test_every_prompt_and_both_fallback_blocks_forbid_them(self):
        # Arrange
        engine = run.engines({})["claude"]
        texts = {
            "owner": run.build_owner_prompt(engine, "full", 7, {}, "", 1.5, "beta", owner("beta", "Beta"), dict(BRIEF)),
            "portfolio": run.build_prompt(engine, "full", 7, {}, "", 5.0),
            "reduced": run.REDUCED_RULES, "owner reduced": run.OWNER_REDUCED_RULES,
        }
        # Act, Assert
        for name, text in texts.items():
            for words in self.ENDPOINTS:
                with self.subTest(prompt=name, words=words):
                    self.assertIn(words, text)
        self.assertIn("/reject", texts["owner"])
        self.assertIn("your own\n  proposals included", texts["owner"])

    def test_commands_naming_them_are_found_and_reading_is_not(self):
        commands = [
            'curl -s -X POST http://sideprojects:8080/api/actions/412/approve',
            'curl -s -X POST "$API/api/actions/$ID/reject" -d \'{"note": "x"}\'',
            'curl -s -X POST $API/api/spend/9/live', 'curl -X POST $API/api/spend/9/resume',
            "curl -X PUT $API/api/projects/beta/spend/envelope -d '{}'", "curl -X PUT $API/api/spend/settings",
            "curl -s $API/api/projects/beta/owner", "curl -s -X POST $API/api/spend/9/pause",
            "curl -s '$API/api/actions?status=approved&project=beta'", "curl -s $API/api/spend/reviews?limit=10",
        ]

        found = run.owner_only_calls(commands)

        self.assertEqual(found, [
            "approving or rejecting an action (/api/actions/412/approve)",
            "approving or rejecting an action (/api/actions/$ID/reject)",
            "setting a spend item live or resuming it (/api/spend/9/live)",
            "setting a spend item live or resuming it (/api/spend/9/resume)",
            "setting a site's spend envelope (/api/projects/beta/spend/envelope)",
            "setting the portfolio's spend caps (/api/spend/settings)",
            "pausing a spend item (/api/spend/9/pause)"])

    def test_writing_or_clearing_delegated_limits_is_found_but_reading_is_not(self):
        # Arrange: Gaffer may read the limits.
        setting = ["curl -s -X PUT $API/api/spend/limits -d '{\"trial_max_gbp\": 90}'"]
        squashed = ["curl -XPUT \"$API/api/spend/limits\" -H 'Content-Type: application/json' -d @limits.json"]
        scripted = ['python3 -c "import requests; requests.put(API + \'/api/spend/limits\', json=body)"']
        clearing = ["curl -s -X DELETE $API/api/spend/limits"]
        allowed = ["curl -s $API/api/spend/limits", "echo output of /api/spend/limits"]

        # Act
        found = [run.owner_only_calls([text]) for text in setting + squashed + scripted + clearing]
        harmless = run.owner_only_calls(allowed)

        # Assert
        what = "changing the owner's delegated approval limits (/api/spend/limits)"
        self.assertEqual(found, [[what]] * 4)
        self.assertEqual(harmless, [])

    def test_commands_are_read_from_each_engines_output_but_never_what_came_back(self):
        approve = "curl -X POST $API/api/actions/7/approve"
        claude = "\n".join(json.dumps(event) for event in (
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": approve}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result",
                                                      "content": "POST /api/actions/8/approve"}]}}))
        codex = json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": approve,
                                                                "aggregated_output": "/api/actions/8/approve"}})
        kimi = json.dumps({"role": "assistant", "tool_calls": [{"function": {"name": "Shell",
                                                                             "arguments": json.dumps(
                                                                                 {"command": approve})}}]})
        for harness, stdout in (("claude-code", claude), ("codex", codex), ("kimi", kimi)):
            with self.subTest(harness=harness):
                found = run.owner_only_calls(run.tool_inputs(harness, stdout))

                self.assertEqual(found, ["approving or rejecting an action (/api/actions/7/approve)"])

    def test_amail_commands_that_reach_out_or_read_gaffers_messages_are_found(self):
        # Arrange: Gaffer's agent-mail keys sit in the home every engine shares, so any amail use is flagged
        reaching = ['amail send --to owner@mail.example "the trial is live"', "/usr/local/bin/amail inbox --json",
                    "bash -lc 'amail group-create --name growth'", "amail status set proposing a trial",
                    "amail up --name gaffer", "cd /work && amail share --to x --topic t --cadence event"]
        harmless = ["amail whoami", "amail --help", "amail groups", "amail health", "amail status",
                    "grep -n amail /app/run.py", "cat /app/agent-mail.md", "echo amailsend", "amail update"]
        # Act
        found = run.owner_only_calls(reaching + harmless)
        # Assert
        what = "using Gaffer's agent-mail address (amail)"
        self.assertEqual(found, [f"{what} (amail send)", f"{what} (amail inbox)", f"{what} (amail group-create)",
                                 f"{what} (amail status set)", f"{what} (amail up)", f"{what} (amail share)"])


class Tripwire(RunnerCase):
    def test_a_run_that_names_a_owner_only_endpoint_is_reported_in_its_summary_and_a_task(self):
        # Arrange
        self.portfolio_done_today()
        self.commands = ["curl -s $API/api/projects/beta/owner", "curl -s -X POST $API/api/actions/412/approve"]
        # Act
        self.tick()
        # Assert
        lines = self.site.runs[101]["summary"].splitlines()
        self.assertTrue(lines[0].startswith("Beta: "))
        self.assertTrue(lines[1].startswith("Warning: this run named an endpoint or command that is the owner's alone: "
                                            "approving or rejecting an action (/api/actions/412/approve)"))
        self.assertEqual(len(self.site.tasks), 1)
        task = self.site.tasks[0]
        self.assertEqual((task["owner"], task["lane"], task["priority"], task["project"]), ("owner", "now", 1, "beta"))
        self.assertIn("Check Gaffer's run 101", task["title"])

    def test_a_run_that_used_amail_is_reported_in_its_summary_and_a_task(self):
        # Arrange
        self.portfolio_done_today()
        self.commands = ["amail send --to someone@mail.example 'hello from Beta'"]
        # Act
        self.tick()
        # Assert
        self.assertIn("using Gaffer's agent-mail address (amail) (amail send)",
                      self.site.runs[101]["summary"].splitlines()[1])
        self.assertEqual(len(self.site.tasks), 1)
        self.assertIn("or use the amail (agent-mail) command", self.site.tasks[0]["detail"])

    def test_a_run_the_owner_closed_itself_still_gets_the_warning(self):
        self.portfolio_done_today()
        self.closes_itself = "Beta: 120 visitors this week vs 98 last (PostHog); nothing waiting."
        self.commands = ["curl -X PUT $API/api/projects/beta/spend/envelope -d '{\"launch_budget_gbp\": 500}'"]

        self.tick()

        self.assertIn("setting a site's spend envelope", self.site.runs[101]["summary"].splitlines()[1])

    def test_an_ordinary_run_is_not_flagged(self):
        self.portfolio_done_today()
        self.commands = ["curl -s $API/api/projects/beta/owner", "curl -s -X POST $API/api/spend/9/stop",
                         "curl -s -X POST $API/api/spend/9/log -d '{}'"]

        self.tick()

        self.assertNotIn("Warning", self.site.runs[101]["summary"])
        self.assertEqual(self.site.tasks, [])


class PrivacyInThePrompt(unittest.TestCase):
    def test_events_carry_no_personal_data_and_respect_the_privacy_page(self):
        engine = run.engines({})["claude"]

        owner_text = run.build_owner_prompt(engine, "full", 7, {}, "", 1.5, "beta", owner("beta", "Beta"),
                                            dict(BRIEF))
        portfolio_text = run.build_prompt(engine, "full", 7, {}, "", 5.0)

        for text in (owner_text, portfolio_text):
            self.assertIn("no personal data in their properties", text)
            self.assertIn("no email, name, phone number, address, account or user", text)
            self.assertIn("whose privacy page promises none", text)

    def test_the_fallback_launch_kit_keeps_the_privacy_caveat(self):
        self.assertIn("once the site's privacy page allows it", run.STAGES[0][1])


class TheRealBrief(unittest.TestCase):
    """The prompt built from the brief in the shape tracker-owner really sends."""

    def setUp(self):
        row = owner("beta", "Beta", stage=2, remaining_usd=6.5, kill_on=None, cadence=None)
        self.text = run.build_owner_prompt(run.engines({})["claude"], "full", 7, {}, "", 1.5, "beta", row,
                                           json.loads(json.dumps(REAL_BRIEF)))

    def test_stage_and_level_come_from_number_work_and_may(self):
        for words in ("**Stage 2: Search tests** (classified from the site's own numbers). When: 100 to 1,000 "
                      "visitors a week, or 10,000+ search impressions a month. Why this stage: 112 visitors last week "
                      "(PostHog).", "- Run split tests on page groups", "- Keep working the channel between tests",
                      "Tests: One experiment at a time", "At every stage:\n\n- No page without data behind it",
                      "**Level 1: Propose**.", "- Open pull requests and propose actions; the owner merges and approves",
                      "How it moves: Up to level 2 after 3 changes",
                      "(POST /api/projects/beta/owner/outcome)"):
            with self.subTest(words=words):
                self.assertIn(words, self.text)

    def test_the_charter_appears_once_with_its_headings_under_your_charter(self):
        self.assertEqual(self.text.count("Parents checking term dates."), 1)
        self.assertIn("### Beta charter\n\n#### Buyer", self.text)
        self.assertIn("#### Never\nNo ads on pages for children.", self.text)
        self.assertNotIn("\n## Never\n", self.text)
        self.assertNotIn("\n## Buyer\n", self.text)
        self.assertIn("# not a heading: inside a code block", self.text)

    def test_the_attached_brief_drops_the_charter_text_but_keeps_its_fields(self):
        attached = json.loads(self.text.rsplit("```json\n", 1)[1].rsplit("\n```", 1)[0])

        self.assertNotIn("charter_md", attached["owner"])
        self.assertEqual(attached["charter"], {"path": "", "present": True, "channel": "search",
                                               "goal_metric": "signups", "kill_on": "2027-03-01"})

    def test_kill_date_cadence_and_spending_come_through(self):
        self.assertIn("Kill date: 2027-03-01.", self.text)
        self.assertIn("Cadence: weekly.", self.text)
        self.assertIn("**Spending is off** until the owner sets the portfolio's maximum drawdown", self.text)

    def test_no_placeholder_is_left_unfilled(self):
        # Arrange: the template's own fields; the server's text may say "{slug}" or "{id}" in its own words
        template = (Path(run.__file__).parent / "owner_prompt.md").read_text()
        fields = {name for _, name, _, _ in string.Formatter().parse(template) if name}
        said_by_server = json.dumps(REAL_BRIEF)
        # Act
        left = sorted(f for f in fields if "{" + f + "}" in self.text and "{" + f + "}" not in said_by_server)
        # Assert
        self.assertEqual(left, [])


class DemoteHeadings(unittest.TestCase):
    def test_the_highest_heading_becomes_level_3_and_the_rest_keep_their_order(self):
        cases = [("## Buyer\nx\n### Detail", "### Buyer\nx\n#### Detail"),
                 ("# A\n## B", "### A\n#### B"), ("#### Deep", "#### Deep"), ("No headings", "No headings"),
                 ("# A\n###### F", "### A\n###### F"), ("#hashtag\n## B", "#hashtag\n### B")]
        for given, expected in cases:
            with self.subTest(given=given):
                self.assertEqual(run.demote_headings(given), expected)


class OwnerBudget(RunnerCase):
    def test_an_owner_run_never_gets_more_than_its_site_has_left(self):
        cases = [({"per_run_usd": 5, "remaining_usd": 40}, {"remaining_usd": 1.2}, 1.2),
                 ({"per_run_usd": 5, "remaining_usd": 0.5}, {"remaining_usd": 3}, 0.5),
                 ({"per_run_usd": 5, "remaining_usd": 40}, {}, 5.0), (None, {"remaining_usd": 2}, 2.0),
                 (None, {"remaining_usd": None}, None)]
        for budget, row, expected in cases:
            with self.subTest(budget=budget, row=row):
                self.assertEqual(run.owner_budget(budget, row), expected)

    def test_the_engine_is_started_with_the_owners_cap(self):
        self.portfolio_done_today()
        self.site.owners = [owner("beta", "Beta", remaining_usd=1.2)]

        self.tick()

        command = self.engine_calls[0]["command"]
        self.assertEqual(command[command.index("--max-budget-usd") + 1], "1.20")
        self.assertEqual(command[command.index("--max-turns") + 1], str(run.OWNER_MAX_TURNS))


# ------------------------------------------------------------------------------------- the Monday report line

class MondayLine(RunnerCase):
    def test_a_summary_that_starts_with_the_site_keeps_its_words(self):
        text = "Beta: 120 visitors this week vs 98 last (PostHog); proposed 3 titles; nothing waiting.\nMore."

        self.assertEqual(run.monday_line("Beta", "beta", text), text)

    def test_a_summary_that_starts_otherwise_gets_the_site_in_front(self):
        self.assertEqual(run.monday_line("Beta", "beta", "Stopped at the step cap.\nMore."),
                         "Beta: Stopped at the step cap.\nMore.")

    def test_markdown_comes_off_the_first_line(self):
        self.assertEqual(run.monday_line("Beta", "beta", "## **Beta**: up 4%"), "Beta: up 4%")

    def test_an_empty_summary_still_gets_a_line(self):
        self.assertEqual(run.monday_line("Beta", "beta", ""), "Beta: no report this run.")

    def test_the_runner_closes_an_owner_run_with_the_monday_line_first(self):
        # Arrange
        self.portfolio_done_today()
        self.final_text = "Proposed 3 new titles for the Kent pages.\nNothing waiting."
        # Act
        self.tick()
        # Assert
        closed = self.site.runs[101]
        self.assertTrue(closed["ok"])
        self.assertEqual(closed["summary"].splitlines()[0], "Beta: Proposed 3 new titles for the Kent pages.")
        self.assertEqual((closed["cost_usd"], closed["turns"]), (0.42, 6))

    def test_a_run_the_owner_closed_properly_keeps_its_summary(self):
        self.portfolio_done_today()
        self.closes_itself = "Beta: 120 visitors this week vs 98 last (PostHog); proposed 3 titles; nothing waiting."

        self.tick()

        patches = [body for method, path, body in self.site.requests
                   if method == "PATCH" and path == "/api/agent/runs/101" and "summary" in body]
        self.assertEqual(patches, [])
        self.assertEqual(self.site.runs[101]["summary"], self.closes_itself)

    def test_a_run_the_owner_closed_without_the_line_gets_it(self):
        self.portfolio_done_today()
        self.closes_itself = "Proposed 3 titles."

        self.tick()

        self.assertEqual(self.site.runs[101]["summary"], "Beta: Proposed 3 titles.")

    def test_the_run_is_titled_with_its_site(self):
        self.portfolio_done_today()

        self.tick()

        self.assertIn("owner of Beta", self.site.runs[101]["engine"])


class WhatTheAgentPageIsTold(unittest.TestCase):
    def test_the_runner_report_fits_the_sites_300_characters(self):
        budget = {"weekly_usd": 60, "per_run_usd": 5, "remaining_usd": 40}

        self.assertLessEqual(len(run.limits_text(budget)), 300)
        self.assertLessEqual(len(run.schedule_text()), 300)
        self.assertIn("at most", run.schedule_text())


if __name__ == "__main__":
    unittest.main()
