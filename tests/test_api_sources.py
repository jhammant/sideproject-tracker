"""Sources and collectors (faked: no real collector runs here), the Mac ingest, and static file serving."""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, empty, make_app, sql  # noqa: E402,F401

from fastapi.testclient import TestClient  # noqa: E402

from app import config, db  # noqa: E402
from app.api import sources as sources_api  # noqa: E402
from app.collectors import pulse  # noqa: E402
from app.logic.util import get_setting, shift  # noqa: E402


def test_unattributed_revenue_copy_matches_the_portfolio_total():
    page = (config.ROOT / "static" / "js" / "pages" / "sources.js").read_text()

    assert "included in the portfolio total but missing from every project's revenue" in page
    assert "and from the portfolio total" not in page


@pytest.fixture
def fake_collectors(monkeypatch):
    """Stands in for app.collectors: two collectors that record their runs the way the real runner does."""
    calls = []

    def run_collector(name: str) -> dict:
        calls.append(name)
        with db.session() as conn:               # the real runner opens its own connection the same way
            now = db.now()
            ok = name != "probe"
            run_id = conn.execute(
                "INSERT INTO collector_runs(collector, started_at, finished_at, ok, summary, error) VALUES(?,?,?,?,?,?)",
                (name, now, now, int(ok), "3 day files" if ok else "", "" if ok else "boom")).lastrowid
            return db.row(conn, "SELECT * FROM collector_runs WHERE id = ?", (run_id,))

    module = types.SimpleNamespace(COLLECTORS={"pulse": None, "probe": None, "custom": None},
                                   run_collector=run_collector, start_scheduler=lambda: calls.append("scheduler"),
                                   INTERVALS={"pulse": 600, "probe": 60}, is_running=lambda name: name == "probe")
    monkeypatch.setattr(sources_api, "collectors_module", lambda: module)
    module.calls = calls
    return module


@pytest.fixture
def no_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "")
    monkeypatch.setattr(config, "GITHUB_TOKEN", "")
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "no-pulse")
    monkeypatch.setattr(config, "LOOM_REGISTRY", tmp_path / "no-loom" / "registry.json")


# ---- sources ----

def test_sources_lists_every_collector_with_its_last_run_and_next_due(client, fake_collectors, no_keys):
    client.post("/api/collect/pulse")
    client.post("/api/collect/probe")

    data = client.get("/api/sources").json()
    by_name = {c["name"]: c for c in data["collectors"]}

    assert [c["name"] for c in data["collectors"]] == ["pulse", "loom", "probe", "audit", "github", "posthog", "custom"]
    assert data["scheduler_on"] is False
    assert set(by_name["pulse"]) == {"name", "what", "registered", "running", "every_minutes", "last_run", "last_ok_at",
                                     "next_due"}
    assert by_name["pulse"]["every_minutes"] == 10                       # the collectors' own schedule wins
    assert by_name["pulse"]["last_run"]["ok"] is True and by_name["pulse"]["last_run"]["summary"] == "3 day files"
    assert by_name["pulse"]["last_ok_at"] == by_name["pulse"]["last_run"]["finished_at"]
    assert by_name["pulse"]["next_due"] > data["now"]
    assert by_name["probe"]["last_run"]["ok"] is False and by_name["probe"]["last_run"]["error"] == "boom"
    assert by_name["probe"]["last_ok_at"] is None and by_name["probe"]["running"] is True
    assert by_name["audit"] == {"name": "audit", "what": by_name["audit"]["what"], "registered": False,
                                "running": False, "every_minutes": 1440, "last_run": None, "last_ok_at": None,
                                "next_due": data["now"]}
    assert by_name["custom"]["every_minutes"] is None and by_name["custom"]["next_due"] is None


