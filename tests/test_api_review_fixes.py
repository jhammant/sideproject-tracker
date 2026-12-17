"""Regression tests for the review findings on the API: cross-site writes, approvals, the brief, Discord."""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, empty, put_traffic, sql  # noqa: E402,F401

from app import config  # noqa: E402
from app.collectors import net  # noqa: E402
from app.logic import agent  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def propose(test_client, **changes) -> dict:
    body = {"project": "pailpal", "title": "Post to Show HN", "kind": "launch", "risk": "approval",
            "detail": "Draft A"}
    response = test_client.post("/api/actions", json={**body, **changes})
    assert response.status_code == 201, response.text
    return response.json()


# ---- cross-site writes ----

def test_a_write_from_another_site_is_refused(client):
    action = propose(client)
    form = {"Origin": "https://evil.example", "Content-Type": "application/x-www-form-urlencoded"}

    by_origin = client.post(f"/api/actions/{action['id']}/approve", headers=form)
    by_fetch_metadata = client.post(f"/api/actions/{action['id']}/approve", headers={"Sec-Fetch-Site": "cross-site"})
    same_site_sibling = client.post(f"/api/actions/{action['id']}/approve", headers={"Sec-Fetch-Site": "same-site"})
    null_origin = client.post(f"/api/actions/{action['id']}/approve", headers={"Origin": "null"})

    assert [r.status_code for r in (by_origin, by_fetch_metadata, same_site_sibling, null_origin)] == [403] * 4
    assert "another site" in by_origin.json()["detail"]
    assert client.get("/api/actions").json()["actions"][0]["status"] == "proposed"


def test_a_body_must_say_it_is_json(client):
    body = json.dumps({"name": "Sneaked in", "slug": "sneaked"})

    no_type = client.post("/api/projects", content=body)
    blob = client.post("/api/projects", content=body, headers={"Content-Type": "application/octet-stream"})
    empty_form = client.post("/api/collect/nothing", headers={"Content-Type": "application/x-www-form-urlencoded"})

    assert no_type.status_code == 415 and blob.status_code == 415 and empty_form.status_code == 415
    assert client.get("/api/projects/sneaked").status_code == 404


def test_the_console_and_scripts_can_still_write(client):
    action = propose(client)
    same_origin = {"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}

    from_console = client.post("/api/projects", json={"name": "From the console"}, headers=same_origin)
    no_body = client.post(f"/api/actions/{action['id']}/approve", headers=same_origin)
    from_a_script = client.post("/api/tasks", json={"title": "From curl"})
    typed_address = client.post("/api/tasks", json={"title": "Typed"}, headers={"Sec-Fetch-Site": "none"})
    read_from_elsewhere = client.get("/api/overview", headers={"Origin": "https://evil.example"})

    assert (from_console.status_code, no_body.status_code, from_a_script.status_code) == (201, 200, 201)
    assert typed_address.status_code == 201 and read_from_elsewhere.status_code == 200


# ---- an approval covers the text that was approved ----

def test_an_approved_action_cannot_be_rewritten(client):
    action = propose(client)
    approved = client.post(f"/api/actions/{action['id']}/approve").json()

    rewrite = client.patch(f"/api/actions/{action['id']}", json={"title": "Buy ads for 500 pounds", "detail": "Draft B"})
    new_kind = client.patch(f"/api/actions/{action['id']}", json={"kind": "outreach"})
    same_text = client.patch(f"/api/actions/{action['id']}", json={"detail": "Draft A", "status": "running"})
    result = client.patch(f"/api/actions/{action['id']}", json={"status": "done", "result": "Posted"})
    after_done = client.patch(f"/api/actions/{action['id']}", json={"detail": "Draft C"})

    assert rewrite.status_code == 409 and new_kind.status_code == 409 and after_done.status_code == 409
    assert "approved as written" in rewrite.json()["detail"]
    assert same_text.status_code == 200 and result.status_code == 200
    final = client.get("/api/actions").json()["actions"][0]
    assert (final["title"], final["detail"], final["kind"]) == ("Post to Show HN", "Draft A", "launch")
    assert final["decided_at"] == approved["decided_at"]


def test_an_action_that_goes_back_to_proposed_needs_a_new_approval(client):
    action = propose(client)
    client.post(f"/api/actions/{action['id']}/approve")
    client.patch(f"/api/actions/{action['id']}", json={"status": "failed", "result": "The post was removed"})

    back = client.patch(f"/api/actions/{action['id']}", json={"status": "proposed", "detail": "Draft C"})
    early = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})
    waiting = client.get("/api/overview").json()["totals"]["awaiting_approval"]
    client.post(f"/api/actions/{action['id']}/approve")
    allowed = client.patch(f"/api/actions/{action['id']}", json={"status": "running"})

    assert back.status_code == 200 and back.json()["decided_at"] is None and back.json()["detail"] == "Draft C"
    assert early.status_code == 409 and waiting == 1
    assert allowed.status_code == 200


