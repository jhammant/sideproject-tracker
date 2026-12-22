"""The sideproject CLI (skills/sideproject/scripts/sp.py): the charter, the site owner, budgets and spend.

The tracker is faked: no test reaches the network, the real write queue or a real project folder."""
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SP_PATH = ROOT / "skills" / "sideproject" / "scripts" / "sp.py"
HEADINGS = ("Buyer", "Goal", "Channel", "Till", "Stage", "Autonomy level", "Budget", "Kill date", "Never")


def load_sp():
    spec = importlib.util.spec_from_file_location("sp_cli", SP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sp(monkeypatch, tmp_path):
    module = load_sp()
    monkeypatch.setattr(module, "QUEUE", tmp_path / "queue.jsonl")
    monkeypatch.setattr(module, "kick", lambda: None)
    monkeypatch.setattr(module, "show", lambda slug: None)
    return module


class FakeTracker:
    """Answers (method, path) from a table; anything else is the tracker's own "no such endpoint" 404."""

    def __init__(self, sp, routes: dict):
        self.sp, self.routes, self.calls = sp, routes, []

    def __call__(self, method, path, body=None, timeout=20):
        self.calls.append((method, path, body))
        answer = self.routes.get((method, path))
        if answer is None:
            raise self.sp.Refused(404, f"no such endpoint: {path}")
        if isinstance(answer, Exception):
            raise answer
        return answer(body) if callable(answer) else answer

    def sent(self, method: str, path: str) -> list:
        return [body for m, p, body in self.calls if (m, p) == (method, path)]

    def paths(self) -> list[str]:
        return [p for _, p, _ in self.calls]


def tracker(sp, monkeypatch, routes: dict) -> FakeTracker:
    fake = FakeTracker(sp, routes)
    monkeypatch.setattr(sp, "call", fake)
    return fake


def project_page(local_path="", priority=2, agent_mode="auto", launched_on=None):
    return {
        "project": {"slug": "shipit", "name": "Ship It", "priority": priority, "agent_mode": agent_mode,
                    "status": "live", "revenue_model": "subscriptions", "local_path": local_path,
                    "url": "https://shipit.example", "tagline": "Ship the thing", "north_star": "Weekly visitors",
                    "north_star_target": None, "launched_on": launched_on},
        "summary": {"visitors_7d": 12, "revenue_30d": None},
        "hosts": [{"host": "shipit.example"}],
        "goals": [{"metric": "Paying customers", "target": 1.0, "title": "First paying customer", "status": "open"},
                  {"metric": "Monthly revenue", "target": 100.0, "title": "An old goal", "status": "dropped"}],
    }


TILLS = {"every_hours": 24, "products": [
    {"slug": "shipit", "name": "Ship It Pro", "price": "£9 a month", "page": "https://shipit.example/pricing",
     "state_word": "Working", "checked_at": "2026-11-22T01:00:00Z", "checks": [{}, {}], "archived": False},
    {"slug": "other", "name": "Not this one", "price": "£1", "page": "https://other.example", "checks": []}]}


def launch_routes(page: dict, owner_enabled=False, owner_patch=None) -> dict:
    return {
        ("PATCH", "/api/projects/shipit"): {"hosts": ["shipit.example"]},
        ("GET", "/api/projects/shipit"): page,
        ("GET", "/api/projects/shipit/owner"): {"owner": {"owner_enabled": owner_enabled}},
        ("GET", "/api/tills"): TILLS,
        ("PATCH", "/api/projects/shipit/owner"): owner_patch or (lambda body: {**body, "level_request": None}),
    }


def headings_in(text: str) -> list[str]:
    return re.findall(r"^## (.+?)\s*$", text, flags=re.M)


A_CHARTER = "# Ship It: growth charter\n\n" + "".join(f"## {h}\n\nthe owner's words.\n\n" for h in HEADINGS)


# ---- drafting ----

def test_the_draft_fills_every_field_and_keeps_the_nine_headings_in_order(sp):
    # Arrange
    page = project_page(launched_on="2026-11-22")
    tills = [t for t in TILLS["products"] if t["slug"] == "shipit"]

    # Act
    text = sp.draft_charter(page, tills, 24, today="2026-11-22", launched_on="2026-11-22", cadence="daily",
                            kill_on=sp.kill_date("2026-11-22"))

    # Assert
    assert "{{" not in text and "<!--" not in text
    assert headings_in(text) == list(HEADINGS)
    assert "Ship It Pro, £9 a month, at https://shipit.example/pricing" in text
    assert "walks it every 24 hours without paying (Ship It Pro: 2 checks, last Working" in text
    assert "Paying customers, target 1 (First paying customer)" in text and "An old goal" not in text
    assert "Stage 0, launch kit, from 2026-11-22 to 2026-12-05" in text
    assert "2027-02-04: the launch day (2026-11-22) plus 14 days of launch kit and 60 days of the channel" in text
    assert "launch budget £0 and maximum drawdown £0, so spending is off" in text
    assert "It runs daily." in text
    assert "**The one channel:** Owner to fill" in text


def test_what_the_tracker_does_not_know_says_owner_to_fill_rather_than_a_guess(sp):
    # Arrange
    page = project_page()
    page["project"].update(north_star="", tagline="", revenue_model="", url="")
    page["summary"] = {"visitors_7d": None, "revenue_30d": None}
    page["goals"] = []

    # Act
    text = sp.draft_charter(page, [], None, today="2026-11-22", launched_on=None, cadence="weekly", kill_on=None)

    # Assert
    assert "**Who pays:** Owner to fill (the tracker: earns by a model not chosen yet)" in text
    assert "**The one number that shows growth:** Owner to fill (visitors in the last 7 days: not measured)" in text
    assert "**The money number:** Owner to fill (revenue in the last 30 days: not recorded)" in text
    assert "Owner to fill: the tracker's till monitor knows no payment path" in text
    assert "## Stage\n\nOwner to fill." in text
    assert "## Kill date\n\nOwner to fill: 60 days after the channel starts." in text
    assert "Site: https://shipit.example" in text          # from the host when the url is empty


def test_the_draft_states_an_envelope_owner_has_set(sp):
    # Arrange
    envelope = {"launch_budget_gbp": 200.0, "max_drawdown_gbp": 50.0}

    # Act
    text = sp.draft_charter(project_page(), [], None, today="2026-11-22", launched_on=None, cadence="daily",
                            kill_on=None, envelope=envelope)

    # Assert
    assert "launch budget £200 and maximum drawdown £50, as the owner set them" in text
    assert "spending is off" not in text


def test_charter_prints_the_tracker_s_stage_and_writes_nothing(sp, monkeypatch, capsys):
    # Arrange
    fake = tracker(sp, monkeypatch, {
        ("GET", "/api/projects/shipit"): project_page(launched_on="2026-09-01"),
        ("GET", "/api/projects/shipit/owner"): {"owner": {"stage": 2, "stage_name": "Search tests",
                                                          "stage_why": "430 visitors a week", "cadence": "weekly",
                                                          "kill_on": "2027-03-01"}},
        ("GET", "/api/tills"): TILLS,
    })

    # Act
    code = sp.main(["charter", "shipit"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert "Stage 2, search tests: 430 visitors a week." in out
    assert "## Kill date\n\n2027-03-01. With no paying customer" in out and "It runs weekly." in out
    assert {m for m, _, _ in fake.calls} == {"GET"}


def test_a_launch_queued_away_from_home_says_the_owner_still_needs_starting(sp, monkeypatch, capsys):
    # Arrange
    def away(method, path, body=None, timeout=20):
        raise sp.Unreachable("could not reach the tracker")
    monkeypatch.setattr(sp, "call", away)

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    assert "run `sp launch shipit --day 2026-11-22` again" in capsys.readouterr().out
    assert '"launch shipit"' in sp.QUEUE.read_text()


def test_a_queued_host_removal_does_not_claim_it_happened(sp, monkeypatch, capsys):
    # Arrange: the lookup succeeds, then the connection disappears before the delete.
    page = project_page()
    page["hosts"][0]["id"] = 7
    tracker(sp, monkeypatch, {("GET", "/api/projects/shipit"): page,
                              ("DELETE", "/api/hosts/7"): sp.Unreachable("offline")})

    # Act
    code = sp.main(["host", "shipit", "rm", "shipit.example"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0 and "queued: remove host" in out
    assert "removed shipit.example" not in out
    assert '"method": "DELETE"' in sp.QUEUE.read_text()


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_flush_keeps_a_temporary_failure_and_everything_behind_it(sp, monkeypatch, capsys, status):
    # Arrange
    entries = [
        {"method": "POST", "path": "/api/tasks", "body": {"title": "done"}},
        {"method": "POST", "path": "/api/notes", "body": {"title": "retry"}},
        {"method": "POST", "path": "/api/goals", "body": {"title": "later"}},
    ]
    sp.QUEUE.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    fake = tracker(sp, monkeypatch, {("POST", "/api/tasks"): {}, ("POST", "/api/notes"): sp.Refused(status, "temporary"),
                                     ("POST", "/api/goals"): {}})

    # Act
    sent = sp.flush(quiet=False)

    # Assert
    assert sent == 1
    assert fake.paths() == ["/api/tasks", "/api/notes"]
    assert [json.loads(line)["path"] for line in sp.QUEUE.read_text().splitlines()] == ["/api/notes", "/api/goals"]
    assert "still queued" in capsys.readouterr().err


def test_the_kill_date_is_launch_plus_74_days_and_focus_products_run_daily(sp):
    # Arrange, Act, Assert
    assert sp.kill_date("2026-11-22") == "2027-02-04"
    assert sp.kill_date("2026-11-15") == "2027-01-28"
    assert [sp.cadence_for(p) for p in (1, 2, 3, 5, None)] == ["daily", "daily", "weekly", "weekly", "weekly"]


def test_an_unknown_template_field_is_an_error_not_a_hole_in_the_charter(sp):
    # Arrange
    template = "# {{name}}\n\n{{nobody_fills_this}}\n"

    # Act, Assert
    with pytest.raises(KeyError, match="nobody_fills_this"):
        sp.draft_charter(project_page(), [], None, today="2026-11-22", launched_on=None, cadence="daily",
                         kill_on=None, template=template)


# ---- sp launch: the charter goes into the project's folder and the owner starts ----

def test_launch_writes_growth_md_uncommitted_and_starts_the_owner(sp, monkeypatch, tmp_path):
    # Arrange
    folder = tmp_path / "shipit"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(folder))))

    # Act
    code = sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    written = (folder / "GROWTH.md").read_text()
    [body] = fake.sent("PATCH", "/api/projects/shipit/owner")
    assert code == 0
    assert body == {"owner_enabled": True, "level": 1, "cadence": "daily", "kill_on": "2027-02-04",
                    "charter_md": written, "charter_path": "GROWTH.md", "author": "owner"}
    assert "stage" not in body                              # the tracker's classifier sets stage 0
    status = subprocess.run(["git", "-C", str(folder), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == "?? GROWTH.md"          # written, never added or committed
    assert headings_in(written) == list(HEADINGS)


def test_launch_says_the_owner_waits_for_owner_when_the_tracker_holds_it(sp, monkeypatch, tmp_path, capsys):
    # Arrange: the tracker answers 202, holding the owner for the owner's approval
    held = lambda body: {**body, "owner_enabled": False, "owner_enabled_request": {"id": 41, "value": 1}}  # noqa: E731
    tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path)), owner_patch=held))

    # Act
    code = sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert "site owner on" not in out
    assert "site owner asked for: level 1 (propose)" in out and "waits for the owner: approve action #41 on" in out