def test_not_connected_lists_what_is_missing_with_a_command_each(client, fake_collectors, no_keys):
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_missing', '[\"PostHog\", \"Stripe\", \"Mystery\"]')")

    missing = {m["key"]: m for m in client.get("/api/sources").json()["not_connected"]}

    assert list(missing) == ["pulse:posthog", "pulse:stripe", "pulse:mystery", "POSTHOG_API_KEY", "GITHUB_TOKEN",
                             "SP_DISCORD_WEBHOOK", "mac_sync", "SP_PULSE_DIR", "SP_LOOM_REGISTRY"]
    assert missing["POSTHOG_API_KEY"]["command"] == "edit .env (see .env.example), then restart the app"
    assert "POSTHOG_API_KEY=<the key>" in missing["POSTHOG_API_KEY"]["why"]
    assert missing["pulse:posthog"]["command"] == "connect PostHog in the job that writes the daily stats files"
    assert missing["pulse:stripe"]["command"].startswith("connect Stripe (a restricted read-only key)")
    assert missing["pulse:mystery"]["label"] == "Mystery"
    assert all(set(m) == {"key", "label", "why", "command"} and m["command"] for m in missing.values())


def test_connected_things_are_not_listed(client, fake_collectors, monkeypatch, tmp_path):
    (tmp_path / "pulse" / "days").mkdir(parents=True)
    (tmp_path / "registry.json").write_text("{}")
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "set")
    monkeypatch.setattr(config, "GITHUB_TOKEN", "set")
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "pulse")
    monkeypatch.setattr(config, "LOOM_REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(config, "DISCORD_WEBHOOK", "set")
    client.post("/api/ingest/mac", json={})                                 # the Mac sync has just run

    assert client.get("/api/sources").json()["not_connected"] == []


def test_sources_survives_a_broken_collectors_package(client, monkeypatch, no_keys):
    def broken():
        raise ImportError("half written")
    monkeypatch.setattr(sources_api, "collectors_module", broken)

    data = client.get("/api/sources")

    assert data.status_code == 200
    assert [c["registered"] for c in data.json()["collectors"]] == [False] * 6
    assert client.post("/api/collect/pulse").status_code == 404


def test_collect_runs_one_collector_now_and_returns_its_row(client, fake_collectors):
    response = client.post("/api/collect/pulse")
    row = response.json()

    assert response.status_code == 200
    assert fake_collectors.calls == ["pulse"]
    assert row["collector"] == "pulse" and row["ok"] is True and row["summary"] == "3 day files"
    assert sql(client, "SELECT collector FROM collector_runs") == [{"collector": "pulse"}]   # written to this app's DB


def test_collect_unknown_name_is_404(client, fake_collectors):
    response = client.post("/api/collect/everything")

    assert response.status_code == 404
    assert response.json() == {"detail": "no collector called 'everything'"}
    assert fake_collectors.calls == []


def test_the_scheduler_starts_only_when_asked(tmp_path, monkeypatch):
    started = []
    module = types.SimpleNamespace(COLLECTORS={}, run_collector=None, start_scheduler=lambda: started.append(1))
    monkeypatch.setattr("app.main.importlib.import_module", lambda name, package=None: module)
    off = make_app(tmp_path, seeded=False)
    on = make_app(tmp_path, seeded=False)
    on.state.collect = True

    with TestClient(off, base_url="http://127.0.0.1:8765"):
        pass
    with TestClient(on, base_url="http://127.0.0.1:8765"):
        pass

    assert started == [1]


def test_each_app_uses_its_own_database_and_hands_config_back(tmp_path):
    before = config.DB_PATH

    with TestClient(make_app(tmp_path, seeded=False), base_url="http://127.0.0.1:8765") as started:
        inside = config.DB_PATH
        started.post("/api/projects", json={"name": "Only here"})

    assert inside == tmp_path / "test.db" and inside.exists()
    assert config.DB_PATH == before


# ---- ingest from the Mac ----

PAYLOAD = {
    "repos": [
        {"path": "/Users/owner/dev/pailpal/", "name": "pailpal", "remote": "git@github.com:example-user/pailpal.git",
         "last_commit": "2026-11-18T21:04:00Z", "commits_7d": 6, "commits_30d": 31, "dirty": True},
        {"path": "/Users/owner/dev/tools/history", "name": "history", "remote": "https://github.com/example-user/chat-ledger.git",
         "last_commit": "2026-10-01T09:00:00Z", "commits_7d": 0, "commits_30d": 2, "dirty": None},
        {"path": "/Users/owner/dev/new-thing", "name": "new-thing", "remote": "", "last_commit": None,
         "commits_7d": 1, "commits_30d": 1, "dirty": False},
    ],
    "hlsites": [
        {"url": "https://pailpal.example/", "title": "PailPal", "kind": "site", "listed": True, "updated": "2026-11-01"},
        {"url": "https://minigame.example.com", "title": "Mini Game", "kind": "play", "listed": True, "updated": ""},
        {"url": "https://labs.example/play/snake/", "title": "Snake", "kind": "play", "listed": False, "updated": ""},
    ],
    "railway": [{"project": "pailpal", "services": ["web", "worker"]}, {"project": "mystery-api", "services": ["api"]}],
}


def test_ingest_feeds_matched_projects_and_puts_the_rest_in_the_inbox(client):
    # Act
    response = client.post("/api/ingest/mac", json=PAYLOAD)
    result = response.json()

    # Assert: the summary
    assert response.status_code == 200
    assert {k: result[k] for k in ("repos", "hlsites", "railway")} == {
        "repos": {"matched": 2, "discovered": 1}, "hlsites": {"matched": 2, "discovered": 1},
        "railway": {"matched": 1, "discovered": 1}}
    assert {(m["kind"], m["project"]) for m in result["matched"]} == {
        ("local_repo", "pailpal"), ("local_repo", "chat-ledger"), ("hlsite", "pailpal"), ("hlsite", "minigame"),
        ("railway", "pailpal")}
    # Assert: commits land on the right projects, as today's numbers from the Mac
    metrics = sql(client, "SELECT p.slug, pm.metric, pm.value, pm.source, pm.day FROM project_metrics pm "
                          "JOIN projects p ON p.id = pm.project_id ORDER BY p.slug, pm.metric")
    assert [(m["slug"], m["metric"], m["value"], m["source"]) for m in metrics] == [
        ("chat-ledger", "commits", 0.0, "mac"), ("chat-ledger", "commits_30d", 2.0, "mac"),
        ("pailpal", "commits", 6.0, "mac"), ("pailpal", "commits_30d", 31.0, "mac")]
    assert {m["day"] for m in metrics} == {db.today()}
    # Assert: the unmatched are in the inbox, keyed as documented
    inbox = client.get("/api/inbox").json()["items"]
    assert [(i["kind"], i["key"], i["label"]) for i in inbox] == [
        ("hlsite", "https://labs.example/play/snake/", "Snake"),
        ("local_repo", "/Users/owner/dev/new-thing", "new-thing"),
        ("railway", "mystery-api", "mystery-api")]
    assert inbox[1]["detail"]["commits_30d"] == 1 and inbox[2]["detail"]["services"] == ["api"]


def test_ingest_fills_in_what_it_learns_and_feeds_last_push(client):
    client.post("/api/ingest/mac", json=PAYLOAD)

    projects = {p["slug"]: p for p in client.get("/api/projects").json()["projects"]}
    overview = {p["slug"]: p for p in client.get("/api/overview").json()["projects"]}
    conn = connect(client)
    last_commit = get_setting(conn, "mac_last_commit")
    conn.close()

    assert projects["pailpal"]["local_path"] == "~/dev/pailpal"                    # the owner's value is kept
    assert projects["chat-ledger"]["local_path"] == "/Users/owner/dev/tools/history"  # was empty: filled in
    assert last_commit == {"pailpal": "2026-11-18T21:04:00Z", "chat-ledger": "2026-10-01T09:00:00Z"}
    assert overview["pailpal"]["last_push"] == "2026-11-18T21:04:00Z"
    assert overview["pailpal"]["days_since_push"] is not None


def test_ingest_twice_does_not_duplicate_and_keeps_ignored_things_ignored(client):
    client.post("/api/ingest/mac", json=PAYLOAD)
    snake = next(i for i in client.get("/api/inbox").json()["items"] if i["kind"] == "hlsite")
    client.post(f"/api/inbox/{snake['id']}/ignore")

    client.post("/api/ingest/mac", json=PAYLOAD)

    assert client.get("/api/inbox").json()["counts"] == {"new": 2, "assigned": 0, "ignored": 2}
    assert sql(client, "SELECT COUNT(*) AS n FROM project_metrics")[0]["n"] == 4


def test_ingest_takes_matched_items_out_of_the_inbox(client):
    client.post("/api/ingest/mac", json={"repos": [PAYLOAD["repos"][2]]})
    item = client.get("/api/inbox").json()["items"][0]
    client.post("/api/projects", json={"name": "New Thing", "local_path": "/Users/owner/dev/new-thing"})

    client.post("/api/ingest/mac", json={"repos": [PAYLOAD["repos"][2]]})

    after = client.get("/api/inbox?state=assigned").json()["items"]
    assert [(i["id"], i["project"]) for i in after] == [(item["id"], "new-thing")]


@pytest.mark.parametrize("payload, status", [
    ({}, 200),
    ({"repos": [], "hlsites": [], "railway": [], "machine": "ghost"}, 200),      # extra keys are ignored
    ({"repos": [{"name": "no path"}]}, 422),
    ({"repos": [{"path": "/x", "commits_7d": -1}]}, 422),
    ({"repos": "everything"}, 422),
    ({"hlsites": [{"title": "no url"}]}, 422),
    ({"railway": [{"services": []}]}, 422),
])
def test_ingest_validates_its_input(client, payload, status):
    response = client.post("/api/ingest/mac", json=payload)

    assert response.status_code == status


# ---- static files ----

@pytest.fixture
def site(tmp_path):
    app = make_app(tmp_path, seeded=False)
    static = app.state.static_dir
    (static / "index.html").write_text("<!doctype html><title>Side Project Tracker</title>")
    (static / "js").mkdir()
    (static / "js" / "app.js").write_text("export const ok = true;")
    (static / "style.css").write_text("body{}")
    (tmp_path / "secret.txt").write_text("outside the static directory")
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


@pytest.mark.parametrize("path", ["/", "/index.html", "/plan", "/p/pailpal", "/static/"])
def test_the_console_is_served_for_the_root_and_unknown_paths(site, path):
    response = site.get(path)

    assert response.status_code == 200
    assert "<title>Side Project Tracker</title>" in response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path, content_type, text", [
    ("/js/app.js", "javascript", "export const ok"),
    ("/static/js/app.js", "javascript", "export const ok"),     # both spellings work
    ("/style.css", "text/css", "body{}"),
])
def test_static_files_are_served_with_their_type(site, path, content_type, text):
    response = site.get(path)

    assert response.status_code == 200
    assert content_type in response.headers["content-type"] and text in response.text


