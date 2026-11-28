"""Loom discovery from a fictional pottery studio's app registry."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import FIXTURES, add_project, conn, no_network, setting  # noqa: E402,F401

from app import config, db  # noqa: E402
from app.collectors import common, loom  # noqa: E402

REGISTRY = FIXTURES / "loom" / "registry.json"


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(config, "LOOM_REGISTRY", REGISTRY)


def inbox(conn) -> dict:
    return {r["key"]: {**r, "detail": json.loads(r["detail"])}
            for r in db.rows(conn, "SELECT * FROM discovered WHERE kind = 'loom_app'")}


def test_public_and_gated_apps_are_discovered_and_private_and_internal_ones_are_not(conn, registry):
    summary = loom.collect(conn)

    found = inbox(conn)
    assert set(found) == {"test-swatch-wall", "test-wheel-laps", "glazefolio", "tilebarter", "test-slip-board", "test-mould-desk",
                          "test-kiln-rota", "test-wax-clock"}
    assert "test-cone-bell" not in found and "test-clay-cards" not in found
    assert found["test-mould-desk"]["detail"]["access"] == "gated"
    assert found["test-wheel-laps"]["detail"]["runtime"] == "docker"
    assert found["test-wheel-laps"]["detail"]["description"].startswith("Practice timer for toy pottery wheels")
    assert summary.startswith("10 apps in the registry, 8 public or gated (7 running)")


def test_loom_addresses_are_never_passed_on_as_hosts(conn, registry):
    loom.collect(conn)

    found = inbox(conn)
    assert found["test-slip-board"]["detail"]["hosts"] == ["slipchart.example"]          # www form folded in
    assert found["test-slip-board"]["detail"]["public_url"] == ""                        # it is a *.loom.home.example URL
    assert found["glazefolio"]["detail"]["public_url"] == "https://glazefolio.example"
    assert found["tilebarter"]["detail"]["hosts"] == ["tilebarter.example"]
    assert found["test-mould-desk"]["detail"]["hosts"] == []
    everything = json.dumps([r["detail"] for r in found.values()]) + json.dumps(setting(conn, "loom_apps"))
    assert "loom.home.example" not in everything and "ts.net" not in everything


def test_the_latest_status_of_each_app_is_kept(conn, registry):
    loom.collect(conn)

    apps = setting(conn, "loom_apps")
    assert apps["test-wax-clock"]["status"] == "asleep"
    wall = apps["test-swatch-wall"]
    assert (wall["access"], wall["status"], wall["runtime"]) == ("public", "running", "static")
    assert wall["hosts"] == ["swatches.studio.example"]
    assert "test-cone-bell" not in apps


def test_an_app_that_already_belongs_to_a_project_stays_out_of_the_inbox(conn, registry):
    by_host = add_project(conn, "slipchart", ["slipchart.example"])
    by_name = add_project(conn, "test-wheel-laps")

    loom.collect(conn)

    found = inbox(conn)
    assert "test-slip-board" not in found and "test-wheel-laps" not in found
    apps = setting(conn, "loom_apps")
    assert apps["test-slip-board"]["project_id"] == by_host
    assert apps["test-wheel-laps"]["project_id"] == by_name


def test_an_app_filed_after_it_was_discovered_leaves_the_inbox(conn, registry):
    loom.collect(conn)
    pid = add_project(conn, "glazefolio", ["glazefolio.example"])

    loom.collect(conn)

    assert inbox(conn)["glazefolio"]["state"] == "assigned"
    assert inbox(conn)["glazefolio"]["project_id"] == pid


def test_a_bare_name_to_app_object_is_accepted(conn, tmp_path, monkeypatch):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "one": {"access": "public", "status": "running", "public_url": "https://one.example.com", "runtime": "node",
                "contract": {"metadata": {"description": "First"}}},
        "two": {"access": "private", "status": "running"},
        "odd": "not an app",
        "bare": {"access": "gated", "status": "stopped", "hostname": "bare.example.com", "contract": None},
    }))
    monkeypatch.setattr(config, "LOOM_REGISTRY", path)

    loom.collect(conn)

    found = inbox(conn)
    assert set(found) == {"one", "bare"}
    assert found["one"]["detail"]["description"] == "First"
    assert found["bare"]["detail"]["hosts"] == ["bare.example.com"]


def test_no_registry_means_not_connected(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOM_REGISTRY", tmp_path / "missing.json")

    assert loom.collect(conn).startswith("not connected")
    assert inbox(conn) == {}


@pytest.mark.parametrize("content", ["{ broken", "[1, 2]", '"text"'])
def test_an_unreadable_registry_fails_the_run_with_a_reason(conn, tmp_path, monkeypatch, content):
    path = tmp_path / "registry.json"
    path.write_text(content)
    monkeypatch.setattr(config, "LOOM_REGISTRY", path)

    with pytest.raises(common.CollectorError):
        loom.collect(conn)


def test_the_fixture_holds_nothing_that_looks_like_a_credential():
    text = REGISTRY.read_text().lower()

    for word in ("secret", "token", "password", "api_key", "bearer", "authorization", "private_key"):
        assert word not in text