def test_an_unapproved_draft_and_an_auto_action_can_still_be_edited(client):
    draft = propose(client)
    auto = client.post("/api/actions", json={"project": "pailpal", "title": "Fix sitemap"}).json()

    edited = client.patch(f"/api/actions/{draft['id']}", json={"detail": "Draft A, tightened"})
    renamed = client.patch(f"/api/actions/{auto['id']}", json={"title": "Fix the sitemap", "status": "done"})

    assert edited.status_code == 200 and edited.json()["detail"] == "Draft A, tightened"
    assert renamed.status_code == 200 and renamed.json()["title"] == "Fix the sitemap"


# ---- the approval queue follows the risk the server enforces ----

def test_actions_caught_by_propose_mode_show_in_the_queue(client):
    run = client.post("/api/agent/runs", json={}).json()
    action = client.post("/api/actions", json={"project": "pailpal", "title": "Rewrite the home page",
                                               "run_id": run["id"]}).json()
    client.patch("/api/projects/pailpal", json={"agent_mode": "propose"})

    overview = client.get("/api/overview").json()
    listed = client.get("/api/actions?status=proposed").json()["actions"][0]
    brief = client.get("/api/agent/brief").json()
    runs = client.get("/api/agent/runs").json()["runs"]
    page = client.get("/api/projects/pailpal").json()["actions"][0]

    assert action["risk"] == "auto"
    assert overview["totals"]["awaiting_approval"] == 1
    assert [i["ref"]["id"] for i in overview["attention"] if i["kind"] == "approval_waiting"] == [action["id"]]
    assert listed["risk"] == "approval" and page["risk"] == "approval"
    assert [a["id"] for a in brief["approval_queue"]] == [action["id"]]
    assert runs[0]["actions_waiting"] == 1


def test_owners_own_actions_are_not_caught_by_propose_mode(client):
    client.post("/api/actions", json={"project": "pailpal", "title": "Mine", "author": "owner"})
    client.patch("/api/projects/pailpal", json={"agent_mode": "propose"})

    assert client.get("/api/overview").json()["totals"]["awaiting_approval"] == 0
    assert client.get("/api/actions").json()["actions"][0]["risk"] == "auto"


# ---- the brief is small enough to read ----

def many_projects(test_client, count: int = 150) -> None:
    for n in range(count):
        kind, status = ("oss", "live") if n % 3 else ("site", "paused")
        made = test_client.post("/api/projects", json={"name": f"Repo {n}", "slug": f"repo-{n}", "kind": kind,
                                                       "status": status, "priority": 4 + n % 2,
                                                       "description": "Words about it. " * 20})
        assert made.status_code == 201
        for i in range(3):
            test_client.post("/api/experiments", json={"project": f"repo-{n}", "title": f"Idea {i}",
                                                       "hypothesis": "Because. " * 30, "change": "Do it. " * 30})


def test_the_default_brief_is_compact(client):
    many_projects(client)

    response = client.get("/api/agent/brief")
    brief = response.json()
    full = client.get("/api/agent/brief?full=true")

    assert len(response.content) < 60_000 < len(full.content)
    assert [p["slug"] for p in brief["projects"]][0] == "pailpal"            # priority 1 first
    assert 0 < len(brief["projects"]) <= brief["scope"]["limit"] == 12
    assert all(p["status"] in ("live", "building") and p["agent_mode"] != "off" for p in brief["projects"])
    assert all(o["status"] != "paused" for o in brief["others"]) and len(brief["skipped"]["paused"]) == 50
    assert (len(brief["projects"]) + len(brief["others"]) + len(brief["skipped"]["paused"])
            == len(full.json()["projects"]))
    assert set(brief["others"][0]) == {"slug", "kind", "status", "priority", "health", "gaps", "tasks", "ideas"}
    assert brief["scope"]["form"] == "compact" and brief["scope"]["one_project"] == "/api/agent/brief?project={slug}"
    pailpal = brief["projects"][0]
    assert pailpal["more"] == "/api/agent/brief?project=pailpal"
    assert [i["title"] for i in pailpal["top_ideas"]] == ["Council landing pages", "Email digest"]
    assert "hypothesis" not in pailpal["top_ideas"][0] and pailpal["ideas"] == 2
    assert set(pailpal["gaps_not_checked"]) >= {"sitemap", "analytics"} and pailpal["gaps_missing"] == []
    assert all(set(p) == {"key", "label", "group", "auto"} for p in brief["patterns"])


