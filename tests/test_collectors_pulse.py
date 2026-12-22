"""pulse: daily stats files. tests/fixtures/pulse/days holds made-up files in the real format."""
import json
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import FIXTURES, add_project, conn, no_network, setting  # noqa: E402,F401

from app import config, db  # noqa: E402
from app.collectors import common, pulse  # noqa: E402
from app.logic import revenue  # noqa: E402


@pytest.fixture
def pulse_days(monkeypatch):
    directory = FIXTURES / "pulse"
    monkeypatch.setattr(config, "PULSE_DIR", directory)
    return {path.stem: json.loads(path.read_text()) for path in (directory / "days").glob("*.json")}


@pytest.fixture
def revenue_days(monkeypatch):
    monkeypatch.setattr(config, "PULSE_DIR", FIXTURES / "pulse_revenue")


def day_file(tmp_path, monkeypatch, day, **content):
    """Write one made-up day file and point the collector at it."""
    days = tmp_path / "pulse" / "days"
    days.mkdir(parents=True, exist_ok=True)
    (days / f"{day}.json").write_text(json.dumps({"day": day, "sites": {}, "stars": None, "revenue": {},
                                                  "missing": [], "failed": [], **content}))
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "pulse")


def metric(conn, host, day, name):
    r = conn.execute("SELECT value, source FROM host_metrics WHERE host=? AND day=? AND metric=?",
                     (host, day, name)).fetchone()
    return (r["value"], r["source"]) if r else None


def project_metric(conn, project_id, day, name):
    r = conn.execute("SELECT value, source FROM project_metrics WHERE project_id=? AND day=? AND metric=?",
                     (project_id, day, name)).fetchone()
    return (r["value"], r["source"]) if r else None


def test_day_files_become_host_metrics(conn, pulse_days):
    add_project(conn, "glazefolio", ["glazefolio.example"])

    summary = pulse.collect(conn)

    for day, host, name in [
        ("2026-11-19", "glazefolio.example", "visitors"),
        ("2026-11-19", "glazefolio.example", "views"),
        ("2026-11-19", "glazefolio.example", "calls"),
        ("2026-11-04", "glazefolio.example", "views"),
        ("2026-11-19", "kilnroster.example", "callers"),
    ]:
        assert metric(conn, host, day, name) == (pulse_days[day]["sites"][host][name], "edge")
    days = [r["day"] for r in conn.execute("SELECT DISTINCT day FROM host_metrics ORDER BY day")]
    assert days == ["2026-11-04", "2026-11-11", "2026-11-18", "2026-11-19"]
    assert summary.startswith("4 day files to 2026-11-19")


def test_hosts_without_a_project_go_to_the_inbox_and_tracked_ones_do_not(conn, pulse_days):
    add_project(conn, "glazefolio", ["glazefolio.example"])

    pulse.collect(conn)

    found = {r["key"]: r for r in db.rows(conn, "SELECT * FROM discovered WHERE kind = 'host'")}
    assert "glazefolio.example" not in found
    assert {"kilnroster.example", "tilebarter.example", "slipchart.example", "wheel.studio.example"} <= set(found)
    detail = json.loads(found["kilnroster.example"]["detail"])
    assert detail["last_day"] == "2026-11-19" and detail["source"] == "edge"
    assert detail["days_seen"] == len(pulse_days)
    assert detail["visitors_7d"] == sum(pulse_days[day]["sites"]["kilnroster.example"]["visitors"]
                                        for day in ("2026-11-18", "2026-11-19"))
    assert found["kilnroster.example"]["state"] == "new"


def test_a_second_run_changes_nothing_and_never_resets_an_ignored_host(conn, pulse_days):
    pulse.collect(conn)
    conn.execute("UPDATE discovered SET state = 'ignored' WHERE key = 'sample.shed.example'")
    conn.commit()
    before = db.rows(conn, "SELECT * FROM host_metrics ORDER BY host, day, metric")

    pulse.collect(conn)

    assert db.rows(conn, "SELECT * FROM host_metrics ORDER BY host, day, metric") == before
    assert db.row(conn, "SELECT state FROM discovered WHERE key = 'sample.shed.example'")["state"] == "ignored"
    assert db.row(conn, "SELECT count(*) n FROM discovered WHERE key = 'kilnroster.example'")["n"] == 1


