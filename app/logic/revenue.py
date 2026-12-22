"""Money: the monthly target, what came in, and which site, family and source it came from.

A day's total is what the projects earned that day (project_metrics.revenue_gbp: read by the pulse collector or
typed in by hand) plus what the pulse collector read but could not place on a project (settings.pulse_revenue).
Only complete days count, so every window ends on yesterday. Pounds only: other currencies are listed, never
converted.
"""
import calendar
import math
import sqlite3

from .. import config, db
from . import portfolio as portfolio_logic
from .util import MAX_VALUE, PROJECT_RANGE_SQL, get_setting, set_setting, shift, span, sum_numbers, valid_number

SERIES_DAYS = 90
EARNING_MODELS = ("ads", "subscriptions", "one-off", "affiliate")
NO_CATEGORY = "Not filed"
MIN_MATCHED_DAYS = 7                     # days with both a visitor count and a revenue figure before a rate is shown


def target(conn: sqlite3.Connection) -> float | None:
    saved = get_setting(conn, "revenue_target", {}) or {}
    if not isinstance(saved, dict) or "monthly_gbp" not in saved:
        return config.TARGET_MONTHLY
    value = saved["monthly_gbp"]
    return float(value) if valid_number(value) and value > 0 else None


def set_target(conn: sqlite3.Connection, monthly_gbp: float | None) -> float | None:
    set_setting(conn, "revenue_target", {"monthly_gbp": round(monthly_gbp, 2) if monthly_gbp is not None else None, "changed_at": db.now()})
    return target(conn)


def pulse_day(entry: dict) -> dict:
    """Rebuild daily totals from the checked breakdown, including for files collected before input validation."""
    count = entry.get("input_count")
    limit = MAX_VALUE * count if type(count) is int and 0 < count < 2**63 else MAX_VALUE

    def amounts(key):
        values = entry.get(key)
        if not isinstance(values, dict):
            return {}
        return {name: v for name, v in values.items() if type(v) in (int, float) and -limit <= v <= limit}

    labels, sources = amounts("unattributed"), amounts("sources")
    loose = sum_numbers(labels.values()) or 0.0
    saved = entry.get("unattributed_gbp")
    # Older collectors rounded every label to pennies but summed the original amounts.
    # Only recover that subtotal when no label was discarded and rounding explains the difference.
    if valid_number(saved) and ("unattributed" not in entry or (
            labels and len(labels) == len(entry["unattributed"]) and abs(saved - loose) <= 0.005 * len(labels)
            and all(v == round(v, 2) for v in labels.values()))):
        loose = saved
    attributed = entry.get("attributed_gbp")
    if type(attributed) not in (int, float) or not -limit <= attributed <= limit:
        # Old days can have a poisoned subtotal even though individual accounts are still recoverable.
        total = sum_numbers(sources.values())
        attributed = total - loose if total is not None else 0.0
    return {"unattributed": labels, "sources": sources, "other_currencies": amounts("other_currencies"),
            "unattributed_gbp": loose, "attributed_gbp": attributed, "total_gbp": attributed + loose}


def pulse_days(conn: sqlite3.Connection) -> dict:
    days = get_setting(conn, "pulse_revenue", {}) or {}
    if not isinstance(days, dict):
        return {}
    return {day: pulse_day(entry) for day, entry in days.items() if isinstance(entry, dict)}


