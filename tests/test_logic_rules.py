"""The agent's action rules, and the small pure helpers the rest of the logic stands on."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import agent, catalogue, growth, ingest, planning, portfolio, sources, util  # noqa: E402


def action(**changes):
    return {**{"status": "proposed", "risk": "auto", "author": "agent", "decided_at": None}, **changes}


# ---- agent rules ----

@pytest.mark.parametrize("risk, author, mode, expected", [
    ("auto", "agent", "auto", "auto"),
    ("approval", "agent", "auto", "approval"),
    ("auto", "agent", "propose", "approval"),      # propose forces approval on the agent
    ("auto", "owner", "propose", "auto"),            # ... but not on the owner
    ("auto", "agent", None, "auto"),               # portfolio-wide action: no project, no mode
])
def test_effective_risk(risk, author, mode, expected):
    assert agent.effective_risk(risk, author, mode) == expected


@pytest.mark.parametrize("risk, status, author, mode, expected", [
    ("auto", "proposed", "agent", "auto", "auto"),
    ("auto", "running", "agent", "auto", "auto"),
    ("auto", "done", "agent", "auto", "auto"),
    ("approval", "proposed", "agent", "auto", "approval"),
    ("approval", "running", "agent", "auto", 409),
    ("approval", "done", "agent", "auto", 409),
    ("approval", "failed", "agent", "auto", "approval"),
    ("auto", "proposed", "agent", "propose", "approval"),
    ("auto", "done", "agent", "propose", 409),
    ("auto", "proposed", "agent", "off", 403),
    ("approval", "proposed", "agent", "off", 403),
    ("auto", "done", "owner", "off", "auto"),        # the owner can still log what they did themselves
    ("approval", "done", "owner", "auto", 409),
])
def test_rules_for_a_new_action(risk, status, author, mode, expected):
    if isinstance(expected, int):
        with pytest.raises(agent.Refused) as refused:
            agent.check_new(risk, status, author, mode)
        assert refused.value.status == expected
    else:
        assert agent.check_new(risk, status, author, mode) == expected


@pytest.mark.parametrize("existing, new_status, new_risk, mode, expected", [
    (action(), "running", None, "auto", "auto"),
    (action(), "done", None, "auto", "auto"),
    (action(status="running"), "done", None, "auto", "auto"),
    (action(status="running"), "failed", None, "auto", "auto"),
    (action(status="failed"), "running", None, "auto", "auto"),
    (action(status="done"), "done", None, "auto", "auto"),                       # same status: just an edit
    (action(status="done"), "running", None, "auto", 409),                       # done is final
    (action(status="rejected", risk="approval", decided_at="t"), "running", None, "auto", 409),
    (action(status="running"), "proposed", None, "auto", 409),
    (action(risk="approval"), "running", None, "auto", 409),                     # not approved yet
    (action(risk="approval"), "done", None, "auto", 409),
    (action(risk="approval"), "failed", None, "auto", "approval"),               # giving up needs no approval
    (action(risk="approval", status="approved", decided_at="t"), "running", None, "auto", "approval"),
    (action(risk="approval", status="approved", decided_at="t"), "done", None, "auto", "approval"),
    (action(risk="approval", status="running", decided_at="t"), "done", None, "auto", "approval"),
    (action(risk="approval", status="failed", decided_at="t"), "running", None, "auto", "approval"),
    (action(risk="approval"), None, "auto", "auto", 409),                        # risk cannot be lowered
    (action(), None, "approval", "auto", "approval"),                            # raised while proposed
    (action(), "running", "approval", "auto", 409),                              # raised and run in one go
    (action(status="running"), None, "approval", "auto", 409),                   # too late to raise
    (action(), "running", None, "propose", 409),                                 # mode changed after it was logged
    (action(), None, None, "propose", "approval"),
    (action(author="owner"), "running", None, "propose", "auto"),
    (action(), "running", None, "off", 403),
    (action(), "failed", None, "off", "auto"),
    (action(author="owner"), "done", None, "off", "auto"),
])
def test_rules_for_changing_an_action(existing, new_status, new_risk, mode, expected):
    if isinstance(expected, int):
        with pytest.raises(agent.Refused) as refused:
            agent.check_change(existing, new_status, new_risk, mode)
        assert refused.value.status == expected
    else:
        assert agent.check_change(existing, new_status, new_risk, mode) == expected


@pytest.mark.parametrize("status, decision, allowed", [
    ("proposed", "approve", True), ("proposed", "reject", True), ("approved", "reject", True),
    ("approved", "approve", False), ("running", "approve", False), ("running", "reject", False),
    ("done", "reject", False), ("rejected", "approve", False), ("failed", "approve", False),
])
def test_what_can_be_approved_or_rejected(status, decision, allowed):
    if allowed:
        agent.check_decision(action(status=status), decision)
    else:
        with pytest.raises(agent.Refused) as refused:
            agent.check_decision(action(status=status), decision)
        assert refused.value.status == 409


def test_every_status_has_its_moves_and_the_rules_name_every_approval_case():
    assert set(agent.MOVES) == {"proposed", "approved", "running", "done", "failed", "rejected"}
    assert len(agent.RULES["needs_approval"]) == 9          # the nine cases in docs/GROWTH.md
    assert set(agent.RULES["agent_mode"]) == {"auto", "propose", "off"}


# ---- hosts, repos, slugs, dates ----

@pytest.mark.parametrize("value, expected", [
    ("pailpal.example", "pailpal.example"),
    ("https://WWW.pailpal.example/councils?x=1#top", "pailpal.example"),
    ("http://user:pw@shop.example.com:8443/", "shop.example.com"),
    ("  play.labs.example.  ", "play.labs.example"),
    ("xn--bcher-kva.example", "xn--bcher-kva.example"),
    ("localhost", None), ("10.20.30.1", None), ("not a host", None), ("", None), ("-bad.example.com", None),
    ("a..b.com", None), (None, None), (42, None),
])
def test_clean_host(value, expected):
    assert util.clean_host(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("example-user/pailpal", "example-user/pailpal"),
    ("https://github.com/example-user/PailPal.git", "example-user/pailpal"),
    ("https://github.com/example-user/pailpal/", "example-user/pailpal"),
    ("git@github.com:example-user/pailpal.git", "example-user/pailpal"),
    ("ssh://git@github.com/example-user/pailpal.git", "example-user/pailpal"),
    ("pailpal", "pailpal"), ("", ""), (None, ""),
])
def test_repo_key(value, expected):
    assert util.repo_key(value) == expected


@pytest.mark.parametrize("a, b, same", [
    ("example-user/x", "git@github.com:example-user/x.git", True),
    ("x", "https://github.com/example-user/x", True),          # one side has no owner: compare names
    ("example-user/x", "someone-else/x", False),
    ("example-user/x", "example-user/y", False),
    ("", "example-user/x", False), ("example-user/x", "", False),
])
def test_repo_matches(a, b, same):
    assert util.repo_matches(a, b) is same


@pytest.mark.parametrize("value, expected", [
    ("Bin Minder", "bin-minder"), ("  Hey, Quillmate!  ", "hey-quillmate"), ("chat_ledger", "chat-ledger"), ("***", ""),
])
def test_slugify(value, expected):
    assert util.slugify(value) == expected


def test_date_helpers():
    assert util.shift("2026-03-01", -1) == "2026-02-28"
    assert util.span("2026-01-02", 4) == ["2025-12-30", "2025-12-31", "2026-01-01", "2026-01-02"]
    assert util.days_between("2026-11-20", "2026-12-01") == 11
    assert util.days_between("2026-11-20T07:15:00Z", "2026-11-20") == 0
    assert util.days_between("soon", "2026-11-20") is None
    assert util.parse_day("2026-02-30") is None


@pytest.mark.parametrize("current, previous, expected", [
    (150, 100, 50.0), (50, 100, -50.0), (100, 100, 0.0), (100, 0, None), (None, 100, None), (0, 3, -100.0),
])
def test_pct_change(current, previous, expected):
    assert util.pct_change(current, previous) == expected


@pytest.mark.parametrize("project_path, repo_path, same", [
    ("/Users/owner/dev/x", "/Users/owner/dev/x/", True),
    ("~/dev/x", "/Users/owner/dev/x", True),
    ("~/dev/x", "/home/owner/dev/x", True),
    ("~/dev/x", "/Users/owner/dev/x-old", False),
    ("~/dev/x", "/srv/dev/x", False),
    ("", "/Users/owner/dev/x", False),
])
def test_same_path(project_path, repo_path, same):
    assert ingest.same_path(project_path, repo_path) is same


# ---- catalogue ----

def test_the_built_in_catalogue_has_every_key_the_spec_names():
    auto = {"https", "analytics", "adsense", "ads_txt", "stripe", "sitemap", "robots", "indexable",
            "meta_description", "og_image", "canonical", "structured_data", "email_capture", "favicon", "cross_links"}
    manual = {"google_search_console", "bing_webmaster", "indexnow", "product_hunt", "launch_post", "directories",
              "backlinks", "affiliate", "pricing_page", "readme_quality", "github_topics", "demo_link"}

    patterns = catalogue.normalise(None)["patterns"]

    assert {p["key"] for p in patterns if p["auto"]} == auto
    assert {p["key"] for p in patterns if not p["auto"]} == manual
    assert all(p["group"] in catalogue.GROUPS for p in patterns)


def test_the_file_wins_over_the_built_in_catalogue_and_bad_entries_are_dropped():
    raw = {"patterns": [
        {"key": "sitemap", "label": "XML sitemap", "group": "Search", "auto": True, "applies_to": ["site", "nonsense"],
         "why": "w", "how": "h", "extra": 1},
        {"key": "newsletter", "group": "Nowhere"},
        {"label": "no key"}, "not a dict", {"key": "sitemap", "label": "duplicate"},
    ], "playbooks": [{"kind": "site", "title": "t", "steps": []}, {"kind": "broken"}]}

    cat = catalogue.normalise(raw)
    by_key = {p["key"]: p for p in cat["patterns"]}

    assert by_key["sitemap"]["label"] == "XML sitemap"
    assert by_key["sitemap"]["applies_to"] == ["site"]
    assert by_key["sitemap"]["extra"] == 1
    assert by_key["newsletter"] == {"key": "newsletter", "label": "Newsletter", "group": "Basics", "auto": False,
                                    "applies_to": [], "why": "", "how": ""}
    assert "https" in by_key                                   # still there from the built-in list
    assert [p["group"] for p in cat["patterns"]] == sorted((p["group"] for p in cat["patterns"]),
                                                           key=catalogue.GROUPS.index)
    assert cat["playbooks"] == [{"kind": "site", "title": "t", "steps": []}]


@pytest.mark.parametrize("kind, row, expected", [
    ("site", None, "unknown"),
    ("site", {"auto_state": "yes", "manual_state": ""}, "yes"),
    ("site", {"auto_state": "no", "manual_state": ""}, "no"),
    ("site", {"auto_state": "no", "manual_state": "yes"}, "yes"),          # manual wins
    ("site", {"auto_state": "yes", "manual_state": "doing"}, "doing"),
    ("site", {"auto_state": "yes", "manual_state": "na"}, "na"),
    ("oss", None, "na"),                                                    # does not apply to this kind
    ("oss", {"auto_state": "yes", "manual_state": ""}, "na"),
    ("oss", {"auto_state": "unknown", "manual_state": "yes"}, "yes"),       # ... unless set by hand
])
def test_effective_state(kind, row, expected):
    pattern = {"key": "sitemap", "applies_to": ["product", "site", "game"]}

    assert catalogue.effective_state(pattern, kind, row) == expected


def test_summarise_counts_what_applies():
    cat = {"patterns": [{"key": k, "applies_to": ["site"]} for k in ("a", "b", "c", "d")]
           + [{"key": "e", "applies_to": ["oss"]}]}
    rows = {"a": {"auto_state": "yes", "manual_state": ""}, "b": {"auto_state": "no", "manual_state": ""},
            "c": {"auto_state": "unknown", "manual_state": "doing"}}

    summary = catalogue.summarise(cat, "site", rows)

    assert (summary["yes"], summary["applicable"], summary["known"]) == (1, 4, 3)
    assert summary["gaps"] == ["b", "d"]
    assert summary["doing"] == ["c"]
    assert summary["states"]["e"] == "na"


# ---- growth ----

def test_ideas_are_ranked_by_impact_x_confidence_x_ease():
    experiments = [
        {"id": 1, "status": "idea", "impact": 5, "confidence": 5, "ease": 5, "project_priority": 3},     # 125
        {"id": 2, "status": "idea", "impact": 10, "confidence": 8, "ease": 2, "project_priority": 3},    # 160
        {"id": 3, "status": "running", "impact": 10, "confidence": 10, "ease": 10, "project_priority": 1},
        {"id": 4, "status": "idea", "impact": 5, "confidence": 5, "ease": 5, "project_priority": 1},     # 125, top project
    ]

    ranked = growth.rank_ideas(experiments)

    assert [(e["id"], e["score"]) for e in ranked] == [(2, 160), (4, 125), (1, 125)]


def facts(slug, **changes):
    base = {"slug": slug, "name": slug.title(), "status": "live", "visitors_7d": None, "visitors_prev_7d": None,
            "visitors_change_pct": None, "visitors_30d": None, "measured": True, "revenue_model": "ads",
            "open_goals": 1, "north_star": "visitors", "patterns": {"states": {"analytics": "yes"}}}
    return {**base, **changes}


def test_momentum_puts_the_biggest_movers_first_and_skips_the_unmeasured():
    projects = [
        facts("steady", visitors_7d=100, visitors_prev_7d=98, visitors_change_pct=2.0),
        facts("rocket", visitors_7d=900, visitors_prev_7d=300, visitors_change_pct=200.0),
        facts("sinking", visitors_7d=50, visitors_prev_7d=400, visitors_change_pct=-87.5),
        facts("fresh", visitors_7d=40, visitors_prev_7d=None),
        facts("dark"),
    ]

    result = growth.momentum(projects)

    assert [(m["project"], m["direction"], m["change"]) for m in result] == [
        ("rocket", "up", 600), ("sinking", "down", -350), ("fresh", "new", 40), ("steady", "flat", 2)]


def test_blind_spots_only_look_at_live_projects():
    projects = [
        facts("fine", visitors_30d=5000),
        facts("unmeasured", measured=False, patterns={"states": {"analytics": "unknown"}}),
        facts("installed", measured=False),
        facts("logs-only", patterns={"states": {"analytics": "no"}}),
        facts("free", visitors_30d=100, revenue_model=""),
        facts("free-small", visitors_30d=99, revenue_model=""),
        facts("decided-none", visitors_30d=4000, revenue_model="none"),
        facts("aimless", open_goals=0, north_star=""),
        facts("paused", status="paused", measured=False, open_goals=0, north_star="", revenue_model="", visitors_30d=900),
    ]

    spots = growth.blind_spots(projects)

    assert [s["project"] for s in spots["no_analytics"]] == ["unmeasured", "installed", "logs-only"]
    assert "installed but no numbers" in spots["no_analytics"][1]["why"]
    assert [s["project"] for s in spots["traffic_no_revenue_model"]] == ["free", "decided-none"]
    assert [s["project"] for s in spots["no_goal"]] == ["aimless"]
    assert [s["project"] for s in spots["no_north_star"]] == ["aimless"]


def test_pattern_gaps_are_ranked_by_how_many_projects_miss_them():
    cat = {"patterns": [{"key": k, "label": k.title(), "group": "Search", "auto": True, "why": "", "how": ""}
                        for k in ("sitemap", "robots", "canonical")]}
    projects = [
        facts("a", patterns={"states": {"sitemap": "no", "robots": "yes", "canonical": "yes"}}),
        facts("b", patterns={"states": {"sitemap": "unknown", "robots": "no", "canonical": "yes"}}),
        facts("c", status="building", patterns={"states": {"sitemap": "doing", "robots": "na", "canonical": "yes"}}),
        facts("d", status="paused", patterns={"states": {"sitemap": "no", "robots": "no", "canonical": "no"}}),
    ]

    gaps = growth.pattern_gaps(projects, cat)

    assert [g["key"] for g in gaps] == ["sitemap", "robots"]                  # canonical: nobody misses it
    assert gaps[0] | {"why": "", "how": ""} == {
        "key": "sitemap", "label": "Sitemap", "group": "Search", "auto": True, "why": "", "how": "",
        "applicable": 3, "have": 0, "doing": 1, "no": 1, "unknown": 1, "missing": 2, "projects": ["a", "b"]}
    assert (gaps[1]["applicable"], gaps[1]["have"], gaps[1]["projects"]) == (2, 1, ["b"])


# ---- portfolio helpers ----

@pytest.mark.parametrize("name, expected", [
    ("visitors_30d", 3000), ("Monthly visitors", 3000), ("visitors", 3000), ("weekly-visitors", 700),
    ("revenue_30d", 12.5), ("uptime", 99.9), ("subscribers", 42), ("MRR GBP", 7.0), ("vibes", None), ("", None),
])
def test_resolve_metric(name, expected):
    project = {"visitors_7d": 700, "visitors_30d": 3000, "revenue_30d": 12.5, "uptime_7d": 99.9}
    latest = {"subscribers": {"value": 42, "day": "2026-11-19"}, "mrr_gbp": {"value": 7.0, "day": "2026-11-01"}}

    assert portfolio.resolve_metric(name, project, latest) == expected


@pytest.mark.parametrize("current, baseline, target, expected", [
    (50, 0, 100, 0.5), (50, None, 100, 0.5), (150, 0, 100, 1.0), (-5, 0, 100, 0.0), (60, 20, 100, 0.5),
    (None, 0, 100, None), (50, 0, None, None), (100, 100, 100, 1.0), (99, 100, 100, 0.0),
    (2.0, 4.0, 1.0, 0.667),                               # a target below the baseline (e.g. response time)
])
def test_progress(current, baseline, target, expected):
    assert portfolio.progress(current, baseline, target) == expected


@pytest.mark.parametrize("cost, expected", [
    ({"amount_gbp": 5, "period": "month"}, 5), ({"amount_gbp": 120, "period": "year"}, 10),
    ({"amount_gbp": 99, "period": "once"}, 0), ({"amount_gbp": None, "period": "month"}, 0),
])
def test_monthly_cost(cost, expected):
    assert portfolio.monthly_gbp(cost) == expected


def test_window_sum_is_none_when_no_day_has_a_number():
    assert portfolio.window_sum({"2026-11-18": 3, "2026-11-19": 4}, ["2026-11-19", "2026-11-20"]) == 4
    assert portfolio.window_sum({"2026-11-01": 3}, ["2026-11-19", "2026-11-20"]) is None


# ---- sources, planning ----

@pytest.mark.parametrize("last_started, every, expected", [
    (None, 30, "2026-11-20T12:00:00Z"),                         # never ran: due now
    ("2026-11-20T11:50:00Z", 30, "2026-11-20T12:20:00Z"),
    ("2026-11-20T09:00:00Z", 30, "2026-11-20T12:00:00Z"),      # late: due now, not in the past
    ("2026-11-20T11:50:00Z", None, None),                       # no known schedule
    ("garbage", 5, "2026-11-20T12:00:00Z"),
])
def test_next_due(last_started, every, expected):
    assert sources.next_due(last_started, every, "2026-11-20T12:00:00Z") == expected


def test_stamps_for_tasks_goals_and_experiments():
    done = planning.stamps("tasks", {"lane": "done"})
    reopened = planning.stamps("tasks", {"lane": "now"}, {"done_at": "2026-11-01T00:00:00Z"})
    kept = planning.stamps("tasks", {"lane": "done"}, {"done_at": "2026-11-01T00:00:00Z"})
    hit = planning.stamps("goals", {"status": "hit"})
    reopened_goal = planning.stamps("goals", {"status": "open"}, {"closed_at": "2026-11-01T00:00:00Z"})
    running = planning.stamps("experiments", {"status": "running"})
    finished = planning.stamps("experiments", {"status": "done"}, {"started": "2026-10-01"})
    untouched = planning.stamps("tasks", {"title": "x"})

    assert done["done_at"] and reopened["done_at"] is None and kept["done_at"] == "2026-11-01T00:00:00Z"
    assert hit["closed_at"] and reopened_goal["closed_at"] is None
    assert running["started"] and "ended" not in running
    assert finished["ended"] and "started" not in finished
    assert untouched == {"title": "x"}
