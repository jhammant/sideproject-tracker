"""Shared by the API tests: an app on a fresh temp database with small seed files, and helpers to fill it.

No network and no real collectors: the app is built with collect=False and tests that touch a collector swap in
a fake module.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import create_app  # noqa: E402

SEED_PROJECTS = {
    "projects": [
        {"slug": "pailpal", "name": "PailPal", "kind": "product", "status": "live", "tagline": "Bin day reminders",
         "url": "https://pailpal.example", "repo": "example-user/pailpal", "local_path": "~/dev/pailpal",
         "hosting": "railway", "revenue_model": "ads", "priority": 1, "tags": ["uk"], "launched_on": "2025-03-01",
         "hosts": ["pailpal.example", "www.pailpal.app"],
         "costs": [{"item": "pailpal.example domain", "amount_gbp": 12, "period": "year", "renews_on": "2026-12-01"}]},
        {"slug": "minigame", "name": "Mini Game", "kind": "game", "status": "live", "hosts": ["minigame.example.com"]},
        {"slug": "chat-ledger", "name": "chat-ledger", "kind": "oss", "status": "live",
         "repo": "https://github.com/example-user/chat-ledger"},
        {"slug": "someday", "name": "Someday", "kind": "idea", "status": "idea"},
    ],
    "ignore": [{"kind": "host", "key": "plex.home.example", "why": "home infrastructure"}],
}
SEED_PLAYBOOKS = {
    "patterns": [
        {"key": "sitemap", "label": "Sitemap", "group": "Search", "auto": True, "applies_to": ["product", "site", "game"],
         "why": "Search engines find pages faster", "how": "Serve /sitemap.xml"},
        {"key": "analytics", "label": "Analytics", "group": "Basics", "auto": True,
         "applies_to": ["product", "site", "game"], "why": "Know who visits", "how": "Add the shared loader"},
        {"key": "launch_post", "label": "Launch post", "group": "Launch", "auto": False,
         "applies_to": ["product", "game", "oss"], "why": "A first audience", "how": "Show HN"},
        {"key": "readme_quality", "label": "README", "group": "Basics", "auto": False, "applies_to": ["oss"],
         "why": "First impression", "how": "Screenshot, install, usage"},
    ],
    "playbooks": [{"kind": "product", "title": "Grow a product",
                   "steps": [{"title": "Fix search basics", "detail": "Sitemap first", "channel": "seo"}]}],
}
SEED_GROWTH = {
    "projects": {
        "pailpal": {
            "north_star": "visitors_30d", "north_star_target": 20000,
            "goals": [{"title": "20k visitors a month", "metric": "visitors_30d", "target": 20000, "due": "2027-01-31"}],
            "ideas": [{"title": "Council landing pages", "hypothesis": "Long-tail search", "change": "One page per council",
                       "channel": "seo", "metric": "visitors_30d", "impact": 8, "confidence": 6, "ease": 5},
                      {"title": "Email digest", "channel": "email", "impact": 4, "confidence": 5, "ease": 9}],
            "tasks": [{"title": "Submit the sitemap", "kind": "growth", "lane": "now"}],
        },
        "not-a-project": {"ideas": [{"title": "Ignored"}]},
    }
}


def write_seed(seed_dir: Path, projects=SEED_PROJECTS, playbooks=SEED_PLAYBOOKS, growth=SEED_GROWTH) -> Path:
    seed_dir.mkdir(parents=True, exist_ok=True)
    for name, data in (("projects.json", projects), ("playbooks.json", playbooks), ("growth.json", growth)):
        if data is not None:
            (seed_dir / name).write_text(json.dumps(data))
    return seed_dir


def make_app(tmp_path: Path, seeded: bool = True):
    """An app on tmp_path/test.db. The seed files are written once, so a second app on the same path is a restart."""
    seed_dir = tmp_path / "seed" if seeded else tmp_path / "no-seed"
    if seeded and not seed_dir.exists():
        write_seed(seed_dir)
    static = tmp_path / "static"
    static.mkdir(exist_ok=True)
    return create_app(bind_host="127.0.0.1", db_path=tmp_path / "test.db", seed_dir=seed_dir, static_dir=static, collect=False)


@pytest.fixture
def client(tmp_path):
    """An operator-configured test portfolio with four projects and an explicit model budget."""
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as test_client:
        test_client.post("/api/agent/budget", json={"weekly_usd": 100}).raise_for_status()
        yield test_client


@pytest.fixture
def empty(tmp_path):
    """A client on an app with no seed files at all."""
    with TestClient(make_app(tmp_path, seeded=False), base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


def connect(test_client):
    return db.connect(test_client.app.state.db_path)


def put_traffic(test_client, host: str, per_day: dict, metric: str = "visitors", source: str = "edge") -> None:
    """per_day maps days-ago (1 = yesterday) to a value."""
    conn = connect(test_client)
    today = db.today()
    from app.logic.util import shift
    for ago, value in per_day.items():
        db.put_host_metric(conn, host, shift(today, -ago), metric, value, source)
    conn.commit()
    conn.close()


def sql(test_client, statement: str, params: tuple = ()) -> list[dict]:
    conn = connect(test_client)
    try:
        found = [dict(r) for r in conn.execute(statement, params).fetchall()]
        conn.commit()
        return found
    finally:
        conn.close()
