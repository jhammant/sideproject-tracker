"""Stateless JSON responses over MCP Streamable HTTP (2025-06-18)."""
import json
import logging
from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import config
from .logic.agent import Refused
from .mcp_tools import TOOLS, execute

router = APIRouter()
VERSION = "2025-06-18"
log = logging.getLogger("sideprojects.mcp")


def valid_origin(request):
    origin = request.headers.get("origin")
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme not in {"http", "https"} or parsed.username is not None
                or parsed.path or parsed.query or parsed.fragment or not parsed.hostname):
            return False
        if not config.ACCESS_TOKEN and parsed.hostname != "localhost" and not ip_address(parsed.hostname).is_loopback:
            return False
        return origin.lower() in {str(request.base_url).rstrip("/").lower(), config.SITE_URL.lower()}
    except ValueError:
        return False


def error(rpc_id, code, message, status=200):
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}, status)


def tool_result(value, failed=False):
    return {"content": [{"type": "text", "text": value if failed else json.dumps(value, allow_nan=False)}],
            "isError": failed}


def dispatch(request, message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return error(None, -32600, "Invalid JSON-RPC request", 400)
    method = message["method"]
    rpc_id = message.get("id")
    if "id" in message and type(rpc_id) not in (int, str):
        return error(None, -32600, "id must be an integer or string", 400)
    if method != "initialize" and request.headers.get("mcp-protocol-version", VERSION) != VERSION:
        return error(rpc_id, -32600, "Unsupported MCP-Protocol-Version", 400)
    params = message.get("params", {})
    if not isinstance(params, dict):
        return error(rpc_id, -32602, "params must be an object", 400)
    if "id" not in message:
        # notifications/initialized needs no state. Never execute a tool as a side effect of a notification.
        return Response(status_code=202 if method.startswith("notifications/") else 400)

    background = BackgroundTasks()
    if method == "initialize":
        info = params.get("clientInfo")
        if not (isinstance(params.get("protocolVersion"), str) and isinstance(params.get("capabilities"), dict)
                and isinstance(info, dict) and all(isinstance(info.get(k), str) for k in ("name", "version"))):
            return error(rpc_id, -32602, "initialize requires protocolVersion, capabilities and clientInfo")
        result = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "sideproject-tracker", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [t.describe() for t in TOOLS.values() if t.available()]}
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return error(rpc_id, -32602, "tools/call needs a tool name and an arguments object")
        tool = TOOLS.get(name)
        if tool is None or not tool.available(arguments):
            return error(rpc_id, -32602, "Unknown or unavailable tool")
        try:
            args = tool.arguments.model_validate(arguments, strict=True)
            result = tool_result(execute(tool, args, request, background))
        except ValidationError as exc:
            why = ", ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            return error(rpc_id, -32602, why)
        except (HTTPException, Refused) as exc:
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": tool_result(
                exc.detail if isinstance(exc, HTTPException) else exc.message, failed=True)})
        except Exception:
            log.exception("MCP tool %s failed", name)
            return error(rpc_id, -32603, "Internal error")
    else:
        return error(rpc_id, -32601, "Method not found")
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result}, background=background)


@router.post("/mcp", include_in_schema=False)
async def post(request: Request):
    try:
        message = json.loads((await request.body()).decode("utf-8"))
        # Reject unpaired surrogate escapes and non-finite numbers before echoing an ID or opening a transaction.
        json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return error(None, -32700, "Parse error", 400)
    return await run_in_threadpool(dispatch, request, message)


@router.get("/mcp", include_in_schema=False)
def get():
    return Response(status_code=405, headers={"Allow": "POST"})