@pytest.mark.parametrize("path", ["/js/missing.js", "/favicon.ico", "/../secret.txt", "/%2e%2e/secret.txt",
                                  "/static/../../secret.txt"])
def test_missing_files_are_404_and_nothing_outside_static_is_served(site, path):
    response = site.get(path)

    assert response.status_code == 404 or "outside the static directory" not in response.text
    assert "outside the static directory" not in response.text


@pytest.mark.parametrize("method, path", [("get", "/api/nope"), ("post", "/api/nope"), ("get", "/api"),
                                          ("delete", "/api/projects"), ("get", "/api/tasks/1")])
def test_unknown_api_paths_are_json_404_or_405_never_the_console(site, method, path):
    response = getattr(site, method)(path)

    assert response.status_code in (404, 405)
    assert "detail" in response.json()


def test_no_index_yet_is_a_plain_404(empty):
    response = empty.get("/")

    assert response.status_code == 404
    assert response.json() == {"detail": "static/index.html does not exist yet"}


def test_unattributed_pulse_figures_use_the_same_completed_days_as_revenue(client, tmp_path, monkeypatch):
    folder = tmp_path / "pulse"
    (folder / "days").mkdir(parents=True)
    monkeypatch.setattr(config, "PULSE_DIR", folder)
    for offset, gbp in [(-31, 4), (-30, 2), (-1, 10), (0, 7)]:
        day = shift(db.today(), offset)
        data = {"day": day, "sites": {}, "revenue": {"stripe": {"shop": {"gbp": gbp}}}}
        (folder / "days" / f"{day}.json").write_text(json.dumps(data))
    assert client.post("/api/collect/pulse").json()["ok"]

    loose = client.get("/api/sources").json()["revenue"]
    revenue = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()

    assert loose["unattributed_gbp"] == revenue["last_30d"] == overview["revenue"]["last_30d"] == 12
    assert loose["unattributed"][0]["days"] == 2


