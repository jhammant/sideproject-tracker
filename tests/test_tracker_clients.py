"""Use the request builders that actually run in the worker and standalone CLI."""
import io
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("client_path", ["agent/run.py", "skills/sideproject/scripts/sp.py"])
@pytest.mark.parametrize("agent_token", ["example-worker", ""])
def test_automation_uses_only_the_agent_credential(client_path, agent_token, monkeypatch):
    monkeypatch.setenv("SP_AGENT_TOKEN", agent_token)
    monkeypatch.setenv("SP_ACCESS_TOKEN", "example-owner")
    monkeypatch.setenv("SP_OWNER_KEY", "example-approval")
    client = runpy.run_path(str(ROOT / client_path))
    sent = []

    def open_request(request, timeout):
        sent.append(request.get_header("Authorization"))
        response = io.BytesIO(b"{}")
        response.status = 200
        return response

    monkeypatch.setattr("urllib.request.urlopen", open_request)
    client["call"]("GET", "/health")

    assert sent == [f"Bearer {agent_token}" if agent_token else None]
    if client_path == "agent/run.py":
        env = client["engine_env"](client["engines"]({})["claude"], {}, {}, "full", 1)
        assert env["SP_AGENT_TOKEN"] == agent_token
        assert "SP_ACCESS_TOKEN" not in env and "SP_OWNER_KEY" not in env


@pytest.mark.parametrize("prompt", ["prompt.md", "owner_prompt.md"])
def test_model_curl_examples_send_token_only_to_tracker(prompt):
    examples = [line.partition("curl -s ")[2] for line in (ROOT / "agent" / prompt).read_text().splitlines()
                if "curl -s " in line]
    assert examples
    for example in examples:
        assert example.startswith('-H "Authorization: Bearer $SP_AGENT_TOKEN"')
        assert "{api}/api/" in example
