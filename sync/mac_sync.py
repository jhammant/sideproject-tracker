#!/usr/bin/env python3
"""Send what only your Mac knows to the Side Project Tracker. Optional.

Gathers, read-only:
  * every git repo under SP_DEV_ROOT (path, name, origin remote, last commit, commits in 7 and 30 days, dirty)
  * `hlsite list --json`, when an `hlsite` command exists (static pages and games on your own hosting)
  * `railway list --json` (project names and their services), when the Railway CLI is logged in

then drops what is not a side project (the filters below, set from the environment) and POSTs
    {"repos": [...], "hlsites": [...], "railway": [...]}
to $SP_URL/api/ingest/mac.

    python3 sync/mac_sync.py              # gather and POST
    python3 sync/mac_sync.py --dry-run    # print the JSON on stdout, send nothing (the counts go to stderr)
    python3 sync/mac_sync.py --all        # skip the filters (worktrees and vendored dirs are still skipped)
    python3 sync/mac_sync.py --offline    # take the tracked projects from $SP_SEED_DIR/projects.json, not the site

A repo that belongs to a tracked project (same local path, or same origin repo) is always sent, whatever folder
it is in, and each tracked project gets exactly one repo: its own folder, else its most recently committed clone.

Standard library only. No secrets: remotes are sent with any user:password@ part removed.
Environment: SP_URL (default http://127.0.0.1:8765), SP_AGENT_TOKEN (when the tracker has one), SP_DEV_ROOT
(default ~/dev), SP_GIT_OWNERS (comma-separated GitHub/GitLab accounts whose remotes count as your own; empty: any),
SP_SYNC_EXCLUDE_AREAS (comma-separated folder names directly under SP_DEV_ROOT that are never side projects, e.g.
"work,dotfiles"), SP_SYNC_EXCLUDE_NAMES (a regular expression for repo names to leave out), SP_SYNC_EXCLUDE_URLS (a
regular expression for hlsite URLs or titles to leave out).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8765"
SEED_FILE = Path(os.environ.get("SP_SEED_DIR", str(Path(__file__).resolve().parent.parent / "seed"))) / "projects.json"
AUTH = {"Authorization": "Bearer " + os.environ["SP_AGENT_TOKEN"]} if os.environ.get("SP_AGENT_TOKEN") else {}
USER_AGENT = "sideprojects-mac-sync/1.0"

# ---- what the walk never enters -------------------------------------------------------------------------------------
PRUNE_DIRS = {
    "node_modules", ".venv", "venv", "env", "__pycache__", "site-packages", "Pods", "DerivedData", ".build",
    "build", "dist", "target", ".next", ".cache", ".tox", ".gradle", ".hlsite", ".deploy", "vendor",
}
MAX_DEPTH = 6  # ~/dev/<area>/<group>/<repo> is the deepest real layout; 6 leaves room

# ---- what does not count as a side project (the SP_SYNC_EXCLUDE_* settings) ---------------------------------------------
# First path component under SP_DEV_ROOT.
EXCLUDE_AREAS = {"dotfiles": "machine setup", "inbox": "loose files"}
EXCLUDE_AREAS.update({a.strip(): "excluded by SP_SYNC_EXCLUDE_AREAS"
                      for a in os.environ.get("SP_SYNC_EXCLUDE_AREAS", "").split(",") if a.strip()})
# Any path component.
EXCLUDE_PARTS = {
    "archive": "archived",
    "forks": "someone else's project",
    "singleuse": "one-off",
    "backups": "backup",
    "videos": "video working folder",
}
# Repo folder name or the repo part of the origin remote.
EXCLUDE_NAME = re.compile(os.environ.get("SP_SYNC_EXCLUDE_NAMES", "") or r"(?!x)x", re.I)   # default: nothing
# A repo whose origin belongs to another account is a clone of someone else's project (empty SP_GIT_OWNERS: any).
OWNERS = {o.strip().lower() for o in os.environ.get("SP_GIT_OWNERS", "").split(",") if o.strip()}
# An untracked repo nobody has committed to for this long is dormant, not an idea with real work behind it.
STALE_DAYS = 180

# hlsite entries that are not projects (decision pages, maps, client work ...): SP_SYNC_EXCLUDE_URLS.
HLSITE_EXCLUDE_URL = re.compile(os.environ.get("SP_SYNC_EXCLUDE_URLS", "") or r"(?!x)x", re.I)
HLSITE_EXCLUDE_TITLE = re.compile(r" map$", re.I)
RAILWAY_EXCLUDE = EXCLUDE_NAME

GIT_TIMEOUT = 20


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- git ------------------------------------------------------------------------------------------------------------
def find_repos(root: Path) -> list[Path]:
    """Every directory under root whose .git is a directory. A .git FILE is a linked worktree or a submodule: skipped.
    The walk stops at the first .git it meets, so vendored repos inside a repo are not listed and it stays quick."""
    found: list[Path] = []
    stack: list[tuple[str, int]] = [(str(root), 0)]
    while stack:
        here, depth = stack.pop()
        try:
            entries = list(os.scandir(here))
        except OSError:
            continue
        git = next((e for e in entries if e.name == ".git"), None)
        if git is not None:
            if git.is_dir(follow_symlinks=False):
                found.append(Path(here))
            continue
        if depth >= MAX_DEPTH:
            continue
        for e in entries:
            if e.name in PRUNE_DIRS or e.name.startswith("."):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append((e.path, depth + 1))
            except OSError:
                continue
    return sorted(found)


_ORIGIN = re.compile(r'\[remote\s+"origin"\]([^\[]*)', re.S)
_URL = re.compile(r"^\s*url\s*=\s*(\S+)", re.M)


def clean_remote(url: str) -> str:
    """Drop credentials embedded in an https remote (https://user:token@host/...)."""
    return re.sub(r"^(\w+://)[^/@\s]+@", r"\1", url.strip())


def origin_remote(repo: Path) -> str:
    try:
        text = (repo / ".git" / "config").read_text(errors="replace")
    except OSError:
        return ""
    block = _ORIGIN.search(text)
    if not block:
        return ""
    url = _URL.search(block.group(1))
    return clean_remote(url.group(1)) if url else ""


def repo_slug(remote: str) -> str:
    """'owner/name' from a GitHub or GitLab remote, lower case; '' when there is none."""
    m = re.search(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", remote)
    return f"{m.group(1)}/{m.group(2)}".lower() if m else ""


def git(repo: Path, *args: str) -> str | None:
    """Output of one git command, or None when it fails or times out. Never writes to the repo."""
    try:
        out = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), *args],
            capture_output=True, text=True, timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def inspect_repo(repo: Path, now: int) -> dict:
    """Two or three git calls per repo, none per commit: recent commit times in one log, then status."""
    # Commit times on HEAD and every local branch (work done in a linked worktree lands on a local branch).
    recent = git(repo, "log", "HEAD", "--branches", "--since=30.days", "--format=%ct")
    if recent is None:  # unborn HEAD (no commits yet) makes "HEAD" a bad revision; retry on branches alone
        recent = git(repo, "log", "--branches", "--since=30.days", "--format=%ct") or ""
    times = [int(t) for t in recent.split() if t.isdigit()]
    if times:
        last = max(times)
    else:
        older = git(repo, "log", "HEAD", "--branches", "-1", "--format=%ct") or ""
        last = int(older.strip()) if older.strip().isdigit() else 0
    status = git(repo, "status", "--porcelain")
    return {
        "path": str(repo),
        "name": repo.name,
        "remote": origin_remote(repo),
        "last_commit": iso(last) if last else None,
        "commits_7d": sum(1 for t in times if t >= now - 7 * 86400),
        "commits_30d": sum(1 for t in times if t >= now - 30 * 86400),
        "dirty": None if status is None else bool(status.strip()),
    }