def by_day(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """day -> pounds, over every project plus the money that is on no project."""
    out: dict = {}
    for r in db.rows(conn, f"""
            SELECT day, SUM(value) AS value FROM project_metrics
            WHERE metric = 'revenue_gbp' AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL}
            GROUP BY day""", (start, end)):
        if math.isfinite(r["value"]):
            out[r["day"]] = r["value"]
    for day, entry in pulse_days(conn).items():
        if start <= day <= end:
            out[day] = out.get(day, 0.0) + entry["unattributed_gbp"]
    return out


def by_project(conn: sqlite3.Connection, start: str, end: str) -> dict:
    return portfolio_logic.project_metric_sums(conn, "revenue_gbp", start, end)


def window(days: dict, start: str, end: str) -> float:
    return round(sum_numbers(v for d, v in days.items() if start <= d <= end) or 0.0, 2)


def source_sums(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """Pounds per source, unrounded: each feed the pulse collector read, and what was typed in by hand."""
    found: dict = {}
    for day, entry in pulse_days(conn).items():
        if not start <= day <= end:
            continue
        for name, amount in entry["sources"].items():
            found[name] = found.get(name, 0.0) + amount
    manual = conn.execute(f"""
        SELECT SUM(value) AS value FROM project_metrics
        WHERE metric = 'revenue_gbp' AND source = 'manual' AND day BETWEEN ? AND ?
          AND value {PROJECT_RANGE_SQL}""", (start, end)).fetchone()["value"]
    if manual and math.isfinite(manual):
        found["typed in by hand"] = manual
    return found


def by_source(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    """Where the money came in, largest first."""
    found = source_sums(conn, start, end)
    return [{"source": name, "gbp": round(amount, 2)}
            for name, amount in sorted(found.items(), key=lambda item: (-item[1], item[0])) if abs(amount) >= 0.005]


def recurring(conn: sqlite3.Connection) -> dict | None:
    """Monthly recurring revenue as Stripe reported it on the newest day that carried it; None before any did.
    When a Stripe account is split by product it also says which project and which product the money is for."""
    saved = get_setting(conn, "pulse_mrr", None)
    if not isinstance(saved, dict):
        return None
    accounts = saved.get("accounts") or {}
    checked = {key: value for key, value in accounts.items() if valid_number(value)}
    gbp = sum_numbers(checked.values()) if accounts else saved.get("gbp")
    if gbp is None or (not accounts and not valid_number(gbp)):
        return None
    out = {"gbp": round(gbp, 2), "day": saved.get("day"), "subscriptions": saved.get("subscriptions"),
           "accounts": checked}
    out.update({key: saved[key] for key in ("projects", "products", "unattributed_gbp") if key in saved})
    return out


def failing(conn: sqlite3.Connection) -> list[str]:
    """Money feeds that have a key but did not answer on the newest day ("AdSense: ... answered 400")."""
    status = get_setting(conn, "pulse_status", {}) or {}
    failed = status.get("failed") if isinstance(status, dict) else []
    return [str(line) for line in failed or []
            if str(line).split(":", 1)[0].strip().lower().startswith(portfolio_logic.REVENUE_SOURCES)]


def per_thousand(revenue_days: dict, visitor_days: dict) -> dict | None:
    """Pounds per 1,000 visitors over the days that have both numbers: a site whose visitors have only been
    counted for a week is not divided into a month of revenue. None until there are enough such days."""
    both = [d for d in revenue_days if visitor_days.get(d)]
    visitors = sum(visitor_days[d] for d in both)
    if len(both) < MIN_MATCHED_DAYS or not visitors:
        return None
    return {"gbp": round(sum(revenue_days[d] for d in both) / visitors * 1000, 2), "days": len(both)}


PAID_MODELS = ("subscriptions", "one-off")
PAID_TAG = "paid-plan"                   # an ad site that also sells something (PailPal Premium) carries this tag


def sells(project: dict) -> bool:
    """Does a customer pay for this? Its main model says so, or it is tagged as having a paid plan."""
    return project.get("revenue_model") in PAID_MODELS or PAID_TAG in (project.get("tags") or [])


# In the order a stranger meets them. Each is a shared pattern, so its state and evidence live on the Patterns grid.
FUNNEL_STEPS = (
    ("analytics", "Visitors are counted"),
    ("pricing_page", "A price can be found"),
    ("stripe", "Checkout is on the site"),
    ("stripe_live", "A real payment has been proven"),
    ("conversion_tracking", "Sign-ups and payments are counted"),
    ("email_capture", "People not ready to pay can leave an email"),
    ("revenue_tracking", "Its money reaches this site"),
)


def paid_funnel(portfolio: dict, per_project_30d: dict, ever: set) -> list[dict]:
    """For each product a customer pays for: every step from stranger to counted payment, and the first one that
    is not known to be in place. 'unknown' is not 'yes': an unproven checkout is the usual reason for no sales."""
    rows = []
    for p in portfolio["projects"]:
        if not sells(p) or p["status"] == "retired":
            continue
        states = p["patterns"]["states"]
        steps = [{"key": key, "label": label, "state": states.get(key, "unknown")} for key, label in FUNNEL_STEPS]
        applies = [s for s in steps if s["state"] != "na"]
        blocker = next((s for s in applies if s["state"] != "yes"), None)
        rows.append({
            "slug": p["slug"], "name": p["name"], "status": p["status"], "revenue_model": p["revenue_model"],
            "visitors_30d": p["visitors_30d"], "measured": p["measured"],
            "revenue_30d": round(per_project_30d.get(p["id"]) or 0.0, 2) if p["id"] in ever else None,
            "steps": steps, "in_place": sum(1 for s in applies if s["state"] == "yes"), "of": len(applies),
            "next_step": blocker,
        })
    rows.sort(key=lambda r: (-(r["revenue_30d"] or 0), -(r["visitors_30d"] or 0), r["name"].lower()))
    return rows


def typed_and_fed(conn: sqlite3.Connection, from_payments: float, start: str, end: str) -> float:
    """The payments feed plus what was typed in by hand on products a customer pays for. A typed figure replaces what
    the feeds put on that project that day, so that money is in no total and comes off again, all of it: the day
    does not say which feed it came from, and ad money must not be counted as paid."""
    marks = ",".join("?" for _ in PAID_MODELS)
    typed = conn.execute(f"""
        SELECT SUM(m.value) AS value FROM project_metrics m JOIN projects p ON p.id = m.project_id
        WHERE m.metric = 'revenue_gbp' AND m.source = 'manual' AND m.day BETWEEN ? AND ?
          AND p.revenue_model IN ({marks}) AND m.value {PROJECT_RANGE_SQL}""",
                         (start, end, *PAID_MODELS)).fetchone()["value"]
    if not typed or not math.isfinite(typed):
        return from_payments
    stored = {r["day"]: r["value"] for r in db.rows(conn, f"""
        SELECT day, SUM(value) AS value FROM project_metrics
        WHERE metric = 'revenue_gbp' AND source = 'pulse' AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL}
        GROUP BY day""", (start, end))}
    replaced = sum(max(0.0, entry["attributed_gbp"] - stored.get(day, 0.0))
                   for day, entry in pulse_days(conn).items() if start <= day <= end)
    return from_payments + typed - replaced


def paid_totals(conn: sqlite3.Connection, paid_models: float, refunded: float, start: str, end: str,
                funnel: list[dict], total: float | None) -> dict:
    """Money from paying customers against money from ads. Until a payments feed is connected the first is not
    known, and it is never shown as zero pounds. `paid_models`: what the products a customer pays for took,
    `refunded`: Stripe refunds on no project (zero or below), which that figure lacks. The largest figure wins because
    each can miss money: Stripe what was typed in by hand, the products a payment to an ad site or to no project, and
    the two together (`typed_and_fed`) what a typed figure replaced.
    The portfolio total includes unassigned ads and payments."""
    from_payments = sum(gbp for name, gbp in source_sums(conn, start, end).items() if name.startswith("stripe"))
    connected = "Stripe" not in portfolio_logic.revenue_not_connected(conn)
    paid = round(max(from_payments, paid_models + refunded, typed_and_fed(conn, from_payments, start, end)), 2)
    return {"connected": connected, "last_30d": paid if (connected or paid) else None,
            "ads_last_30d": round(total - paid, 2) if total is not None else None, "funnel": funnel}


def headline(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """The few numbers the overview and the weekly message show."""
    today = today or db.today()
    yesterday = shift(today, -1)
    goal = target(conn)
    month_start = today[:8] + "01"
    days = by_day(conn, shift(today, -60), yesterday)
    elapsed = int(today[8:10]) - 1                                  # complete days of this month
    in_month = calendar.monthrange(int(today[:4]), int(today[5:7]))[1]
    last_30 = window(days, shift(today, -30), yesterday)
    previous_30 = window(days, shift(today, -60), shift(today, -31))
    month_to_date = window(days, month_start, yesterday) if elapsed else 0.0
    known = bool(days) or bool(pulse_days(conn))
    not_connected = portfolio_logic.revenue_not_connected(conn)
    return {
        "target_gbp": goal,
        "known": known,                                             # False until a first figure has ever arrived
        "last_30d": last_30 if known else None,
        "previous_30d": previous_30 if known else None,
        "month": today[:7],
        "month_to_date": month_to_date if known else None,
        "month_days": {"elapsed": elapsed, "of": in_month},
        "projected_month": round(month_to_date / elapsed * in_month, 2) if known and elapsed else None,
        "pct_of_target": round(last_30 / goal * 100, 1) if known and goal is not None else None,
        "gap_gbp": round(max(0.0, goal - last_30), 2) if known and goal is not None else None,
        "per_day_needed": round(goal / 30, 2) if goal is not None else None,
        "per_day_now": round(last_30 / 30, 2) if known else None,
        "recurring": recurring(conn),
        "not_connected": not_connected,
        "failing": failing(conn),
    }


def summary(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Everything the Revenue page shows."""
    today = today or db.today()
    yesterday = shift(today, -1)
    head = headline(conn, today)
    month_start = today[:8] + "01"
    portfolio = portfolio_logic.load(conn, today)
    last = by_project(conn, shift(today, -30), yesterday)
    before = by_project(conn, shift(today, -60), shift(today, -31))
    this_month = by_project(conn, month_start, yesterday) if head["month_days"]["elapsed"] else {}
    per_day: dict = {}
    for r in db.rows(conn, f"""
            SELECT project_id, day, SUM(value) AS value FROM project_metrics
            WHERE metric = 'revenue_gbp' AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL}
            GROUP BY project_id, day""", (shift(today, -30), yesterday)):
        if math.isfinite(r["value"]):
            per_day.setdefault(r["project_id"], {})[r["day"]] = r["value"]
    ever = {r["project_id"] for r in conn.execute(
        f"SELECT DISTINCT project_id FROM project_metrics WHERE metric = 'revenue_gbp' AND value {PROJECT_RANGE_SQL}")}

    rows, took_30d = [], {}
    families: dict = {}
    total = paid_models = 0.0                       # summed from the unrounded amounts, and rounded once at the end
    for p in portfolio["projects"]:
        earns = p["revenue_model"] in EARNING_MODELS
        if p["id"] not in ever and not (earns and p["status"] != "retired"):
            continue
        took, took_this_month = last.get(p["id"]) or 0.0, this_month.get(p["id"]) or 0.0
        total += took
        took_30d[p["slug"]] = took
        paid_models += took if p["revenue_model"] in PAID_MODELS else 0.0
        name = p.get("category") or NO_CATEGORY
        family = families.setdefault(name, {"category": name, "projects": 0, "last_30d": 0.0, "month_to_date": 0.0})
        family["projects"] += 1
        family["last_30d"] += took
        family["month_to_date"] += took_this_month
        visitors = p["visitors_30d"]
        rate = per_thousand(per_day.get(p["id"]) or {}, portfolio["traffic"].get(p["id"], {}).get("visitors") or {})
        rows.append({
            "slug": p["slug"], "name": p["name"], "category": p.get("category") or "", "kind": p["kind"],
            "status": p["status"], "revenue_model": p["revenue_model"], "primary_host": p["primary_host"],
            "connected": p["id"] in ever,
            "last_30d": round(took, 2) if p["id"] in ever else None,
            "previous_30d": round(before.get(p["id"]) or 0.0, 2) if p["id"] in ever else None,
            "month_to_date": round(took_this_month, 2) if p["id"] in ever else None,
            "visitors_30d": visitors, "visitors_source": p["visitors_source"],
            "per_1000_visitors": rate["gbp"] if rate else None,
            "per_1000_days": rate["days"] if rate else None,
            "monthly_cost": p["monthly_cost"],
        })
    rows.sort(key=lambda r: (-(r["last_30d"] or 0), not r["connected"], r["name"].lower()))
    shown_total = round(total, 2)                   # amounts that cancel out leave noise, which is no total to share
    for r in rows:
        share = round(took_30d[r["slug"]] / total * 100, 1) if shown_total else None
        r["share_pct"] = share if share or r["last_30d"] else None      # pennies too few to show can still be a share

    for family in families.values():
        family.update(last_30d=round(family["last_30d"], 2), month_to_date=round(family["month_to_date"], 2))

    loose: dict = {}
    other: dict = {}
    unattributed = 0.0
    since = shift(today, -30)
    for day, entry in pulse_days(conn).items():
        if not since <= day <= yesterday:
            continue
        unattributed += entry["unattributed_gbp"]
        for label, amount in entry["unattributed"].items():
            loose[label] = loose.get(label, 0.0) + amount
        for currency, amount in entry["other_currencies"].items():
            other[currency] = round(other.get(currency, 0.0) + amount, 2)

    off_project = sum(amount for label, amount in loose.items() if label.startswith("stripe"))

    dates = span(yesterday, SERIES_DAYS)
    days = by_day(conn, dates[0], yesterday)
    costs = portfolio_logic.totals(conn, portfolio)["monthly_cost"]
    return {
        "today": today, "to": yesterday, **head,
        "monthly_cost": costs,
        "after_costs_30d": round(head["last_30d"] - costs, 2) if head["last_30d"] is not None and costs is not None else None,
        "projects": rows,
        "paid": paid_totals(conn, paid_models, min(0.0, off_project), since, yesterday,
                            paid_funnel(portfolio, last, ever), total=head["last_30d"]),
        "categories": sorted(families.values(), key=lambda f: (-f["last_30d"], f["category"].lower())),
        "sources": by_source(conn, since, yesterday),
        "unattributed_gbp": round(unattributed, 2),
        "unattributed": [{"label": label, "gbp": amount} for label, amount in sorted(loose.items(), key=lambda i: -i[1])],
        "other_currencies": other,
        "series": {"dates": dates, "gbp": [round(days[d], 2) if d in days else None for d in dates]},
    }