def test_a_host_filed_under_a_project_since_last_time_leaves_the_inbox(conn, pulse_days):
    pulse.collect(conn)
    pid = add_project(conn, "kilnroster", ["kilnroster.example"])

    pulse.collect(conn)

    row = db.row(conn, "SELECT state, project_id FROM discovered WHERE kind = 'host' AND key = 'kilnroster.example'")
    assert row == {"state": "assigned", "project_id": pid}


def test_loom_tailnet_localhost_and_ip_hosts_are_never_stored_or_discovered(conn, tmp_path, monkeypatch):
    row = {"visitors": 5, "views": 9, "errors": 0, "callers": 5, "calls": 9, "source": "edge"}
    day_file(tmp_path, monkeypatch, "2026-11-19", sites={
        "talltale.loom.home.example": row, "ghost.your-tailnet.ts.net": row, "localhost": row, "10.20.30.221": row,
        "WWW.Real-Site.com": row, "real-site.com": row,
    })

    pulse.collect(conn)

    assert [r["key"] for r in db.rows(conn, "SELECT key FROM discovered")] == ["real-site.com"]
    assert [r["host"] for r in db.rows(conn, "SELECT DISTINCT host FROM host_metrics")] == ["real-site.com"]
    assert metric(conn, "real-site.com", "2026-11-19", "views") == (18.0, "edge")   # www and bare added up


def test_stars_are_written_for_projects_whose_repo_matches(conn, pulse_days):
    deck = add_project(conn, "glaze-deck", repo="example-user/FixtureGlazeDeck")
    dial = add_project(conn, "kiln-dial", repo="https://github.com/example-user/fixture-kiln-dial.git")
    bare = add_project(conn, "tile-roll", repo="fixture-tile-roll")
    theirs = add_project(conn, "someone-elses", repo="other-example/fixture-clay-index")

    pulse.collect(conn)

    for day, snapshot in pulse_days.items():
        stars = snapshot["stars"]
        for project, repo in [(deck, "FixtureGlazeDeck"), (dial, "fixture-kiln-dial"), (bare, "fixture-tile-roll")]:
            expected = (stars["repos"][repo], "pulse") if stars else None
            assert project_metric(conn, project, day, "stars") == expected
    assert db.rows(conn, "SELECT * FROM project_metrics WHERE project_id = ?", (theirs,)) == []


def test_missing_sources_are_recorded(conn, pulse_days):
    pulse.collect(conn)

    assert setting(conn, "pulse_missing") == ["PostHog", "AdSense", "Stripe"]
    assert setting(conn, "pulse_status")["day"] == "2026-11-19"


def test_revenue_in_the_shape_pulse_py_writes_is_split_by_project(conn, revenue_days, tmp_path, monkeypatch):
    shutil.copytree(FIXTURES / "pulse_revenue" / "days", tmp_path / "p" / "days")
    (tmp_path / "p" / "days" / "2026-11-21.json").unlink()
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "p")
    bins = add_project(conn, "pailpal", ["pailpal.example"])
    quillmate = add_project(conn, "quillmate", ["quillmate.example"])

    summary = pulse.collect(conn)

    assert project_metric(conn, bins, "2026-11-20", "revenue_gbp") == (8.0, "pulse")        # 800p of AdSense
    assert project_metric(conn, quillmate, "2026-11-20", "revenue_gbp") == (19.0, "pulse")     # Stripe account QUILLMATE
    kept = setting(conn, "pulse_revenue")["2026-11-20"]
    assert kept["total_gbp"] == 27.64
    assert kept["attributed_gbp"] == 27.0
    assert kept["unattributed"] == {"not-a-project.example.co.uk": 0.64}
    assert kept["other_currencies"] == {"usd": 5.0}
    assert "revenue £27.64" in summary
    assert setting(conn, "pulse_missing") == ["PostHog"]
    assert setting(conn, "pulse_status")["unmeasured"] == {"catchmentcompass.example": "hosted on AWS, no PostHog tag"}


def test_revenue_in_the_spec_shape_is_attributed_and_the_rest_kept_as_a_total(conn, revenue_days):
    bins = add_project(conn, "pailpal", ["pailpal.example"])

    pulse.collect(conn)

    assert project_metric(conn, bins, "2026-11-21", "revenue_gbp") == (8.64, "pulse")
    kept = setting(conn, "pulse_revenue")["2026-11-21"]
    assert kept["total_gbp"] == 8.64 and kept["attributed_gbp"] == 8.64
    assert kept["unattributed"] == {"stripe:test_studio": 0.0}


