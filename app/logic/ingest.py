"""What your Mac knows (sync/mac_sync.py): local repos, hlsite pages and Railway projects.

Anything that matches a project feeds its numbers; everything else goes to the inbox (`discovered`).
Keys used in `discovered`: local_repo -> the repo's path, hlsite -> its URL, railway -> the Railway project name.
"""
import re
import sqlite3

from .. import db
from .agent import can_write_id
from .util import clean_host, clean_path, clean_url, get_setting, repo_key, repo_matches, set_setting


HOME = re.compile(r"^/(Users|home)/[^/]+")


def same_path(project_path: str, repo_path: str) -> bool:
    """'~/dev/x' on a project is the same place as '/Users/owner/dev/x' sent by the Mac."""
    mine, theirs = clean_path(project_path), clean_path(repo_path)
    if not mine or not theirs:
        return False
    return mine == theirs or (mine.startswith("~/") and HOME.sub("~", theirs) == mine)


def match_repos(repo: dict, projects: list[dict]) -> list[dict]:
    """Every project a local repo belongs to: those with the same local path, or failing that the same GitHub
    repo. Two projects can share one repository (PailPal and PailPal international)."""
    by_path = [p for p in projects if same_path(p["local_path"], repo.get("path") or "")]
    return by_path or [p for p in projects if repo_matches(p["repo"], repo.get("remote") or "")]


def match_repo(repo: dict, projects: list[dict]) -> dict | None:
    """The first project a local repo belongs to (see `match_repos`)."""
    found = match_repos(repo, projects)
    return found[0] if found else None


def match_site(url: str, projects: list[dict], hosts: dict) -> dict | None:
    """The project an hlsite page belongs to: the same URL, or (for a site at the root of a host) that host."""
    target = clean_url(url)
    for project in projects:
        if target and clean_url(project["url"]) == target:
            return project
    if "/" not in target:
        project_id = hosts.get(clean_host(target) or "")
        return next((p for p in projects if p["id"] == project_id), None)
    return None


def match_railway(name: str, projects: list[dict]) -> dict | None:
    wanted = name.strip().lower()
    for project in projects:
        if project["hosting"].lower() == "railway" and wanted in (project["slug"], project["name"].lower()):
            return project
    return None


REGISTRAR = "Route 53"                 # a cost row whose note starts with this is kept in step with the registrar


def ingest_domains(conn: sqlite3.Connection, domains: list[dict], hosts: dict, skipped: list) -> dict:
    """One yearly cost per registered domain, with its renewal date. A domain goes on the project that uses it:
    the project whose host it is, or the only project with hosts under it; otherwise it is a shared cost. The
    date always follows the registrar; the amount and note do too, until the owner edits the note."""
    counts = {"added": 0, "updated": 0}
    for entry in domains:
        domain = clean_host(entry.get("domain") or "")
        if not domain:
            continue
        under = {pid for host, pid in hosts.items() if host == domain or host.endswith("." + domain)}
        project_id = hosts.get(domain) or (next(iter(under)) if len(under) == 1 else None)
        note = REGISTRAR + (", renews by itself" if entry.get("auto_renew") else ", AUTO-RENEW IS OFF"
                            if entry.get("auto_renew") is False else "")
        if entry.get("price_note"):
            note += f". {entry['price_note']}"
        item = f"Domain: {domain}"
        # a row typed in before the sync knew about domains ("pailpal.example domain, Route53 ...") is the same cost
        found = db.row(conn, "SELECT * FROM costs WHERE item = ? COLLATE NOCASE OR lower(item) LIKE ? ORDER BY id LIMIT 1",
                       (item, domain + " domain%"))
        owner_id = found["project_id"] if found else project_id
        if not can_write_id(conn, owner_id):
            skipped.append({"kind": "domain", "key": domain, "project_id": owner_id})
            continue
        if not found:
            conn.execute("INSERT INTO costs(project_id, item, amount_gbp, period, renews_on, note) VALUES(?,?,?,?,?,?)",
                         (project_id, item, entry.get("renew_gbp") or 0, "year", entry.get("expires"), note))
            counts["added"] += 1
            continue
        values = {"renews_on": entry.get("expires") or found["renews_on"]}
        if found["note"].startswith(REGISTRAR) or not found["note"]:
            values["note"] = note
            if entry.get("renew_gbp"):
                values.update(amount_gbp=entry["renew_gbp"], period="year")
        if any(found[k] != v for k, v in values.items()):
            assignments = ", ".join(f"{k} = ?" for k in values)
            conn.execute(f"UPDATE costs SET {assignments} WHERE id = ?", (*values.values(), found["id"]))
            counts["updated"] += 1
    return counts


