"""Where the numbers come from: each collector's last run and next due time, and what is not connected yet."""
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, db
from .util import days_between, get_setting, set_setting, shift, valid_number

# Minutes between runs, from the spec. A collector that is not listed here has no known schedule.
EVERY_MINUTES = {"pulse": 30, "loom": 30, "probe": 5, "audit": 24 * 60, "github": 6 * 60, "posthog": 6 * 60}
WHAT = {
    "pulse": "Visitors, views, stars and revenue from daily stats files (optional)",
    "loom": "Apps in a loom registry (optional), to spot ones that are not filed yet",
    "probe": "Uptime, response time and certificate checks",
    "audit": "The automatic columns of the shared-patterns grid",
    "github": "Stars, forks, open issues and last push per repo",
    "posthog": "Daily views and visitors, top pages and referrers",
    "till": "Each earning product's payment path, walked without paying",
    "demand": "Hacker News threads asking for what a focus product sells (searched once a week)",
    "funnel": "Sign-ups, checkouts and payments per site and day, from the shared loader's events in PostHog",
    "stage": "Each project's growth stage, from its visitors, search impressions and paying customers",
    # the demand radar (24 Nov 2026): each source collects once a week (data.gov.uk daily); see #/demand
    "radar_gsc": "Demand radar: our Search Console queries ranking 5th or worse, clustered into themes",
    "radar_hn": "Demand radar: Hacker News asks (\"is there a tool\", \"I'd pay\", \"Ask HN: alternative\")",
    "radar_reddit": "Demand radar: Reddit search (not connected while reddit.com's robots.txt disallows it)",
    "radar_govuk": "Demand radar: GOV.UK announcements, consultations and guidance with a deadline or a new duty",
    "radar_datagovuk": "Demand radar: datasets newly published or updated on data.gov.uk (daily)",
    "radar_appstore": "Demand radar: rivals' 1-2 star App Store reviews (not connected while Apple's robots.txt "
                      "disallows the API)",
    "radar_wikipedia": "Demand radar: the Wikipedia interest trend of each opportunity's article",
}

