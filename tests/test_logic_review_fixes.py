"""Regression tests for the review findings in the pure logic: health, attention, growth."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import attention, growth, health  # noqa: E402
from app.logic.health import HealthInputs  # noqa: E402

LIVE = dict(status="live", hosts=1, uptime_7d=100.0, response_ms=200, cert_days=60, visitors_7d=500,
            visitors_prev_7d=500, measured=True, analytics_installed=True, days_since_commit=3, has_goal=True,
            patterns_yes=10, patterns_applicable=10, patterns_known=10)


def host(cert_days):
    return {"host": "a.com", "probe": True, "is_primary": True,
            "status": {"ok": True, "cert_days": cert_days, "down_since": None, "error": "", "status_code": 200}}


# ---- a certificate in its last day is not expired ----

@pytest.mark.parametrize("days, phrase, capped", [
    (0, "expires today", False),
    (-1, "has expired", True),
    (1, "expires in 1 day", False),
])
def test_certificate_wording_on_its_last_day(days, phrase, capped):
    scored = health.score_health(HealthInputs(**{**LIVE, "cert_days": days}))
    items = attention.certificates({"slug": "p", "name": "P", "hosts": [host(days)]})

    assert any(phrase in r for r in scored["reasons"])
    assert phrase in items[0]["title"] and items[0]["severity"] == "high"
    assert (scored["score"] <= health.CAPS["certificate_expired"]) is capped


# ---- a live site nobody measures is not "good" ----

def test_a_live_project_that_is_not_measured_is_at_best_watch():
    scored = health.score_health(HealthInputs(**{**LIVE, "measured": False, "visitors_7d": None,
                                                 "visitors_prev_7d": None, "analytics_installed": False}))
    measured = health.score_health(HealthInputs(**LIVE))
    cannot_be = health.score_health(HealthInputs(**{**LIVE, "measured": None, "visitors_7d": None,
                                                    "visitors_prev_7d": None}))
    building = health.score_health(HealthInputs(**{**LIVE, "status": "building", "measured": False}))

    assert scored["grade"] == "watch" and scored["score"] == health.CAPS["not_measured"] < health.GOOD
    assert measured["grade"] == "good" and cannot_be["grade"] == "good" and building["grade"] == "good"


# ---- the pattern reason says what is missing and what was never checked ----

def test_the_pattern_reason_separates_missing_from_not_checked():
    scored = health.score_health(HealthInputs(**{**LIVE, "patterns_yes": 13, "patterns_applicable": 35,
                                                 "patterns_known": 15, "patterns_no": 2}))
    all_checked = health.score_health(HealthInputs(**{**LIVE, "patterns_yes": 8, "patterns_applicable": 10,
                                                      "patterns_known": 10, "patterns_no": 2}))

    assert "13 of 35 shared patterns are in place (2 missing, 20 not checked)" in scored["reasons"]
    assert "8 of 10 shared patterns are in place (2 missing)" in all_checked["reasons"]


# ---- traffic that cannot be compared is not a drop ----

def test_no_traffic_drop_when_the_weeks_cannot_be_compared():
    project = {"slug": "p", "name": "P", "visitors_7d": 400, "visitors_prev_7d": 700}

    assert attention.traffic_drop({**project, "traffic_days": {"week": 4, "previous_week": 7, "comparable": False}}) == []
    assert len(attention.traffic_drop({**project, "traffic_days": {"week": 7, "previous_week": 7, "comparable": True}})) == 1
    assert len(attention.traffic_drop(project)) == 1


# ---- blind spots are worded from where the numbers come from ----

def spot_project(**changes):
    base = {"slug": "s", "name": "S", "status": "live", "measured": True, "visitors_source": "posthog",
            "visitors_30d": 0, "revenue_model": "ads", "open_goals": 1, "north_star": "x",
            "patterns": {"states": {"analytics": "no"}}}
    return {**base, **changes}


def test_a_site_counted_by_posthog_is_not_called_server_logs_only():
    by_posthog = growth.blind_spots([spot_project()])["no_analytics"]
    by_edge = growth.blind_spots([spot_project(visitors_source="edge")])["no_analytics"]

    assert by_posthog == []
    assert [s["why"] for s in by_edge] == ["Counted from server logs only: no analytics on the page"]