@pytest.mark.parametrize("rate, sites, days, expected", [
    (0.004, 100, 1, 0.40), (0.006, 100, 1, 0.60), (0.004, 1, 10, 0.04), (0.000049, 200, 1, 0.01),
])
def test_pulse_keeps_fractional_ad_earnings_until_the_reporting_total(
        client, tmp_path, monkeypatch, rate, sites, days, expected):  # noqa: F811 (pytest fixture)
    folder = tmp_path / "pulse"
    (folder / "days").mkdir(parents=True)
    monkeypatch.setattr(config, "PULSE_DIR", folder)
    labels = {f"news{i}.example": rate for i in range(sites)}
    for offset in range(1, days + 1):
        day = shift(db.today(), -offset)
        data = {"day": day, "revenue": {"adsense": {"gbp": rate * sites, "by_site": labels}}}
        (folder / "days" / f"{day}.json").write_text(json.dumps(data))

    collected = client.post("/api/collect/pulse")
    sources = client.get("/api/sources").json()["revenue"]
    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()["revenue"]

    assert collected.json()["ok"]
    assert page["sources"] == [{"source": "adsense", "gbp": expected}]
    assert sources["unattributed_gbp"] == sources["total_gbp"] == page["unattributed_gbp"] == expected
    assert page["last_30d"] == page["paid"]["ads_last_30d"] == overview["last_30d"] == expected
    for report in (page, sources):
        assert sum(row["gbp"] for row in report["unattributed"]) == pytest.approx(rate * sites * days)
    weeks = client.get("/api/scorecard").json()["weeks"]
    for week in weeks:
        if week["days_counted"]:
            assert week["revenue_gbp"] == round(rate * sites * week["days_counted"], 2)


