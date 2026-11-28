"""The growth page: ranked ideas, running experiments, momentum, blind spots and pattern gaps."""
import json
import sqlite3

from .. import db
from . import portfolio as portfolio_logic

TRAFFIC_WORTH_MONETISING = 100      # visitors in 30 days above which "no revenue model" is a blind spot
GROWING = ("live", "building")      # the statuses the growth page looks at


def idea_score(experiment: dict) -> int:
    return (experiment.get("impact") or 0) * (experiment.get("confidence") or 0) * (experiment.get("ease") or 0)


def rank_ideas(experiments: list[dict]) -> list[dict]:
    """Ideas (status 'idea'), best score first; ties go to the higher-priority project, then the older idea."""
    ideas = [dict(e, score=idea_score(e)) for e in experiments if e.get("status") == "idea"]
    return sorted(ideas, key=lambda e: (-e["score"], e.get("project_priority") or 3, e["id"]))


def momentum(projects: list[dict]) -> list[dict]:
    """Visitors in the last 7 days against the 7 before, per project that has any, biggest movers first."""
    out = []
    for p in projects:
        current, previous = p["visitors_7d"], p["visitors_prev_7d"]
        if current is None and previous is None:
            continue
        change = p["visitors_change_pct"]
        days = p.get("traffic_days") or {}
        direction = "flat"
        if change is None and not previous:
            direction = "new" if (current or 0) > 0 else "flat"
        elif change is None:
            direction = "partial"       # days are missing or the counting changed: the weeks cannot be compared
        elif change >= 10:
            direction = "up"
        elif change <= -10:
            direction = "down"
        out.append({"project": p["slug"], "name": p["name"], "visitors_7d": current or 0,
                    "visitors_prev_7d": previous or 0, "change": (current or 0) - (previous or 0),
                    "change_pct": change, "direction": direction,
                    "days": {k: days.get(k) for k in ("week", "previous_week")}})
    return sorted(out, key=lambda m: -abs(m["change"]))


def blind_spots(projects: list[dict]) -> dict:
    """Live projects that are flying blind, by reason. Each entry: {"project", "name", "why"}."""
    live = [p for p in projects if p["status"] == "live"]

    def entry(p: dict, why: str) -> dict:
        return {"project": p["slug"], "name": p["name"], "why": why}

    no_analytics = []
    for p in live:
        state = p["patterns"]["states"].get("analytics")
        if p["measured"] is False:
            no_analytics.append(entry(p, "Analytics is installed but no numbers are arriving" if state == "yes"
                                      else "No visitor numbers in the last 30 days"))
        elif state == "no" and p.get("visitors_source") not in ("posthog", "mixed"):
            # the audit only reads the home page's HTML; a site whose numbers arrive from PostHog has analytics
            no_analytics.append(entry(p, "Counted from server logs only: no analytics on the page"))
    return {
        "no_analytics": no_analytics,
        "traffic_no_revenue_model": [
            entry(p, f"{p['visitors_30d']:,.0f} visitors in 30 days and no revenue model")
            for p in live if (p["visitors_30d"] or 0) >= TRAFFIC_WORTH_MONETISING and p["revenue_model"] in ("", "none")],
        "no_goal": [entry(p, "No open goal") for p in live if not p["open_goals"]],
        "no_north_star": [entry(p, "No north star metric") for p in live if not p["north_star"]],
    }


def pattern_gaps(projects: list[dict], catalogue: dict) -> list[dict]:
    """Per pattern: which live or building projects lack it. Patterns checked and found missing ('no') come
    first, most-missed first; a pattern nobody has checked yet ('unknown') is a question, not a gap, and only
    breaks ties."""
    growing = [p for p in projects if p["status"] in GROWING]
    out = []
    for pattern in catalogue["patterns"]:
        states = [(p, p["patterns"]["states"].get(pattern["key"], "na")) for p in growing]
        applicable = [(p, s) for p, s in states if s != "na"]
        missing = [p["slug"] for p, s in applicable if s in ("no", "unknown")]
        if not missing:
            continue
        out.append({"key": pattern["key"], "label": pattern["label"], "group": pattern["group"],
                    "auto": pattern["auto"], "why": pattern["why"], "how": pattern["how"],
                    "applicable": len(applicable), "have": sum(1 for _, s in applicable if s == "yes"),
                    "doing": sum(1 for _, s in applicable if s == "doing"),
                    "no": sum(1 for _, s in applicable if s == "no"),
                    "unknown": sum(1 for _, s in applicable if s == "unknown"),
                    "missing": len(missing), "projects": missing})
    return sorted(out, key=lambda g: (-g["no"], -g["missing"], g["label"]))


