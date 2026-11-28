"""Replay synthetic runner requests against the tracker API on a fresh database.

The fixture covers weekly scoring, storing and attaching each panel, and closing a seven-day test with the
tracker's measured figures. agent/tests/test_radar_contract.py exercises the runner against these routes.
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, sql  # noqa: E402,F401

from app import db  # noqa: E402
from app.logic import radar  # noqa: E402

CONSOLE = {"Sec-Fetch-Site": "same-origin"}
SCENARIO = json.loads((Path(__file__).resolve().parent / "fixtures" / "radar" / "runner_requests.json").read_text())
PAGE_HOST = "swaps.studio.example"


def requests(method: str, path_start: str) -> list[dict]:
    return [r for r in SCENARIO["requests"] if r["method"] == method and r["path"].startswith(path_start)]


def seed_signals(test_client) -> list[int]:
    conn = connect(test_client)
    ids = [radar.put_signal(conn, s["source"], s["key"], "x", s["title"], url=s["url"],
                            excerpt="I'd pay for this", count=s["count"], detail=s["detail"])[0]
           for s in SCENARIO["seeded_signals"]]
    conn.commit()
    conn.close()
    return ids


def replay_week(test_client) -> dict:
    """The weekly set and its panels from the fixture, returning opportunity IDs by key."""
    [weekly] = requests("PUT", "/api/demand/opportunities")
    written = test_client.put("/api/demand/opportunities", json=weekly["body"])
    assert written.status_code == 200, written.text
    ids = dict(zip([o["key"] for o in weekly["body"]["opportunities"]], written.json()["ids"]))
    for stored, attach in zip(requests("POST", "/api/panels"), requests("POST", "/api/demand/opportunities/")):
        made = test_client.post("/api/panels", json=stored["body"])
        assert made.status_code == 201, made.text
        key = stored["body"]["subject"].removeprefix("demand:")
        assert attach["body"].keys() == {"panel_id"}
        attached = test_client.post(f"/api/demand/opportunities/{ids[key]}/panel",
                                    json={**attach["body"], "panel_id": made.json()["id"]})
        assert attached.status_code == 200, attached.text
    return ids


def test_the_runners_weekly_set_keeps_its_score_parts_and_its_panels_attach(client):
    # Arrange
    assert seed_signals(client) == [1, 2, 3]            # the ids the fixture references

    # Act
    ids = replay_week(client)
    found = {o["key"]: o for o in client.get("/api/demand/opportunities").json()["opportunities"]}

    # Assert
    swaps = found["glaze-swap-dates"]
    said = {name: (part["said"] or {}).get("value") if part["measured"] else part["value"]
            for name, part in swaps["parts"].items()}
    assert said == {"demand": 4, "growth": None, "money": None, "weakness": 3, "test_cost": 5, "fit": 4}
    assert swaps["score"] > 0 and swaps["parts"]["money"]["measured"] == "keyword_planner"
    kilns = found["kiln-slot-alerts"]
    assert [kilns["parts"][p]["value"] for p in radar.PARTS] == [3, None, 4, None, 4, 0]
    for key in ids:
        assert found[key]["panel_id"] is not None and found[key]["panel"]["question"]
    assert sorted(s["id"] for s in swaps["signals"]) == [1, 2]


def test_the_runners_day_7_review_from_measured_figures_closes_the_test(client):
    # Arrange: the owner tests the opportunity; the page went live 7 days ago; the collectors counted it
    seed_signals(client)
    ids = replay_week(client)
    test = client.post(f"/api/demand/opportunities/{ids['glaze-swap-dates']}/test", json={},
                       headers=CONSOLE).json()
    today = date.fromisoformat(db.today())
    client.patch(f"/api/demand/tests/{test['id']}", headers=CONSOLE,
                 json={"page_url": f"https://{PAGE_HOST}/", "started_on": (today - timedelta(days=7)).isoformat()})
    assert len(SCENARIO["test_days"]) == 7
    start_day = today - timedelta(days=7)
    for offset, sample in enumerate(SCENARIO["test_days"]):
        day = (start_day + timedelta(days=offset)).isoformat()
        sql(client, "INSERT INTO host_metrics(host, day, metric, value, source) VALUES(?,?,?,?,?)",
            (PAGE_HOST, day, "visitors", sample["visits"], "posthog"))
        sql(client, "INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?)",
            (PAGE_HOST, day, "signup", sample["signups"]))
    [review_request] = requests("POST", "/api/demand/tests/")
    measured = client.get("/api/demand/tests").json()["tests"][0]["measured"]

    # Act
    reviewed = client.post(f"/api/demand/tests/{test['id']}/review", json=review_request["body"])

    # Assert
    assert (measured["visits"], measured["signups"]) == (review_request["body"]["visits"],
                                                         review_request["body"]["signups"])
    assert reviewed.status_code == 201, reviewed.text
    assert (reviewed.json()["status"], reviewed.json()["review"]["figures"]) == ("build", "measured")
    found = client.get(f"/api/demand/opportunities/{ids['glaze-swap-dates']}").json()
    assert found["state"] == "passed" and found["decided_by"] == "agent"
