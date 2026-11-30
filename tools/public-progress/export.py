#!/usr/bin/env python3
"""Publish a static, allowlisted view of a tracker's revenue using only its HTTP API."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
from datetime import date
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from page import render, robots_txt, sitemap_xml

DEFAULT_NOTE = "Revenue the tracker records from ad networks and payments, in GBP, before costs."
# Some trackers use the primary host or a URL as the project's display name.
HOST_IN_NAME = re.compile(r"://|\b(?:[\w-]+\.)+[a-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b", re.I)


def object_fields(value, fields, label):
    if not isinstance(value, dict) or value.keys() - fields:
        raise ValueError(f"Unexpected fields or format in {label}")
    return value


def string(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be non-empty text")
    return value


def number(value, field):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError(f"{field} must be a finite number or null")
    return value


def flag(value, field):
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be true or false")
    return value


def http_url(value, field):
    string(value, field)
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value)):
        raise ValueError(f"{field} must be an HTTP(S) URL without credentials")
    return value


def load_config(path):
    cfg = object_fields(json.loads(path.read_text(encoding="utf-8")), {
        "title", "subtitle", "owner", "currency_symbol", "target", "projects", "show_other",
        "output_dir", "tracker_url", "measurement_note", "analytics_snippet",
        "page_title", "description", "site_url", "showcase_title", "showcase_intro", "showcase",
    }, "config")
    for key, default in (("title", "Revenue progress"), ("currency_symbol", "£"),
                         ("measurement_note", DEFAULT_NOTE), ("output_dir", "public-progress-site")):
        cfg[key] = string(cfg.get(key, default), key)
    cfg["page_title"] = string(cfg.get("page_title", cfg["title"]), "page_title")
    cfg["showcase_title"] = string(cfg.get("showcase_title", "Projects"), "showcase_title")
    for key in ("subtitle", "owner", "analytics_snippet", "description", "showcase_intro"):
        if not isinstance(cfg.setdefault(key, ""), str):
            raise ValueError(f"{key} must be text")
    if number(cfg.get("target"), "target") is not None and cfg["target"] <= 0:
        raise ValueError("target must be positive or null")
    cfg["show_other"] = flag(cfg.get("show_other", True), "show_other")
    projects = cfg.get("projects", [])
    if not isinstance(projects, list):
        raise ValueError("projects must be a list of slugs or project settings")
    by_slug = {}
    for item in projects:
        item = {"slug": item} if isinstance(item, str) else item
        object_fields(item, {"slug", "name", "link", "show_visitors", "show_costs"}, "project settings")
        slug = string(item.get("slug"), "slug")
        if slug in by_slug:
            raise ValueError("Each configured project slug must be unique")
        if "name" in item:
            string(item["name"], "name")
        if "link" in item:
            http_url(item["link"], "link")
        for key in ("show_visitors", "show_costs"):
            flag(item.get(key, False), key)
        by_slug[slug] = item
    cfg["projects"] = by_slug
    if cfg.get("site_url") is not None:
        site = http_url(cfg["site_url"], "site_url")
        if urlsplit(site).query or urlsplit(site).fragment:
            raise ValueError("site_url cannot contain a query or fragment")
        cfg["site_url"] = site if site.endswith("/") else site + "/"
    cfg["showcase"] = load_showcase(cfg.get("showcase", []))
    return cfg


SCHEMA_TYPES = {"WebApplication", "WebSite", "VideoGame", "SoftwareApplication", "MobileApplication"}


def load_showcase(items):
    """Projects to point readers at. Every field is typed by hand: nothing here comes from the tracker."""
    if not isinstance(items, list):
        raise ValueError("showcase must be a list of projects")
    shown, names = [], set()
    for item in items:
        object_fields(item, {"name", "description", "url", "repo", "category", "type"}, "showcase project")
        name = string(item.get("name"), "showcase name")
        if name in names:
            raise ValueError("Each showcase project name must be unique")
        names.add(name)
        project = {"name": name, "description": string(item.get("description"), "showcase description")}
        for key in ("url", "repo"):
            if item.get(key) is not None:
                project[key] = http_url(item[key], f"showcase {key}")
        if item.get("category") is not None:
            project["category"] = string(item["category"], "showcase category")
        kind = item.get("type", "WebApplication" if "url" in project else "SoftwareApplication")
        if kind not in SCHEMA_TYPES:
            raise ValueError(f"showcase type must be one of {', '.join(sorted(SCHEMA_TYPES))}")
        project["type"] = kind
        shown.append(project)
    return shown


class NoRedirect(HTTPRedirectHandler):
    """Keep the tracker credential on the exact endpoint the operator specified."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_revenue(base_url):
    base = http_url(base_url, "tracker URL")
    if urlsplit(base).query or urlsplit(base).fragment:
        raise ValueError("The tracker base URL cannot contain a query or fragment")
    headers = {"Accept": "application/json"}
    token = os.getenv("SP_AGENT_TOKEN") or os.getenv("SP_ACCESS_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(base.rstrip("/") + "/api/revenue", headers=headers)
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ValueError(f"GET /api/revenue returned HTTP {exc.code}") from None


def percentage(amount, total):
    if amount is None or not total:
        return None
    return round(amount / total * 100, 1)


def aggregate(rows, field):
    amounts = [number(row[field], field) for row in rows if row[field] is not None]
    return round(sum(amounts), 2) if amounts else None


def public_name(slug, settings, row):
    if "name" in settings:
        return settings["name"]
    name = string(row.get("name") or slug, "project name")
    host = row.get("primary_host")
    if HOST_IN_NAME.search(name) or (isinstance(host, str) and host and host.lower() in name.lower()):
        return slug
    return name


def snapshot(revenue, cfg):
    updated = date.fromisoformat(revenue["today"]).isoformat()
    if revenue["month"] != updated[:7]:
        raise ValueError("The tracker's month and snapshot date disagree")
    progress = {"updated": updated}
    for field in ("month_to_date", "projected_month", "last_30d", "previous_30d"):
        progress[field] = number(revenue[field], field)
    target = cfg.get("target")
    if target is None:
        target = number(revenue["target_gbp"], "target_gbp")
    progress["target"] = target if target and target > 0 else None
    mtd = progress["month_to_date"]
    progress["pct_of_target"] = percentage(mtd, progress["target"])

    if not isinstance(revenue["projects"], list):
        raise ValueError("Expected project rows in /api/revenue")
    rows = {row["slug"]: row for row in revenue["projects"]}
    if len(rows) != len(revenue["projects"]):
        raise ValueError("Duplicate project slug in /api/revenue")
    shown = []
    names = set()
    for slug, settings in cfg["projects"].items():
        row = rows.pop(slug, {})
        name = public_name(slug, settings, row)
        if name in names or name == "Other projects":
            raise ValueError("Choose distinct public project names in the config")
        names.add(name)
        public = {"name": name}
        if "link" in settings:
            public["link"] = settings["link"]
        for field in ("month_to_date", "last_30d"):
            public[field] = number(row[field], field) if row else None
        public["share_pct"] = percentage(public["month_to_date"], mtd)
        for opt_in, field in (("show_visitors", "visitors_30d"), ("show_costs", "monthly_cost")):
            if settings.get(opt_in):
                public[field] = number(row.get(field), field)
        shown.append(public)
    progress["projects"] = shown
    if cfg["show_other"] and rows:
        other = {key: aggregate(rows.values(), key) for key in ("month_to_date", "last_30d")}
        other["share_pct"] = percentage(other["month_to_date"], mtd)
        progress["other_projects"] = other
    return progress


def update_history(path, progress):
    history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not isinstance(history, list):
        raise ValueError("Expected a list of monthly snapshots in history.json")
    updated = progress["updated"]
    month = updated[:7]
    projects = {row["name"]: row["month_to_date"] for row in progress["projects"]}
    previous = ""
    for entry in history:
        object_fields(entry, {"month", "updated", "month_to_date", "projects"}, "history.json")
        day = date.fromisoformat(entry["updated"]).isoformat()
        if entry["updated"] != day or entry["month"] != day[:7] or entry["month"] <= previous:
            raise ValueError("Invalid monthly snapshot order or date in history.json")
        if day > updated:
            raise ValueError("Tracker snapshot is older than the published history")
        previous = entry["month"]
        # Previously published months are immutable. Never carry an unapproved name forward.
        if previous < month:
            if not isinstance(entry["projects"], dict) or entry["projects"].keys() - projects.keys():
                raise ValueError("Earlier history contains a project name outside the current config. "
                                 "Use a new output directory or redact that history before publishing.")
            number(entry["month_to_date"], "historical total")
            for value in entry["projects"].values():
                number(value, "historical project revenue")
    if previous == month:
        history.pop()
    history.append({"month": month, "updated": updated, "month_to_date": progress["month_to_date"],
                    "projects": projects})
    return history


def json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def export(config_path, base_url=None):
    cfg = load_config(config_path)
    output = (config_path.parent / cfg["output_dir"]).resolve()
    if config_path.resolve().is_relative_to(output):
        raise ValueError("Keep the private config outside the public output directory")
    base = base_url or cfg.get("tracker_url") or os.getenv("SP_URL") or "http://127.0.0.1:8765"
    progress = snapshot(fetch_revenue(base), cfg)
    output.mkdir(parents=True, exist_ok=True)
    stage = output / ".progress-export"
    try:
        stage.mkdir()
    except FileExistsError:
        raise ValueError("Export already in progress. If an export was interrupted, remove the "
                         ".progress-export directory after it has stopped.") from None
    try:
        history = update_history(output / "history.json", progress)
        files = {"history.json": json_text(history), "progress.json": json_text(progress),
                 "index.html": render(cfg, progress, history)}
        if cfg.get("site_url"):
            files["robots.txt"] = robots_txt(cfg["site_url"])
            files["sitemap.xml"] = sitemap_xml(cfg["site_url"], progress["updated"])
        for name, content in files.items():
            (stage / name).write_text(content, encoding="utf-8")
        # Replace complete files, with the self-contained public page becoming visible last.
        for name in files:
            (stage / name).replace(output / name)
    finally:
        shutil.rmtree(stage)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("public-progress.json"))
    parser.add_argument("--url", help="tracker base URL (overrides config and SP_URL)")
    args = parser.parse_args(argv)
    try:
        output = export(args.config, args.url)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, OverflowError) as exc:
        parser.exit(1, f"Progress export failed: {exc}\n")
    print(f"Published progress files to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