def pages_list(value) -> list:
    """An experiment's stored page group (a JSON array of paths) as a list; anything unreadable as an empty one."""
    try:
        found = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return []
    return [str(p) for p in found] if isinstance(found, list) else []


def experiment_out(experiment: dict) -> dict:
    """An experiment row as the API returns it: `pages` as a list, `stopped_for_harm` as a boolean."""
    shaped = dict(experiment)
    if "pages" in shaped:
        shaped["pages"] = pages_list(shaped["pages"])
    if "stopped_for_harm" in shaped:
        shaped["stopped_for_harm"] = bool(shaped["stopped_for_harm"])
    return shaped


def experiments_with_projects(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> list[dict]:
    found = [experiment_out(e) for e in db.rows(conn, f"""
        SELECT e.*, p.slug AS project, p.name AS project_name, p.priority AS project_priority, p.status AS project_status
        FROM experiments e JOIN projects p ON p.id = e.project_id {where}
        ORDER BY e.created_at DESC, e.id DESC""", params)]
    for e in found:
        e["score"] = idea_score(e)
    return found


def growth(conn: sqlite3.Connection, today: str | None = None) -> dict:
    portfolio = portfolio_logic.load(conn, today)
    projects = [p for p in portfolio["projects"] if p["status"] != "retired"]
    experiments = experiments_with_projects(conn, "WHERE p.status != 'retired'")
    return {
        "today": portfolio["today"],
        "as_of": portfolio["as_of"],
        "ideas": rank_ideas(experiments),
        "running": [e for e in experiments if e["status"] == "running"],
        "momentum": momentum(projects),
        "blind_spots": blind_spots(projects),
        "pattern_gaps": pattern_gaps(projects, portfolio["catalogue"]),
    }


# ---- rollouts: one pattern, every live project ----

ROLLOUT_FIRST = ("analytics", "https", "indexable", "sitemap", "meta_description", "og_image", "cross_links")


EARNING_MODELS = ("ads", "subscriptions", "one-off", "affiliate")


def rollouts(portfolio: dict, only_auto: bool = False, earning_only: bool = False) -> list[dict]:
    """For each shared pattern: how many live projects have it, which are missing it and which were never
    checked. Analytics first (nothing else can be judged without it), then the widest gaps."""
    live = [p for p in portfolio["projects"] if p["status"] == "live"
            and (not earning_only or p["revenue_model"] in EARNING_MODELS)]
    out = []
    for pattern in portfolio["catalogue"]["patterns"]:
        if only_auto and not pattern.get("auto"):
            continue
        key = pattern["key"]
        applies = [p for p in live if p["patterns"]["states"].get(key, "na") != "na"]
        if not applies:
            continue
        missing = [p for p in applies if p["patterns"]["states"][key] == "no"]
        unchecked = [p for p in applies if p["patterns"]["states"][key] == "unknown"]
        order = sorted(missing, key=lambda p: (p["priority"], -(p["visitors_30d"] or 0), p["name"].lower()))
        out.append({"key": key, "label": pattern["label"], "group": pattern["group"], "auto": bool(pattern.get("auto")),
                    "applies": len(applies), "have": len(applies) - len(missing) - len(unchecked),
                    "missing": [{"slug": p["slug"], "name": p["name"], "host": p["primary_host"], "hosting": p["hosting"],
                                 "repo": p["repo"], "visitors_30d": p["visitors_30d"]} for p in order],
                    "not_checked": [p["slug"] for p in unchecked]})

    def rank(row: dict) -> tuple:
        first = ROLLOUT_FIRST.index(row["key"]) if row["key"] in ROLLOUT_FIRST else len(ROLLOUT_FIRST)
        return (first, -len(row["missing"]), row["label"].lower())
    return sorted(out, key=rank)