def test_owner_says_which_changes_wait_for_owner_including_the_owner_and_the_kill_date(sp, monkeypatch, capsys):
    # Arrange
    tracker(sp, monkeypatch, {("PATCH", "/api/projects/shipit/owner"): {
        "owner_enabled": False, "owner_enabled_request": {"id": 5, "value": 1},
        "kill_on": "2027-02-04", "kill_on_request": {"id": 6, "value": "2027-03-01"}, "cadence": "daily"}})

    # Act
    sp.main(["owner", "shipit", "--enable", "--kill-on", "2027-03-01", "--cadence", "daily"])

    # Assert
    out = capsys.readouterr().out
    assert "the site owner waits for the owner: approve action #5 on" in out
    assert "kill date 2027-03-01 waits for the owner: approve action #6 on" in out
    assert "shipit: cadence = daily" in out and "owner_enabled" not in out and "kill_on" not in out


def test_launch_runs_weekly_for_a_project_that_is_not_a_focus_product(sp, monkeypatch, tmp_path):
    # Arrange
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path), priority=4)))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    assert fake.sent("PATCH", "/api/projects/shipit/owner")[0]["cadence"] == "weekly"


def test_launch_keeps_a_charter_already_in_the_folder_and_sends_it(sp, monkeypatch, tmp_path):
    # Arrange
    (tmp_path / "GROWTH.md").write_text(A_CHARTER)
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path))))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    [body] = fake.sent("PATCH", "/api/projects/shipit/owner")
    assert (tmp_path / "GROWTH.md").read_text() == A_CHARTER
    assert body["charter_md"] == A_CHARTER and body["charter_path"] == "GROWTH.md"


