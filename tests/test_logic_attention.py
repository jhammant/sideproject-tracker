"""The attention list: pure functions, table-driven."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import attention  # noqa: E402

TODAY = "2026-11-20"


def host(name="a.com", ok=True, cert_days=60, probe=True, **status):
    return {"host": name, "probe": probe, "is_primary": True,
            "status": {"ok": ok, "cert_days": cert_days, "down_since": None, "error": "", "status_code": 200, **status}}


def project(**changes):
    base = {"slug": "p", "name": "P", "status": "live", "priority": 3, "hosts": [host()], "visitors_7d": 500,
            "visitors_prev_7d": 500, "measured": True, "analytics_installed": True}
    return {**base, **changes}


def kinds(items):
    return [i["kind"] for i in items]


def test_a_healthy_portfolio_needs_no_attention():
    assert attention.build_attention([project()], [], [], [], TODAY) == []


def test_host_down_says_which_host_why_and_since_when():
    down = host("shop.example.com", ok=False, error="timed out", down_since="2026-11-20T08:00:00Z")

    items = attention.hosts_down(project(hosts=[host(), down]))

    assert len(items) == 1
    assert items[0]["kind"] == "host_down" and items[0]["severity"] == "high"
    assert items[0]["title"] == "shop.example.com is down"
    assert items[0]["detail"] == "timed out; down since 2026-11-20T08:00:00Z"
    assert items[0]["ref"] == {"type": "host", "id": "shop.example.com"}
    assert items[0]["project"] == "p"


@pytest.mark.parametrize("status, expected", [
    ({"error": "", "status_code": 503}, "HTTP 503"),
    ({"error": "", "status_code": None}, "no response"),
    ({"error": "connection refused"}, "connection refused"),
])
def test_host_down_cause(status, expected):
    items = attention.hosts_down(project(hosts=[host(ok=False, **status)]))

    assert items[0]["detail"] == expected


def test_hosts_that_are_not_probed_or_never_checked_are_skipped():
    unprobed = host("old.example.com", ok=False, probe=False)
    unchecked = {"host": "new.example.com", "probe": True, "is_primary": False, "status": None}

    assert attention.hosts_down(project(hosts=[unprobed, unchecked])) == []
    assert attention.certificates(project(hosts=[unprobed, unchecked])) == []


@pytest.mark.parametrize("days, severity, phrase", [
    (60, None, None), (14, None, None),                    # 14 days or more: fine
    (13, "medium", "expires in 13 days"), (7, "medium", "expires in 7 days"),
    (6, "high", "expires in 6 days"), (1, "high", "expires in 1 day"),
    (0, "high", "expires today"), (-1, "high", "has expired"), (-2, "high", "has expired"),
    (None, None, None),                                    # not read yet
])
def test_certificates_under_14_days(days, severity, phrase):
    items = attention.certificates(project(hosts=[host(cert_days=days)]))

    if severity is None:
        assert items == []
    else:
        assert items[0]["severity"] == severity
        assert phrase in items[0]["title"]


@pytest.mark.parametrize("current, previous, flagged", [
    (500, 500, False),
    (301, 500, False),        # down 39.8%
    (300, 500, False),        # down exactly 40%: not "over 40%"
    (299, 500, True),
    (0, 500, True),
    (10, 49, False),          # tiny numbers are ignored
    (29, 50, True),           # just big enough to count
    (None, 500, False),       # no numbers this week is "not measured", not a drop
    (500, None, False),
    (900, 500, False),
])
def test_traffic_drop_over_40_percent(current, previous, flagged):
    items = attention.traffic_drop(project(visitors_7d=current, visitors_prev_7d=previous))

    assert bool(items) == flagged


def test_traffic_drop_wording():
    item = attention.traffic_drop(project(visitors_7d=1000, visitors_prev_7d=4000))[0]

    assert item["title"] == "Visitors down 75% week on week"
    assert item["detail"] == "4,000 visitors the week before, 1,000 in the last 7 days"
    assert item["severity"] == "medium"


@pytest.mark.parametrize("status, measured, flagged", [
    ("live", False, True), ("live", True, False), ("live", None, False),      # None: it has no host
    ("building", False, False), ("paused", False, False), ("idea", False, False),
])
def test_only_live_projects_are_flagged_as_not_measured(status, measured, flagged):
    items = attention.not_measured(project(status=status, measured=measured))

    assert bool(items) == flagged


@pytest.mark.parametrize("installed, phrase", [(True, "connect the source"), (False, "add the shared analytics loader")])
def test_not_measured_says_what_to_do(installed, phrase):
    item = attention.not_measured(project(measured=False, analytics_installed=installed))[0]

    assert phrase in item["detail"] and item["severity"] == "low"


@pytest.mark.parametrize("renews_on, severity, phrase", [
    ("2026-11-20", "medium", "renews today"),
    ("2026-11-21", "medium", "renews in 1 day"),
    ("2026-11-27", "medium", "renews in 7 days"),
    ("2026-11-28", "low", "renews in 8 days"),
    ("2026-12-20", "low", "renews in 30 days"),
    ("2026-12-21", None, None),                            # 31 days away
    ("2026-11-19", None, None),                            # already past
    (None, None, None), ("soon", None, None),
])
def test_renewals_within_30_days(renews_on, severity, phrase):
    cost = {"id": 4, "item": "example.com", "amount_gbp": 12.5, "renews_on": renews_on, "project": "p", "project_name": "P"}

    items = attention.renewals([cost], TODAY)

    if severity is None:
        assert items == []
    else:
        assert items[0]["severity"] == severity
        assert items[0]["title"] == f"example.com {phrase}"
        assert items[0]["detail"] == f"£12.50 on {renews_on}"
        assert items[0]["ref"] == {"type": "cost", "id": 4}


def test_a_shared_cost_has_no_project():
    cost = {"id": 1, "item": "Railway plan", "amount_gbp": 5, "renews_on": "2026-11-25", "project": None}

    assert attention.renewals([cost], TODAY)[0]["project"] is None


@pytest.mark.parametrize("due, lane, severity, phrase", [
    ("2026-11-19", "now", "low", "1 day ago"),
    ("2026-11-13", "next", "low", "7 days ago"),
    ("2026-11-12", "later", "medium", "8 days ago"),
    ("2026-11-20", "now", None, None),                     # due today is not overdue
    ("2026-12-01", "now", None, None),
    ("2026-11-01", "done", None, None),
    (None, "now", None, None),
])
def test_overdue_tasks(due, lane, severity, phrase):
    task = {"id": 9, "title": "Renew the domain", "due": due, "lane": lane, "project": "p", "project_name": "P"}

    items = attention.overdue_tasks([task], TODAY)

    if severity is None:
        assert items == []
    else:
        assert items[0]["severity"] == severity
        assert items[0]["title"] == "Overdue: Renew the domain"
        assert phrase in items[0]["detail"]


@pytest.mark.parametrize("status, risk, waiting", [
    ("proposed", "approval", True), ("proposed", "auto", False), ("approved", "approval", False),
    ("rejected", "approval", False), ("done", "approval", False),
])
def test_only_proposed_approval_actions_wait(status, risk, waiting):
    action = {"id": 3, "title": "Post to Show HN", "status": status, "risk": risk, "project": "p",
              "project_name": "P", "created_at": "2026-11-19T10:00:00Z"}

    items = attention.approvals([action])

    assert bool(items) == waiting
    if waiting:
        assert items[0]["title"] == "Waiting for approval: Post to Show HN"
        assert items[0]["ref"] == {"type": "action", "id": 3}


def test_the_list_is_ordered_by_severity_then_kind_then_project_priority():
    # Arrange
    top = project(slug="top", name="Top", priority=1, hosts=[host("top.com", ok=False)])
    low = project(slug="low", name="Low", priority=5, hosts=[host("low.com", ok=False)], measured=False)
    dropping = project(slug="drop", name="Drop", visitors_7d=100, visitors_prev_7d=900, hosts=[host("d.com", cert_days=3)])
    costs = [{"id": 1, "item": "d.com", "amount_gbp": 10, "renews_on": "2026-12-10", "project": "drop"}]
    tasks = [{"id": 2, "title": "Ship", "due": "2026-11-01", "lane": "now", "project": "top"}]
    actions = [{"id": 3, "title": "Tweet", "status": "proposed", "risk": "approval", "project": "top"}]

    # Act
    items = attention.build_attention([low, dropping, top], costs, tasks, actions, TODAY)

    # Assert
    assert [(i["kind"], i["project"]) for i in items] == [
        ("host_down", "top"), ("host_down", "low"), ("cert_expiring", "drop"),
        ("approval_waiting", "top"), ("traffic_drop", "drop"), ("task_overdue", "top"),
        ("renewal", "drop"), ("not_measured", "low"),
    ]
    assert [i["severity"] for i in items] == ["high", "high", "high", "medium", "medium", "medium", "low", "low"]


def test_retired_projects_are_left_out():
    retired = project(slug="old", status="retired", hosts=[host(ok=False, cert_days=1)], visitors_7d=0,
                      visitors_prev_7d=900)
    costs = [{"id": 1, "item": "old.com", "amount_gbp": 10, "renews_on": "2026-11-25", "project": "old"}]
    tasks = [{"id": 2, "title": "Tidy", "due": "2026-11-01", "lane": "now", "project": "old"}]

    assert attention.build_attention([retired], costs, tasks, [], TODAY) == []


def test_every_item_has_the_same_shape():
    items = attention.build_attention([project(hosts=[host(ok=False)], measured=False)], [], [], [], TODAY)

    for item in items:
        assert set(item) == {"kind", "severity", "project", "project_name", "title", "detail", "ref"}
        assert item["kind"] in attention.KIND_ORDER