def ingest_mac(conn: sqlite3.Connection, payload: dict, today: str | None = None) -> dict:
    today = today or db.today()
    projects = db.rows(conn, "SELECT id, slug, name, url, repo, local_path, hosting FROM projects")
    hosts = {r["host"]: r["project_id"] for r in db.rows(conn, "SELECT host, project_id FROM project_hosts")}
    last_commit = get_setting(conn, "mac_last_commit", {}) or {}
    matched, skipped = [], []
    counts: dict = {kind: {"matched": 0, "discovered": 0} for kind in ("repos", "hlsites", "railway")}

    def note(kind: str, key: str, project: dict) -> bool:
        if not can_write_id(conn, project["id"]):
            skipped.append({"kind": kind, "key": key, "project_id": project["id"]})
            return False
        matched.append({"kind": kind, "key": key, "project": project["slug"]})
        conn.execute("UPDATE discovered SET state = 'assigned', project_id = ? WHERE kind = ? AND key = ? "
                     "AND state = 'new'", (project["id"], kind, key))
        return True

    def discover(group: str, kind: str, key: str, label: str, entry: dict) -> None:
        previous = db.row(conn, "SELECT project_id FROM discovered WHERE kind = ? AND key = ?", (kind, key))
        if previous and not can_write_id(conn, previous["project_id"]):
            skipped.append({"kind": kind, "key": key, "project_id": previous["project_id"]})
            return
        counts[group]["discovered"] += 1
        db.discover(conn, kind, key, label, entry)

    for repo in payload.get("repos", []):
        path = clean_path(repo["path"])
        owners = match_repos(repo, projects)
        if not owners:
            discover("repos", "local_repo", path, repo.get("name") or path.rsplit("/", 1)[-1], repo)
            continue
        accepted = [p for p in owners if note("local_repo", path, p)]
        if accepted:
            counts["repos"]["matched"] += 1      # counts are per repo, not per project
        for project in accepted:
            # `commits` is the trailing 7-day count as of today: the sync sends counts, not one row per commit.
            db.put_project_metric(conn, project["id"], today, "commits", repo.get("commits_7d") or 0, "mac")
            db.put_project_metric(conn, project["id"], today, "commits_30d", repo.get("commits_30d") or 0, "mac")
            if repo.get("last_commit"):
                last_commit[project["slug"]] = repo["last_commit"]
            if not project["local_path"]:
                conn.execute("UPDATE projects SET local_path = ? WHERE id = ?", (path, project["id"]))
                project["local_path"] = path
            if not project["repo"] and "/" in repo_key(repo.get("remote") or ""):
                conn.execute("UPDATE projects SET repo = ? WHERE id = ?", (repo_key(repo["remote"]), project["id"]))
                project["repo"] = repo_key(repo["remote"])

    for site in payload.get("hlsites", []):
        url = site["url"].strip()
        project = match_site(url, projects, hosts)
        if project:
            counts["hlsites"]["matched"] += int(note("hlsite", url, project))
        else:
            discover("hlsites", "hlsite", url, site.get("title") or clean_url(url), site)

    for entry in payload.get("railway", []):
        name = entry["project"].strip()
        project = match_railway(name, projects)
        if project:
            counts["railway"]["matched"] += int(note("railway", name, project))
        else:
            discover("railway", "railway", name, name, entry)

    counts["domains"] = ingest_domains(conn, payload.get("domains") or [], hosts, skipped)
    set_setting(conn, "mac_last_commit", last_commit)
    set_setting(conn, "mac_last_sync", db.now())
    return {**counts, "skipped": skipped, "matched": matched}