def test_switched_off_projects_are_named_but_not_briefed(client):
    client.patch("/api/projects/minigame", json={"agent_mode": "off"})

    brief = client.get("/api/agent/brief").json()

    assert brief["skipped"] == {"paused": [], "agent_off": ["minigame"]}
    assert "minigame" not in [p["slug"] for p in brief["projects"]] + [o["slug"] for o in brief["others"]]


def test_the_brief_can_be_asked_for_one_project_or_a_slice(client):
    many_projects(client, 12)

    one = client.get("/api/agent/brief?project=repo-0").json()
    slice_ = client.get("/api/agent/brief?kind=oss&status=live&limit=3").json()
    top = client.get("/api/agent/brief?priority=1").json()

    assert [p["slug"] for p in one["projects"]] == ["repo-0"] and one["others"] == []
    assert len(one["projects"][0]["experiments"]) == 3            # a paused project is still given in full when asked for
    assert one["projects"][0]["experiments"][0]["hypothesis"].startswith("Because.")
    assert one["patterns"] and all(p["how"] is not None and "site" in p["applies_to"] for p in one["patterns"])
    assert one["rules"]["needs_approval"] and one["rules"]["rule_book"] == "GET /api/agent/rules"
    assert len(slice_["projects"]) == 3 and all(p["kind"] == "oss" for p in slice_["projects"])
    assert all(o["kind"] == "oss" and o["status"] == "live" for o in slice_["others"])
    assert [p["slug"] for p in top["projects"]] == ["pailpal"] and top["others"] == []
    waiting = propose(client)
    assert [a["id"] for a in client.get("/api/agent/brief?project=pailpal").json()["approval_queue"]] == [waiting["id"]]
    assert client.get("/api/agent/brief?project=minigame").json()["approval_queue"] == []
    assert client.get("/api/agent/brief?project=nope").status_code == 404
    assert client.get("/api/agent/brief?limit=0").status_code == 422
    assert client.get("/api/agent/brief?status=sleeping").status_code == 422


# ---- one rule set ----

def approval_headings() -> list[str]:
    """The bold lead of each bullet under "What always waits for the owner" in docs/GROWTH.md."""
    text = (ROOT / "docs" / "GROWTH.md").read_text()
    section = text.split("## What always waits for the owner", 1)[1].split("\n## ", 1)[0]
    import re
    return [m.rstrip(".:,") for m in re.findall(r"^- \*\*(.+?)\*\*", section, flags=re.M)]


def test_the_rules_in_the_brief_carry_the_whole_approval_list(client):
    rules = client.get("/api/agent/rules").json()
    listed = " | ".join(rules["needs_approval"]).lower()
    headings = approval_headings()

    assert len(headings) >= 9
    assert [h for h in headings if h.lower() not in listed] == []
    assert "prices" in rules["summary"].lower() and "delet" in rules["summary"].lower()
    assert any("RUNBOOK" in line and "alters existing tables" in line for line in rules["deploys"])
    assert rules["rule_book"].startswith("# Growth agent: operating rules")
    compact = client.get("/api/agent/brief").json()["rules"]
    assert compact == {**rules, "rule_book": "GET /api/agent/rules"}        # the book itself by reference
    assert client.get("/api/agent/brief?full=true").json()["rules"] == rules


# ---- Discord ----

@pytest.fixture
def discord(monkeypatch):
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(json.loads(request.content))
        return httpx.Response(204)

    monkeypatch.setattr(config, "DISCORD_WEBHOOK", "https://discord.com/api/webhooks/1/token")
    net.set_transport(httpx.MockTransport(handler))
    yield posts
    net.set_transport(None)


def test_a_finished_run_and_a_new_approval_are_posted_to_discord(client, discord):
    run = client.post("/api/agent/runs", json={"engine": "claude"}).json()
    propose(client, run_id=run["id"])
    client.post("/api/actions", json={"project": "pailpal", "title": "Fix sitemap", "status": "done", "run_id": run["id"]})
    client.patch(f"/api/agent/runs/{run['id']}", json={"summary": "Halfway"})

    client.patch(f"/api/agent/runs/{run['id']}", json={"ok": True, "summary": "Fixed the sitemap.\nOne post is waiting."})

    assert len(discord) == 2
    assert "Waiting for approval" in discord[0]["content"] and "Post to Show HN" in discord[0]["content"]
    assert "PailPal" in discord[0]["content"]
    assert f"run {run['id']} finished" in discord[1]["content"] and "Fixed the sitemap." in discord[1]["content"]
    assert "1 done" in discord[1]["content"] and "1 waiting" in discord[1]["content"]
    assert all(post["allowed_mentions"] == {"parse": []} and len(post["content"]) <= 1900 for post in discord)


