"""Health scoring: pure functions, table-driven."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import health  # noqa: E402
from app.logic.health import HealthInputs, score_health  # noqa: E402

# A live site with nothing wrong: every part scores 1.
PERFECT = dict(status="live", hosts=1, hosts_down=(), uptime_7d=100.0, response_ms=200, cert_days=60,
               visitors_7d=500, visitors_prev_7d=480, measured=True, days_since_commit=3, overdue_tasks=0,
               has_goal=True, patterns_yes=10, patterns_applicable=10)


def inputs(**changes) -> HealthInputs:
    return HealthInputs(**{**PERFECT, **changes})


def test_weights_add_up_to_100_and_every_part_has_a_label_and_a_function():
    assert sum(health.WEIGHTS.values()) == 100
    assert set(health.WEIGHTS) == set(health.LABELS) == set(health.PARTS)


def test_a_perfect_live_site_scores_100_and_says_so():
    result = score_health(inputs())

    assert result["score"] == 100
    assert result["grade"] == "good"
    assert result["reasons"] == ["Nothing needs attention"]
    assert {c["key"] for c in result["components"]} == set(health.WEIGHTS)


@pytest.mark.parametrize("score, grade", [
    (100, "good"), (75, "good"), (74, "watch"), (50, "watch"), (49, "poor"), (0, "poor"), (None, "unknown"),
])
def test_grade_boundaries(score, grade):
    assert health.grade_for(score) == grade


@pytest.mark.parametrize("value, expected", [
    (100, 1.0), (99.9, 1.0), (99.89, 0.8), (99.5, 0.8), (99.2, 0.6), (99.0, 0.6), (98.0, 0.3), (97.0, 0.3),
    (96.9, 0.0), (0, 0.0),
])
def test_uptime_steps(value, expected):
    assert health.uptime(inputs(uptime_7d=value))[0] == expected


@pytest.mark.parametrize("days, expected, phrase", [
    (90, 1.0, None), (30, 1.0, None), (29, 0.6, "expires in 29 days"), (14, 0.6, "expires in 14 days"),
    (13, 0.3, "expires in 13 days"), (7, 0.3, "expires in 7 days"), (6, 0.1, "expires in 6 days"),
    (1, 0.1, "expires in 1 day"), (0, 0.0, "expires today"), (-1, 0.0, "has expired"), (-3, 0.0, "has expired"),
])
def test_certificate_steps_and_wording(days, expected, phrase):
    score, reason = health.certificate(inputs(cert_days=days))

    assert score == expected
    assert (reason is None) if phrase is None else (phrase in reason)


@pytest.mark.parametrize("ms, expected", [(50, 1.0), (600, 1.0), (601, 0.7), (1200, 0.7), (2500, 0.3), (2501, 0.0)])
def test_response_time_steps(ms, expected):
    assert health.speed(inputs(response_ms=ms))[0] == expected


@pytest.mark.parametrize("days, expected", [(0, 1.0), (30, 1.0), (31, 0.6), (90, 0.6), (91, 0.3), (180, 0.3), (181, 0.0)])
def test_commit_age_steps(days, expected):
    assert health.activity(inputs(days_since_commit=days))[0] == expected


@pytest.mark.parametrize("overdue, expected, phrase", [
    (0, 1.0, None), (1, 0.5, "1 task is overdue"), (2, 0.25, "2 tasks are overdue"), (3, 0.0, "3 tasks are overdue"),
    (12, 0.0, "12 tasks are overdue"),
])
def test_overdue_task_steps(overdue, expected, phrase):
    assert health.tasks(inputs(overdue_tasks=overdue)) == (expected, phrase)


@pytest.mark.parametrize("current, previous, expected", [
    (500, 500, 0.0),          # flat
    (450, 500, -0.10),
    (250, 500, -0.5),
    (0, 500, -1.0),
    (600, 500, 0.2),
    (100, 0, 1.0),            # traffic appeared from nothing
    (60, 10, 5.0),
    (10, 40, None),           # both weeks tiny: a trend would be noise
    (0, 0, None),
    (None, 500, None),        # a week with no numbers at all
    (500, None, None),
])
def test_traffic_change(current, previous, expected):
    change = health.traffic_change(current, previous)

    assert change == (pytest.approx(expected) if expected is not None else None)


@pytest.mark.parametrize("current, previous, expected", [
    (500, 500, 1.0), (450, 500, 1.0), (449, 500, 0.7), (375, 500, 0.7), (374, 500, 0.4), (300, 500, 0.4),
    (299, 500, 0.0), (10, 40, None),
])
def test_traffic_part_scores(current, previous, expected):
    assert health.traffic(inputs(visitors_7d=current, visitors_prev_7d=previous))[0] == expected


def test_traffic_reason_gives_both_weeks():
    _, reason = health.traffic(inputs(visitors_7d=1000, visitors_prev_7d=2500))

    assert reason == "Visitors are down 60% week on week (2,500 to 1,000)"


@pytest.mark.parametrize("hosts, down, expected, phrase", [
    (0, (), None, None),                                   # never probed: cannot be judged
    (1, (), 1.0, None),
    (1, ("a.com",), 0.0, "a.com is down"),
    (2, ("a.com",), 0.25, "a.com is down (1 of 2 hosts)"),
    (4, ("a.com",), 0.375, "a.com is down (1 of 4 hosts)"),
    (2, ("a.com", "b.com"), 0.0, "All 2 hosts are down: a.com, b.com"),
])
def test_availability(hosts, down, expected, phrase):
    assert health.availability(inputs(hosts=hosts, hosts_down=down)) == (expected, phrase)


@pytest.mark.parametrize("measured, installed, expected, phrase", [
    (True, False, 1.0, None),
    (None, False, None, None),                             # no host: nothing to measure
    (False, False, 0.0, "Not measured"),
    (False, True, 0.0, "no numbers are arriving"),
])
def test_measured(measured, installed, expected, phrase):
    score, reason = health.measured(inputs(measured=measured, analytics_installed=installed))

    assert score == expected
    assert (reason is None) if phrase is None else (phrase in reason)


@pytest.mark.parametrize("yes, applicable, known, expected", [
    (0, 0, None, None),          # nothing applies to this kind
    (0, 10, None, 0.0), (5, 10, None, 0.5), (10, 10, None, 1.0),
    (0, 10, 0, None),            # nothing checked yet: not a judgement
    (0, 10, 4, 0.0),             # checked, and none of them is in place
    (3, 10, 4, 0.3),             # unchecked ones count as missing once any has been checked
])
def test_pattern_coverage(yes, applicable, known, expected):
    part = health.patterns(inputs(patterns_yes=yes, patterns_applicable=applicable, patterns_known=known))

    assert part[0] == expected


# ---- the whole score ----

@pytest.mark.parametrize("changes, score, grade", [
    ({}, 100, "good"),
    ({"has_goal": False}, 95, "good"),
    ({"overdue_tasks": 3, "has_goal": False}, 90, "good"),
    ({"measured": False}, 74, "watch"),                    # 90 by the parts, capped: nobody can count it
    ({"uptime_7d": 96.0}, 85, "good"),
    ({"visitors_7d": 100, "visitors_prev_7d": 500}, 90, "good"),
    ({"measured": False, "patterns_yes": 0, "has_goal": False, "days_since_commit": 400}, 70, "watch"),
    ({"measured": False, "patterns_yes": 0, "has_goal": False, "days_since_commit": 400, "uptime_7d": 96.0,
      "visitors_7d": None, "visitors_prev_7d": None, "response_ms": 5000, "overdue_tasks": 5}, 39, "poor"),
])
def test_scores_for_a_live_site(changes, score, grade):
    result = score_health(inputs(**changes))

    assert (result["score"], result["grade"]) == (score, grade)


def test_parts_that_cannot_be_judged_are_left_out_of_the_average():
    # Arrange: only the planning parts and the commit age are known; all of them perfect.
    known = HealthInputs(status="live", days_since_commit=1, has_goal=True)

    # Act
    result = score_health(known)

    # Assert: 100, not 15 out of 100.
    assert result["score"] == 100
    assert [c["key"] for c in result["components"] if c["score"] is not None] == ["activity", "tasks", "goal"]


@pytest.mark.parametrize("changes, cap", [
    ({"hosts": 1, "hosts_down": ("a.com",)}, health.CAPS["all_hosts_down"]),
    ({"hosts": 3, "hosts_down": ("a.com",)}, health.CAPS["host_down"]),
    ({"cert_days": -1}, health.CAPS["certificate_expired"]),
])
def test_a_site_that_is_down_or_has_an_expired_certificate_is_capped(changes, cap):
    result = score_health(inputs(**changes))

    assert result["score"] == cap
    assert result["grade"] != "good"


def test_one_host_down_is_the_first_reason():
    result = score_health(inputs(hosts=1, hosts_down=("pailpal.example",), has_goal=False))

    assert result["reasons"][0] == "pailpal.example is down"
    assert result["reasons"][-1] == "No open goal"
    assert result["grade"] == "poor"


def test_reasons_are_ordered_by_points_lost():
    result = score_health(inputs(has_goal=False, measured=False, uptime_7d=98.0, overdue_tasks=1))

    # uptime loses 10.5, measured 10, goal 5, tasks 2.5
    assert result["reasons"] == [
        "Uptime was 98.0% over the last 7 days",
        "Not measured: no visitor numbers in the last 30 days",
        "No open goal",
        "1 task is overdue",
    ]


@pytest.mark.parametrize("status", ["idea", "retired"])
def test_ideas_and_retired_projects_are_unknown(status):
    result = score_health(inputs(status=status))

    assert result["score"] is None
    assert result["grade"] == "unknown"
    assert result["components"] == []
    assert len(result["reasons"]) == 1


def test_a_live_project_with_no_checks_or_numbers_is_unknown():
    result = score_health(HealthInputs(status="live", has_goal=True, patterns_applicable=6, patterns_known=0))

    assert (result["score"], result["grade"]) == (None, "unknown")


@pytest.mark.parametrize("status, judged, not_judged", [
    ("building", {"availability", "uptime", "certificate", "speed", "activity", "tasks", "goal"},
     {"traffic", "measured", "patterns"}),
    ("paused", {"availability", "uptime", "certificate", "speed", "tasks"},
     {"traffic", "measured", "patterns", "activity", "goal"}),
])
def test_building_and_paused_projects_are_judged_on_fewer_parts(status, judged, not_judged):
    # Arrange: bad at everything a paused or unlaunched project should not be blamed for.
    result = score_health(inputs(status=status, measured=False, patterns_yes=0, visitors_7d=0, visitors_prev_7d=900))

    keys = {c["key"] for c in result["components"]}

    assert keys == judged
    assert not keys & not_judged
    assert result["score"] == 100


def test_components_show_weight_points_and_reason():
    result = score_health(inputs(uptime_7d=99.2))

    uptime = next(c for c in result["components"] if c["key"] == "uptime")

    assert uptime == {"key": "uptime", "label": "Uptime, 7 days", "weight": 15, "score": 0.6, "points": 9.0,
                      "reason": "Uptime was 99.2% over the last 7 days"}
