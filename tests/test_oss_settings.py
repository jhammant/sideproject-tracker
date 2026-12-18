"""The settings added for the open-source copy: the optional access token, the catalogue files and the .env reader."""
import base64
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import access, config  # noqa: E402
from app.logic import demand, tills  # noqa: E402
from test_api_support import make_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.mark.parametrize("header, expected", [
    ("", False), ("Bearer right", True), ("Bearer wrong", False), ("bearer right", True),
    (basic("anyone", "right"), True), (basic("", "right"), True), (basic("", " right "), False), (basic("right", "wrong"), False),
    ("Basic not-base64!", False), ("Token right", False),
])
def test_a_request_needs_the_token_as_bearer_or_basic_password(header, expected, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "right")
    assert (access.credential({"authorization": header}) == "owner") is expected


def test_without_a_token_loopback_is_open(tmp_path):
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/overview").status_code == 200


def test_the_app_asks_for_the_token_including_on_health(tmp_path, monkeypatch):
    # Arrange
    monkeypatch.setattr(config, "ACCESS_TOKEN", "right")

    # Act
    with TestClient(make_app(tmp_path), base_url="http://127.0.0.1:8765") as client:
        health = client.get("/health")
        refused = client.get("/api/overview")
        console = client.get("/")
        allowed = client.get("/api/overview", headers={"Authorization": "Bearer right"})

    # Assert
    assert health.status_code == 401
    assert refused.status_code == 401 and console.status_code == 401
    assert console.headers["www-authenticate"].startswith("Basic ")
    assert allowed.status_code == 200


def test_example_environment_documents_search_console_and_the_private_address_override():
    example = (ROOT / ".env.example").read_text()

    for name in ("GSC_SERVICE_ACCOUNT_JSON", "GSC_SERVICE_ACCOUNT_FILE", "SP_ALLOW_PRIVATE_HOSTS"):
        assert f"# {name}=" in example
    assert "base64" in example and "private/loopback" in example


def test_the_example_catalogues_load_and_a_missing_one_is_empty(tmp_path):
    products, never = tills.read_catalogue(ROOT / "config" / "tills.example.json")
    topics = demand.read_topics(ROOT / "config" / "demand.example.json")

    assert [p["slug"] for p in products] == ["kettlewatch"] and never
    assert [c["kind"] for c in products[0]["checks"]] == ["page", "json", "request", "request"]
    assert [t["slug"] for t in topics] == ["invoice-otter"]
    assert tills.read_catalogue(tmp_path / "none.json") == ([], ())
    assert demand.read_topics(tmp_path / "none.json") == []


def test_a_broken_catalogue_is_empty_not_an_error(tmp_path):
    (tmp_path / "t.json").write_text(json.dumps({"products": [{"slug": "x", "name": "X", "checks": [{"kind": "??"}]}]}))
    (tmp_path / "d.json").write_text("{not json")

    assert tills.read_catalogue(tmp_path / "t.json") == ([], ())
    assert demand.read_topics(tmp_path / "d.json") == []


def test_the_dotenv_reader_never_overrides_the_environment(tmp_path, monkeypatch):
    # Arrange
    (tmp_path / ".env").write_text('# a comment\nSP_TEST_A="from file"\nexport SP_TEST_B=b\nSP_TEST_C=file\n\nnot a pair\n')
    monkeypatch.setenv("SP_TEST_C", "from env")
    for name in ("SP_TEST_A", "SP_TEST_B"):
        monkeypatch.delenv(name, raising=False)

    # Act
    config._load_dotenv(tmp_path / ".env")

    # Assert
    assert (os.environ["SP_TEST_A"], os.environ["SP_TEST_B"], os.environ["SP_TEST_C"]) == ("from file", "b", "from env")
    for name in ("SP_TEST_A", "SP_TEST_B"):
        monkeypatch.delenv(name)


def test_collector_examples_are_safe_to_uncomment(tmp_path, monkeypatch):
    example = (ROOT / ".env.example").read_text().splitlines()
    names = ("GSC_SERVICE_ACCOUNT_FILE", "GSC_SERVICE_ACCOUNT_JSON", "SP_ALLOW_PRIVATE_HOSTS")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    lines = [next(line[2:] for line in example if line.startswith(f"# {name}=")) for name in names]
    path = tmp_path / ".env"
    path.write_text("\n".join(lines).replace("HOSTS=0", "HOSTS=1"))

    config._load_dotenv(path)

    assert config.env("GSC_SERVICE_ACCOUNT_FILE") == "./data/gsc-service-account.json"
    assert "data/" in (ROOT / ".gitignore").read_text().splitlines()
    assert config.env("GSC_SERVICE_ACCOUNT_JSON") == ""
    assert config.env("SP_ALLOW_PRIVATE_HOSTS") == "1"
