"""pulse (optional): daily stats files -> host_metrics, stars, revenue, and the inbox of unknown hosts.

The files (SP_PULSE_DIR/days/YYYY-MM-DD.json) are written by a job of your own, one per day:
    {"day", "sites": {host: {visitors, views, errors, callers, calls, source}}, "stars": {"total", "repos"} | null,
     "revenue": {...}, "missing": [...], "failed": [...], "unmeasured": {...}}
A Stripe account that sells for several projects arrives already split by product (the job that writes the
files does that): its node carries "projects": {slug: {"day", "mrr", "subscriptions", "products"}} and
"unattributed" beside the account's own "day". Each project's part is filed under that project and the rest
stays on a label of its own, `stripe:<ACCOUNT>:unattributed`.
Every file is read on every run (they are a few KB each) and written with upserts, so a re-run is harmless.
Stars and revenue are filed per project, and which project a host or a repo belongs to can change: for every
day re-read, the rows an earlier run wrote are removed first, so the history follows the host (or the repo) to
its new project instead of being counted twice.
"""
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .. import config, db
from ..logic.util import MAX_VALUE, valid_number
from . import common, net

METRICS = ("visitors", "views", "errors", "callers", "calls")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_FILE_BYTES = 5 * 1024 * 1024
REVENUE_DAYS_KEPT = 120
SITE_MAP_KEYS = ("sites", "by_site", "by_host", "hosts", "domains")
UNATTRIBUTED = "unattributed"


def _num(v) -> float | None:
    return float(v) if valid_number(v) else None


def _money(raw, scale=1.0) -> float | None:
    """Apply the measurement limit in major currency units, before adding accounts or sites."""
    if type(raw) not in (int, float) or not -MAX_VALUE * 100 <= raw <= MAX_VALUE * 100:
        return None
    amount = raw * scale
    return amount if valid_number(amount) else None


def _is_host_map(d) -> bool:
    return (isinstance(d, dict) and bool(d)
            and all(isinstance(k, str) and "." in k for k in d)
            and any(type(v) in (int, float) for v in d.values()))


@dataclass
class Revenue:
    inputs: int = 0                               # number of individual values checked for this day
    hosts: dict = field(default_factory=dict)      # host -> pounds
    labels: dict = field(default_factory=dict)     # 'adsense', 'stripe:rls_global' -> pounds not tied to a host
    other: dict = field(default_factory=dict)      # currency -> amount in that currency (no conversion)
    split: dict = field(default_factory=dict)      # a label pulse.py placed itself -> (its account's label, the
    #                                                project slug it named, or None for what it could not place)

    @property
    def total_gbp(self) -> float:
        return math.fsum((*self.hosts.values(), *self.labels.values()))


def parse_revenue(revenue) -> Revenue:
    """Read a day file's `revenue` section whatever its exact shape.

    Understands what pulse.py writes today (amounts in minor units next to a `currency`, a per-domain
    `sites` map, Stripe accounts as {"day": {"gbp": 1234}}) and the simpler pounds shape in the spec
    ({"gbp": 8.64, "by_site": {host: 8.64}}). Anything else is walked: a {host: number} map is money per
    host, a group of named accounts is read account by account.
    """
    out = Revenue()
    if not isinstance(revenue, dict):
        return out
    for name, node in revenue.items():
        n = _money(node)
        if n is not None:                                   # "adsense": 8.64
            out.inputs += 1
            out.labels[str(name)] = out.labels.get(str(name), 0.0) + n
        else:
            _block(str(name), node, out, depth=0)
    return out


