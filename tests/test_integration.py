"""The parts working together: the demo seed files (demo/ with seed/playbooks.json) through the real app, and the seams between the collectors,
the API and the console that only showed when everything was run at once.

No network. The collectors read tests/fixtures; nothing probes a live host.
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

from collectors_support import add_project, conn, no_network  # noqa: E402,F401
from fastapi.testclient import TestClient  # noqa: E402

from app import config, db  # noqa: E402
from app.collectors import loom, pulse  # noqa: E402
from app.main import create_app  # noqa: E402

# The seed a demo start reads: the made-up portfolio in demo/ and the real pattern catalogue.
SEED = Path(tempfile.mkdtemp(prefix="sp-demo-seed-"))
for _name, _src in (("playbooks.json", ROOT / "seed"), ("projects.json", ROOT / "demo"), ("growth.json", ROOT / "demo")):
    shutil.copy(_src / _name, SEED / _name)
FIXTURES = ROOT / "tests" / "fixtures"
COUNTED = ("projects", "project_hosts", "patterns", "goals", "tasks", "experiments", "costs", "discovered")


def seed_file(name: str) -> dict:
    return json.loads((SEED / name).read_text())


def counts(path) -> dict:
    with db.session(path) as c:
        return {table: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in COUNTED}


def ignore(conn, kind: str, key: str, why: str) -> None:
    conn.execute("INSERT INTO discovered(kind, key, label, detail, state, first_seen, last_seen) VALUES(?,?,?,?,?,?,?)",
                 (kind, key, key, json.dumps({"why": why}), "ignored", db.now(), db.now()))


# ---- the demo seed ----

def test_the_demo_seed_loads_whole_and_a_second_start_adds_nothing(tmp_path):
    # Arrange: what the three files say should exist
    projects, playbooks, growth = seed_file("projects.json"), seed_file("playbooks.json"), seed_file("growth.json")
    kinds = {p["slug"]: p["kind"] for p in projects["projects"]}
    plans = growth["projects"].values()
    expected = {
        "projects": len(projects["projects"]),
        "project_hosts": sum(len(p.get("hosts", [])) for p in projects["projects"]),
        "patterns": sum(1 for kind in kinds.values() for p in playbooks["patterns"] if kind in p["applies_to"]),
        "goals": sum(len(plan.get("goals", [])) for plan in plans),
        "tasks": sum(len(plan.get("tasks", [])) for plan in plans) + len(growth["portfolio"]["tasks"]),
        "experiments": sum(len(plan.get("ideas", [])) for plan in plans),
        "costs": sum(len(p.get("costs", [])) for p in projects["projects"]),
        "discovered": len(projects["ignore"]),
    }
    path = tmp_path / "demo.db"

    # Act: start twice on the same database
    with TestClient(create_app(bind_host="127.0.0.1", db_path=path, seed_dir=SEED, collect=False),
                    base_url="http://127.0.0.1:8765") as client:
        first, report = counts(path), client.app.state.seed
        catalogue = client.get("/api/patterns").json()
        off = client.get("/api/projects/shed-swap").json()["project"]["agent_mode"]
    with TestClient(create_app(bind_host="127.0.0.1", db_path=path, seed_dir=SEED, collect=False),
                    base_url="http://127.0.0.1:8765") as client:
        second, again = counts(path), client.app.state.seed

    # Assert
    assert first == expected
    assert report["problems"] == [] and again["problems"] == []
    assert second == first
    assert all(again[key] == 0 for key in again if key.endswith("_added")) and again["ignored"] == 0
    assert len(catalogue["patterns"]) == len(playbooks["patterns"])
    assert off == "off"                                   # the seed's agent_mode is honoured, not defaulted to auto


def test_every_growth_slug_is_a_seeded_project():
    slugs = {p["slug"] for p in seed_file("projects.json")["projects"]}

    unknown = set(seed_file("growth.json")["projects"]) - slugs

    assert unknown == set()


# ---- the inbox ----

def test_rediscovering_an_ignored_item_keeps_it_ignored_and_keeps_the_reason(conn):
    ignore(conn, "host", "plex.example.com", "home infrastructure")

    db.discover(conn, "host", "plex.example.com", "plex.example.com", {"visitors_7d": 3})
    db.discover(conn, "host", "new.example.com", "new.example.com", {"visitors_7d": 1})
    db.discover(conn, "host", "new.example.com", "new.example.com", {"visitors_7d": 2})

    rows = {r["key"]: r for r in db.rows(conn, "SELECT * FROM discovered")}
    assert rows["plex.example.com"]["state"] == "ignored"
    assert json.loads(rows["plex.example.com"]["detail"]) == {"visitors_7d": 3, "why": "home infrastructure"}
    assert json.loads(rows["new.example.com"]["detail"]) == {"visitors_7d": 2}


def test_a_collector_only_counts_what_really_shows_in_the_inbox(conn, monkeypatch):
    # Arrange: the fixture registry has 8 public or gated apps; two are on the ignore list
    monkeypatch.setattr(config, "LOOM_REGISTRY", FIXTURES / "loom" / "registry.json")
    ignore(conn, "loom_app", "test-mould-desk", "a utility, not a project")
    ignore(conn, "loom_app", "test-wax-clock", "a test app")

    summary = loom.collect(conn)

    new = conn.execute("SELECT COUNT(*) FROM discovered WHERE kind = 'loom_app' AND state = 'new'").fetchone()[0]
    assert new == 6
    assert summary.endswith("0 belong to a project, 6 in the inbox, 2 already filed or ignored")


def test_pulse_says_how_many_untracked_hosts_were_already_ignored(conn, monkeypatch):
    monkeypatch.setattr(config, "PULSE_DIR", FIXTURES / "pulse")
    first = pulse.collect(conn)                            # nothing tracked or ignored yet: every host is new
    hosts = [r["key"] for r in db.rows(conn, "SELECT key FROM discovered WHERE kind = 'host' ORDER BY key")]
    conn.execute("UPDATE discovered SET state = 'ignored' WHERE key = ?", (hosts[0],))
    add_project(conn, "tracked", [hosts[1]])

    second = pulse.collect(conn)

    n = len(hosts)
    assert f"{n} hosts (0 tracked, {n} in the inbox)" in first
    assert f"{n} hosts (1 tracked, {n - 2} in the inbox, 1 already filed or ignored)" in second


# ---- responses the console and the agent read ----

@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(bind_host="127.0.0.1", db_path=tmp_path / "sp.db", seed_dir=SEED, collect=False),
                    base_url="http://127.0.0.1:8765") as c:
        yield c


def test_the_brief_does_not_repeat_each_how_to_for_every_project(client):
    brief = client.get("/api/agent/brief?full=true")

    body = brief.json()
    gaps = [gap for project in body["projects"] for gap in project["pattern_gaps"]]
    assert gaps and all("how" not in gap for gap in gaps)
    how = {pattern["key"]: pattern["how"] for pattern in body["patterns"]}
    assert {gap["key"] for gap in gaps} <= set(how)        # every gap can be looked up in the catalogue, once
    repeated = sum(len(how[gap["key"]]) for gap in gaps)
    assert repeated > len(brief.content) // 2              # the text left out is a large share of the brief


def test_big_responses_are_compressed(client):
    plain = client.get("/api/patterns", headers={"Accept-Encoding": "identity"})

    packed = client.get("/api/patterns", headers={"Accept-Encoding": "gzip"})

    assert packed.headers["content-encoding"] == "gzip"
    assert packed.json() == plain.json()
    assert int(packed.headers["content-length"]) < len(plain.content) / 5
