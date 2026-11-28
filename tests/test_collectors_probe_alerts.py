"""probe: one Discord message when a host goes down, one when it comes back."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

from collectors_support import add_project, conn, html, no_network, serve  # noqa: E402,F401

from app import db  # noqa: E402
from app.collectors import probe  # noqa: E402


def test_a_host_is_reported_down_after_two_failed_checks_and_once_when_it_is_back(conn, monkeypatch):
    # Arrange
    said = []
    monkeypatch.setattr(probe.notify, "post", lambda text: said.append(text) or True)
    monkeypatch.setattr(probe, "cert_expires_at", lambda host, timeout=5.0: None)
    add_project(conn, "labs", ["labs.example"])
    serve({("labs.example", "/"): 503})

    # Act: three failed checks, then a good one, then another good one
    probe.collect(conn)
    after_one = list(said)
    conn.execute("UPDATE host_status SET down_since = '2026-11-01T00:00:00Z'")      # the first failure was earlier
    conn.commit()
    probe.collect(conn)
    probe.collect(conn)
    after_three = list(said)
    serve({("labs.example", "/"): html("back")})
    probe.collect(conn)
    probe.collect(conn)

    # Assert: nothing on a single blip, one message for the outage, one for the recovery
    assert after_one == []
    assert len(after_three) == 1 and "Down: 1 host" in after_three[0] and "labs.example" in after_three[0]
    assert "HTTP 503" in after_three[0]
    assert len(said) == 2 and "Back up: 1" in said[1] and "down since 2026-11-01T00:00:00Z" in said[1]


def test_an_api_with_no_home_page_is_up_when_its_health_endpoint_answers(conn, monkeypatch):
    # Arrange: nothing at "/", a health endpoint that answers; and another host with neither
    monkeypatch.setattr(probe.notify, "post", lambda text: True)
    monkeypatch.setattr(probe, "cert_expires_at", lambda host, timeout=5.0: None)
    add_project(conn, "api", ["api.example.com"])
    add_project(conn, "gone", ["gone.example.com"])
    serve({("api.example.com", "/"): 404, ("api.example.com", "/health"): html("ok"),
           ("gone.example.com", "/"): 404, ("gone.example.com", "/health"): 404})

    # Act
    probe.collect(conn)
    state = {r["host"]: r for r in db.rows(conn, "SELECT host, ok, status_code, error FROM host_status")}

    # Assert
    assert (state["api.example.com"]["ok"], state["api.example.com"]["status_code"]) == (1, 200)
    assert (state["gone.example.com"]["ok"], state["gone.example.com"]["error"]) == (0, "HTTP 404")