@pytest.mark.parametrize("rounded, expected", [(0, 0.40), (0.01, 0.60)])
def test_old_pulse_days_keep_the_unrounded_sum_when_only_the_labels_lost_precision(
        client, rounded, expected):  # noqa: F811 (pytest fixture)
    day = shift(db.today(), -1)
    labels = {f"news{i}.example": rounded for i in range(100)}
    entry = {"total_gbp": expected, "attributed_gbp": 0, "unattributed_gbp": expected,
             "unattributed": labels, "sources": {"adsense": expected}}
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_revenue', ?)", (json.dumps({day: entry}),))

    page = client.get("/api/revenue").json()
    sources = client.get("/api/sources").json()["revenue"]

    assert page["last_30d"] == page["unattributed_gbp"] == sources["total_gbp"] == expected


@pytest.mark.parametrize("mapped", [False, True])
@pytest.mark.parametrize("first, second, expected", [
    (600_000_000_000, 600_000_000_000, 1_200_000_000_000),
    (1e308, 10, 10),
    (1_000_000_000_001, -10, -10),
])
def test_pulse_validates_accounts_before_combining_them(client, tmp_path, monkeypatch, mapped, first, second, expected):
    day = shift(db.today(), -1)
    folder = tmp_path / "pulse"
    (folder / "days").mkdir(parents=True)
    monkeypatch.setattr(config, "PULSE_DIR", folder)
    accounts = {"shop-a": {"gbp": first}, "shop-b": {"gbp": second}}
    if mapped:
        for label in accounts:
            client.post("/api/sources/revenue-map", json={"label": f"stripe:{label}", "project": "pailpal"}).raise_for_status()
    data = {"day": day, "revenue": {"stripe": accounts}}
    (folder / "days" / f"{day}.json").write_text(json.dumps(data))

    collected = client.post("/api/collect/pulse")
    sources = client.get("/api/sources").json()["revenue"]
    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()

    assert collected.json()["ok"]
    assert sources["total_gbp"] == page["last_30d"] == overview["revenue"]["last_30d"] == expected
    assert sources["attributed_gbp"] == (expected if mapped else 0)
    assert sources["unattributed_gbp"] == (0 if mapped else expected)
    assert page["series"]["gbp"][-1] == sum(s["gbp"] for s in page["sources"]) == expected
    if mapped:
        assert next(p for p in page["projects"] if p["slug"] == "pailpal")["last_30d"] == expected
        assert client.get("/api/projects/pailpal").json()["metrics"]["series"]["revenue_gbp"][-2] == expected


