"""The Side Project Tracker app: the JSON API under /api and the static single-page console for everything else.

Run it with `make run` (or `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765`). Tests build their own with
`create_app(db_path=..., seed_dir=..., static_dir=...)`.
"""
import importlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import access, config, db, mcp, seed
from .api import agent, analytics, chat, inbox, overview, owner, patterns, planning, projects, revenue, sources, tills
from .api import panels, radar, sessions, spend
from .logic import agent as agent_logic, projects as project_logic

log = logging.getLogger("sideprojects")
ROUTERS = (overview, projects, planning, patterns, inbox, agent, sources, revenue, analytics, chat, tills, owner)
ROUTERS += (spend, panels, sessions, radar)
ANY_METHOD = ["GET", "POST", "PUT", "PATCH", "DELETE"]
NO_CACHE = {"Cache-Control": "no-cache"}        # no build step: always revalidate, so a deploy shows at once
READ_ONLY = {"GET", "HEAD", "OPTIONS"}
SAME_ORIGIN = {"same-origin", "none"}           # Sec-Fetch-Site: the console itself, or a typed address / a script


def refuse_write(method: str, headers) -> tuple[int, str] | None:
    """Why a writing request must not be served: (status, message), or None when it may go ahead.

    A page on another site can make your browser send a form or a `no-cors` fetch here, including in tokenless
    loopback mode. A write is served only when the
    browser says it comes from the console itself, and a body only when it is declared as JSON (a type no form
    can send, and one a cross-site fetch cannot set without a preflight this app never answers). Scripts (curl,
    the agent, the Mac sync) send neither Origin nor Sec-Fetch-Site and are not affected.
    """
    if method in READ_ONLY:
        return None
    site = headers.get("sec-fetch-site", "").strip().lower()
    origin = headers.get("origin", "").strip().lower()
    if site:
        if site not in SAME_ORIGIN:
            return 403, "this request comes from another site: writes are only accepted from the console itself"
    elif origin:
        hosts = {headers.get(name, "").strip().lower() for name in ("host", "x-forwarded-host")} - {""}
        if urlsplit(origin).netloc not in hosts:
            return 403, "this request comes from another site: writes are only accepted from the console itself"
    kind = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    has_body = headers.get("content-length", "0").strip() not in ("", "0") or "transfer-encoding" in headers
    if (has_body or kind) and kind != "application/json":
        return 415, "send the body as JSON with the header Content-Type: application/json"
    return None


def validation_message(error: RequestValidationError) -> tuple[str, list[dict]]:
    """Pydantic's errors as one readable line plus a list of {"field", "message"}."""
    problems = []
    for e in error.errors():
        where = [str(part) for part in e.get("loc", ()) if part not in ("body", "query", "path")]
        message = str(e.get("msg", "invalid")).removeprefix("Value error, ")
        problems.append({"field": ".".join(where), "message": message})
    line = "; ".join(f"{p['field']}: {p['message']}" if p["field"] else p["message"] for p in problems)
    return line, problems


def create_app(db_path: Path | str | None = None, seed_dir: Path | str | None = None,
               static_dir: Path | str | None = None, collect: bool | None = None,
               bind_host: str | None = None) -> FastAPI:
    """Build the app. Nothing touches the disk until it starts (the lifespan creates the tables and seeds)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        access.validate_bind(bind_host)
        before = config.DB_PATH
        config.DB_PATH = app.state.db_path          # the collectors open their own connections through db.connect()
        with db.session(app.state.db_path) as conn:
            db.init(conn)
            app.state.seed = seed.run(conn, app.state.seed_dir)
        log.info("seeded: %s", app.state.seed)
        if app.state.collect:
            importlib.import_module(".collectors", __package__).start_scheduler()
        app.state.started = True
        try:
            yield
        finally:
            app.state.started = False
            config.DB_PATH = before

    app = FastAPI(title="Side Project Tracker", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.db_path = Path(db_path) if db_path else config.DB_PATH
    app.state.seed_dir = Path(seed_dir) if seed_dir else config.SEED_DIR
    app.state.static_dir = Path(static_dir) if static_dir else config.STATIC_DIR
    app.state.collect = config.COLLECT if collect is None else collect
    app.state.started = False
    app.state.seed = None
    app.add_middleware(GZipMiddleware, minimum_size=2000)     # the grid and the agent brief are 0.5-1 MB of JSON

    @app.middleware("http")
    async def same_origin_writes(request: Request, call_next):
        if not app.state.started:
            return JSONResponse({"detail": "tracker startup validation is required"}, status_code=503)
        if not access.allowed_host(request.headers.get("host", "")):
            return JSONResponse({"detail": "this Host is not allowed: use a loopback address or the host in SP_SITE_URL"},
                                status_code=403)
        is_mcp = request.scope["path"] == "/mcp"
        who = access.credential(request.headers, bearer_only=is_mcp)
        if config.ACCESS_TOKEN and who is None:
            challenge = "Bearer" if is_mcp else 'Basic realm="Side Project Tracker"'
            detail = "present a tracker Bearer token" if is_mcp else "sign in: this console needs its access token (SP_ACCESS_TOKEN)"
            return JSONResponse({"detail": detail}, status_code=401, headers={"WWW-Authenticate": challenge})
        if is_mcp and not mcp.valid_origin(request):
            return JSONResponse({"detail": "invalid MCP origin"}, status_code=403)
        refused = refuse_write(request.method, request.headers)
        if refused:
            return JSONResponse({"detail": refused[1]}, status_code=refused[0])
        token = access.actor.set(who)
        try:
            return await call_next(request)
        finally:
            access.actor.reset(token)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        line, problems = validation_message(error)
        return JSONResponse({"detail": line, "errors": problems}, status_code=422)

    @app.exception_handler(project_logic.Conflict)
    async def conflict(request: Request, error: project_logic.Conflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(project_logic.Invalid)
    async def invalid(request: Request, error: project_logic.Invalid):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(agent_logic.Refused)
    async def refused(request: Request, error: agent_logic.Refused):
        return JSONResponse({"detail": error.message}, status_code=error.status)

    @app.get("/api/config")
    def public_config():
        """Display settings for the console."""
        return {"owner_name": config.OWNER_NAME}

    @app.get("/health")
    def health():
        return {"ok": True}

    app.include_router(mcp.router)
    for module in ROUTERS:
        app.include_router(module.router, dependencies=[Depends(access.enforce_authority)])

    @app.api_route("/api/{path:path}", methods=ANY_METHOD, include_in_schema=False)
    def no_such_endpoint(path: str):
        raise HTTPException(404, f"no such endpoint: /api/{path}")

    @app.get("/{path:path}", include_in_schema=False)
    def console(path: str):
        """A file from static/ when the path names one; otherwise the console (it routes with the hash)."""
        if path == "api":
            raise HTTPException(404, "no such endpoint: /api")
        root = app.state.static_dir.resolve()
        for candidate in (path, path.removeprefix("static/")):
            target = (root / candidate).resolve()
            if candidate and target.is_file() and target.is_relative_to(root):
                return FileResponse(target, headers=NO_CACHE)
        if "." in path.rsplit("/", 1)[-1]:
            raise HTTPException(404, f"no such file: /{path}")
        index = root / "index.html"
        if not index.is_file():
            raise HTTPException(404, "static/index.html does not exist yet")
        return FileResponse(index, headers=NO_CACHE)

    return app


app = create_app(bind_host=access.uvicorn_bind())
