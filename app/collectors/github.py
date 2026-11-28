"""github: stars, forks and open issues for projects with a repo, last push per repo, and the inbox of repos
that have no project. Uses the public API; `GITHUB_TOKEN` only raises the rate limit."""
import json

from .. import config, db
from . import common, net

API = "https://api.github.com"
PER_PAGE = 100
MAX_PAGES = 10
MAX_BYTES = 8 * 1024 * 1024


def list_repos(http, user: str, token: str = "") -> list[dict]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    repos: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        url = f"{API}/users/{user}/repos?per_page={PER_PAGE}&type=owner&sort=pushed&page={page}"
        r = net.fetch(http, url, headers=headers, max_bytes=MAX_BYTES)
        if r.error:
            raise common.CollectorError(f"GitHub: {r.error}")
        if not r.ok:
            left = r.headers.get("x-ratelimit-remaining")
            why = "rate limit reached" if r.status in (403, 429) and left == "0" else f"HTTP {r.status}"
            raise common.CollectorError(f"GitHub: {why}" + ("" if token else " (no GITHUB_TOKEN set)"))
        if r.truncated:
            raise common.CollectorError("GitHub: response larger than expected")
        try:
            batch = json.loads(r.body.decode("utf-8", "replace"))
            if not isinstance(batch, list):
                raise ValueError("not a list of repos")
        except ValueError as e:
            raise common.CollectorError(f"GitHub: unreadable response ({e})") from e
        repos += [x for x in batch if isinstance(x, dict) and x.get("name")]
        if len(batch) < PER_PAGE:
            break
    return repos


def _int(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def collect(conn) -> str:
    user = config.GITHUB_USER
    if not user:
        return "not connected: set GITHUB_USER to list your public repositories"
    if not all(c.isalnum() or c == "-" for c in user):
        raise common.CollectorError("GITHUB_USER is not a valid GitHub login")
    with net.client() as http:
        repos = list_repos(http, user, config.GITHUB_TOKEN)

    by_repo = common.projects_by_repo(conn, user)
    pushed = common.get_setting(conn, "repo_pushed", {}) or {}
    if not isinstance(pushed, dict):
        pushed = {}
    today = db.today()
    matched = found = ignored = 0
    for repo in repos:
        if repo.get("private"):
            continue
        name = str(repo["name"])
        full = str(repo.get("full_name") or f"{user}/{name}")
        projects = by_repo.get(name.lower(), [])
        if repo.get("pushed_at"):
            pushed[full] = repo["pushed_at"]
        for p in projects:
            db.put_project_metric(conn, p["id"], today, "stars", _int(repo.get("stargazers_count")), "github")
            db.put_project_metric(conn, p["id"], today, "forks", _int(repo.get("forks_count")), "github")
            db.put_project_metric(conn, p["id"], today, "open_issues", _int(repo.get("open_issues_count")), "github")
            if repo.get("pushed_at"):
                pushed[p["repo"]] = repo["pushed_at"]     # also under the project's own spelling of the repo
            common.settle(conn, "repo", full, p["id"])
            matched += 1
        if projects or repo.get("fork"):
            continue
        if common.discover(conn, "repo", full, name, {
            "description": common.clip(repo.get("description") or "", 300),
            "url": str(repo.get("html_url") or f"https://github.com/{full}"),
            "homepage": str(repo.get("homepage") or ""),
            "language": str(repo.get("language") or ""),
            "stars": _int(repo.get("stargazers_count")),
            "forks": _int(repo.get("forks_count")),
            "pushed_at": str(repo.get("pushed_at") or ""),
            "archived": bool(repo.get("archived")),
            "topics": [str(t) for t in repo.get("topics") or [] if isinstance(t, str)][:10],
        }):
            found += 1
        else:
            ignored += 1
    common.set_setting(conn, "repo_pushed", pushed)
    conn.commit()
    return f"{len(repos)} repos for {user}: {matched} matched to projects, {common.inbox_words(found, ignored)}"
