"""The till and demand endpoints, the project page's till, and both in the Monday summary."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect  # noqa: E402,F401

from app import config  # noqa: E402
from app.logic import demand, tills  # noqa: E402

FOUND = {
    "pailpal": {"state": "ok", "checked_at": "2026-11-22T06:00:00Z", "since": "2026-11-21T06:00:00Z",
                  "last_ok_at": "2026-11-22T06:00:00Z", "attempts": 1,
                  "checks": [{"name": "Pricing page and its upgrade button", "method": "GET", "ok": True, "closed": False,
                              "status": 200, "ms": 300, "detail": "answered 200",
                              "url": "https://www.pailpal.example/pricing"}]},
    "shedwise": {"state": "broken", "checked_at": "2026-11-22T06:00:00Z", "since": "2026-11-22T06:00:00Z",
               "last_ok_at": None, "attempts": 2,
               "checks": [{"name": "Stripe webhook refuses an unsigned event", "method": "POST", "ok": False,
                           "closed": False, "status": 503, "ms": 6, "detail": "answered 503, expected 400",
                           "url": "https://shedwise.example/api/webhooks/stripe"}]},
}
LIST = {"week": demand.week_of(), "built_at": "2026-11-23T00:30:00Z", "window": {"from": "2026-11-16", "to": "2026-11-23"},
        "searches": 50, "candidates": 4, "shortlisted": 4, "drafted_by": "claude-sonnet", "problems": [],
        "items": [{"id": "301", "url": "https://news.ycombinator.com/item?id=301", "kind": "story",
                   "title": "Ask HN: Are you sick of buying domains", "story_title": "", "text": "…",
                   "product": "namenursery", "product_name": "Name Nursery", "reason": "Asks about unused domains",
                   "reply": "Let most of them lapse.", "mentions_product": False, "matched": "domain names",
                   "score": 6}]}


def store(test_client, key, value):
    conn = connect(test_client)
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, json.dumps(value)))
    conn.commit()
    conn.close()


def test_the_tills_before_the_first_walk_are_all_unchecked(client):
    # Act
    view = client.get("/api/tills").json()

    # Assert
    assert [p["slug"] for p in view["products"]] == [e["slug"] for e in tills.CATALOGUE]
    assert view["counts"] == {"ok": 0, "closed": 0, "broken": 0, "unchecked": 8}
    assert view["checked_at"] is None and view["every_hours"] == 24
    pailpal = view["products"][0]
    assert (pailpal["project_name"], pailpal["state_word"]) == ("PailPal", "Not checked yet")
    assert pailpal["checks"][2]["expects"] == "the POST is refused with 404 saying “Subscription not found”"


def test_what_the_last_walk_found_is_served_per_product_and_on_the_project_page(client):
    # Arrange
    store(client, tills.STATE_KEY, FOUND)

    # Act
    view = client.get("/api/tills").json()
    shedwise = client.get("/api/tills/shedwise").json()
    page = client.get("/api/projects/pailpal").json()

    # Assert
    assert view["counts"] == {"ok": 1, "closed": 0, "broken": 1, "unchecked": 6}
    assert view["checked_at"] == "2026-11-22T06:00:00Z"
    assert shedwise["state"] == "broken" and shedwise["problems"][0].startswith(
        "Stripe webhook refuses an unsigned event: answered 503, expected 400 (503 means")
    assert [c["ok"] for c in shedwise["checks"]] == [None, None, False]     # the other two were not in this run
    assert page["till"]["state"] == "ok" and page["till"]["checks"][0]["status"] == 200


def test_a_project_without_a_till_says_so(client):
    assert client.get("/api/projects/minigame").json()["till"] is None
    assert client.get("/api/tills/minigame").status_code == 404


def test_the_demand_list_is_served_with_what_is_searched_for(client):
    # Arrange
    store(client, demand.SETTING, [LIST])

    # Act
    view = client.get("/api/demand").json()

    # Assert
    assert view["current"]["items"][0]["product_name"] == "Name Nursery"
    assert view["earlier"] == [] and view["this_week"] == demand.week_of()
    assert [t["slug"] for t in view["topics"]] == ["catchment-compass", "termtally", "pailpal", "kerbkeeper",
                                                   "answer-audit", "namenursery"]


def test_searching_again_replaces_this_weeks_list(client, monkeypatch):
    # Arrange: a fake Hacker News and a fake model
    from app.collectors import demand as collector

    def fake_make(conn, force=False):
        made = demand.build(conn, lambda url: (200, b'{"hits": []}'), force=force, drafter=lambda s: ([], "m", []))
        return made

    monkeypatch.setattr(collector, "make", fake_make)
    store(client, demand.SETTING, [LIST])

    # Act
    monkeypatch.setattr(config, "ACCESS_TOKEN", "operator")
    answer = client.post("/api/demand/refresh", headers={"Authorization": "Bearer operator"})

    # Assert
    assert answer.status_code == 200 and answer.json()["made"] is True
    assert answer.json()["current"]["items"] == [] and answer.json()["current"]["week"] == demand.week_of()


def test_searching_again_when_hacker_news_is_down_is_a_503(client, monkeypatch):
    # Arrange
    from app.collectors import common, demand as collector

    def down(conn, force=False):
        raise common.CollectorError("Hacker News search did not answer: “bin day”: 503")

    monkeypatch.setattr(collector, "make", down)

    # Act
    monkeypatch.setattr(config, "ACCESS_TOKEN", "operator")
    answer = client.post("/api/demand/refresh", headers={"Authorization": "Bearer operator"})

    # Assert
    assert answer.status_code == 503 and "did not answer" in answer.json()["detail"]


def test_the_monday_summary_carries_the_tills_and_the_demand_list(client):
    # Arrange
    store(client, tills.STATE_KEY, FOUND)
    store(client, demand.SETTING, [LIST])

    # Act
    text = client.post("/api/review/weekly/send").json()["text"]
    review = client.get("/api/review/weekly").json()

    # Assert
    assert ("Tills: 1 of 8 working; broken: Shedwise (Stripe webhook refuses an unsigned event: answered 503, "
            "expected 400") in text
    assert "Demand this week: 1 thread with a drafted reply (https://sideprojects.labs.example/#/demand)" in text
    assert "• Name Nursery: Ask HN: Are you sick of buying domains <https://news.ycombinator.com/item?id=301>" in text
    assert text.endswith("/#/growth") and len(text) <= 1900
    assert review["tills"]["counts"]["broken"] == 1 and review["demand"]["items"][0]["id"] == "301"


def test_a_long_demand_list_never_pushes_the_link_out_of_the_message(client):
    # Arrange: five threads with very long titles
    long = dict(LIST, items=[dict(LIST["items"][0], id=str(n), url=f"https://news.ycombinator.com/item?id={n}",
                                  title="T" * 400) for n in range(5)])
    store(client, demand.SETTING, [long])

    # Act
    text = client.post("/api/review/weekly/send").json()["text"]

    # Assert
    assert text.endswith("/#/growth") and len(text) <= 1900
    assert text.count("• Name Nursery:") == 5


def test_the_demand_list_never_shows_who_wrote_a_thread_even_from_a_list_kept_before(client):
    # Arrange: a list saved before 24 Nov 2026 kept the author
    old = {**LIST, "items": [{**LIST["items"][0], "author": "someone"}]}
    store(client, demand.SETTING, [old])

    # Act
    view = client.get("/api/demand").json()

    # Assert
    assert view["current"]["items"][0]["id"] == "301"
    assert "author" not in view["current"]["items"][0]