@pytest.mark.parametrize("first, second, expected", [
    (600_000_000_000, 600_000_000_000, 1_200_000_000_000),
    (1e308, 10, 10),
])
def test_old_pulse_totals_can_be_recovered_from_individual_labels(client, first, second, expected):
    day = shift(db.today(), -1)
    labels = {"stripe:a": first, "stripe:b": second}
    entry = {"total_gbp": first + second, "unattributed_gbp": first + second, "attributed_gbp": 0,
             "unattributed": labels, "sources": labels}
    sql(client, "INSERT INTO settings(key, value) VALUES('pulse_revenue', ?)", (json.dumps({day: entry}),))

    sources = client.get("/api/sources").json()["revenue"]
    page = client.get("/api/revenue").json()
    overview = client.get("/api/overview").json()

    assert sources["total_gbp"] == sources["unattributed_gbp"] == expected
    assert page["last_30d"] == overview["revenue"]["last_30d"] == expected
    assert sum(row["gbp"] for row in page["unattributed"]) == expected


def test_pulse_keeps_the_part_of_a_penny_a_feed_did_not_place(client, tmp_path, monkeypatch):  # noqa: F811
    # Arrange: thirty days of £0.01, of which the feed places £0.006 on a tracked site
    folder = tmp_path / "pulse"
    (folder / "days").mkdir(parents=True)
    monkeypatch.setattr(config, "PULSE_DIR", folder)
    for ago in range(1, 31):
        day = shift(db.today(), -ago)
        (folder / "days" / f"{day}.json").write_text(json.dumps(
            {"day": day, "revenue": {"adsense": {"gbp": 0.01, "by_site": {"pailpal.example": 0.006}}}}))

    # Act
    collected = client.post("/api/collect/pulse").json()
    page, sources = client.get("/api/revenue").json(), client.get("/api/sources").json()["revenue"]

    # Assert
    assert collected["ok"]
    assert page["last_30d"] == sources["total_gbp"] == 0.30
    assert (sources["attributed_gbp"], sources["unattributed_gbp"]) == (0.18, 0.12)
    assert page["sources"] == [{"source": "adsense", "gbp": 0.30}]


def test_pulse_does_not_invent_a_remainder_from_floating_point_noise():
    revenue = pulse.parse_revenue({"adsense": {"gbp": 0.3, "by_site": {"a.example": 0.1, "b.example": 0.2}}})

    assert revenue.labels == {}
