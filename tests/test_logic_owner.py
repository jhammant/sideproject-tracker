"""The owner rules that need no HTTP: the stage classifier and the playbook text the brief is built from."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import owner, owner_playbook as playbook  # noqa: E402

TODAY = "2026-11-22"


def stage_of(**changes) -> tuple[int, str]:
    facts = {"status": "live", "launched_on": "2026-01-01", "today": TODAY, "visitors_7d": 50,
             "impressions_30d": 500, "paying": 0}
    return owner.classify(**{**facts, **changes})


@pytest.mark.parametrize("changes, expected", [
    ({"launched_on": "2026-11-09", "visitors_7d": 5000}, 0),          # 13 days after launch: still the launch kit
    ({"launched_on": "2026-11-08"}, 1),                               # 14 days: the numbers decide
    ({"status": "building", "launched_on": None}, 0),                 # not launched yet
    ({"status": "live", "launched_on": "2026-12-01"}, 0),             # launches next month
    ({"launched_on": None}, 1),                                       # no launch date: the numbers decide
    ({"visitors_7d": 99}, 1),
    ({"visitors_7d": 100}, 2),
    ({"visitors_7d": 1000}, 2),
    ({"visitors_7d": 1001}, 3),
    ({"visitors_7d": 50, "impressions_30d": 10_000}, 2),              # search tests start early on impressions
    ({"visitors_7d": 50, "impressions_30d": 9_999}, 1),
    ({"visitors_7d": 2000, "paying": 9}, 3),
    ({"visitors_7d": 50, "paying": 10}, 4),
])
def test_the_stage_follows_launch_date_traffic_impressions_and_customers(changes, expected):
    # Arrange: the facts in `changes`
    # Act
    stage, why = stage_of(**changes)

    # Assert
    assert stage == expected
    assert why


def test_the_why_gives_the_numbers_and_the_threshold():
    stage, why = stage_of(visitors_7d=1234)

    assert stage == 3
    assert why == "1,234 visitors in the last 7 days (over 1,000)."


def test_the_why_names_every_number_that_was_not_measured_and_counts_it_as_zero():
    stage, why = stage_of(visitors_7d=None, impressions_30d=None, paying=None)

    assert stage == 1
    assert "visitors are not measured, so counted as 0" in why
    assert "no Search Console numbers" in why
    assert "paying customers are not known yet, so counted as 0" in why


def test_the_launch_kit_why_says_how_long_ago_it_launched():
    stage, why = stage_of(launched_on="2026-11-21")

    assert (stage, why) == (0, "Launched on 2026-11-21, 1 day ago: the first 14 days are the launch kit.")


def test_every_stage_and_level_has_its_text_and_every_stage_a_budget():
    stages = [playbook.stage_text(n) for n in range(5)]
    levels = [playbook.level_text(n) for n in (1, 2)]

    assert [s["name"] for s in stages] == ["Launch kit", "Getting found", "Search tests", "Conversion tests", "Revenue"]
    assert all(s["work"] and s["when"] and s["tests"] and s["always"] for s in stages)
    assert any("No page without data" in rule for rule in stages[0]["always"])
    assert [lv["name"] for lv in levels] == ["Propose", "Ship within limits"]
    assert all(lv["may"] and lv["moves"] and lv["never"] for lv in levels)
    assert playbook.BUDGET_USD == {0: 3.0, 1: 3.0, 2: 8.0, 3: 15.0, 4: 15.0}


PROJECT = {"agent_mode": "auto", "status": "live"}
ROOM = {"allowed": True, "why": ""}
SPENT = {"allowed": False, "why": "this week's owner budget of $3.00 (stage 1) is spent ($3.00 since 2026-11-16)"}


@pytest.mark.parametrize("cadence, live_trial, last_run_at, spend, expected", [
    ("weekly", False, "2026-11-20T06:30:00Z", ROOM, (False, "it already ran this week")),
    ("weekly", True, "2026-11-20T06:30:00Z", ROOM, (True, "")),             # a live trial: every day
    ("weekly", True, "2026-11-22T06:30:00Z", ROOM, (False, "it already ran today")),
    ("weekly", False, "2026-11-15T06:30:00Z", ROOM, (True, "")),            # last week's run
    ("daily", False, "2026-11-21T06:30:00Z", ROOM, (True, "")),
    ("weekly", True, "2026-11-20T06:30:00Z", SPENT, (False, SPENT["why"])),  # the budget still decides
    ("weekly", False, None, ROOM, (True, "")),
])
def test_a_run_is_due_by_cadence_or_daily_while_a_spend_trial_is_live(cadence, live_trial, last_run_at, spend, expected):
    # Arrange: today is Sunday 22 November 2026, so the week began on Monday the 16th
    owner_row = {"cadence": cadence}

    # Act
    found = owner.due(owner_row, PROJECT, last_run_at, spend, TODAY, live_trial)

    # Assert
    assert found == expected


def test_a_merge_counts_only_as_a_pull_request_on_the_projects_repository():
    project = {"name": "PailPal", "repo": "https://github.com/example-user/PailPal.git"}

    stored = owner.merged_ref(project, "https://github.com/example-user/pailpal/pull/42#discussion_r1")

    assert stored == "https://github.com/example-user/pailpal/pull/42"
    for ref in ("PR-42", "https://github.com/example-user/pailpal/pull/", "https://gitlab.com/example-user/pailpal/pull/4",
                "https://github.com/someone/pailpal/pull/42"):
        with pytest.raises(owner.Refused) as refused:
            owner.merged_ref(project, ref)
        assert refused.value.status == 422