# ---- what is already tracked (so a filter never hides a project you track) -----------------------------------------
def tracked(url: str, offline: bool) -> list[tuple[str, str]]:
    """(local path, repo slug) of each tracked project: from the site when it answers, else seed/projects.json."""
    projects: list = []
    if not offline:
        try:
            req = urllib.request.Request(url.rstrip("/") + "/api/projects", headers={"User-Agent": USER_AGENT, **AUTH})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.load(resp)
            projects = data.get("projects", []) if isinstance(data, dict) else data
        except (OSError, ValueError):
            projects = []
    if not projects:
        try:
            projects = json.loads(SEED_FILE.read_text()).get("projects", [])
        except (OSError, ValueError, AttributeError):
            projects = []
    pairs = []
    for p in projects if isinstance(projects, list) else []:
        if not isinstance(p, dict) or p.get("status") == "retired":
            continue
        path = os.path.expanduser(str(p.get("local_path") or "")).rstrip("/")
        slug = repo_slug("/" + str(p["repo"])) if p.get("repo") else ""
        if path or slug:
            pairs.append((path, slug))
    return pairs


def copy_reason(repo: dict, root: Path) -> str:
    """Why a repo is a copy, an archive or a one-off by where it sits; '' when it is none of those."""
    rel = Path(repo["path"]).relative_to(root).parts
    for part in rel[:-1]:
        if part in EXCLUDE_PARTS:
            return EXCLUDE_PARTS[part]
    if repo["remote"].startswith(("/", "~", "file:")):
        return "clone of another local repo"
    return ""


