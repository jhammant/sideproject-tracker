"""Shared helpers for tests/test_collectors*.py.

Each test file puts this directory on sys.path and imports what it needs, including the `conn` and
`no_network` fixtures (importing a fixture into a test module is how pytest finds it there).
"""
import socket
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent
ROOT = FIXTURES.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pytest  # noqa: E402

from app import config, db  # noqa: E402
from app.collectors import net, probe  # noqa: E402

REAL_CERT_EXPIRES_AT = probe.cert_expires_at     # the genuine one; `no_network` swaps it out in every test


@pytest.fixture
def conn(tmp_path, monkeypatch):
    """A fresh database per test; config.DB_PATH points at it so run_collector uses it too."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    c = db.connect()
    db.init(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing in these tests may reach the real network: sockets refuse, and the collectors' HTTP helper
    gets a transport that answers 599 until a test installs its own with `serve(...)`."""
    def refuse(*args, **kwargs):
        raise AssertionError("a collector test tried to open a real network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(probe, "cert_expires_at", lambda host, timeout=5.0: None)
    # whatever keys the developer's shell happens to export must not change what a test does
    monkeypatch.setattr(config, "GITHUB_USER", "example-user")
    monkeypatch.setattr(config, "GITHUB_TOKEN", "")
    monkeypatch.setattr(config, "POSTHOG_API_KEY", "")
    net.set_transport(httpx.MockTransport(lambda request: httpx.Response(599, text="no route in this test")))
    yield
    net.set_transport(None)


def add_project(conn, slug, hosts=(), *, repo="", status="live", kind="site", name=None, probe=1) -> int:
    """Insert a project; the first host is its primary one. Returns the project id."""
    now = db.now()
    cur = conn.execute(
        "INSERT INTO projects(slug, name, kind, status, repo, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
        (slug, name or slug, kind, status, repo, now, now))
    for i, host in enumerate(hosts):
        conn.execute("INSERT INTO project_hosts(project_id, host, is_primary, probe) VALUES(?,?,?,?)",
                     (cur.lastrowid, host, 1 if i == 0 else 0, probe))
    conn.commit()
    return cur.lastrowid


def html(body, status=200, **headers):
    return status, {"content-type": "text/html; charset=utf-8", **headers}, body


def text(body, status=200, **headers):
    return status, {"content-type": "text/plain; charset=utf-8", **headers}, body


def xml(body, status=200, **headers):
    return status, {"content-type": "application/xml", **headers}, body


def redirect(to, status=301):
    return status, {"location": to}, b""


class Site:
    """A fake internet. `routes` maps (host, path) or host to an answer:
    an int (status), a (status, headers, body) tuple, an Exception to raise, or a function of the request
    returning one of those. Anything not listed is a 404. Every request is kept in `.requests`."""

    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.url.host, request.url.path)
        answer = self.routes[key] if key in self.routes else self.routes.get(request.url.host, 404)
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            answer = (answer, {"content-type": "text/plain"}, b"")
        status, headers, body = answer
        return httpx.Response(status, headers=headers, content=body.encode() if isinstance(body, str) else body)

    @property
    def hosts(self) -> set[str]:
        return {r.url.host for r in self.requests}

    def paths(self, host: str) -> list[str]:
        return [r.url.path for r in self.requests if r.url.host == host]


def serve(routes) -> Site:
    site = Site(routes)
    net.set_transport(httpx.MockTransport(site))
    return site


def setting(conn, key):
    import json
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(r["value"]) if r else None


def patterns(conn, project_id) -> dict:
    return {r["key"]: dict(r) for r in conn.execute("SELECT * FROM patterns WHERE project_id = ?", (project_id,))}