def _block(name: str, node, out: Revenue, depth: int) -> None:
    if not isinstance(node, dict) or depth > 4:
        return
    if _is_host_map(node):                                  # {host: pounds}
        _add_hosts(out, name, node, 1.0)
        return
    currency = str(node.get("currency") or "gbp").lower()
    day = node.get("day")
    minor = "currency" in node or isinstance(day, dict)     # pulse.py writes pence, Stripe-style
    scale = 0.01 if minor else 1.0
    site_map = next((node[k] for k in SITE_MAP_KEYS if _is_host_map(node.get(k))), None)
    if site_map is None:
        site_map = next((v for k, v in node.items() if k not in ("month", "mrr") and _is_host_map(v)), None)

    if isinstance(day, dict):                               # Stripe account: {"day": {"gbp": 1234, "usd": 500}}
        totals = {str(c).lower(): v for c, raw in day.items() if (v := _money(raw, 0.01)) is not None}
    elif (amount := _money(day, scale)) is not None:        # AdSense: {"currency": "gbp", "day": 864}
        totals = {currency: amount}
    elif (amount := _money(node.get("gbp"))) is not None:   # the spec's shape, already pounds
        totals, currency, scale = {"gbp": amount}, "gbp", 1.0
    elif site_map is not None:
        if currency == "gbp":
            _add_hosts(out, name, site_map, scale)
            return
        amounts = [v for raw in site_map.values() if (v := _money(raw, scale)) is not None]
        out.inputs += len(amounts)
        out.other[currency] = round(out.other.get(currency, 0.0) + sum(amounts), 4)
        return
    else:                                                   # a group of accounts: "stripe": {label: {...}}
        for k, v in node.items():
            if isinstance(v, dict):
                _block(f"{name}:{k}", v, out, depth + 1)
        return

    out.inputs += len(totals)
    for cur, amount in totals.items():
        if cur != "gbp":
            out.other[cur] = round(out.other.get(cur, 0.0) + amount, 4)
    pounds = totals.get("gbp")
    if isinstance(day, dict) and isinstance(node.get("projects"), dict):
        _split(out, name, node["projects"], pounds)
        return
    by_host = 0.0
    if site_map is not None and currency == "gbp":
        by_host = _add_hosts(out, name, site_map, scale)
    if pounds is None:
        return
    rest = pounds - by_host
    # Keep even part of a penny: a small daily remainder adds up. Only floating point noise is dropped, so the
    # relative tolerance is a few dozen times a float's own precision and is no more than a penny at a trillion pounds.
    if not math.isclose(pounds, by_host, rel_tol=1e-14, abs_tol=1e-9) or (site_map is None and "gbp" in totals):
        out.labels[name] = out.labels.get(name, 0.0) + rest


def _split(out: Revenue, name: str, projects: dict, pounds: float | None) -> None:
    """A Stripe account split by product: one label per project (`stripe:SHARED:quillmate`), and whatever of the
    account's day is on no project as `stripe:SHARED:unattributed`. That last one is worked out as the
    difference, so the parts always add up to the account and no pound is lost between the two."""
    parts = {}
    for slug, part in projects.items():
        day = part.get("day") if isinstance(part, dict) else None
        amount = _money(day.get("gbp"), 0.01) if isinstance(day, dict) else None
        if amount:
            parts[str(slug)] = amount
    out.inputs += len(parts)
    # Stripe's product split is in whole pence. Remove subtraction noise here, before mixing in ad earnings.
    rest = round(pounds - math.fsum(parts.values()), 2) if pounds is not None else 0
    if abs(rest) >= 0.005:
        parts[None] = rest
    for slug, amount in parts.items():
        label = f"{name}:{slug or UNATTRIBUTED}"
        out.labels[label] = out.labels.get(label, 0.0) + amount
        out.split[label] = (name, slug)


def source_totals(revenue) -> dict:
    """Pounds per feed for one day: {"adsense": 8.64, "stripe:pailpal": 12.0}. A feed that splits its money by
    site (AdSense) is one source; a group of accounts (Stripe) is one source per account, split by product or not."""
    out: dict = {}
    for name, node in revenue.items() if isinstance(revenue, dict) else []:
        one = parse_revenue({name: node})
        if one.hosts:
            out[str(name)] = one.total_gbp
            continue
        for label, amount in one.labels.items():
            if label in one.split:
                account = one.split[label][0]
                out[account] = round(out.get(account, 0.0) + amount, 2)
            else:
                out[label] = out.get(label, 0.0) + amount
    return {name: amount for name, amount in out.items() if amount}


def _mrr_gbp(node) -> float:
    mrr = node.get("mrr") if isinstance(node, dict) else None
    amount = _money(mrr.get("gbp"), 0.01) if isinstance(mrr, dict) else None
    return round(amount, 2) if amount else 0.0


def recurring(revenue, day: str) -> dict | None:
    """Monthly recurring revenue from the Stripe accounts in one day file (pence in, pounds out); None when the
    day carries none. Other currencies are left out, like everywhere else. An account split by product adds
    `projects` (project slug -> pounds), `products` (one row per Stripe product with subscribers) and, when some
    of it is on no project, `unattributed_gbp`."""
    accounts = revenue.get("stripe") if isinstance(revenue, dict) else None
    if not isinstance(accounts, dict):
        return None
    per_account, subscriptions, seen = {}, 0, False
    per_project, products, loose, split = {}, [], 0.0, False
    for label, node in accounts.items():
        mrr = node.get("mrr") if isinstance(node, dict) else None
        if not isinstance(mrr, dict):
            continue
        seen = True
        if _mrr_gbp(node):
            per_account[str(label)] = _mrr_gbp(node)
        count = _num(node.get("subscriptions"))
        subscriptions += int(count) if count else 0
        if not isinstance(node.get("projects"), dict):
            continue
        split = True
        loose += _mrr_gbp(node.get(UNATTRIBUTED))
        for slug, part in node["projects"].items():
            if _mrr_gbp(part):
                per_project[str(slug)] = round(per_project.get(str(slug), 0.0) + _mrr_gbp(part), 2)
            named = part.get("products") if isinstance(part, dict) else None
            for name, product in named.items() if isinstance(named, dict) else []:
                if _mrr_gbp(product):
                    held = _num(product.get("subscriptions"))
                    products.append({"product": str(name), "project": str(slug), "gbp": _mrr_gbp(product),
                                     "subscriptions": int(held) if held else 0})
    if not seen:
        return None
    out = {"day": day, "gbp": round(sum(per_account.values()), 2), "subscriptions": subscriptions,
           "accounts": per_account}
    if split:
        out["projects"] = per_project
        out["products"] = sorted(products, key=lambda p: (-p["gbp"], p["product"]))
        if loose:
            out["unattributed_gbp"] = round(loose, 2)
    return out


