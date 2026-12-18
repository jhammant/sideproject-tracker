"""Authentication and the tracker operations reserved for its operator."""
import base64
import hmac
from contextvars import ContextVar
from ipaddress import ip_address
from urllib.parse import urlsplit

from click import get_current_context
from fastapi import HTTPException, Request
from uvicorn import main as uvicorn_cli

from . import config

# Also available to action writers called several layers below the HTTP handler.
actor = ContextVar("credential_actor", default=None)


def model_route(route: tuple[str, str], path_params) -> bool:
    return (route in {("POST", "/api/chat"), ("POST", "/api/demand/refresh")}
            or (route == ("POST", "/api/collect/{name}") and (path_params or {}).get("name") == "demand"))


# FastAPI's matched route template, never a test against the caller's raw URL.
OWNER_ROUTES = {
    ("POST", "/api/agent/unpriced-engines"),
    ("POST", "/api/agent/budget"), ("POST", "/api/agent/state"), ("POST", "/api/agent/scope"),
    ("PATCH", "/api/projects/{slug}/owner"), ("DELETE", "/api/projects/{slug}"),
    ("POST", "/api/actions/{action_id}/approve"), ("POST", "/api/actions/{action_id}/reject"),
    ("PUT", "/api/projects/{slug}/spend/envelope"), ("PUT", "/api/spend/settings"),
    ("PUT", "/api/spend/limits"), ("DELETE", "/api/spend/limits"),
    ("POST", "/api/spend/{item_id}/live"), ("POST", "/api/spend/{item_id}/pause"),
    ("POST", "/api/spend/{item_id}/resume"), ("POST", "/api/revenue/target"),
    ("POST", "/api/demand/opportunities/{opportunity_id}/hand"),
    ("POST", "/api/demand/opportunities/{opportunity_id}/test"),
    ("POST", "/api/demand/opportunities/{opportunity_id}/reopen"),
    ("POST", "/api/demand/tests/{test_id}/plan"),
} | {("DELETE", f"/api/{resource}/{{row_id}}") for resource in ("goals", "tasks", "notes", "experiments", "costs")}
# These endpoints also accept ordinary agent work.
OWNER_FIELDS = {
    ("PATCH", "/api/projects/{slug}"): {"agent_mode", "revenue_model", "status", "launched_on"},
    ("PATCH", "/api/demand/tests/{test_id}"): {"bar_signup_pct", "bar_preorders", "price_gbp", "days"},
}


def requires_operator(route: tuple[str, str], fields=(), path_params=None) -> bool:
    return (model_route(route, path_params) or route in OWNER_ROUTES
            or bool(OWNER_FIELDS.get(route, set()).intersection(fields))
            or (route == ("POST", "/api/collect/{name}") and (path_params or {}).get("name") == "stage"))


async def enforce_authority(request: Request) -> None:
    route = request.method, request.scope["route"].path
    if actor.get() == "owner" or (actor.get() is None and not model_route(route, request.path_params)):
        return
    body = await request.json() if route in OWNER_FIELDS and await request.body() else {}
    if requires_operator(route, body if isinstance(body, dict) else (), request.path_params):
        raise HTTPException(403, "this operation requires the operator credential (SP_ACCESS_TOKEN)")


def uvicorn_bind() -> str | None:
    """Uvicorn's resolved CLI options include defaults and UVICORN_HOST. ASGI lifespan itself has no bind address."""
    ctx = get_current_context(silent=True)
    if ctx and ctx.command is uvicorn_cli and ctx.params.get("fd") is None and not ctx.params.get("uds"):
        return ctx.params["host"]
    return None


def validate_bind(host: str | None) -> None:
    if config.AGENT_TOKEN and (not config.ACCESS_TOKEN or config.AGENT_TOKEN == config.ACCESS_TOKEN):
        raise RuntimeError("SP_AGENT_TOKEN requires a distinct operator SP_ACCESS_TOKEN")
    if config.ACCESS_TOKEN:
        return
    try:
        loopback = ip_address(host or "").is_loopback
    except ValueError:
        loopback = host == "localhost"
    if config.REQUIRE_TOKEN or not loopback:
        raise RuntimeError("Set SP_ACCESS_TOKEN before starting with a non-loopback or unknown bind address "
                           "or SP_REQUIRE_TOKEN=1. For local use, run make run on 127.0.0.1.")


def allowed_host(host: str) -> bool:
    """Internal worker addresses require authentication even on a loopback bind."""
    if config.ACCESS_TOKEN and host.strip().lower() in config.INTERNAL_HOSTS:
        return True
    try:
        hostname = urlsplit(f"//{host.strip()}").hostname
        configured = urlsplit(config.SITE_URL).hostname
    except ValueError:
        return False
    if not hostname:
        return False
    hostname = hostname.rstrip(".").lower()
    if configured and hostname == configured.rstrip(".").lower():
        return True
    if hostname == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


def credential(headers, *, bearer_only=False) -> str | None:
    """Verify the presented credential. A tokenless loopback install has no credential actor."""
    scheme, _, value = headers.get("authorization", "").strip().partition(" ")
    scheme = scheme.lower()
    if scheme == "basic" and not bearer_only:
        try:
            value = base64.b64decode(value.strip(), validate=True).decode().partition(":")[2]
        except (ValueError, UnicodeDecodeError):
            return None
    elif scheme != "bearer":
        return None
    given = value.encode() if scheme == "basic" else value.strip().encode()
    if config.ACCESS_TOKEN and hmac.compare_digest(given, config.ACCESS_TOKEN.encode()):
        return "owner"
    if scheme == "bearer" and config.AGENT_TOKEN and hmac.compare_digest(given, config.AGENT_TOKEN.encode()):
        return "gaffer"
    return None


def domain_author(default: str) -> str:
    """Existing business rules and stored authors use 'agent' for Gaffer."""
    return {"owner": "owner", "gaffer": "agent"}.get(actor.get(), default)


def operator_request(headers) -> bool:
    """For old tokenless local installs retain the console-origin check."""
    if actor.get() is not None:
        return actor.get() == "owner"
    return headers.get("sec-fetch-site", "").strip().lower() == "same-origin"