def test_nothing_is_posted_without_a_webhook_and_a_failed_post_is_not_an_error(client, monkeypatch):
    calls = []
    net.set_transport(httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500)))
    try:
        quiet = propose(client)
        monkeypatch.setattr(config, "DISCORD_WEBHOOK", "https://discord.com/api/webhooks/1/token")
        loud = client.post("/api/actions", json={"project": "pailpal", "title": "Email users", "risk": "approval"})
    finally:
        net.set_transport(None)

    assert quiet["status"] == "proposed" and loud.status_code == 201
    assert len(calls) == 1


# ---- week on week only compares complete, like-for-like weeks ----

from app import db  # noqa: E402
from app.logic.util import shift  # noqa: E402


def steady(days_ago: range, value: int = 100) -> dict:
    return {n: value for n in days_ago}


def row(test_client, slug: str) -> dict:
    return next(p for p in test_client.get("/api/overview").json()["projects"] if p["slug"] == slug)


def test_a_feed_outage_is_not_a_traffic_drop(client):
    put_traffic(client, "pailpal.example", steady(range(6, 40)))             # steady, but nothing for 5 days

    overview = client.get("/api/overview").json()
    pailpal = next(p for p in overview["projects"] if p["slug"] == "pailpal")

    assert overview["as_of"] == shift(db.today(), -3)
    assert (pailpal["visitors_7d"], pailpal["visitors_prev_7d"]) == (400, 700)
    assert pailpal["visitors_change_pct"] is None
    assert pailpal["traffic_days"] == {"week": 4, "previous_week": 7, "comparable": False}
    assert not [i for i in overview["attention"] if i["kind"] == "traffic_drop"]
    assert not [r for r in pailpal["health"]["reasons"] if "Visitors are down" in r]
    assert overview["totals"]["visitors_change_pct"] is None


def test_a_missing_day_file_is_not_a_drop_but_a_quiet_day_is(client):
    put_traffic(client, "pailpal.example", {n: 100 for n in range(1, 15) if n != 3})       # one day missing for everyone
    put_traffic(client, "minigame.example.com", {**steady(range(8, 15), 100), 1: 50, 2: 50, 4: 50})

    unsure = row(client, "pailpal")
    put_traffic(client, "pailpal.app", {3: 1})        # the feed did report that day: the others had no visitors
    sure, dropped = row(client, "pailpal"), row(client, "minigame")
    attention = client.get("/api/overview").json()["attention"]

    assert unsure["visitors_change_pct"] is None and unsure["traffic_days"]["week"] == 6
    assert sure["traffic_days"] == {"week": 7, "previous_week": 7, "comparable": True}
    assert sure["visitors_change_pct"] == -14.1                              # 601 against 700: a real quiet day
    assert dropped["visitors_change_pct"] == -78.6                          # 150 against 700: days with no row count as 0
    assert [i["project"] for i in attention if i["kind"] == "traffic_drop"] == ["minigame"]


def test_a_project_first_measured_this_fortnight_is_left_out_of_the_comparison(client):
    put_traffic(client, "pailpal.example", steady(range(1, 15)))
    put_traffic(client, "minigame.example.com", steady(range(1, 6), 500))    # numbers began 5 days ago

    overview = client.get("/api/overview").json()
    totals = overview["totals"]
    minigame = next(p for p in overview["projects"] if p["slug"] == "minigame")
    momentum = {m["project"]: m for m in client.get("/api/growth").json()["momentum"]}

    assert minigame["visitors_change_pct"] is None and minigame["traffic_days"]["comparable"] is False
    assert (totals["visitors_7d"], totals["visitors_prev_7d"]) == (3200, 700)
    assert totals["visitors_change_pct"] == 0.0                              # 700 against 700: pailpal only
    assert totals["visitors_compared"] == {"projects": 1, "week": 700, "previous_week": 700}
    assert momentum["minigame"]["direction"] == "new" and momentum["pailpal"]["direction"] == "flat"


