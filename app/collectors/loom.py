"""loom (optional): a loom app registry -> the inbox (public and gated apps) and settings['loom_apps'].

The registry is {"version": 1, "apps": {name: app}} (a bare {name: app} object is accepted too). Only
`access`, `status`, `runtime`, `public_url`, `hostname`, `purpose` and `contract.metadata` are read; nothing
else in the file is copied anywhere.
"""
import json

from .. import config, db
from . import common, net

WANTED = ("public", "gated")
MAX_BYTES = 20 * 1024 * 1024


def read_registry(path) -> dict[str, dict]:
    if path.stat().st_size > MAX_BYTES:
        raise common.CollectorError(f"{path} is larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise common.CollectorError(f"cannot read {path}: {e}") from e
    if isinstance(data, dict) and isinstance(data.get("apps"), dict):
        data = data["apps"]
    if not isinstance(data, dict):
        raise common.CollectorError(f"{path} is not a JSON object of apps")
    return {str(name): app for name, app in data.items() if isinstance(app, dict)}


def describe(name: str, app: dict) -> dict:
    """The few safe, useful facts about one app."""
    contract = app.get("contract") if isinstance(app.get("contract"), dict) else {}
    meta = contract.get("metadata") if isinstance(contract.get("metadata"), dict) else {}
    names = app.get("hostname") or []
    if isinstance(names, str):
        names = [names]
    hosts: list[str] = []
    for raw in [*names, app.get("public_url")]:
        host = net.norm_host(raw)
        if net.trackable(host) and host not in hosts:
            hosts.append(host)
    public_url = str(app.get("public_url") or "")
    return {
        "access": str(app.get("access") or ""),
        "status": str(app.get("status") or ""),
        "runtime": str(app.get("runtime") or ""),
        # an address under SP_PRIVATE_DOMAINS is not something we track, so it is not passed on
        "public_url": public_url if net.trackable(public_url) else "",
        "hosts": hosts,
        "description": common.clip(meta.get("description") or app.get("purpose") or "", 300),
        "tags": [str(t) for t in meta.get("tags") or [] if isinstance(t, str)][:10],
        "updated_at": str(app.get("updated_at") or ""),
    }


def collect(conn) -> str:
    path = config.LOOM_REGISTRY
    if not path.is_file():
        return f"not connected: {path} not found"
    apps = read_registry(path)

    tracked = common.host_projects(conn)
    slugs = {r["slug"]: r["id"] for r in db.rows(conn, "SELECT id, slug FROM projects")}
    latest, found, filed, ignored = {}, 0, 0, 0
    for name, app in sorted(apps.items()):
        if app.get("access") not in WANTED:
            continue
        info = describe(name, app)
        latest[name] = info
        project_id = next((tracked[h] for h in info["hosts"] if h in tracked), None) or slugs.get(name)
        if project_id is not None:
            info["project_id"] = project_id
            common.settle(conn, "loom_app", name, project_id)
            filed += 1
            continue
        if common.discover(conn, "loom_app", name, name, info):
            found += 1
        else:
            ignored += 1
    common.set_setting(conn, "loom_apps", latest)
    conn.commit()
    running = sum(1 for a in latest.values() if a["status"] == "running")
    return (f"{len(apps)} apps in the registry, {len(latest)} public or gated ({running} running): "
            f"{filed} belong to a project, {common.inbox_words(found, ignored)}")