def why_excluded(repo: dict, root: Path, now: int) -> str:
    """'' when an untracked repo counts, else the reason it is dropped."""
    rel = Path(repo["path"]).relative_to(root).parts
    if rel and rel[0] in EXCLUDE_AREAS:
        return EXCLUDE_AREAS[rel[0]]
    reason = copy_reason(repo, root)
    if reason:
        return reason
    owner, _, remote_name = repo_slug(repo["remote"]).rpartition("/")
    if EXCLUDE_NAME.search(repo["name"]) or EXCLUDE_NAME.search(remote_name):
        return "excluded by SP_SYNC_EXCLUDE_NAMES"
    if owner and OWNERS and owner not in OWNERS:
        return "someone else's repository"
    if not repo["last_commit"]:
        return "no commits"
    last = datetime.strptime(repo["last_commit"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if now - int(last.timestamp()) > STALE_DAYS * 86400:
        return f"untracked, no commit in {STALE_DAYS} days"
    return ""


def gather_repos(root: Path, keep_all: bool, known: list[tuple[str, str]]) -> tuple[list[dict], dict[str, int]]:
    """Every repo, inspected, then cut down: each tracked project gets ONE repo (the site keeps one commit count
    per project, so a stale second clone must not overwrite it) and untracked repos have to pass the filters."""
    now = int(time.time())
    paths = find_repos(root)
    with ThreadPoolExecutor(max_workers=8) as pool:
        repos = list(pool.map(lambda p: inspect_repo(p, now), paths))
    if keep_all:
        return repos, {}
    here = {r["path"] for r in repos}
    tracked_paths = {path for path, _ in known if path in here}
    claimed = {slug for path, slug in known if slug and path in here}      # these projects have their own folder
    wanted = {slug for _, slug in known if slug} - claimed                 # tracked by repo only: find their clone
    kept: list[dict] = []
    dropped: dict[str, int] = {}
    by_slug: dict[str, list[dict]] = {}

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    for repo in repos:
        slug = repo_slug(repo["remote"])
        if repo["path"] in tracked_paths:
            kept.append(repo)
        elif slug and slug in claimed:
            drop("another clone of a tracked project")
        elif slug and slug in wanted:
            reason = copy_reason(repo, root)
            if reason:
                drop(reason)
            else:
                by_slug.setdefault(slug, []).append(repo)
        else:
            reason = why_excluded(repo, root, now)
            if reason:
                drop(reason)
            else:
                kept.append(repo)
    for clones in by_slug.values():        # several clones of one tracked repo: the most recently committed wins
        clones.sort(key=lambda r: r["last_commit"] or "", reverse=True)
        kept.append(clones[0])
        for _ in clones[1:]:
            drop("another clone of a tracked project")
    return sorted(kept, key=lambda r: r["path"]), dropped


# ---- hlsite and railway ---------------------------------------------------------------------------------------------
def run_json(cmd: list[str], timeout: int = 40):
    """Parsed JSON output of a CLI, or None with a line on stderr saying why not."""
    if not shutil.which(cmd[0]):
        log(f"{cmd[0]}: not installed, skipped")
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"{cmd[0]}: {exc.__class__.__name__}, skipped")
        return None
    if out.returncode != 0:
        first = (out.stderr or out.stdout).strip().splitlines()[:1]
        log(f"{cmd[0]}: exit {out.returncode} {first[0] if first else ''} (skipped)")
        return None
    try:
        return json.loads(out.stdout)
    except ValueError:
        log(f"{cmd[0]}: output was not JSON, skipped")
        return None


def gather_hlsites(keep_all: bool) -> tuple[list[dict], int]:
    data = run_json(["hlsite", "list", "--json"])
    if not isinstance(data, dict):
        return [], 0
    sites, dropped = [], 0
    for key, site in data.items():
        if not isinstance(site, dict) or not site.get("url"):
            continue
        url, title = str(site["url"]), str(site.get("title") or "")
        owner = str(site.get("owner_dir") or "")
        out = (
            HLSITE_EXCLUDE_URL.search(url) or HLSITE_EXCLUDE_TITLE.search(title)
            or "/project-map/" in owner
        )
        if out and not keep_all:
            dropped += 1
            continue
        sites.append({
            "url": url,
            "title": title,
            "kind": key.split("/", 1)[0],        # play | pages | site ...
            "listed": bool(site.get("listed")),
            "updated": site.get("updated") or site.get("created") or "",
        })
    sites.sort(key=lambda s: s["updated"], reverse=True)
    return sites, dropped


def gather_railway(keep_all: bool) -> list[dict]:
    data = run_json(["railway", "list", "--json"])
    if not isinstance(data, list):
        return []
    projects = []
    for proj in data:
        if not isinstance(proj, dict) or not proj.get("name") or proj.get("deletedAt"):
            continue
        if RAILWAY_EXCLUDE.search(proj["name"]) and not keep_all:
            continue
        edges = ((proj.get("services") or {}).get("edges") or [])
        services = sorted(e["node"]["name"] for e in edges if isinstance(e, dict) and (e.get("node") or {}).get("name"))
        projects.append({"project": proj["name"], "services": services})
    return sorted(projects, key=lambda p: p["project"])


# ---- domains (Route 53) -----------------------------------------------------------------------------------------------
def usd_to_gbp() -> tuple[float, str] | None:
    """Today's European Central Bank reference rate, or None when it cannot be fetched (then no price is sent:
    a made-up rate would put made-up pounds on the site)."""
    try:
        req = urllib.request.Request("https://api.frankfurter.app/latest?from=USD&to=GBP", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read(4000))
        rate = float(data["rates"]["GBP"])
        return (rate, str(data.get("date") or "")) if 0.3 < rate < 2 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def gather_domains() -> list[dict]:
    """Every domain registered at Route 53: when it renews, whether it renews by itself, and a year's renewal
    price converted to pounds."""
    aws = ["aws", "route53domains", "--region", "us-east-1", "--output", "json"]
    listed = run_json([*aws, "list-domains"], timeout=60)
    if not isinstance(listed, dict):
        return []
    prices = {}
    priced = run_json([*aws, "list-prices"], timeout=120)
    for row in (priced or {}).get("Prices") or [] if isinstance(priced, dict) else []:
        renewal = (row.get("RenewalPrice") or {})
        if row.get("Name") and renewal.get("Currency") == "USD" and isinstance(renewal.get("Price"), (int, float)):
            prices[str(row["Name"]).lower()] = float(renewal["Price"])
    rate = usd_to_gbp() if prices else None
    out = []
    for row in listed.get("Domains") or []:
        name = str(row.get("DomainName") or "").lower().rstrip(".")
        if not name:
            continue
        # the longest price-list suffix wins: "co.uk" before "uk"
        tld = next((name.split(".", n)[-1] for n in range(1, name.count(".") + 1) if name.split(".", n)[-1] in prices), None)
        entry = {"domain": name, "expires": str(row.get("Expiry") or "")[:10] or None, "auto_renew": row.get("AutoRenew")}
        if tld and rate:
            usd = prices[tld]
            entry["renew_gbp"] = round(usd * rate[0], 2)
            entry["price_note"] = f"US${usd:.2f} a year, at {rate[0]:.4f} on {rate[1]}"
        out.append(entry)
    return sorted(out, key=lambda d: d["domain"])


# ---- send -----------------------------------------------------------------------------------------------------------
def post(url: str, payload: dict) -> tuple[int, str]:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **AUTH},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read(2000).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(2000).decode(errors="replace")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Send local repos, hlsite sites and Railway projects to Side Project Tracker.")
    ap.add_argument("--dry-run", action="store_true", help="print the JSON payload and send nothing")
    ap.add_argument("--all", action="store_true", help="do not filter out excluded areas, names, archives ...")
    ap.add_argument("--offline", action="store_true", help="do not ask the site which projects are tracked")
    ap.add_argument("--root", default=os.environ.get("SP_DEV_ROOT", "~/dev"), help="folder to scan (default ~/dev)")
    ap.add_argument("--url", default=os.environ.get("SP_URL", DEFAULT_URL), help="site base URL (default $SP_URL)")
    args = ap.parse_args(argv)

    root = Path(os.path.expanduser(args.root)).resolve()
    if not root.is_dir():
        log(f"{root} is not a folder")
        return 2
    started = time.time()
    known = tracked(args.url, args.offline)
    repos, dropped = gather_repos(root, args.all, known)
    hlsites, hl_dropped = gather_hlsites(args.all)
    railway = gather_railway(args.all)
    domains = gather_domains()
    payload = {"repos": repos, "hlsites": hlsites, "railway": railway, "domains": domains}

    detail = ", ".join(f"{n} {why}" for why, n in sorted(dropped.items(), key=lambda kv: -kv[1])) or "none"
    log(f"repos: {len(repos)} kept; dropped: {detail}")
    log(f"hlsites: {len(hlsites)} kept, {hl_dropped} dropped; railway: {len(railway)} projects; "
        f"domains: {len(domains)} ({sum(1 for d in domains if d.get('renew_gbp'))} priced)")
    log(f"gathered in {time.time() - started:.1f}s")

    if args.dry_run:
        print(json.dumps(payload, indent=1))
        return 0
    target = args.url.rstrip("/") + "/api/ingest/mac"
    try:
        status, text = post(target, payload)
    except OSError as exc:
        log(f"POST {target} failed: {exc}")
        return 1
    log(f"POST {target} -> {status} {text.strip()[:300]}")
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