def test_a_source_that_lags_a_day_does_not_cut_the_others_short(client):
    put_traffic(client, "pailpal.example", steady(range(2, 20)), source="edge")          # the 07:15 file is not in yet
    put_traffic(client, "minigame.example.com", steady(range(1, 20)), source="posthog")  # PostHog already has yesterday

    overview = client.get("/api/overview").json()
    rows = {p["slug"]: p for p in overview["projects"]}

    assert overview["as_of"] == shift(db.today(), -1)
    assert rows["minigame"]["visitors_change_pct"] == 0.0
    assert rows["pailpal"]["visitors_change_pct"] is None and rows["pailpal"]["traffic_days"]["week"] == 6


def test_a_switch_to_posthog_is_one_clean_break_not_a_mix(client):
    put_traffic(client, "minigame.example.com", steady(range(1, 20), 14), source="edge")
    put_traffic(client, "minigame.example.com", {4: 2, 2: 3}, source="posthog")          # PostHog began 4 days ago
    conn_rows = sql(client, "SELECT day, source FROM host_metrics WHERE host = 'minigame.example.com' AND day = ?",
                    (shift(db.today(), -3),))

    minigame = row(client, "minigame")
    series = client.get("/api/projects/minigame/metrics?days=10").json()

    assert conn_rows[0]["source"] == "edge"                                  # the edge row for day 3 is still stored
    assert minigame["visitors_series"][-6:] == [14, 14, 2, None, 3, None]    # ... but not read after the switch
    assert minigame["visitors_source"] == "mixed" and minigame["visitors_change_pct"] is None
    assert series["series"]["visitors"][-7:-1] == [14, 14, 2, None, 3, None]


def test_the_source_of_the_visitor_numbers_is_given(client):
    put_traffic(client, "pailpal.example", steady(range(1, 20)), source="posthog")
    put_traffic(client, "minigame.example.com", steady(range(1, 20)), source="edge")

    rows = {p["slug"]: p for p in client.get("/api/overview").json()["projects"]}

    assert rows["pailpal"]["visitors_source"] == "posthog" and rows["minigame"]["visitors_source"] == "edge"
    assert rows["someday"]["visitors_source"] is None
    assert client.get("/api/projects/pailpal").json()["summary"]["visitors_source"] == "posthog"


# ---- revenue ----

def test_revenue_windows_end_on_the_last_complete_day(client):
    for ago in range(1, 41):
        client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 10,
                                                             "day": shift(db.today(), -ago)})

    pailpal = row(client, "pailpal")
    review = client.get("/api/review/weekly").json()
    week = next(p for p in review["projects"] if p["project"] == "pailpal")

    assert pailpal["revenue_30d"] == 300.0
    assert week["revenue_7d"] == 70.0 and review["totals"]["revenue_7d"] == 70.0


def test_revenue_that_was_never_recorded_is_unknown_not_zero(client):
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_missing', ?)", ('["PostHog", "AdSense", "Stripe"]',))
    client.patch("/api/projects/pailpal", json={"north_star": "Monthly revenue", "north_star_target": 450})
    goal = client.post("/api/goals", json={"project": "pailpal", "title": "450 a month", "metric": "revenue_30d",
                                           "baseline": 259.2, "target": 450}).json()

    overview = client.get("/api/overview").json()
    pailpal = next(p for p in overview["projects"] if p["slug"] == "pailpal")
    review = client.get("/api/review/weekly").json()
    saved = client.post("/api/review/weekly", json={"text": "Quiet."}).json()

    assert pailpal["revenue_30d"] is None
    assert pailpal["north_star_current"] is None and pailpal["north_star_progress"] is None
    assert (goal["current"], goal["progress"]) == (None, None)
    assert overview["totals"]["revenue_30d"] is None
    assert overview["totals"]["revenue_not_connected"] == ["AdSense", "Stripe"]
    assert review["totals"]["revenue_7d"] is None and "Revenue: not recorded" in saved["body"]
    assert client.get("/api/projects/pailpal").json()["summary"]["revenue_30d"] is None


def test_a_project_with_revenue_points_reads_zero_when_the_month_was_empty(client):
    client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 5,
                                                         "day": shift(db.today(), -60)})

    overview = client.get("/api/overview").json()
    pailpal = next(p for p in overview["projects"] if p["slug"] == "pailpal")

    assert pailpal["revenue_30d"] == 0 and overview["totals"]["revenue_30d"] == 0


# ---- charts stop at the last complete day ----