def test_launch_leaves_a_growth_md_that_is_not_a_charter_alone(sp, monkeypatch, tmp_path):
    # Arrange
    (tmp_path / "GROWTH.md").write_text("# Growth notes\n\nSomething else entirely.\n")
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path))))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    [body] = fake.sent("PATCH", "/api/projects/shipit/owner")
    assert (tmp_path / "GROWTH.md").read_text() == "# Growth notes\n\nSomething else entirely.\n"
    assert "Owner to fill" in body["charter_md"] and "charter_path" not in body


def test_launch_with_no_folder_on_this_machine_sends_the_charter_to_the_tracker_only(sp, monkeypatch, tmp_path):
    # Arrange
    gone = tmp_path / "not-here"
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(gone))))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    [body] = fake.sent("PATCH", "/api/projects/shipit/owner")
    assert not gone.exists()
    assert body["charter_md"].startswith("# Ship It: growth charter") and "charter_path" not in body


def test_launch_leaves_an_owner_that_is_already_on_alone(sp, monkeypatch, tmp_path):
    # Arrange
    fake = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path)), owner_enabled=True))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    assert fake.sent("PATCH", "/api/projects/shipit/owner") == []
    assert not (tmp_path / "GROWTH.md").exists()


def test_launch_starts_no_owner_when_the_agent_must_leave_the_project_alone(sp, monkeypatch, tmp_path):
    # Arrange
    off = tracker(sp, monkeypatch, launch_routes(project_page(local_path=str(tmp_path), agent_mode="off")))

    # Act
    sp.main(["launch", "shipit", "--day", "2026-11-22"])
    sp.main(["launch", "shipit", "--day", "2026-11-22", "--no-owner"])

    # Assert
    assert "/api/projects/shipit/owner" not in off.paths()
    assert not (tmp_path / "GROWTH.md").exists()