# What the daily stats files report as missing (their "missing" list) -> what to connect. The files come from your
# own job (see docs/API.md, "Daily stats files"), so the step is a pointer, not a command.
PULSE_CONNECT = {
    "posthog": ("PostHog (daily stats)", "Sites that are not on your own server are only counted through PostHog",
                "connect PostHog in the job that writes the daily stats files"),
    "adsense": ("AdSense", "Ad revenue per site", "connect AdSense in the job that writes the daily stats files"),
    "stripe": ("Stripe", "Payments revenue, one key per Stripe account",
               "connect Stripe (a restricted read-only key) in the job that writes the daily stats files"),
    "github": ("GitHub (daily stats)", "Stars per repo", "connect GitHub in the job that writes the daily stats files"),
}
# This app's own keys live in its environment (.env next to the repo, or your container's settings).
APP_SECRET_COMMAND = "edit .env (see .env.example), then restart the app"
APP_SECRET_STEP = 'Add {name}=<the key> to the app\'s environment and restart it.'
MAC_SYNC_COMMAND = "python3 sync/mac_sync.py"
MAC_SYNC_STALE_DAYS = 2
REVENUE_DAYS = 30


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def next_due(last_started: str | None, every_minutes: int | None, now: str) -> str | None:
    """When the scheduler should run it next: straight away if it never ran or is late."""
    if every_minutes is None:
        return None
    if not last_started:
        return now
    try:
        started = datetime.strptime(last_started, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return now
    return max(iso(started + timedelta(minutes=every_minutes)), now)


def collectors(conn: sqlite3.Connection, registered: list[str], now: str | None = None,
               every_minutes: dict | None = None, running: tuple = ()) -> list[dict]:
    """One row per collector. `every_minutes` overrides the spec's schedule (the collectors export their own)."""
    now = now or db.now()
    every = {**EVERY_MINUTES, **(every_minutes or {})}
    last = {r["collector"]: r for r in db.rows(conn, """
        SELECT cr.* FROM collector_runs cr
        JOIN (SELECT collector, MAX(id) AS id FROM collector_runs GROUP BY collector) newest ON newest.id = cr.id""")}
    last_ok = {r["collector"]: r["at"] for r in db.rows(conn, """
        SELECT collector, MAX(finished_at) AS at FROM collector_runs WHERE ok = 1 GROUP BY collector""")}
    names = list(EVERY_MINUTES) + sorted(n for n in registered if n not in EVERY_MINUTES)
    out = []
    for name in names:
        run = last.get(name)
        out.append({
            "name": name,
            "what": WHAT.get(name, ""),
            "registered": name in registered,
            "running": name in running,
            "every_minutes": every.get(name),
            "last_run": None if not run else {
                "id": run["id"], "started_at": run["started_at"], "finished_at": run["finished_at"],
                "ok": None if run["ok"] is None else bool(run["ok"]), "summary": run["summary"], "error": run["error"]},
            "last_ok_at": last_ok.get(name),
            "next_due": next_due(run["started_at"] if run else None, every.get(name), now),
        })
    return out


def not_connected(conn: sqlite3.Connection) -> list[dict]:
    """Each thing that is not feeding numbers yet: {"key", "label", "why", "command"}."""
    out = []
    missing = get_setting(conn, "pulse_missing", []) or []
    for name in missing if isinstance(missing, list) else []:
        key = str(name).strip().lower()
        label, why, command = PULSE_CONNECT.get(key, (str(name), "Reported missing by the daily stats files",
                                                      "check the job that writes the daily stats files"))
        out.append({"key": f"pulse:{key}", "label": label, "why": why, "command": command})
    if not config.POSTHOG_API_KEY:
        out.append({"key": "POSTHOG_API_KEY", "label": "PostHog (this app)",
                    "why": "The posthog collector is idle: sites without daily stats files have no visitor numbers, "
                           "and no site has top pages or referrers. "
                           + APP_SECRET_STEP.format(name="POSTHOG_API_KEY"),
                    "command": APP_SECRET_COMMAND})
    if not config.GITHUB_TOKEN:
        out.append({"key": "GITHUB_TOKEN", "label": "GitHub token (optional)",
                    "why": "The github collector works without it but is limited to 60 requests an hour. "
                           + APP_SECRET_STEP.format(name="GITHUB_TOKEN"),
                    "command": APP_SECRET_COMMAND})
    if not config.DISCORD_WEBHOOK:
        out.append({"key": "SP_DISCORD_WEBHOOK", "label": "Discord webhook (optional)",
                    "why": "Finished agent runs and new approval requests are not posted to Discord. "
                           + APP_SECRET_STEP.format(name="SP_DISCORD_WEBHOOK"),
                    "command": APP_SECRET_COMMAND})
    sync = mac_sync(conn)
    if sync["stale"]:
        age = "has never run" if sync["last_sync"] is None else f"last ran {sync['days_ago']} days ago"
        out.append({"key": "mac_sync", "label": "Mac sync",
                    "why": f"The Mac sync {age}. It is the only source of the last commit for private repositories, "
                           "so their commit age is not judged until it runs again. It is not scheduled: run it "
                           "by hand, or schedule it on the Mac",
                    "command": MAC_SYNC_COMMAND})
    if not (config.PULSE_DIR / "days").is_dir():
        out.append({"key": "SP_PULSE_DIR", "label": "Traffic update data",
                    "why": f"{config.PULSE_DIR}/days does not exist, so the pulse collector has nothing to read",
                    "command": "set SP_PULSE_DIR to a folder holding days/YYYY-MM-DD.json (docs/API.md, "
                               "\"Daily stats files\")"})
    if not config.LOOM_REGISTRY.is_file():
        out.append({"key": "SP_LOOM_REGISTRY", "label": "Loom app registry (optional)",
                    "why": f"{config.LOOM_REGISTRY} does not exist, so apps on your server are not spotted",
                    "command": "set SP_LOOM_REGISTRY to a read-only copy of loom's registry.json, or leave it off"})
    return out


def mac_sync(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """When sync/mac_sync.py last posted, and whether that is too long ago to trust for commit ages."""
    last = get_setting(conn, "mac_last_sync", None)
    last = last if isinstance(last, str) else None
    days = days_between(last or "", today or db.today())
    return {"what": "Local repositories and their last commits, static pages and Railway projects, from your Mac",
            "last_sync": last, "days_ago": days, "stale": days is None or days > MAC_SYNC_STALE_DAYS,
            "stale_after_days": MAC_SYNC_STALE_DAYS, "command": MAC_SYNC_COMMAND, "scheduled": False}


def revenue(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Money the pulse collector read in the last 30 days but could not put on a project, and takings in other
    currencies (never converted). `map` is label -> project slug: what the collector uses on its next run."""
    today = today or db.today()
    since = shift(today, -REVENUE_DAYS)
    days = get_setting(conn, "pulse_revenue", {}) or {}
    loose: dict = {}
    other: dict = {}
    total = attributed = 0.0
    for day, entry in days.items() if isinstance(days, dict) else []:
        if not since <= day < today or not isinstance(entry, dict):
            continue
        if valid_number(entry.get("total_gbp")):
            total += entry["total_gbp"]
        if valid_number(entry.get("attributed_gbp")):
            attributed += entry["attributed_gbp"]
        for label, amount in (entry.get("unattributed") or {}).items():
            if not valid_number(amount):
                continue
            found = loose.setdefault(label, {"label": label, "gbp": 0.0, "days": 0})
            found["gbp"] = round(found["gbp"] + (amount or 0), 2)
            found["days"] += 1
        for currency, amount in (entry.get("other_currencies") or {}).items():
            if valid_number(amount):
                other[currency] = round(other.get(currency, 0.0) + amount, 2)
    mapped = get_setting(conn, "pulse_revenue_map", {}) or {}
    return {"days": REVENUE_DAYS, "total_gbp": round(total, 2), "attributed_gbp": round(attributed, 2),
            "unattributed_gbp": round(sum(e["gbp"] for e in loose.values()), 2),
            "unattributed": sorted(loose.values(), key=lambda e: (-e["gbp"], e["label"])),
            "other_currencies": other, "map": mapped if isinstance(mapped, dict) else {}}


def map_revenue(conn: sqlite3.Connection, label: str, slug: str | None) -> dict:
    """Send a revenue label (a Stripe account, an ad host) to a project, or stop doing so with slug None."""
    mapped = get_setting(conn, "pulse_revenue_map", {}) or {}
    mapped = dict(mapped) if isinstance(mapped, dict) else {}
    previous = mapped.get(label)
    if previous and previous != slug:
        from .agent import check_write
        check_write(conn, db.row(conn, "SELECT * FROM projects WHERE slug = ?", (previous,)))
    if slug:
        mapped[label] = slug
    else:
        mapped.pop(label, None)
    set_setting(conn, "pulse_revenue_map", mapped)
    return mapped