def test_a_projects_traffic_series_leaves_out_today(client):
    put_traffic(client, "pailpal.example", {0: 120, 1: 570, 2: 625})
    put_traffic(client, "pailpal.example", {0: 120, 1: 570}, metric="views")
    client.post("/api/projects/pailpal/metrics", json={"metric": "stars", "value": 7})

    series = client.get("/api/projects/pailpal/metrics?days=5").json()

    assert series["dates"][-1] == db.today() and series["as_of"] == shift(db.today(), -1)
    assert series["series"]["visitors"] == [None, None, 625, 570, None]
    assert series["series"]["views"][-2:] == [570, None]
    assert series["hosts"]["pailpal.example"]["visitors"][-2:] == [570, None]
    assert series["series"]["stars"][-1] == 7                               # a count, not a running total: today is fine


# ---- costs ----

def test_costs_with_no_amount_are_not_a_total_of_nothing(empty):
    empty.post("/api/projects", json={"name": "Labs", "slug": "labs"})
    empty.post("/api/costs", json={"project": "labs", "item": "labs.example domain", "amount_gbp": 0, "period": "year"})

    before = empty.get("/api/overview").json()
    empty.post("/api/costs", json={"project": "labs", "item": "Hosting", "amount_gbp": 6, "period": "month"})
    after = empty.get("/api/overview").json()

    assert before["totals"]["monthly_cost"] is None and before["totals"]["costs_without_amount"] == 1
    assert before["projects"][0]["monthly_cost"] is None
    assert after["totals"]["monthly_cost"] == 6.0 and after["totals"]["costs_without_amount"] == 1
    assert after["projects"][0]["monthly_cost"] == 6.0


# ---- not measured ----

def test_a_project_marked_as_not_to_be_measured_is_not_nagged(client):
    before = client.get("/api/overview").json()
    client.patch("/api/projects/minigame/patterns/analytics", json={"manual_state": "na", "note": "Gated: no analytics"})
    after = client.get("/api/overview").json()
    minigame = next(p for p in after["projects"] if p["slug"] == "minigame")
    spots = client.get("/api/growth").json()["blind_spots"]["no_analytics"]

    assert "minigame" in [i["project"] for i in before["attention"] if i["kind"] == "not_measured"]
    assert "minigame" not in [i["project"] for i in after["attention"] if i["kind"] == "not_measured"]
    assert minigame["measured"] is None and "minigame" not in [s["project"] for s in spots]


def test_google_analytics_only_sites_are_told_the_truth(client):
    sql(client, "UPDATE patterns SET auto_state = 'yes', evidence = 'Google Analytics' WHERE key = 'analytics' "
                "AND project_id = (SELECT id FROM projects WHERE slug = 'minigame')")

    item = next(i for i in client.get("/api/overview").json()["attention"]
                if i["kind"] == "not_measured" and i["project"] == "minigame")

    assert "Google Analytics" in item["detail"] and "cannot be read here" in item["detail"]
    assert "under Sources" not in item["detail"]


# ---- the Mac sync ----

MAC = {"repos": [{"path": "/Users/owner/dev/pailpal", "name": "pailpal", "remote": "git@github.com:example-user/pailpal.git",
                  "last_commit": "2026-11-19T10:00:00Z", "commits_7d": 4, "commits_30d": 9}]}


def test_the_mac_sync_is_listed_and_goes_stale(client):
    never = client.get("/api/sources").json()
    client.post("/api/ingest/mac", json=MAC)
    fresh = client.get("/api/sources").json()
    sql(client, "UPDATE settings SET value = ? WHERE key = 'mac_last_sync'", ('"%sT06:00:00Z"' % shift(db.today(), -3),))
    stale = client.get("/api/sources").json()

    def missing(body):
        return [n["key"] for n in body["not_connected"]]

    assert never["mac_sync"]["last_sync"] is None and "mac_sync" in missing(never)
    assert "sync/mac_sync.py" in next(n for n in never["not_connected"] if n["key"] == "mac_sync")["command"]
    assert fresh["mac_sync"]["stale"] is False and "mac_sync" not in missing(fresh)
    assert stale["mac_sync"]["stale"] is True and "mac_sync" in missing(stale)


def test_commit_age_is_not_judged_from_a_stale_mac_sync(client):
    old = {"repos": [{**MAC["repos"][0], "last_commit": "%sT10:00:00Z" % shift(db.today(), -42)}]}
    client.post("/api/ingest/mac", json=old)
    fresh = row(client, "pailpal")
    sql(client, "UPDATE settings SET value = ? WHERE key = 'mac_last_sync'", ('"%sT06:00:00Z"' % shift(db.today(), -30),))
    stale = row(client, "pailpal")

    assert fresh["days_since_push"] == 42 and any("No commits for 42 days" in r for r in fresh["health"]["reasons"])
    assert stale["last_push"] == fresh["last_push"] and stale["days_since_push"] is None
    assert not any("No commits" in r for r in stale["health"]["reasons"])