def test_a_revenue_label_can_be_mapped_to_a_project_by_hand(conn, tmp_path, monkeypatch):
    studio = add_project(conn, "clay-studio")
    common.set_setting(conn, "pulse_revenue_map", {"stripe:test_studio": "clay-studio"})
    day_file(tmp_path, monkeypatch, "2026-11-19", revenue={"stripe": {"test_studio": {"gbp": 49}}})

    pulse.collect(conn)

    assert project_metric(conn, studio, "2026-11-19", "revenue_gbp") == (49.0, "pulse")


@pytest.mark.parametrize("revenue, hosts, labels, other", [
    ({}, {}, {}, {}),
    (None, {}, {}, {}),
    ("nonsense", {}, {}, {}),
    ({"adsense": 8.64}, {}, {"adsense": 8.64}, {}),
    ({"adsense": {"a.com": 1.5, "www.b.co.uk": 2}}, {"a.com": 1.5, "b.co.uk": 2.0}, {}, {}),
    ({"adsense": {"gbp": 10, "by_site": {"a.com": 4}}}, {"a.com": 4.0}, {"adsense": 6.0}, {}),
    ({"adsense": {"currency": "gbp", "day": 250, "month": 9000, "sites": {"a.com": 250}}}, {"a.com": 2.5}, {}, {}),
    ({"adsense": {"currency": "usd", "day": 250, "month": 9000, "sites": {"a.com": 250}}}, {}, {}, {"usd": 2.5}),
    ({"stripe": {"shop": {"day": {"gbp": 1250, "eur": 300}, "month": {"gbp": 99999}, "payments": 4}}},
     {}, {"stripe:shop": 12.5}, {"eur": 3.0}),
    ({"stripe": {"shop": {"day": {}, "month": {}, "payments": 0}}}, {}, {}, {}),
    ({"stripe": {"shop": {"gbp": 3}, "other": {"gbp": 0}}}, {}, {"stripe:shop": 3.0, "stripe:other": 0.0}, {}),
    ({"adsense": {"sites": {"10.20.30.1": 5, "a.com": 1}}}, {"a.com": 1.0}, {"adsense:10.20.30.1": 5.0}, {}),
    ({"weird": {"deep": {"deeper": {"deepest": {"a.com": 1}}}}, "list": [1, 2], "flag": True}, {"a.com": 1.0}, {}, {}),
])
def test_parse_revenue_copes_with_every_shape(revenue, hosts, labels, other):
    parsed = pulse.parse_revenue(revenue)

    assert (parsed.hosts, parsed.labels, parsed.other) == (hosts, labels, other)


def test_pence_and_host_values_are_checked_before_adding_them(conn, tmp_path, monkeypatch):
    day = "2026-11-19"
    account = {"day": {"gbp": 60_000_000_000_000}, "mrr": {"gbp": 60_000_000_000_000}}
    invalid = {"day": {"gbp": 10**400}, "mrr": {"gbp": 1e308}}
    day_file(tmp_path, monkeypatch, day, revenue={
        "stripe": {"a": account, "b": account, "bad": invalid},
        "adsense": {"sites": {"shop.example": 600_000_000_000, "bad.example": 1e308, "www.shop.example": 600_000_000_000}},
    })

    pulse.collect(conn)
    report = revenue.summary(conn, today="2026-11-20")

    assert report["last_30d"] == 2_400_000_000_000
    assert report["recurring"]["gbp"] == 1_200_000_000_000
    assert report["sources"][0] == {"source": "adsense", "gbp": 1_200_000_000_000}
    assert len(report["unattributed"]) == 3