def test_launch_before_the_tracker_has_owners_writes_the_charter_and_says_what_to_run(sp, monkeypatch, tmp_path,
                                                                                      capsys):
    # Arrange
    routes = launch_routes(project_page(local_path=str(tmp_path)))
    del routes[("GET", "/api/projects/shipit/owner")], routes[("PATCH", "/api/projects/shipit/owner")]
    tracker(sp, monkeypatch, routes)

    # Act
    code = sp.main(["launch", "shipit", "--day", "2026-11-22"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0 and (tmp_path / "GROWTH.md").exists()
    assert "has no site owners yet" in out
    assert f"sp owner shipit --enable --level 1 --cadence daily --kill-on 2027-02-04 --charter {tmp_path / 'GROWTH.md'}" in out


def test_a_bad_launch_day_is_refused_before_anything_is_written(sp, monkeypatch):
    # Arrange
    fake = tracker(sp, monkeypatch, {})

    # Act
    with pytest.raises(SystemExit):
        sp.main(["launch", "shipit", "--day", "22/11/2026"])

    # Assert
    assert fake.calls == []


# ---- sp owner ----

def test_owner_flags_become_one_patch(sp, monkeypatch, tmp_path):
    # Arrange
    charter = tmp_path / "GROWTH.md"
    charter.write_text(A_CHARTER)
    fake = tracker(sp, monkeypatch, {("PATCH", "/api/projects/shipit/owner"): lambda body: {**body, "level": 1}})

    # Act
    sp.main(["owner", "shipit", "--enable", "--stage", "2", "--level", "1", "--cadence", "weekly", "--kill-on",
             "none", "--charter", str(charter), "--channel", "Search", "--goal-metric", "Weekly visitors"])
    sp.main(["owner", "shipit", "--unpin", "--disable"])

    # Assert
    first, second = fake.sent("PATCH", "/api/projects/shipit/owner")
    assert first == {"owner_enabled": True, "stage": 2, "level": 1, "cadence": "weekly", "kill_on": None,
                     "charter_md": A_CHARTER, "channel": "Search", "goal_metric": "Weekly visitors", "author": "owner"}
    assert second == {"owner_enabled": False, "stage": None, "author": "owner"}


@pytest.mark.parametrize("argv", [
    ["owner", "shipit", "--stage", "1", "--unpin"],
    ["owner", "shipit", "--enable", "--disable"],
    ["owner", "shipit", "--stage", "5"],
    ["owner", "shipit", "--level", "3"],
    ["owner", "shipit", "--kill-on", "soon"],
])
def test_owner_refuses_flags_that_contradict_or_make_no_sense(sp, monkeypatch, argv):
    # Arrange
    fake = tracker(sp, monkeypatch, {})

    # Act
    with pytest.raises(SystemExit):
        sp.main(argv)

    # Assert
    assert fake.calls == []


def test_owner_refuses_the_raw_template_as_a_charter(sp, monkeypatch):
    # Arrange
    fake = tracker(sp, monkeypatch, {})

    # Act
    with pytest.raises(SystemExit):
        sp.main(["owner", "shipit", "--charter", str(ROOT / "templates" / "GROWTH.md")])

    # Assert
    assert fake.calls == []


def test_a_change_the_tracker_holds_for_owner_says_who_approves_it(sp, monkeypatch, capsys):
    # Arrange
    tracker(sp, monkeypatch, {("PATCH", "/api/projects/shipit/owner"): {
        "level": 1, "level_request": {"id": 77, "value": 2},
        "stage": 1, "stage_request": {"id": 78, "value": 3}, "cadence": "daily"}})

    # Act
    sp.main(["owner", "shipit", "--level", "2", "--stage", "3", "--cadence", "daily"])

    # Assert
    out = capsys.readouterr().out
    assert "level 2 waits for the owner: approve action #77 on" in out and "/#/agent" in out
    assert "stage 3 waits for the owner: approve action #78" in out
    assert "shipit: cadence = daily" in out and "stage = 1" not in out and "level = 1" not in out


def test_owner_without_flags_shows_the_brief(sp, monkeypatch, capsys):
    # Arrange
    brief = {
        "project": {"name": "Ship It"},
        "owner": {"owner_enabled": True, "stage": 1, "stage_name": "Getting found", "stage_source": "auto",
                  "stage_why": "12 visitors a week", "level": 1, "level_name": "Propose", "cadence": "daily",
                  "due": False, "why_not_due": "ran today", "last_run_at": "2026-11-22T06:30:00Z",
                  "weekly_budget_usd": 3.0, "spent_week_usd": 1.25, "remaining_usd": 1.75, "kill_on": "2027-02-04",
                  "days_to_kill": 74, "channel": "Search", "goal_metric": "Weekly visitors"},
        "level": {"merged_streak": 2, "promote_after": 3},
        "charter": {"present": True, "markdown": A_CHARTER, "path": "GROWTH.md"},
        "experiment": None,
        "funnel": {"last_7_days": {"visit": 12, "signup": None, "checkout": None, "paid": None}},
        "spend": {"envelope": {"launch_budget_gbp": 0, "max_drawdown_gbp": 0}, "spending_on": False,
                  "why_not": "no launch budget"},
        "waiting_for_owner": {"approvals": [{"id": 5, "title": "Post the launch thread"}], "tasks": []},
    }
    tracker(sp, monkeypatch, {("GET", "/api/projects/shipit/owner"): brief})

    # Act
    code = sp.main(["owner", "shipit"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert "site owner on" in out and "stage 1 getting found (auto): 12 visitors a week" in out
    assert "merged in a row with no harm: 2 of 3" in out and "due now: no (ran today)" in out
    assert "$1.25 spent of $3.00, $1.75 left" in out and "kill date: 2027-02-04 (74 days)" in out
    assert "funnel, 7 days: visit 12 · signup not measured · checkout not measured · paid not measured" in out
    assert "spending off (no launch budget)" in out and "#5 Post the launch thread" in out


# ---- sp budget: the owner only, and it never approves ----

def test_budget_asks_for_the_envelope_and_never_approves_it(sp, monkeypatch, capsys):
    # Arrange
    fake = tracker(sp, monkeypatch, {("PUT", "/api/projects/shipit/spend/envelope"):
                                     {"waiting_for_owner": True, "action": {"id": 12}}})

    # Act
    code = sp.main(["budget", "shipit", "--launch", "£200", "--drawdown", "50"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert fake.sent("PUT", "/api/projects/shipit/spend/envelope") == [
        {"launch_budget_gbp": 200.0, "max_drawdown_gbp": 50.0, "author": "owner"}]
    assert not any("approve" in path for path in fake.paths())
    assert "Nothing changes until the owner approves action #12" in out


def test_budget_inside_owners_delegated_limits_says_it_was_approved_at_once(sp, monkeypatch, capsys):
    # Arrange: the tracker approved the request under the owner's limits as it was made
    fake = tracker(sp, monkeypatch, {("PUT", "/api/projects/shipit/spend/envelope"):
                                     {"waiting_for_owner": False, "approved_under_limit": True, "action": {"id": 14}}})

    # Act
    code = sp.main(["budget", "shipit", "--launch", "40", "--drawdown", "40"])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert not any("approve" in path for path in fake.paths())
    assert "Approved at once under the owner's delegated limits (action #14)" in out
    assert "Nothing changes until the owner approves" not in out


def test_budget_outside_owners_delegated_limits_says_which_limit(sp, monkeypatch, capsys):
    # Arrange
    tracker(sp, monkeypatch, {("PUT", "/api/projects/shipit/spend/envelope"):
                              {"waiting_for_owner": True, "approved_under_limit": False, "action": {"id": 15},
                               "limit_why": "its launch budget of £80.00 is above your per-site limit of £60.00"}})

    # Act
    sp.main(["budget", "shipit", "--launch", "80", "--drawdown", "40"])

    # Assert
    out = capsys.readouterr().out
    assert "Nothing changes until the owner approves action #15" in out
    assert "outside their limits: its launch budget of £80.00 is above your per-site limit of £60.00" in out


def test_budget_asks_for_the_portfolio_caps(sp, monkeypatch):
    # Arrange
    fake = tracker(sp, monkeypatch, {("PUT", "/api/spend/settings"): {"action": {"id": 13}}})

    # Act
    sp.main(["budget", "--portfolio-drawdown", "300", "--monthly", "1,000.50"])

    # Assert
    assert fake.sent("PUT", "/api/spend/settings") == [
        {"portfolio_max_drawdown_gbp": 300.0, "portfolio_monthly_cap_gbp": 1000.5, "author": "owner"}]


@pytest.mark.parametrize("argv", [
    ["budget", "shipit", "--launch", "10"],
    ["budget", "shipit", "--drawdown", "10"],
    ["budget", "shipit", "--launch", "-5", "--drawdown", "1"],
    ["budget", "shipit", "--launch", "lots", "--drawdown", "1"],
    ["budget", "shipit", "--launch", "2000000", "--drawdown", "1"],
    ["budget", "shipit", "--launch", "1", "--drawdown", "1", "--monthly", "3"],
    ["budget", "--monthly", "5"],
    ["budget", "--launch", "5", "--drawdown", "5"],
])
def test_budget_needs_both_figures_in_the_right_place_and_no_odd_amounts(sp, monkeypatch, argv):
    # Arrange
    fake = tracker(sp, monkeypatch, {})

    # Act
    with pytest.raises(SystemExit):
        sp.main(argv)

    # Assert
    assert [c for c in fake.calls if c[0] == "PUT"] == []


def test_budget_drops_the_author_when_the_tracker_does_not_take_it(sp, monkeypatch):
    # Arrange
    def envelope(body):
        if "author" in body:
            raise sp.Refused(422, "author: extra inputs are not permitted")
        return {"action": {"id": 14}}
    fake = tracker(sp, monkeypatch, {("PUT", "/api/projects/shipit/spend/envelope"): envelope})

    # Act
    code = sp.main(["budget", "shipit", "--launch", "100", "--drawdown", "40"])

    # Assert
    assert code == 0
    assert fake.sent("PUT", "/api/projects/shipit/spend/envelope")[-1] == {"launch_budget_gbp": 100.0,
                                                                          "max_drawdown_gbp": 40.0}


def test_budget_away_from_home_is_queued_for_later(sp, monkeypatch):
    # Arrange
    def away(method, path, body=None, timeout=20):
        raise sp.Unreachable("could not reach the tracker")
    monkeypatch.setattr(sp, "call", away)

    # Act
    code = sp.main(["budget", "shipit", "--launch", "100", "--drawdown", "40"])

    # Assert
    assert code == 0
    queued = sp.QUEUE.read_text()
    assert '"/api/projects/shipit/spend/envelope"' in queued and '"author": "owner"' in queued


# ---- sp spend ----

def test_spend_shows_a_project_and_the_portfolio(sp, monkeypatch, capsys):
    # Arrange
    project = {"project": "shipit", "name": "Ship It", "envelope": {"launch_budget_gbp": 200, "max_drawdown_gbp": 50,
                                                                    "started_at": "2026-11-23T09:00:00Z"},
               "spent_gbp": 20, "committed_gbp": 30, "revenue_since_gbp": 5, "revenue_known": True,
               "drawdown_gbp": 15, "headroom_gbp": 5, "spending_on": True, "frozen": False,
               "items": [{"id": 3, "status": "approved", "vendor": "Google Ads", "what": "Search trial",
                          "amount_gbp": 50, "approved_gbp": 50, "actual_gbp": 20, "starts_on": "2026-11-24",
                          "ends_on": "2026-11-30"}],
               "waiting_for_owner": [{"action_id": 9, "title": "Spend £40 on a listing"}]}
    portfolio = {"month": "2026-11", "spending_on": True, "frozen": False,
                 "settings": {"portfolio_max_drawdown_gbp": 300, "portfolio_monthly_cap_gbp": 100},
                 "totals": {"actual_gbp": 20, "spent_month_gbp": 20, "committed_gbp": 30, "revenue_since_gbp": 5,
                            "drawdown_gbp": 15, "drawdown_left_gbp": 255, "month_left_gbp": 50},
                 "projects": [{"slug": "shipit", "launch_budget_gbp": 200, "max_drawdown_gbp": 50, "actual_gbp": 20,
                               "drawdown_gbp": 15, "headroom_gbp": 5, "live_items": 1, "waiting_items": 1}],
                 "waiting_for_owner": []}
    tracker(sp, monkeypatch, {("GET", "/api/projects/shipit/spend"): project, ("GET", "/api/spend"): portfolio})

    # Act
    sp.main(["spend", "shipit"])
    sp.main(["spend"])

    # Assert
    out = capsys.readouterr().out
    assert "launch budget £200.00 · maximum drawdown £50.00" in out and "headroom £5.00" in out
    assert "#3 [approved] Google Ads: Search trial  asked £50.00, approved £50.00, spent £20.00" in out
    assert "waiting for the owner: #9 Spend £40 on a listing" in out
    assert "spending on" in out and "maximum drawdown £300.00 (£255.00 left)" in out
    assert re.search(r"shipit\s+launch\s+£200\.00", out) and "1 live  1 waiting" in out


def test_spend_before_the_tracker_has_a_ledger_says_so(sp, monkeypatch, capsys):
    # Arrange
    tracker(sp, monkeypatch, {})

    # Act
    code = sp.main(["spend"])

    # Assert
    assert code == 1 and "has no spend ledger yet" in capsys.readouterr().out


# ---- the charter template in this repository ----

def test_the_charter_template_has_the_nine_headings_in_order():
    # Arrange
    text = (ROOT / "templates" / "GROWTH.md").read_text()

    # Act
    found = [h for h in headings_in(text) if h in HEADINGS]

    # Assert
    assert found == list(HEADINGS)


def test_new_write_waits_for_earlier_queued_rename(sp, monkeypatch):
    path = "/api/projects/shipit"
    queued = {"method": "PATCH", "path": path, "body": {"name": "first"}}
    sp.QUEUE.write_text(json.dumps(queued) + "\n")
    fake = tracker(sp, monkeypatch, {("PATCH", path): sp.Refused(503, "temporary")})

    sp.main(["set", "shipit", "name=second"])
    fake.routes[("PATCH", path)] = {}
    sp.main(["flush"])

    assert fake.sent("PATCH", path) == [{"name": "first"}, {"name": "first"}, {"name": "second"}]
    assert not sp.QUEUE.exists()
