"""Applies to every test: whatever the developer's shell exports must not make a test talk to the outside."""
import os
import sys
from pathlib import Path

import pytest

# Fixed before the app is imported: no .env file, and the same home folder whoever runs the tests.
os.environ["SP_NO_DOTENV"] = "1"
os.environ["SP_OWNER_NAME"] = "You"
os.environ.pop("SP_TARGET_MONTHLY", None)
for setting in ("SP_ACCESS_TOKEN", "SP_AGENT_TOKEN", "SP_REQUIRE_TOKEN", "SP_OWNER_KEY"):
    os.environ.pop(setting, None)
os.environ["SP_HOME"] = "/Users/you"
os.environ["SP_SESSION_EXCLUDE"] = "/Users/you/dev/dayjob"
os.environ["SP_SITE_URL"] = "https://sideprojects.labs.example"
os.environ["SP_TRACKER_DIR"] = "/Users/you/dev/utilities/sideprojects"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def no_discord(monkeypatch):
    monkeypatch.setattr(config, "DISCORD_WEBHOOK", "")


@pytest.fixture(autouse=True)
def example_settings(monkeypatch):
    """The settings the tests were written against, whatever the developer's environment says: a GitHub login, a
    private domain, a shared analytics loader, the example till and demand catalogues, and no access token."""
    from app.logic import demand, tills
    monkeypatch.setattr(config, "GITHUB_USER", "example-user")
    monkeypatch.setattr(config, "PRIVATE_DOMAINS", ("loom.home.example",))
    monkeypatch.setattr(config, "SHARED_LOADER", "labs.example/a.js")
    monkeypatch.setattr(config, "ACCESS_TOKEN", "")
    tills.use_catalogue(FIXTURES / "config" / "tills.json")
    demand.use_topics(FIXTURES / "config" / "demand.json")


@pytest.fixture(autouse=True)
def no_sitemaps(monkeypatch):
    """No test reads a real sitemap: every host has none, unless a test swaps in its own reader (or a fake
    transport, with radar_pages.read_host as the reader)."""
    from app.logic import radar_pages
    radar_pages.clear_cache()
    monkeypatch.setattr(radar_pages, "reader", lambda host, allowed=None: radar_pages.HostRead(
        host=host, status="no_sitemap", note="no sitemap read in tests"))
    yield
    radar_pages.clear_cache()