def test_legacy_metrics_and_manual_overrides_keep_the_single_input_limit(tmp_path):
    with db.session(tmp_path / "old.db") as conn:
        conn.execute("""CREATE TABLE project_metrics (project_id INTEGER, day TEXT, metric TEXT, value REAL,
                        source TEXT, PRIMARY KEY (project_id, day, metric))""")
        conn.execute("INSERT INTO project_metrics VALUES (1, '2026-11-19', 'revenue_gbp', 1200000000000, 'pulse')")

        db.init(conn)
        before = revenue.by_day(conn, "2026-11-19", "2026-11-19")
        db.put_project_metric(conn, 1, "2026-11-19", "revenue_gbp", 1_200_000_000_000, "pulse", input_count=2)
        combined = revenue.by_day(conn, "2026-11-19", "2026-11-19")
        db.put_project_metric(conn, 1, "2026-11-19", "revenue_gbp", 1_200_000_000_000, "manual")
        overridden = revenue.by_day(conn, "2026-11-19", "2026-11-19")

    assert before == overridden == {}
    assert combined == {"2026-11-19": 1_200_000_000_000}


def test_edge_numbers_do_not_overwrite_what_posthog_measured(conn, pulse_days):
    db.put_host_metric(conn, "glazefolio.example", "2026-11-19", "visitors", 250, "posthog")
    db.put_host_metric(conn, "glazefolio.example", "2026-11-19", "views", 900, "posthog")
    conn.commit()

    pulse.collect(conn)

    assert metric(conn, "glazefolio.example", "2026-11-19", "visitors") == (250.0, "posthog")
    assert metric(conn, "glazefolio.example", "2026-11-19", "views") == (900.0, "posthog")
    assert metric(conn, "glazefolio.example", "2026-11-19", "errors") == (
        pulse_days["2026-11-19"]["sites"]["glazefolio.example"]["errors"], "edge")
    assert metric(conn, "glazefolio.example", "2026-11-18", "visitors")[1] == "edge"


def test_stars_from_github_or_typed_by_hand_are_left_alone(conn, pulse_days):
    pid = add_project(conn, "kiln-dial", repo="example-user/fixture-kiln-dial")
    db.put_project_metric(conn, pid, "2026-11-19", "stars", 40, "github")
    db.put_project_metric(conn, pid, "2026-11-18", "stars", 1, "manual")
    conn.commit()

    pulse.collect(conn)

    assert project_metric(conn, pid, "2026-11-19", "stars") == (40.0, "github")
    assert project_metric(conn, pid, "2026-11-18", "stars") == (1.0, "manual")
    assert project_metric(conn, pid, "2026-11-11", "stars")[1] == "pulse"


def test_no_pulse_directory_means_not_connected(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "nowhere")

    summary = pulse.collect(conn)

    assert summary.startswith("not connected")
    assert db.rows(conn, "SELECT * FROM host_metrics") == []


def test_a_broken_file_is_skipped_and_the_rest_still_read(conn, tmp_path, monkeypatch):
    day_file(tmp_path, monkeypatch, "2026-11-19", sites={"a-site.com": {"visitors": 3, "views": "lots", "source": "edge"}})
    days = tmp_path / "pulse" / "days"
    (days / "2026-11-18.json").write_text("{ not json")
    (days / "2026-11-17.json").write_text("[1, 2, 3]")
    (days / "notes.json").write_text("{}")

    summary = pulse.collect(conn)

    assert metric(conn, "a-site.com", "2026-11-19", "visitors") == (3.0, "edge")
    assert metric(conn, "a-site.com", "2026-11-19", "views") is None          # not a number: ignored
    assert "2 unreadable" in summary


def test_when_no_file_can_be_read_the_run_fails_clearly(conn, tmp_path, monkeypatch):
    (tmp_path / "pulse" / "days").mkdir(parents=True)
    (tmp_path / "pulse" / "days" / "2026-11-19.json").write_text("garbage")
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "pulse")

    with pytest.raises(common.CollectorError):
        pulse.collect(conn)


@pytest.mark.parametrize("day, sites, rest", [
    (1_000_000_000, [999_999_999.50], 0.50),                  # a real leftover beside a very large amount
    (8.64, [8.638], 0.002),                                   # part of a penny
    (0.3, [0.1, 0.2], None),                                  # 0.1 + 0.2 is not quite 0.3: noise, not money
    (1_000_000.3, [1_000_000.1, 0.2], None),
])
def test_a_leftover_is_kept_whatever_the_size_of_the_feed_and_noise_is_not(day, sites, rest):
    hosts = {f"site{n}.example": gbp for n, gbp in enumerate(sites)}

    found = pulse.parse_revenue({"adsense": {"gbp": day, "by_site": hosts}})

    assert found.labels == ({} if rest is None else {"adsense": pytest.approx(rest, abs=1e-6)})