def test_a_local_repo_feeds_every_project_that_shares_it(client):
    client.post("/api/projects", json={"name": "PailPal (international)", "slug": "pailpal-world",
                                       "local_path": "~/dev/pailpal"})

    result = client.post("/api/ingest/mac", json=MAC).json()
    rows = {p["slug"]: p for p in client.get("/api/overview").json()["projects"]}

    assert {m["project"] for m in result["matched"]} == {"pailpal", "pailpal-world"}
    assert rows["pailpal"]["last_push"] == rows["pailpal-world"]["last_push"] == "2026-11-19T10:00:00Z"
    assert result["repos"] == {"matched": 1, "discovered": 0}


# ---- patterns ----

def test_money_patterns_follow_the_revenue_model(client):
    grid = client.get("/api/patterns").json()
    assert "adsense" in {p["key"] for p in grid["patterns"]}                # built-in keys join the seeded catalogue
    client.post("/api/projects", json={"name": "Paid", "slug": "paid", "kind": "product", "revenue_model": "subscriptions"})
    sql(client, "UPDATE patterns SET auto_state = 'yes' WHERE key = 'ads_txt' "
                "AND project_id = (SELECT id FROM projects WHERE slug = 'paid')")

    cells = {p["slug"]: p["cells"] for p in client.get("/api/patterns").json()["projects"]}
    page = {p["key"]: p["state"] for p in client.get("/api/projects/pailpal").json()["patterns"]}

    assert cells["pailpal"]["stripe"]["state"] == "na" and cells["pailpal"]["pricing_page"]["state"] == "na"
    assert cells["pailpal"]["adsense"]["state"] == "unknown"              # ads is its model
    assert cells["paid"]["adsense"]["state"] == "na" and cells["paid"]["stripe"]["state"] == "unknown"
    assert cells["paid"]["ads_txt"]["state"] == "yes"                        # what the audit found is still shown
    assert cells["minigame"]["adsense"]["state"] == "unknown"                # no model chosen yet: everything applies
    assert page["stripe"] == "na"


def test_pattern_gaps_put_confirmed_gaps_first(client):
    sql(client, "UPDATE patterns SET auto_state = 'no' WHERE key = 'sitemap' "
                "AND project_id = (SELECT id FROM projects WHERE slug = 'minigame')")

    gaps = client.get("/api/growth").json()["pattern_gaps"]

    assert gaps[0]["key"] == "sitemap" and (gaps[0]["no"], gaps[0]["unknown"]) == (1, 1)
    assert [g["no"] for g in gaps] == sorted((g["no"] for g in gaps), reverse=True)


# ---- the inbox's Move ----

def discovered(test_client, kind: str, key: str) -> int:
    conn = db.connect(test_client.app.state.db_path)
    db.discover(conn, kind, key, key, {})
    conn.commit()
    found = conn.execute("SELECT id FROM discovered WHERE kind = ? AND key = ?", (kind, key)).fetchone()["id"]
    conn.close()
    return found


def test_a_filed_host_can_be_moved_to_another_project(client):
    item = discovered(client, "host", "gamma.example.com")
    client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"})

    moved = client.post(f"/api/inbox/{item}/assign", json={"project": "pailpal"})
    hosts = {p["slug"]: p["hosts"] for p in client.get("/api/projects").json()["projects"]}

    assert moved.status_code == 200 and moved.json()["item"]["project"] == "pailpal"
    assert moved.json()["item"]["state"] == "assigned"
    assert "gamma.example.com" in hosts["pailpal"] and "gamma.example.com" not in hosts["minigame"]
    assert hosts["minigame"] == ["minigame.example.com"]


def test_a_host_another_project_owns_is_still_not_taken_by_a_new_item(client):
    item = discovered(client, "host", "pailpal.example")          # found again, but pailpal already has it

    taken = client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"})

    assert taken.status_code == 409 and "already belongs" in taken.json()["detail"]


