"""The overview, the growth page and the weekly review, on a database with real-looking numbers."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, empty, put_traffic, sql  # noqa: E402,F401

from app import db  # noqa: E402
from app.logic import portfolio  # noqa: E402
from app.logic.util import shift  # noqa: E402


def probe(test_client, host, ok=True, cert_days=60, ms=120, error="", down_since=None, checks=((1, 1),)):
    """Record the latest status of a host and some raw checks: (hours ago, ok) pairs."""
    conn = connect(test_client)
    now = db.now()
    conn.execute("INSERT OR REPLACE INTO host_status(host, checked_at, ok, status_code, ms, error, cert_days, down_since) "
                 "VALUES(?,?,?,?,?,?,?,?)", (host, now, int(ok), 200 if ok else None, ms, error, cert_days, down_since))
    for days_ago, passed in checks:
        conn.execute("INSERT INTO probes(host, checked_at, ok, status_code, ms) VALUES(?,?,?,?,?)",
                     (host, shift(db.today(), -days_ago) + "T12:00:00Z", passed, 200 if passed else None, ms))
    conn.commit()
    conn.close()


def test_overview_of_an_empty_database(empty):
    overview = empty.get("/api/overview").json()

    assert overview["projects"] == [] and overview["attention"] == []
    assert overview["today"] == db.today() and overview["as_of"] == shift(db.today(), -1)
    assert len(overview["series_days"]) == 30 and overview["series_days"][-1] == overview["as_of"]
    assert overview["totals"] == {
        "projects": 0, "by_status": {"idea": 0, "building": 0, "live": 0, "paused": 0, "retired": 0},
        "visitors_7d": 0, "visitors_prev_7d": 0, "visitors_change_pct": None,
        "visitors_compared": {"projects": 0, "week": 0, "previous_week": 0}, "views_7d": 0,
        "revenue_30d": None, "revenue_not_connected": [],          # nothing recorded is unknown, not £0
        "monthly_cost": None, "costs_without_amount": 0, "stars": 0, "hosts": 0, "hosts_down": 0, "hosts_down_list": [], "open_tasks": 0,
        "overdue_tasks": 0, "awaiting_approval": 0, "inbox_new": 0}


def test_overview_totals_and_rows(client):
    # Arrange: pailpal has two hosts with traffic, revenue, stars and a probe; minigame's traffic halved.
    put_traffic(client, "pailpal.example", {**{n: 100 for n in range(1, 8)}, **{n: 80 for n in range(8, 15)}, 20: 50})
    put_traffic(client, "pailpal.app", {1: 10})
    put_traffic(client, "pailpal.example", {1: 400}, metric="views")
    put_traffic(client, "minigame.example.com", {2: 100, 9: 400, 25: 0})   # measured since before both weeks
    put_traffic(client, "minigame.example.com", {0: 9999})                 # today is not finished: not counted
    probe(client, "pailpal.example", checks=((1, 1), (2, 1), (3, 1), (4, 0)))
    client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 8.64, "day": shift(db.today(), -1)})
    client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 100, "day": shift(db.today(), -40)})
    client.post("/api/projects/chat-ledger/metrics", json={"metric": "stars", "value": 100, "day": shift(db.today(), -3)})
    client.post("/api/projects/chat-ledger/metrics", json={"metric": "stars", "value": 120})
    sql(client, "INSERT INTO settings(key, value) VALUES('repo_pushed', ?)",
        ('{"example-user/chat-ledger": "%sT08:00:00Z"}' % shift(db.today(), -5),))
    client.post("/api/tasks", json={"project": "pailpal", "title": "Late", "lane": "next", "due": shift(db.today(), -2)})

    # Act
    overview = client.get("/api/overview").json()
    rows = {p["slug"]: p for p in overview["projects"]}
    pailpal, minigame, oss = rows["pailpal"], rows["minigame"], rows["chat-ledger"]

    # Assert: totals
    totals = overview["totals"]
    assert (totals["projects"], totals["by_status"]["live"], totals["by_status"]["idea"]) == (4, 3, 1)
    assert (totals["visitors_7d"], totals["visitors_prev_7d"]) == (810, 960)
    assert totals["visitors_change_pct"] == -15.6
    assert totals["revenue_30d"] == 8.64 and totals["monthly_cost"] == 1.0 and totals["stars"] == 120
    assert (totals["hosts"], totals["hosts_down"], totals["open_tasks"], totals["overdue_tasks"]) == (1, 0, 2, 1)
    # Assert: one row has everything the table needs
    assert set(pailpal) == set(portfolio.OVERVIEW_FIELDS) | {"hosts", "health", "patterns"}
    assert (pailpal["visitors_7d"], pailpal["visitors_prev_7d"], pailpal["visitors_change_pct"]) == (710, 560, 26.8)
    assert pailpal["visitors_30d"] == 1320 and pailpal["views_7d"] == 400
    assert len(pailpal["visitors_series"]) == 30 and pailpal["visitors_series"][-1] == 110
    assert pailpal["visitors_series"][-20] == 50 and pailpal["visitors_series"][0] is None
    assert pailpal["primary_host"] == "pailpal.example" and pailpal["hosts"] == ["pailpal.example", "pailpal.app"]
    assert pailpal["uptime_7d"] == 75.0 and pailpal["response_ms"] == 120 and pailpal["cert_days"] == 60
    assert pailpal["revenue_30d"] == 8.64 and pailpal["monthly_cost"] == 1.0 and pailpal["measured"] is True
    assert (pailpal["open_tasks"], pailpal["overdue_tasks"]) == (2, 1)
    assert pailpal["next_task"]["title"] == "Submit the sitemap" and pailpal["next_task"]["lane"] == "now"
    assert pailpal["north_star"] == "visitors_30d" and pailpal["north_star_current"] == 1320
    assert pailpal["health"]["grade"] in ("good", "watch") and set(pailpal["health"]) == {"score", "grade", "reasons"}
    assert "Uptime was 75.0% over the last 7 days" in pailpal["health"]["reasons"]
    # Assert: the others
    assert (minigame["visitors_7d"], minigame["visitors_prev_7d"], minigame["visitors_change_pct"]) == (100, 400, -75.0)
    assert (oss["stars"], oss["days_since_push"], oss["measured"]) == (120, 5, None)
    assert oss["last_push"].startswith(shift(db.today(), -5))
    assert rows["someday"]["health"] == {"score": None, "grade": "unknown", "reasons": ["An idea: nothing to judge yet"]}


FROZEN_TODAY = "2026-10-15"     # pailpal's seeded domain renews on 2026-12-01: 47 days on, outside the 30-day window


def test_attention_collects_every_kind(client, monkeypatch):
    # Arrange: today frozen, so what renews within 30 days does not depend on the day the suite runs
    monkeypatch.setattr(db, "today", lambda: FROZEN_TODAY)
    put_traffic(client, "minigame.example.com", {**{n: 15 for n in range(1, 8)}, **{n: 60 for n in range(8, 15)}})  # down 75%
    probe(client, "pailpal.example", ok=False, error="timed out", down_since="2026-11-20T08:00:00Z", cert_days=5)
    client.post("/api/tasks", json={"project": "minigame", "title": "Late", "due": shift(db.today(), -3)})
    client.post("/api/costs", json={"project": "minigame", "item": "minigame.example.com", "amount_gbp": 10,
                                    "period": "year", "renews_on": shift(db.today(), 5)})
    client.post("/api/actions", json={"project": "minigame", "title": "Post on Reddit", "risk": "approval"})

    # Act
    overview = client.get("/api/overview").json()
    found = [(i["kind"], i["project"], i["severity"]) for i in overview["attention"]]

    # Assert
    assert overview["today"] == FROZEN_TODAY
    assert found[:5] == [
        ("host_down", "pailpal", "high"), ("cert_expiring", "pailpal", "high"),
        ("approval_waiting", "minigame", "medium"), ("traffic_drop", "minigame", "medium"),
        ("renewal", "minigame", "medium")]
    assert ("task_overdue", "minigame", "low") in found
    assert ("not_measured", "pailpal", "low") in found
    assert not [i for i in found if i[0] == "renewal" and i[1] == "pailpal"]     # 2026-12-01 is 47 days away
    assert overview["totals"]["hosts_down"] == 1 and overview["totals"]["hosts_down_list"] == ["pailpal.example"]
    assert overview["totals"]["awaiting_approval"] == 1
    pailpal = next(p for p in overview["projects"] if p["slug"] == "pailpal")
    assert pailpal["hosts_down"] == ["pailpal.example"] and pailpal["health"]["grade"] == "poor"
    assert pailpal["health"]["reasons"][0] == "pailpal.example is down"


@pytest.mark.parametrize("latest_days_ago, expected_days_ago", [
    (None, 1),      # no numbers at all: yesterday
    (0, 1),         # numbers for today (PostHog is live): still yesterday, the last complete day
    (1, 1),
    (2, 2),         # the daily update has not landed yet: do not call the gap a drop
    (3, 3),
    (9, 3),         # but stale numbers are not hidden for ever
])
def test_as_of_is_the_last_complete_day_with_numbers(client, latest_days_ago, expected_days_ago):
    if latest_days_ago is not None:
        put_traffic(client, "pailpal.example", {latest_days_ago: 10})

    overview = client.get("/api/overview").json()

    assert overview["as_of"] == shift(db.today(), -expected_days_ago)


# ---- growth ----

def test_growth_page(client):
    # Arrange
    put_traffic(client, "pailpal.example", {**{n: 100 for n in range(1, 8)}, **{n: 50 for n in range(8, 15)}})
    client.post("/api/experiments", json={"project": "minigame", "title": "Leaderboard", "status": "running",
                                          "impact": 9, "confidence": 9, "ease": 9, "metric": "signups",
                                          "min_count": 20, "read_on": shift(db.today(), 14)})
    client.post("/api/experiments", json={"project": "minigame", "title": "Share button", "impact": 10,
                                          "confidence": 10, "ease": 10})
    client.patch("/api/projects/pailpal", json={"revenue_model": ""})
    client.patch("/api/projects/minigame/patterns/sitemap", json={"manual_state": "yes"})

    # Act
    growth = client.get("/api/growth").json()

    # Assert
    assert set(growth) == {"today", "as_of", "ideas", "running", "momentum", "blind_spots", "pattern_gaps"}
    assert [(i["title"], i["score"], i["project"]) for i in growth["ideas"]] == [
        ("Share button", 1000, "minigame"), ("Council landing pages", 240, "pailpal"), ("Email digest", 180, "pailpal")]
    assert [e["title"] for e in growth["running"]] == ["Leaderboard"]
    assert growth["momentum"] == [{"project": "pailpal", "name": "PailPal", "visitors_7d": 700,
                                   "visitors_prev_7d": 350, "change": 350, "change_pct": 100.0, "direction": "up",
                                   "days": {"week": 7, "previous_week": 7}}]
    spots = growth["blind_spots"]
    assert [s["project"] for s in spots["no_analytics"]] == ["minigame"]
    assert [s["project"] for s in spots["traffic_no_revenue_model"]] == ["pailpal"]
    assert {s["project"] for s in spots["no_goal"]} == {"minigame", "chat-ledger"}
    assert {s["project"] for s in spots["no_north_star"]} == {"minigame", "chat-ledger"}
    gaps = {g["key"]: g for g in growth["pattern_gaps"]}
    assert gaps["launch_post"]["missing"] == 3 and gaps["launch_post"]["projects"] == ["pailpal", "chat-ledger", "minigame"]
    assert (gaps["sitemap"]["missing"], gaps["sitemap"]["have"], gaps["sitemap"]["projects"]) == (1, 1, ["pailpal"])
    assert growth["pattern_gaps"][0]["key"] == "launch_post"                 # most-missed first
    assert gaps["sitemap"]["how"] == "Serve /sitemap.xml"


# ---- weekly review ----

def test_weekly_review_numbers_and_what_was_done(client):
    # Arrange
    put_traffic(client, "pailpal.example", {**{n: 100 for n in range(1, 8)}, **{n: 50 for n in range(8, 15)}})
    client.post("/api/projects/pailpal/metrics", json={"metric": "revenue_gbp", "value": 6.5, "day": shift(db.today(), -2)})
    client.post("/api/projects/chat-ledger/metrics", json={"metric": "stars", "value": 100, "day": shift(db.today(), -8)})
    client.post("/api/projects/chat-ledger/metrics", json={"metric": "stars", "value": 112})
    task = client.get("/api/tasks?project=pailpal").json()["items"][0]
    client.patch(f"/api/tasks/{task['id']}", json={"lane": "done"})
    old = client.post("/api/tasks", json={"project": "pailpal", "title": "Long ago", "lane": "done"}).json()
    sql(client, "UPDATE tasks SET done_at = ? WHERE id = ?", (shift(db.today(), -30) + "T10:00:00Z", old["id"]))
    idea = client.get("/api/experiments?project=pailpal").json()["items"][0]
    client.patch(f"/api/experiments/{idea['id']}", json={"status": "done", "verdict": "win", "learnings": "Opens are high"})
    client.post("/api/actions", json={"project": "pailpal", "title": "Submitted to Bing", "status": "done"})
    client.post("/api/actions", json={"project": "pailpal", "title": "Still thinking"})

    # Act
    review = client.get("/api/review/weekly").json()
    pailpal = next(p for p in review["projects"] if p["project"] == "pailpal")
    oss = next(p for p in review["projects"] if p["project"] == "chat-ledger")

    # Assert
    assert review["week"] == {"from": shift(db.today(), -6), "to": db.today(), "traffic_as_of": shift(db.today(), -1),
                              "revenue_to": shift(db.today(), -1)}
    assert review["totals"] == {"visitors_7d": 700, "visitors_prev_7d": 350, "visitors_change_pct": 100.0,
                                "visitors_compared": {"projects": 1, "week": 700, "previous_week": 350},
                                "revenue_7d": 6.5, "tasks_done": 1, "experiments_ended": 1, "actions_done": 1}
    assert (pailpal["visitors_7d"], pailpal["revenue_7d"], pailpal["tasks_done"], pailpal["experiments_ended"],
            pailpal["actions_done"]) == (700, 6.5, 1, 1, 1)
    assert (oss["stars"], oss["stars_change"]) == (112, 12)
    assert [t["title"] for t in review["done"]["tasks"]] == ["Submit the sitemap"]
    assert [(e["title"], e["verdict"]) for e in review["done"]["experiments"]] == [("Email digest", "win")]
    assert [a["title"] for a in review["done"]["actions"]] == ["Submitted to Bing"]
    assert review["previous_reviews"] == []


def test_saving_the_review_keeps_owners_text_and_the_numbers_as_a_note(client):
    put_traffic(client, "pailpal.example", {1: 250})

    saved = client.post("/api/review/weekly", json={"text": "Good week. **Ship the digest next.**"})
    note = saved.json()
    notes = client.get("/api/notes").json()["items"]
    review = client.get("/api/review/weekly").json()

    assert saved.status_code == 201
    assert (note["kind"], note["author"], note["project_id"]) == ("review", "owner", None)
    assert note["title"] == f"Weekly review, {shift(db.today(), -6)} to {db.today()}"
    assert note["body"].startswith("Good week. **Ship the digest next.**\n\n---\n\n**Week ")
    assert "- Visitors: 250 (week before: 0)" in note["body"] and "| PailPal | 250 |" in note["body"]
    assert [n["id"] for n in notes if n["kind"] == "review"] == [note["id"]]
    assert [r["id"] for r in review["previous_reviews"]] == [note["id"]]


def test_a_review_can_be_saved_with_no_text_and_a_title(client):
    note = client.post("/api/review/weekly", json={"title": "Week 47"}).json()

    assert note["title"] == "Week 47" and note["body"].startswith("**Week ")
    assert client.post("/api/review/weekly", json={"words": "x"}).status_code == 422


def test_the_weekly_summary_is_built_and_not_sent_without_a_webhook(client):
    # Arrange: one action waiting for approval
    client.post("/api/actions", json={"project": "pailpal", "title": "Post to Show HN", "kind": "launch",
                                      "risk": "approval", "detail": "Draft"})

    # Act
    answer = client.post("/api/review/weekly/send").json()

    # Assert: tests blank the webhook, so nothing leaves the machine
    assert answer["sent"] is False
    assert answer["waiting"] == 1
    assert "Waiting for your approval: 1" in answer["text"] and "/#/growth" in answer["text"]
