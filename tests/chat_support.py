"""Shared by the chat tests: an app with the chat router, and a fake model server (no network, ever)."""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.api import chat as chat_api  # noqa: E402
from app.logic import chat  # noqa: E402
from test_api_support import make_app  # noqa: E402

KEY = "sk-test-9f8e7d6c5b4a39281706"          # a made-up key that looks real; it must never come back out  gitleaks:allow
FIRST = {"name": "first", "base_url": "http://first.test/v1", "model": "model-a"}
SECOND = {"name": "second", "base_url": "http://second.test/v1", "model": "model-b"}


def with_chat(app):
    """The app with the chat routes. Until app/main.py registers the router itself, they are added here, ahead
    of the catch-all `/api/{path}` route that would otherwise answer 404 first."""
    if not any(getattr(route, "path", "") == "/api/chat/status" for route in app.router.routes):
        before = list(app.router.routes)
        app.include_router(chat_api.router)
        added = [route for route in app.router.routes if route not in before]
        app.router.routes[:] = added + before
    return app


def says(text: str) -> httpx.Response:
    """An OpenAI-compatible reply that is just text."""
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]})


def wants(*calls: tuple) -> httpx.Response:
    """An OpenAI-compatible reply asking for tools: wants(("revenue_breakdown", {"by": "site"}), ...)."""
    tool_calls = [{"id": f"call_{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                  for n, (name, args) in enumerate(calls, 1)]
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": tool_calls},
                                                  "finish_reason": "tool_calls"}]})


class FakeModels:
    """Stands in for every model server. `script[host]` is a list of answers given in order (the last one repeats);
    an answer is an httpx.Response, an exception to raise, or a function of the request."""

    def __init__(self, **script):
        self.script = {host.replace("_", "."): list(answers) for host, answers in script.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answers = self.script.get(request.url.host)
        assert answers, f"unexpected request to {request.url}"
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer) and not isinstance(answer, httpx.Response):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    def to(self, host: str) -> list[dict]:
        """The JSON bodies sent to one host, in order."""
        return [json.loads(r.content) for r in self.requests if r.url.host == host]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any model request a test did not script fails loudly instead of leaving the machine."""
    def refuse(request):
        raise AssertionError(f"a test tried to reach {request.url}")
    monkeypatch.delenv(chat.SETTING, raising=False)
    chat.set_transport(httpx.MockTransport(refuse))
    yield
    chat.set_transport(None)


@pytest.fixture
def models(monkeypatch):
    """models(first=[...], second=[...]) scripts the fake servers and configures the chain first -> second."""
    def start(chain=(FIRST, SECOND), **script) -> FakeModels:
        fake = FakeModels(**{host if "." in host else f"{host}.test": answers for host, answers in script.items()})
        monkeypatch.setenv(chat.SETTING, json.dumps(list(chain)))
        chat.set_transport(httpx.MockTransport(fake))
        return fake
    return start


OPERATOR = {"Authorization": "Bearer chat-operator"}


def configure_budget(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "chat-operator")
    monkeypatch.setenv("SP_CHAT_WEEKLY_USD", "1")
    monkeypatch.setenv("SP_CHAT_MAX_CALL_USD", "0.01")


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A seeded app with an operator token and a budget for fake model requests."""
    configure_budget(monkeypatch)
    with TestClient(with_chat(make_app(tmp_path)), base_url="http://127.0.0.1:8765", headers=OPERATOR) as test_client:
        yield test_client