def test_moving_a_repo_takes_it_and_its_stars_away_from_the_old_project(client):
    item = discovered(client, "repo", "example-user/widget")
    client.post(f"/api/inbox/{item}/assign", json={"project": "minigame"})
    client.post("/api/projects/minigame/metrics", json={"metric": "open_issues", "value": 2})
    sql(client, "INSERT INTO project_metrics(project_id, day, metric, value, source) "
                "SELECT id, ?, 'stars', 40, 'github' FROM projects WHERE slug = 'minigame'", (db.today(),))

    moved = client.post(f"/api/inbox/{item}/assign", json={"project": "someday"})
    overview = client.get("/api/overview").json()
    rows = {p["slug"]: p for p in overview["projects"]}

    assert moved.status_code == 200
    assert (rows["minigame"]["repo"], rows["someday"]["repo"]) == ("", "example-user/widget")
    assert rows["minigame"]["stars"] is None and overview["totals"]["stars"] == 0
    assert client.get("/api/projects/minigame/metrics?days=2").json()["series"]["open_issues"][-1] == 2   # hand-typed: kept


def test_changing_a_projects_repo_drops_the_old_repos_numbers(client):
    sql(client, "INSERT INTO project_metrics(project_id, day, metric, value, source) "
                "SELECT id, ?, 'stars', 120, 'github' FROM projects WHERE slug = 'chat-ledger'", (db.today(),))

    same = client.patch("/api/projects/chat-ledger", json={"repo": "example-user/chat-ledger"})
    kept = row(client, "chat-ledger")["stars"]
    client.patch("/api/projects/chat-ledger", json={"repo": "example-user/something-else"})

    assert same.status_code == 200 and kept == 120                 # the same repository written another way
    assert row(client, "chat-ledger")["stars"] is None


# ---- a goal's number can be recorded from the goal ----

def test_a_goals_current_value_can_be_recorded(client):
    goal = client.post("/api/goals", json={"project": "pailpal", "title": "First ten customers",
                                           "metric": "Paying customers", "target": 10}).json()

    recorded = client.post(f"/api/goals/{goal['id']}/value", json={"value": 3})
    listed = next(g for g in client.get("/api/goals?project=pailpal").json()["items"] if g["id"] == goal["id"])
    series = client.get("/api/projects/pailpal/metrics?days=1").json()

    assert (goal["current"], goal["recordable"]) == (None, True)
    assert recorded.status_code == 201 and (recorded.json()["current"], recorded.json()["progress"]) == (3, 0.3)
    assert listed["current"] == 3
    assert series["series"]["paying_customers"] == [3] and series["sources"]["paying_customers"] == "manual"


def test_a_goal_whose_number_is_worked_out_or_missing_cannot_be_typed(client):
    worked_out = client.get("/api/goals?project=pailpal").json()["items"][0]            # metric visitors_30d
    no_metric = client.post("/api/goals", json={"project": "pailpal", "title": "Be findable"}).json()
    no_project = client.post("/api/goals", json={"title": "Portfolio", "metric": "Subscribers"}).json()

    answers = [client.post(f"/api/goals/{g['id']}/value", json={"value": 1}) for g in (worked_out, no_metric, no_project)]

    assert [a.status_code for a in answers] == [422, 422, 422]
    assert "worked out" in answers[0].json()["detail"]
    assert [g["recordable"] for g in (worked_out, no_metric, no_project)] == [False, False, False]
    assert client.post("/api/goals/9999/value", json={"value": 1}).status_code == 404


# ---- the seed ----

def test_portfolio_tasks_are_seeded_once(tmp_path):
    from fastapi.testclient import TestClient

    from test_api_support import SEED_GROWTH, make_app, write_seed
    growth = {**SEED_GROWTH, "portfolio": {"tasks": [
        {"title": "Enter the domain renewals", "detail": "Question 12", "kind": "ops", "lane": "now", "owner": "owner"},
        {"title": ""}, "nonsense"]}}
    write_seed(tmp_path / "seed", growth=growth)

    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as first:
        seeded = [t for t in first.get("/api/tasks").json()["items"] if t["project"] is None]
        first.delete(f"/api/tasks/{seeded[0]['id']}")
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as restarted:
        after = [t for t in restarted.get("/api/tasks").json()["items"] if t["project"] is None]

    assert [(t["title"], t["lane"], t["owner"]) for t in seeded] == [("Enter the domain renewals", "now", "owner")]
    assert after == []                                    # a task the owner deleted does not come back


def test_the_demo_seed_has_no_filler_goals_and_its_portfolio_tasks_are_the_owners():
    growth = json.loads((ROOT / "demo" / "growth.json").read_text())
    titles = [g["title"] for entry in growth["projects"].values() for g in entry.get("goals") or []]
    repeated = {t for t in titles if titles.count(t) > 5}

    assert repeated == set() and not [t for t in titles if t.startswith("No growth goal")]
    assert len(growth["portfolio"]["tasks"]) >= 1
    assert all(t["owner"] == "owner" and len(t["title"]) <= 300 for t in growth["portfolio"]["tasks"])
