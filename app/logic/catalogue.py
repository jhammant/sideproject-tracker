"""The shared-patterns catalogue and the playbooks.

The catalogue comes from seed/playbooks.json (copied into settings['playbooks'] at startup). The keys the spec
names are built in as a fallback, so the grid and the audit still line up when that file is missing or leaves one out.
"""
import sqlite3

from .util import get_setting

GROUPS = ["Basics", "Search", "Money", "Launch", "Audience"]
KINDS = ("product", "site", "game", "api", "oss", "tool", "idea")
MANUAL_STATES = ("", "yes", "no", "na", "doing")

# Money patterns only make sense for some revenue models: pattern key -> the models it belongs to. A project with
# no model chosen yet ('') keeps every pattern, and so does one where the audit already found the thing in place.
REVENUE_MODELS_FOR = {
    "adsense": ("ads",), "ads_txt": ("ads",),
    "stripe": ("subscriptions", "one-off"), "pricing_page": ("subscriptions", "one-off"),
}

WEB = ["product", "site", "game", "tool"]
PUBLIC = ["product", "site", "game"]


def _p(key, label, group, auto, applies_to):
    return {"key": key, "label": label, "group": group, "auto": auto, "applies_to": applies_to, "why": "", "how": ""}


DEFAULT_PATTERNS = [
    _p("https", "HTTPS", "Basics", True, WEB + ["api"]),
    _p("analytics", "Analytics", "Basics", True, WEB),
    _p("favicon", "Favicon", "Basics", True, WEB),
    _p("readme_quality", "README quality", "Basics", False, ["oss"]),
    _p("github_topics", "GitHub topics", "Basics", False, ["oss"]),
    _p("demo_link", "Demo link", "Basics", False, ["oss"]),
    _p("sitemap", "Sitemap", "Search", True, PUBLIC),
    _p("robots", "robots.txt", "Search", True, PUBLIC),
    _p("indexable", "Indexable", "Search", True, PUBLIC),
    _p("meta_description", "Meta description", "Search", True, PUBLIC),
    _p("og_image", "Share image", "Search", True, PUBLIC),
    _p("canonical", "Canonical URL", "Search", True, PUBLIC),
    _p("structured_data", "Structured data", "Search", True, PUBLIC),
    _p("google_search_console", "Google Search Console", "Search", False, PUBLIC),
    _p("bing_webmaster", "Bing Webmaster", "Search", False, PUBLIC),
    _p("indexnow", "IndexNow", "Search", False, PUBLIC),
    _p("adsense", "AdSense", "Money", True, PUBLIC),
    _p("ads_txt", "ads.txt", "Money", True, PUBLIC),
    _p("stripe", "Stripe", "Money", True, ["product"]),
    _p("affiliate", "Affiliate links", "Money", False, PUBLIC),
    _p("pricing_page", "Pricing page", "Money", False, ["product"]),
    _p("product_hunt", "Product Hunt", "Launch", False, ["product", "tool", "game"]),
    _p("launch_post", "Launch post", "Launch", False, ["product", "site", "game", "tool", "oss"]),
    _p("directories", "Directories", "Launch", False, ["product", "site", "game", "tool"]),
    _p("backlinks", "Backlinks", "Launch", False, PUBLIC),
    _p("email_capture", "Email capture", "Audience", True, PUBLIC),
    _p("cross_links", "Cross links", "Audience", True, WEB),
]


def normalise(raw) -> dict:
    """A catalogue that is safe to use, whatever the file held: {"patterns": [...], "playbooks": [...]}."""
    raw = raw if isinstance(raw, dict) else {}
    patterns, seen = [], set()
    for entry in raw.get("patterns") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not entry["key"].strip():
            continue
        key = entry["key"].strip()
        if key in seen:
            continue
        seen.add(key)
        applies_to = [k for k in entry.get("applies_to") or [] if k in KINDS]
        known = ("key", "label", "group", "auto", "applies_to", "why", "how")
        patterns.append({
            "key": key,
            "label": str(entry.get("label") or key.replace("_", " ").capitalize()),
            "group": entry.get("group") if entry.get("group") in GROUPS else "Basics",
            "auto": bool(entry.get("auto")),
            "applies_to": applies_to,
            "why": str(entry.get("why") or ""),
            "how": str(entry.get("how") or ""),
            **{k: v for k, v in entry.items() if k not in known},        # anything else the file carries
        })
    patterns += [dict(p) for p in DEFAULT_PATTERNS if p["key"] not in seen]
    patterns.sort(key=lambda p: GROUPS.index(p["group"]))          # stable: file order is kept inside a group
    playbooks = [p for p in raw.get("playbooks") or [] if isinstance(p, dict) and isinstance(p.get("steps"), list)]
    return {"patterns": patterns, "playbooks": playbooks}


def load(conn: sqlite3.Connection) -> dict:
    return normalise(get_setting(conn, "playbooks", {}))


def applies(pattern: dict, kind: str) -> bool:
    return kind in pattern["applies_to"]


def fits_revenue_model(pattern: dict, revenue_model: str | None) -> bool:
    models = REVENUE_MODELS_FOR.get(pattern["key"])
    return not models or not revenue_model or revenue_model in models


def effective_state(pattern: dict, kind: str, row: dict | None, revenue_model: str | None = None) -> str:
    """yes | no | doing | na | unknown. The owner's or the agent's manual state wins; otherwise what the audit saw.
    A pattern that does not apply to the project's kind, or to the way it earns, is 'na'."""
    if row and row.get("manual_state"):
        return row["manual_state"]
    if not applies(pattern, kind):
        return "na"
    state = (row or {}).get("auto_state") or "unknown"
    if state != "yes" and not fits_revenue_model(pattern, revenue_model):
        return "na"
    return state


def cell(pattern: dict, kind: str, row: dict | None, revenue_model: str | None = None) -> dict:
    row = row or {}
    return {"state": effective_state(pattern, kind, row, revenue_model), "auto_state": row.get("auto_state") or "unknown",
            "manual_state": row.get("manual_state") or "", "evidence": row.get("evidence") or "",
            "note": row.get("note") or "", "checked_at": row.get("checked_at"), "updated_at": row.get("updated_at")}


def ensure_rows(conn: sqlite3.Connection, project_id: int, kind: str, catalogue: dict) -> int:
    """A pattern row (auto 'unknown') for every pattern that applies to this kind. Existing rows are untouched."""
    made = 0
    for pattern in catalogue["patterns"]:
        if applies(pattern, kind):
            made += conn.execute("INSERT OR IGNORE INTO patterns(project_id, key) VALUES(?, ?)",
                                 (project_id, pattern["key"])).rowcount
    return made


def playbook_for(catalogue: dict, kind: str) -> dict | None:
    return next((p for p in catalogue["playbooks"] if p.get("kind") == kind), None)


def summarise(catalogue: dict, kind: str, rows: dict, revenue_model: str | None = None) -> dict:
    """Coverage for one project. `rows` maps pattern key -> its patterns row."""
    states = {p["key"]: effective_state(p, kind, rows.get(p["key"]), revenue_model) for p in catalogue["patterns"]}
    applicable = [k for k, s in states.items() if s != "na"]
    return {"states": states, "applicable": len(applicable),
            "known": sum(1 for k in applicable if states[k] != "unknown"),
            "yes": sum(1 for k in applicable if states[k] == "yes"),
            "no": sum(1 for k in applicable if states[k] == "no"),
            "gaps": [k for k in applicable if states[k] in ("no", "unknown")],
            "doing": [k for k in applicable if states[k] == "doing"]}