def _add_hosts(out: Revenue, name: str, site_map: dict, scale: float) -> float:
    added = []
    for raw, value in site_map.items():
        amount = _money(value, scale)
        if amount is None:
            continue
        out.inputs += 1
        host = net.norm_host(raw)
        if net.trackable(host):
            out.hosts[host] = out.hosts.get(host, 0.0) + amount
        else:
            out.labels[f"{name}:{raw}"] = out.labels.get(f"{name}:{raw}", 0.0) + amount
        added.append(amount)
    return math.fsum(added)


def _slugish(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _load(path) -> dict | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def collect(conn) -> str:
    days_dir = config.PULSE_DIR / "days"
    if not days_dir.is_dir():
        return f"not connected: {days_dir} not found"
    files = sorted(p for p in days_dir.glob("*.json") if DAY_RE.match(p.stem))
    if not files:
        return f"no day files in {days_dir}"

    tracked = common.host_projects(conn)
    by_repo = common.projects_by_repo(conn)
    by_label = {}
    for p in db.rows(conn, "SELECT id, slug, name FROM projects"):
        by_label.setdefault(_slugish(p["slug"]), p["id"])
        by_label.setdefault(_slugish(p["name"]), p["id"])
    by_slug = {p["slug"]: p["id"] for p in db.rows(conn, "SELECT id, slug FROM projects")}
    revenue_map = common.get_setting(conn, "pulse_revenue_map", {}) or {}   # optional: label -> project slug
    # Numbers a better source already wrote are left alone: PostHog's page counts beat the edge log's
    # estimate, the GitHub collector's stars are fresher, and a hand-typed figure always wins.
    from_posthog = {(r["host"], r["day"], r["metric"]) for r in conn.execute(
        "SELECT host, day, metric FROM host_metrics WHERE source = 'posthog'")}
    kept = {(r["project_id"], r["day"], r["metric"]) for r in conn.execute(
        "SELECT project_id, day, metric FROM project_metrics "
        "WHERE (metric = 'stars' AND source IN ('github', 'manual')) OR (metric = 'revenue_gbp' AND source = 'manual')")}

    seen: dict[str, dict] = {}            # host -> {day: row}, for the inbox detail
    revenue_days = common.get_setting(conn, "pulse_revenue", {}) or {}
    if not isinstance(revenue_days, dict):
        revenue_days = {}
    read = bad = starred = 0
    mrr = None                             # the newest day's Stripe recurring revenue (files are read oldest first)
    latest: dict = {}
    latest_day = ""

    for path in files:
        data = _load(path)
        if data is None:
            bad += 1
            continue
        day = data.get("day") if isinstance(data.get("day"), str) and DAY_RE.match(data["day"]) else path.stem
        read += 1
        latest, latest_day = data, day
        # this run rewrites the day's stars and revenue below, in the same transaction
        conn.execute("DELETE FROM project_metrics WHERE day = ? AND source = 'pulse' "
                     "AND metric IN ('stars', 'revenue_gbp')", (day,))

        # sites -> host_metrics
        merged: dict[str, dict] = {}
        sites = data.get("sites") if isinstance(data.get("sites"), dict) else {}
        for raw, row in sites.items():
            host = net.norm_host(raw)
            if not isinstance(row, dict) or not net.trackable(host):
                continue
            m = merged.setdefault(host, {"source": "pulse"})
            if isinstance(row.get("source"), str) and row["source"]:
                m["source"] = row["source"][:20]
            for metric in METRICS:
                v = _num(row.get(metric))
                if v is not None:
                    m[metric] = m.get(metric, 0.0) + v
        for host, m in merged.items():
            for metric in METRICS:
                if metric not in m:
                    continue
                if m["source"] != "posthog" and (host, day, metric) in from_posthog:
                    continue
                db.put_host_metric(conn, host, day, metric, m[metric], m["source"])
            seen.setdefault(host, {})[day] = m

        # stars -> project_metrics (pulse.py lists only repos with at least one star)
        stars = data.get("stars") if isinstance(data.get("stars"), dict) else {}
        repos = stars.get("repos") if isinstance(stars.get("repos"), dict) else {}
        for repo, count in repos.items():
            v = _num(count)
            for p in by_repo.get(str(repo).lower(), []) if v is not None else []:
                if (p["id"], day, "stars") not in kept:
                    db.put_project_metric(conn, p["id"], day, "stars", v, "pulse")
                    starred += 1

        # revenue -> project_metrics where it can be pinned on a project, the rest kept as a total
        rev = parse_revenue(data.get("revenue"))
        mrr = recurring(data.get("revenue"), day) or mrr
        if rev.hosts or rev.labels or rev.other:
            per_project: dict[int, float] = {}
            loose: dict[str, float] = {}
            for host, amount in rev.hosts.items():
                pid = tracked.get(host)
                if pid is None:                               # a host with no project can be mapped by hand too
                    pid = by_slug.get(revenue_map.get(host) or "")
                if pid is None:
                    loose[host] = loose.get(host, 0.0) + amount
                else:
                    per_project[pid] = per_project.get(pid, 0.0) + amount
            for label, amount in rev.labels.items():
                if label in rev.split:                        # pulse.py placed it: that project, or nobody,
                    pid = by_slug.get(revenue_map.get(label) or rev.split[label][1] or "")   # unless mapped by hand
                else:
                    slug = revenue_map.get(label) or revenue_map.get(label.split(":")[-1])
                    pid = by_slug.get(slug) if slug else by_label.get(_slugish(label.split(":")[-1]))
                if pid is None:
                    loose[label] = loose.get(label, 0.0) + amount
                else:
                    per_project[pid] = per_project.get(pid, 0.0) + amount
            for pid, amount in per_project.items():
                if (pid, day, "revenue_gbp") not in kept:
                    db.put_project_metric(conn, pid, day, "revenue_gbp", amount, "pulse",
                                          input_count=rev.inputs)
            revenue_days[day] = {
                "input_count": rev.inputs,
                "total_gbp": rev.total_gbp,
                "attributed_gbp": math.fsum(per_project.values()),
                "unattributed_gbp": math.fsum(loose.values()),
                "unattributed": dict(sorted(loose.items())),
                "other_currencies": rev.other,
                "sources": source_totals(data.get("revenue")),
            }
        else:
            revenue_days.pop(day, None)

    if not read:
        raise common.CollectorError(f"none of the {len(files)} day files in {days_dir} could be read")

    # the inbox: every host that has no project, with enough numbers to decide what it is
    week_start = (date.fromisoformat(latest_day) - timedelta(days=6)).isoformat()
    unfiled = ignored = 0
    for host, days in sorted(seen.items()):
        if host in tracked:
            common.settle(conn, "host", host, tracked[host])
            continue
        last = max(days)
        week = [m for d, m in days.items() if d >= week_start]
        if common.discover(conn, "host", host, host, {
            "source": days[last]["source"], "last_day": last, "days_seen": len(days),
            "visitors_7d": int(sum(m.get("visitors", 0) for m in week)),
            "views_7d": int(sum(m.get("views", 0) for m in week)),
            "calls_7d": int(sum(m.get("calls", 0) for m in week)),
        }):
            unfiled += 1
        else:
            ignored += 1

    missing = [str(x) for x in latest.get("missing") or [] if isinstance(x, (str, int))]
    common.set_setting(conn, "pulse_missing", missing)
    common.set_setting(conn, "pulse_status", {
        "day": latest_day, "files": read, "unreadable": bad,
        "failed": [common.clip(x, 200) for x in latest.get("failed") or []],
        "unmeasured": latest.get("unmeasured") if isinstance(latest.get("unmeasured"), dict) else {},
    })
    keep = sorted(revenue_days)[-REVENUE_DAYS_KEPT:]
    common.set_setting(conn, "pulse_revenue", {d: revenue_days[d] for d in keep})
    if mrr:
        common.set_setting(conn, "pulse_mrr", mrr)
    conn.commit()

    parts = [f"{read} day files to {latest_day}", f"{len(seen)} hosts ({len(seen) - unfiled - ignored} tracked, {common.inbox_words(unfiled, ignored)})"]
    if starred:
        parts.append(f"{starred} star readings")
    if latest_day in revenue_days:
        parts.append(f"revenue £{revenue_days[latest_day]['total_gbp']:.2f}")
    if missing:
        parts.append("not connected: " + ", ".join(missing))
    if bad:
        parts.append(f"{bad} unreadable")
    return "; ".join(parts)
