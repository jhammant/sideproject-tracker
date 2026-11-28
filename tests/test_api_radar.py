"""The demand radar's API: the runner's weekly set and panels, the signals it reads, Test this / Dismiss / Watch,
the validation test's life to its day-7 review, the Keyword Planner import, the sources and the Monday line."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402

from test_api_support import client, connect, sql  # noqa: E402,F401

from app import db  # noqa: E402
from app.collectors import net  # noqa: E402
from app.logic import radar  # noqa: E402

CONSOLE = {"Sec-Fetch-Site": "same-origin"}
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "radar"


def garden(**extra):
    return {"key": "garden-waste-collection-dates", "name": "Garden waste collection dates",
            "who": "Households with a garden bin subscription", "summary": "Councils change the dates every spring.",
            "why_now": "Renewals open in February.", "keywords": ["garden waste collection"],
            "wiki_article": "Waste collection",
            "evidence": [{"title": "Search Console: garden waste collection dates", "url": "https://pailpal.example/"}],
            "parts": {"demand": {"value": 4, "evidence": "9,842 impressions in 30 days"},
                      "weakness": {"value": 3, "evidence": "council pages, PDFs"},
                      "test_cost": {"value": 5, "evidence": "a landing page and a search ad"},
                      "fit": {"value": 5, "evidence": "PailPal's audience"}}, **extra}


def parking(**extra):
    return {"key": "ev-charger-grants", "name": "EV charger grants for flats", "who": "Flat owners",
            "parts": {"demand": {"value": 2, "evidence": "GOV.UK guidance changed"}}, **extra}


def put(test_client, *opportunities, **body):
    return test_client.put("/api/demand/opportunities", json={"opportunities": list(opportunities), **body})


def signal(test_client, source="hn", key="1", title="Is there a tool for X?", **extra):
    conn = connect(test_client)
    made, _ = radar.put_signal(conn, source, key, extra.pop("kind", "ask"), title, **extra)
    conn.commit()
    conn.close()
    return made


# ---------------------------------------------------------------------------------------------- the weekly set

def test_the_weekly_set_is_idempotent_by_key_and_ranked_by_its_score(client):
    # Act
    first = put(client, garden(), parking()).json()
    second = put(client, garden(), parking()).json()

    # Assert
    assert (first["created"], first["updated"], first["unchanged"]) == (2, 0, 0)
    assert (second["created"], second["updated"], second["unchanged"]) == (0, 0, 2)
    assert first["ids"] == second["ids"]
    assert [o["key"] for o in second["top"]] == ["garden-waste-collection-dates", "ev-charger-grants"]
    assert len(sql(client, "SELECT id FROM opportunities")) == 2


def test_an_opportunity_shows_each_part_with_its_evidence_and_unknowns_as_unknown(client):
    # Arrange
    put(client, garden())

    # Act
    [found] = client.get("/api/demand/opportunities").json()["opportunities"]

    # Assert
    assert found["parts"]["money"]["value"] is None and found["parts"]["money"]["evidence"] == ""
    assert found["parts"]["demand"] == {"label": "Demand volume", "weight": 3, "value": 4.0,
                                        "evidence": "9,842 impressions in 30 days", "measured": None, "said": None}
    assert found["unknown"] == ["growth", "money"]
    assert found["score"] == round((3 * 4 + 2 * 3 + 2 * 5 + 1 * 5) / 65 * 100)
    assert found["ceiling"] == round((3 * 4 + 2 * 3 + 2 * 5 + 1 * 5 + 2 * 5 + 3 * 5) / 65 * 100)


def test_a_bad_part_is_refused_naming_where_it_is(client):
    # Act
    answer = put(client, garden(parts={"demand": {"value": 9, "evidence": "x"}}))

    # Assert
    assert answer.status_code == 422
    assert "opportunities[0].parts.demand.value" in answer.json()["detail"]


def test_a_dismissed_or_tested_opportunity_is_never_put_back_even_under_a_new_key(client):
    # Arrange
    ids = put(client, garden(), parking()).json()["ids"]
    client.post(f"/api/demand/opportunities/{ids[0]}/dismiss", json={"reason": "Councils already do this"},
                headers=CONSOLE)
    client.post(f"/api/demand/opportunities/{ids[1]}/test", json={}, headers=CONSOLE)

    # Act
    again = put(client, garden(), parking(), garden(key="garden-bin-dates-v2")).json()

    # Assert
    assert again["created"] == 0 and again["ids"] == []
    assert sorted((s["key"], s["state"]) for s in again["skipped"]) == [
        ("ev-charger-grants", "testing"), ("garden-bin-dates-v2", "dismissed"),
        ("garden-waste-collection-dates", "dismissed")]


def test_signal_ids_must_exist_and_unknown_ones_are_named(client):
    # Arrange
    known = signal(client)

    # Act
    answer = put(client, garden(signal_ids=[known, 999])).json()
    found = client.get(f"/api/demand/opportunities/{answer['ids'][0]}").json()

    # Assert
    assert answer["unknown_signal_ids"] == ["999"]
    assert [s["id"] for s in found["signals"]] == [known]


def test_personal_details_in_what_the_pass_sends_are_taken_out_before_storing(client):
    # Act
    ids = put(client, garden(summary="Asked by jo@example.com and @jo_bloggs on 07700 900123")).json()["ids"]

    # Assert
    stored = sql(client, "SELECT summary FROM opportunities WHERE id = ?", (ids[0],))[0]["summary"]
    assert stored == "Asked by [email] and [handle] on [number]"


# ---------------------------------------------------------------------------------------------- signals

def test_signals_since_a_day_by_source_and_never_with_an_author(client):
    # Arrange
    signal(client, "hn", "1", "Ask HN: alternative to X", detail={"author": "pg", "points": 4}, count=4)
    signal(client, "govuk", "/guidance/x", "New rules from April", kind="deadline")
    sql(client, "UPDATE signals SET last_seen = '2026-01-01T00:00:00Z' WHERE source = 'govuk'")

    # Act
    recent = client.get("/api/demand/signals", params={"since": "2026-11-01"}).json()
    everything = client.get("/api/demand/signals", params={"since": "2025-01-01"}).json()
    hn_only = client.get("/api/demand/signals", params={"since": "2025-01-01T00:00:00Z", "source": "hn"}).json()
    bad = client.get("/api/demand/signals", params={"since": "last week"})

    # Assert
    assert [s["source"] for s in recent["signals"]] == ["hn"] and recent["since"] == "2026-11-01T00:00:00Z"
    assert everything["count"] == 2 and everything["by_source"] == {"govuk": 1, "hn": 1}
    assert hn_only["signals"][0]["detail"] == {"points": 4}
    assert bad.status_code == 422
    assert {s["name"] for s in recent["sources"]} == set(radar.SOURCE_NAMES)


def test_the_signals_limit_holds_for_each_source_and_says_what_was_cut(client):
    # Arrange: a large Keyword Planner import sorts before the sources after it
    for n in range(3):
        signal(client, "keyword_planner", f"kw{n}", f"keyword {n}", kind="keyword", count=1000 + n)
    signal(client, "reddit", "r1", "Is there an app for boiler service reminders?", count=4)
    signal(client, "wikipedia", "w1", "Waste collection", kind="trend", count=9000)

    # Act
    found = client.get("/api/demand/signals", params={"limit": 2}).json()
    one_source = client.get("/api/demand/signals", params={"limit": 2, "source": "reddit"}).json()

    # Assert
    assert [(s["source"], s["title"]) for s in found["signals"]] == [
        ("keyword_planner", "keyword 2"), ("keyword_planner", "keyword 1"),
        ("reddit", "Is there an app for boiler service reminders?"), ("wikipedia", "Waste collection")]
    assert found["cut"] == {"keyword_planner": {"shown": 2, "total": 3}}
    assert found["by_source"] == {"keyword_planner": 3, "reddit": 1, "wikipedia": 1}
    assert one_source["cut"] == {} and one_source["count"] == 1


# ---------------------------------------------------------------------------------------------- the model panel

def panel_body(key):
    return {"subject": f"demand:{key}", "question": "Could this make GBP 500 a month within 6 months?",
            "views": [{"engine": "claude", "model": "opus", "role": "view",
                       "lines": {"revenue_month_6_gbp": {"low": 0, "expected": 150, "high": 600}},
                       "key_assumption": "1% of searchers sign up"},
                      {"engine": "codex", "role": "view",
                       "lines": {"revenue_month_6_gbp": {"low": 50, "expected": 400, "high": 900}}}]}


def test_the_runner_attaches_a_panel_and_the_page_shows_its_range_and_diversity(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    made = client.post("/api/panels", json=panel_body("garden-waste-collection-dates")).json()

    # Act
    found = client.post(f"/api/demand/opportunities/{opportunity_id}/panel", json={"panel_id": made["id"]}).json()
    missing = client.post(f"/api/demand/opportunities/{opportunity_id}/panel", json={"panel_id": 9999})

    # Assert
    panel = found["panel"]
    assert panel["diversity"] == "medium" and panel["engines"] == ["claude", "codex"]
    assert panel["lines"] == [{"line": "revenue_month_6_gbp", "low": 0, "expected": 275.0, "high": 900,
                               "views": 2, "disagree": False}]
    assert panel["assumptions"][0]["assumes"] == "1% of searchers sign up"
    assert missing.status_code == 422


def test_a_panel_about_something_else_is_never_attached(client):
    # Arrange
    ids = put(client, garden(), parking()).json()["ids"]
    other = client.post("/api/panels", json=panel_body("ev-charger-grants")).json()
    spend_like = client.post("/api/panels", json={**panel_body("x"), "subject": "decision:pailpal"}).json()

    # Act
    wrong_opportunity = client.post(f"/api/demand/opportunities/{ids[0]}/panel", json={"panel_id": other["id"]})
    not_demand = client.post(f"/api/demand/opportunities/{ids[0]}/panel", json={"panel_id": spend_like["id"]})
    its_own = client.post(f"/api/demand/opportunities/{ids[1]}/panel", json={"panel_id": other["id"]})

    # Assert
    assert wrong_opportunity.status_code == 409 and "demand:garden-waste-collection-dates" in \
        wrong_opportunity.json()["detail"]
    assert not_demand.status_code == 409
    assert its_own.status_code == 200 and its_own.json()["panel_id"] == other["id"]
    assert client.get(f"/api/demand/opportunities/{ids[0]}").json()["panel_id"] is None


def test_a_long_name_makes_a_key_that_can_name_its_panel(client):
    # Arrange: the runner's panel subject allows a key of 63 characters at most
    long_name = "A tool that tells households " + "exactly when every kind of council bin is collected " * 3

    # Act
    [opportunity_id] = put(client, {"name": long_name.strip()}).json()["ids"]
    key = client.get(f"/api/demand/opportunities/{opportunity_id}").json()["key"]
    made = client.post("/api/panels", json=panel_body(key)).json()
    attached = client.post(f"/api/demand/opportunities/{opportunity_id}/panel", json={"panel_id": made["id"]})

    # Assert
    assert len(key) <= 63 and not key.endswith("-")
    assert attached.status_code == 200


# ---------------------------------------------------------------------------------------------- Test this, Dismiss, Watch

def test_test_this_makes_the_test_an_idea_project_and_a_task_for_owner_with_the_claude_button(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]

    # Act
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()
    again = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE)

    # Assert
    assert (test["status"], test["bar_signup_pct"], test["bar_preorders"], test["days"]) == ("building", 3.0, 1, 7)
    assert test["price_gbp"] is None and "pre-orders count too once the owner sets a price" in test["bar"]
    project = client.get(f"/api/projects/{test['project']['slug']}").json()["project"]
    assert (project["kind"], project["status"], project["category"]) == ("idea", "idea", "Demand tests")
    task = test["task"]
    assert task["title"] == "Build the validation page for Garden waste collection dates"
    assert (task["owner"], task["lane"]) == ("owner", "now")
    assert task["open_in_claude"]["prompt"] == f"/sideproject work task {task['id']}"
    assert test["trial"]["item"] is None and "No trial proposed yet" in test["trial"]["note"]
    assert client.get(f"/api/demand/opportunities/{opportunity_id}").json()["state"] == "testing"
    assert again.status_code == 409


def test_test_this_is_owners_alone_and_its_idea_project_waits_for_him(client):
    # Arrange
    from app.logic import limits
    [opportunity_id] = put(client, garden()).json()["ids"]

    # Act
    by_gaffer = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={"author": "agent"})
    said_to_be_owner = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={"author": "owner"})
    by_owner = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE)

    # Assert
    assert by_gaffer.status_code == 403 and said_to_be_owner.status_code == 403
    assert by_owner.status_code == 201 and by_owner.json()["author"] == "owner"
    project = client.get(f"/api/projects/{by_owner.json()['project']['slug']}").json()["project"]
    assert project["agent_mode"] == "propose"
    conn = connect(client)
    waits = limits.project_reasons(conn, {"project_id": project["id"], "kind": "trial"})
    conn.close()
    assert waits and "only propose" in waits[0]


def test_a_test_owner_did_not_start_never_widens_gaffers_scope(client):
    # Arrange: an idea project with an open test filed by someone else (as one made before this rule would be)
    from app.logic import agent
    sql(client, "INSERT OR REPLACE INTO settings(key, value) VALUES('agent_scope', '\"earning\"')")
    [opportunity_id] = put(client, garden()).json()["ids"]
    now = db.now()
    sql(client, """INSERT INTO demand_tests(opportunity_id, project_id, hypothesis, status, author, created_at,
                   updated_at) SELECT ?, id, 'h', 'running', 'agent', ?, ? FROM projects WHERE slug = 'someday'""",
        (opportunity_id, now, now))
    conn = connect(client)
    someday = db.row(conn, "SELECT * FROM projects WHERE slug = 'someday'")

    # Act
    widened = agent.in_scope(conn, someday)
    conn.close()

    # Assert
    assert widened is False


def test_the_idea_project_never_takes_an_existing_projects_slug(client):
    # Arrange
    [opportunity_id] = put(client, garden(key="pailpal")).json()["ids"]

    # Act
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()

    # Assert
    assert test["project"]["slug"] == "pailpal-idea"


def test_dismiss_needs_a_reason_and_watch_toggles(client):
    # Arrange
    ids = put(client, garden(), parking()).json()["ids"]

    # Act
    no_reason = client.post(f"/api/demand/opportunities/{ids[0]}/dismiss", json={"reason": ""}, headers=CONSOLE)
    dismissed = client.post(f"/api/demand/opportunities/{ids[0]}/dismiss", json={"reason": "Too crowded"},
                            headers=CONSOLE).json()
    watched = client.post(f"/api/demand/opportunities/{ids[1]}/watch", json={"watch": True}).json()
    top = client.get("/api/demand/radar").json()["top"]
    unwatched = client.post(f"/api/demand/opportunities/{ids[1]}/watch", json={"watch": False}).json()

    # Assert
    assert no_reason.status_code == 422
    assert (dismissed["state"], dismissed["reason"], dismissed["decided_by"]) == ("dismissed", "Too crowded", "owner")
    assert watched["state"] == "watching" and [o["id"] for o in top] == [ids[1]]
    assert unwatched["state"] == "open"


def test_only_owner_from_the_console_reopens_a_dismissed_opportunity(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    client.post(f"/api/demand/opportunities/{opportunity_id}/dismiss", json={"reason": "Not now"}, headers=CONSOLE)

    # Act
    from_script = client.post(f"/api/demand/opportunities/{opportunity_id}/reopen")
    from_console = client.post(f"/api/demand/opportunities/{opportunity_id}/reopen", headers=CONSOLE)

    # Assert
    assert from_script.status_code == 403
    assert from_console.json()["state"] == "open"


def test_owner_said_by_a_script_is_recorded_as_api(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]

    # Act
    found = client.post(f"/api/demand/opportunities/{opportunity_id}/dismiss",
                        json={"reason": "Pretending", "author": "owner"}).json()

    # Assert
    assert found["decided_by"] == "api"


# ---------------------------------------------------------------------------------------------- the test's life

def started_test(test_client, days_ago=7):
    """A test whose page went live `days_ago` days ago. Only the owner sets a day before today (from the console), so a
    backdated start is sent as the console sends it."""
    [opportunity_id] = put(test_client, garden()).json()["ids"]
    test = test_client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()
    started = (date.fromisoformat(db.today()) - timedelta(days=days_ago)).isoformat()
    live = test_client.patch(f"/api/demand/tests/{test['id']}",
                             json={"page_url": "https://garden.example.com", "started_on": started},
                             headers=CONSOLE if days_ago > 0 else {}).json()
    return opportunity_id, live


def review(test_client, test_id, **body):
    return test_client.post(f"/api/demand/tests/{test_id}/review",
                            json={"visits": 400, "signups": 4, "verdict": "kill", "why": "Too few joined", **body})


def day_from(start: str, days: int) -> str:
    return (date.fromisoformat(start) + timedelta(days=days)).isoformat()


def counted(test_client, host, days, visitors=None, signups=None, event="signup"):
    """What the posthog and funnel collectors would store for `host`: visitors and `event` counts per day."""
    for day in days:
        if visitors is not None:
            sql(test_client, "INSERT INTO host_metrics(host, day, metric, value, source) VALUES(?,?,?,?,?)",
                (host, day, "visitors", visitors, "posthog"))
        if signups is not None:
            sql(test_client, "INSERT INTO funnel_events(host, day, event, count) VALUES(?,?,?,?)",
                (host, day, event, signups))


def test_a_test_goes_from_start_to_live_to_measured_figures_to_its_review(client, monkeypatch):
    # Arrange: the owner presses Test this; their session checks one sign-up arrives, then puts the page live from tomorrow
    first_day = db.today()
    [opportunity_id] = put(client, garden()).json()["ids"]
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()
    live = client.patch(f"/api/demand/tests/{test['id']}",
                        json={"page_url": "https://garden-dates.example.org/", "started_on": day_from(first_day, 1)})
    counted(client, "garden-dates.example.org", [first_day], signups=1)                       # the check, not counted
    counted(client, "garden-dates.example.org", [day_from(first_day, n) for n in range(1, 8)], visitors=30, signups=1)
    monkeypatch.setattr(db, "today", lambda: day_from(first_day, 8))                          # the review day

    # Act
    listed = client.get("/api/demand/tests").json()["tests"][0]
    reviewed = client.post(f"/api/demand/tests/{test['id']}/review",
                           json={"verdict": "build", "why": "3.3% joined", "author": "agent"})

    # Assert: the host is the idea project's, so the collectors file the page under it
    assert live.status_code == 200 and live.json()["status"] == "running"
    page = client.get(f"/api/projects/{test['project']['slug']}").json()
    assert [h["host"] for h in page["hosts"]] == ["garden-dates.example.org"]
    assert page["project"]["url"] == "https://garden-dates.example.org/"
    assert listed["measured"] == {"from": day_from(first_day, 1), "to": day_from(first_day, 7), "days": 7,
                                  "complete": True, "visits": 210, "signups": 7, "preorders": None,
                                  "hosts": ["garden-dates.example.org"], "missing": ""}
    assert reviewed.status_code == 201
    review_filed = reviewed.json()["review"]
    assert (review_filed["visits"], review_filed["signups"], review_filed["figures"]) == (210, 7, "measured")
    assert reviewed.json()["status"] == "build"
    assert client.get(f"/api/demand/opportunities/{opportunity_id}").json()["state"] == "passed"


def test_what_was_not_measured_is_null_never_zero_and_cannot_be_reviewed_without_figures(client):
    # Arrange: the page is live a week, but no visitor numbers and never a sign-up event from its host
    _, test = started_test(client)

    # Act
    found = client.get(f"/api/demand/tests/{test['id']}").json()
    without_figures = client.post(f"/api/demand/tests/{test['id']}/review", json={"verdict": "kill", "why": "None"})

    # Assert
    measured = found["measured"]
    assert (measured["visits"], measured["signups"], measured["preorders"]) == (None, None, None)
    assert "has not sent a `signup` event" in measured["missing"] and "no visitor numbers" in measured["missing"]
    assert without_figures.status_code == 422 and "not measured" in without_figures.json()["detail"]


def test_a_building_test_has_nothing_measured(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()

    # Act
    found = client.get(f"/api/demand/tests/{test['id']}").json()

    # Assert
    assert found["status"] == "building" and found["measured"] is None


def test_a_page_on_another_projects_host_or_a_private_one_is_refused(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()

    # Act
    shared = client.patch(f"/api/demand/tests/{test['id']}", json={"page_url": "https://pailpal.example/garden"})
    private = client.patch(f"/api/demand/tests/{test['id']}", json={"page_url": "https://garden.loom.home.example/"})

    # Assert
    assert shared.status_code == 409 and "belongs to the project 'pailpal'" in shared.json()["detail"]
    assert private.status_code == 422
    assert client.get(f"/api/demand/tests/{test['id']}").json()["page_url"] == ""


def test_only_owner_starts_a_test_on_an_earlier_day(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()
    yesterday = day_from(db.today(), -1)
    body = {"page_url": "https://garden.example.com", "started_on": yesterday}

    # Act
    from_script = client.patch(f"/api/demand/tests/{test['id']}", json=body)
    far_ahead = client.patch(f"/api/demand/tests/{test['id']}", json={**body, "started_on": day_from(db.today(), 60)})
    from_console = client.patch(f"/api/demand/tests/{test['id']}", json=body, headers=CONSOLE)

    # Assert
    assert from_script.status_code == 422 and "only the owner sets an earlier day" in from_script.json()["detail"]
    assert far_ahead.status_code == 422
    assert from_console.status_code == 200 and from_console.json()["started_on"] == yesterday


def test_a_review_said_to_be_owners_by_a_script_is_recorded_as_api(client):
    # Arrange
    opportunity_id, test = started_test(client)

    # Act
    reviewed = review(client, test["id"], author="owner").json()

    # Assert
    assert reviewed["review"]["author"] == "api"
    assert client.get(f"/api/demand/opportunities/{opportunity_id}").json()["decided_by"] == "api"
    notes = sql(client, "SELECT author FROM notes WHERE project_id = (SELECT project_id FROM demand_tests)")
    assert notes == [{"author": "api"}]


def test_a_pass_on_the_signup_rate_needs_enough_visitors_until_the_test_was_extended_twice(client):
    # Arrange
    _, test = started_test(client, days_ago=21)

    # Act
    too_few = review(client, test["id"], visits=20, signups=5, verdict="build", why="25% joined")
    review(client, test["id"], visits=20, signups=5, verdict="extend", why="Too few visitors")
    review(client, test["id"], visits=40, signups=6, verdict="extend", why="Still too few")
    after_two = review(client, test["id"], visits=60, signups=7, verdict="build", why="12% joined over 3 weeks")

    # Assert
    assert too_few.status_code == 409 and "too few to pass" in too_few.json()["detail"]
    assert after_two.status_code == 201 and after_two.json()["status"] == "build"


def test_owner_may_pass_a_test_on_few_visitors_from_the_console(client):
    # Arrange
    _, test = started_test(client)

    # Act
    passed = client.post(f"/api/demand/tests/{test['id']}/review", headers=CONSOLE,
                         json={"visits": 20, "signups": 5, "verdict": "build", "why": "Strong replies",
                               "author": "owner"})

    # Assert
    assert passed.status_code == 201 and passed.json()["review"]["author"] == "owner"


def test_the_page_going_live_starts_the_clock(client):
    # Act
    _, test = started_test(client, days_ago=0)

    # Assert
    assert test["status"] == "running" and test["page_url"] == "https://garden.example.com"
    assert test["ends_on"] == (date.fromisoformat(db.today()) + timedelta(days=7)).isoformat()
    assert test["days_left"] == 7 and test["review_due"] is False


def test_a_test_is_not_reviewed_before_its_last_day(client):
    # Arrange
    _, test = started_test(client, days_ago=2)

    # Act
    early = review(client, test["id"])

    # Assert
    assert early.status_code == 409 and "runs until" in early.json()["detail"]


def test_a_kill_closes_the_opportunity_for_good_and_is_written_everywhere(client):
    # Arrange
    opportunity_id, test = started_test(client)

    # Act
    reviewed = review(client, test["id"], cost_gbp=25).json()
    put_again = put(client, garden()).json()

    # Assert
    r = reviewed["review"]
    assert (reviewed["status"], r["verdict"], r["signup_pct"], r["bar_met"]) == ("kill", "kill", 1.0, False)
    assert r["cost_per_signup_gbp"] == 6.25
    opportunity = client.get(f"/api/demand/opportunities/{opportunity_id}").json()
    assert opportunity["state"] == "killed" and opportunity["outcome"]["verdict"] == "kill"
    assert opportunity["reason"].startswith("Kill on day 7: 4 of 400 visitors joined (1%; the bar is 3%)")
    notes = sql(client, "SELECT title, author FROM notes WHERE project_id = (SELECT project_id FROM demand_tests)")
    assert notes == [{"title": f"Validation test #{test['id']}: kill", "author": "agent"}]
    assert put_again["skipped"][0]["state"] == "killed"


def test_build_needs_the_bar_met(client):
    # Arrange
    opportunity_id, test = started_test(client)

    # Act
    refused = review(client, test["id"], verdict="build", why="Looks good")
    passed = review(client, test["id"], signups=20, verdict="build", why="5% joined")

    # Assert
    assert refused.status_code == 409 and "the bar was not met" in refused.json()["detail"]
    assert passed.json()["status"] == "build" and passed.json()["review"]["bar_met"] is True
    assert client.get(f"/api/demand/opportunities/{opportunity_id}").json()["state"] == "passed"


def test_extend_runs_another_week_at_most_twice(client):
    # Arrange
    _, test = started_test(client, days_ago=21)

    # Act
    first = review(client, test["id"], verdict="extend", why="Too few visits").json()
    second = review(client, test["id"], verdict="extend", why="Still too few").json()
    third = review(client, test["id"], verdict="extend", why="Again")

    # Assert
    assert first["status"] == "running" and first["ends_on"] == (date.fromisoformat(test["ends_on"])
                                                                 + timedelta(days=7)).isoformat()
    assert len(second["reviews"]) == 2
    assert third.status_code == 409


def test_the_bar_and_the_price_are_owners_from_the_console(client):
    # Arrange
    _, test = started_test(client, days_ago=0)

    # Act
    from_script = client.patch(f"/api/demand/tests/{test['id']}", json={"bar_signup_pct": 0.5})
    from_console = client.patch(f"/api/demand/tests/{test['id']}", json={"bar_signup_pct": 5, "price_gbp": 9.99},
                                headers=CONSOLE).json()

    # Assert
    assert from_script.status_code == 403
    assert from_console["bar"] == "at least 5% of visitors join the waiting list, or 1 pre-order at £9.99"


def test_preorders_count_only_with_a_price(client):
    # Arrange
    _, test = started_test(client)

    # Act
    answer = review(client, test["id"], preorders=2, verdict="build", why="Two pre-orders")

    # Assert
    assert answer.status_code == 422 and "no price" in answer.json()["detail"]


def test_a_trial_that_waits_for_a_budget_says_so_on_the_test(client):
    # Arrange
    _, test = started_test(client, days_ago=0)
    now = db.now()
    sql(client, """INSERT INTO spend_items(project_id, kind, vendor, what, amount_gbp, state, budget_short, created_at,
                   updated_at, starts_on, ends_on) SELECT project_id, 'ads', 'Google Ads', 'Validation trial', 25,
                   'needs_budget', '[]', ?, ?, ?, ? FROM demand_tests WHERE id = ?""",
        (now, now, db.today(), db.today(), test["id"]))

    # Act
    found = client.get(f"/api/demand/tests/{test['id']}").json()

    # Assert
    assert found["trial"]["status"] == "needs_budget"
    assert found["trial"]["note"].startswith("It waits for the owner: the portfolio has no room for it now")


def test_gaffer_may_work_on_an_idea_project_only_while_its_test_is_open(client):
    # Arrange: the agent works only on earning projects, and an idea project has no revenue model yet
    from app.logic import agent
    sql(client, "INSERT OR REPLACE INTO settings(key, value) VALUES('agent_scope', '\"earning\"')")
    _, test = started_test(client, days_ago=7)
    conn = connect(client)
    project = db.row(conn, "SELECT * FROM projects WHERE slug = ?", (test["project"]["slug"],))
    someday = db.row(conn, "SELECT * FROM projects WHERE slug = 'someday'")

    # Act
    while_open = agent.in_scope(conn, project)
    other_idea = agent.in_scope(conn, someday)
    conn.close()
    review(client, test["id"])
    conn = connect(client)
    after_kill = agent.in_scope(conn, project)
    conn.close()

    # Assert
    assert (while_open, other_idea, after_kill) == (True, False, False)


# ---------------------------------------------------------------------------------------------- Keyword Planner

def test_an_import_stores_keywords_and_measures_the_opportunities_they_match(client):
    # Arrange
    [opportunity_id] = put(client, garden()).json()["ids"]
    text = ("Keyword\tCurrency\tAvg. monthly searches\tCompetition\tTop of page bid (low range)\t"
            "Top of page bid (high range)\n"
            "garden waste collection dates\tGBP\t12,000\tLow\t0.40\t1.60\n"
            "leeds garden waste collection\tGBP\t1K – 10K\tLow\t0.30\t0.90\n"
            "bin day app\tGBP\t500\tHigh\t1.00\t4.50\n")

    # Act
    made = client.post("/api/demand/import", json={"csv": text, "filename": "Keyword Stats.csv"}).json()
    found = client.get(f"/api/demand/opportunities/{opportunity_id}").json()

    # Assert
    assert (made["keywords"], made["new"], made["matched"]) == (3, 3, 1)
    assert made["opportunities"] == [{"id": opportunity_id, "name": "Garden waste collection dates", "keywords": 2,
                                      "searches": 13000.0}]
    assert found["parts"]["demand"]["value"] == 4 and found["parts"]["demand"]["measured"] == "keyword_planner"
    assert found["parts"]["demand"]["said"]["value"] == 4.0
    assert found["parts"]["money"]["value"] == 3 and "£1.60" in found["parts"]["money"]["evidence"]
    assert client.get("/api/demand/radar").json()["imports"][0]["filename"] == "Keyword Stats.csv"


def test_an_empty_or_unreadable_upload_is_refused(client):
    # Act
    empty = client.post("/api/demand/import", json={"csv": "  ", "filename": "x.csv"})
    wrong = client.post("/api/demand/import", json={"csv": "a,b\n1,2\n", "filename": "x.csv"})

    # Assert
    assert empty.status_code == 422 and wrong.status_code == 422


# ---------------------------------------------------------------------------------------------- sources and summaries

def test_every_source_is_listed_with_its_status_and_the_setup_step_when_not_connected(client):
    # Act
    found = {s["name"]: s for s in client.get("/api/demand/sources").json()["sources"]}
    on_sources_page = client.get("/api/sources").json()["demand_sources"]

    # Assert
    assert list(found) == list(radar.SOURCE_NAMES) and len(on_sources_page) == len(found)
    assert found["google_trends"]["status"] == "not_connected" and "alpha" in found["google_trends"]["setup"]
    assert found["serpapi"]["kind"] == "pluggable" and "SERPAPI_KEY" in found["serpapi"]["setup"]
    assert found["keyword_planner"]["status"] == "not_connected" and "Keyword Planner" in found["keyword_planner"]["setup"]
    assert found["hn"]["status"] == "not_run"


def test_collect_now_runs_a_source_and_records_it(client):
    # Arrange
    reddit_robots = (FIXTURES / "robots_reddit.txt").read_text()
    net.set_transport(httpx.MockTransport(lambda request: httpx.Response(200, text=reddit_robots)
                                          if request.url.path == "/robots.txt" else httpx.Response(599)))
    try:
        # Act
        run = client.post("/api/demand/sources/radar_reddit/collect").json()
        unknown = client.post("/api/demand/sources/radar_nothing/collect")
    finally:
        net.set_transport(None)

    # Assert
    assert run["ok"] is True and run["summary"].startswith("not connected: www.reddit.com's robots.txt")
    assert unknown.status_code == 404
    reddit = {s["name"]: s for s in client.get("/api/demand/sources").json()["sources"]}["reddit"]
    assert reddit["status"] == "not_connected" and "reddit.com/prefs/apps" in reddit["setup"]
    assert sql(client, "SELECT collector, ok FROM collector_runs") == [{"collector": "radar_reddit", "ok": 1}]


def test_collect_now_is_refused_again_within_fifteen_minutes(client):
    # Arrange
    asked = []
    reddit_robots = (FIXTURES / "robots_reddit.txt").read_text()

    def answer(request):
        asked.append(request.url.path)
        return httpx.Response(200, text=reddit_robots) if request.url.path == "/robots.txt" else httpx.Response(599)
    net.set_transport(httpx.MockTransport(answer))
    try:
        # Act
        first = client.post("/api/demand/sources/radar_reddit/collect")
        again = client.post("/api/demand/sources/radar_reddit/collect")
        other_source = client.get("/api/demand/sources")      # nothing else is held up
    finally:
        net.set_transport(None)

    # Assert
    assert first.status_code == 200
    assert again.status_code == 429 and "at most once every 15 minutes" in again.json()["detail"]
    assert int(again.headers["Retry-After"]) > 0
    assert asked == ["/robots.txt"] and other_source.status_code == 200


def test_the_monday_message_names_the_top_change_and_the_top_new_idea_with_links(client):
    # Arrange: garden waste is a change to PailPal (its Search Console theme), EV grants a new idea
    theme = signal(client, "gsc", "pailpal.example:garden waste collection", "garden waste collection",
                   kind="query_theme", url="https://pailpal.example/", count=5400,
                   detail={"host": "pailpal.example", "position": 8.2, "clicks": 12})
    ids = put(client, garden(signal_ids=[theme]), parking()).json()["ids"]

    # Act
    text = client.post("/api/review/weekly/send").json()["text"]

    # Assert
    assert "Demand radar: 1 change and 1 new idea (https://sideprojects.labs.example/#/demand)" in text
    assert "• Top change on PailPal: Garden waste collection dates, expected " in text
    assert f"/#/demand/{ids[0]})" in text
    assert "• Top new idea: EV charger grants for flats, expected " in text and f"/#/demand/{ids[1]})" in text


def test_the_radar_page_has_everything_the_demand_page_shows(client):
    # Arrange
    put(client, garden())

    # Act
    page = client.get("/api/demand/radar").json()

    # Assert
    assert set(page) >= {"this_week", "week", "top", "opportunities", "tests", "sources", "imports", "parts",
                         "defaults", "signals_week"}
    assert page["defaults"] == {"bar_signup_pct": 3.0, "bar_preorders": 1, "days": 7, "trial_gbp": 25}
    assert [p["name"] for p in page["parts"]] == list(radar.PARTS)
