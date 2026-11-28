"""What a spending proposal must carry before the owner sees it: the trial and its business case.

Pure functions, no database. logic/spend.py checks a proposal with them and writes the approval request from them;
logic/spend_trials.py compares a finished trial with its plan.

Every number in a business case is a *figure*: `{"value": 0.04, "basis": "measured", "source": "...", "dates":
"..."}` or `{"value": 0.04, "basis": "assumed", "reason": "..."}`. The server works out everything that follows
(visits, sign-ups, paying customers, revenue, ROI, payback, break-even, the three cases, and whether the trial is
big enough to tell anything), so the arithmetic the owner approves is never the proposer's own.
"""
import math
import re
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .. import config

MAX_DAYS = 7                               # ends_on may be at most starts_on + 7
VISIT_KINDS = ("ads", "listing", "sponsorship")   # these buy visits: creative, landing URL and targeting required
DEFAULT_RESULTS_NEEDED = 5
METRICS = {
    "cost_per_signup": {"count": "signups", "noun": "sign-up", "label": "cost per sign-up"},
    "cost_per_checkout": {"count": "checkouts", "noun": "checkout", "label": "cost per checkout"},
    "cost_per_paid": {"count": "paid", "noun": "paying customer", "label": "cost per paying customer"},
    "click_through": {"count": "clicks", "noun": "click", "label": "click-through rate"},
}
RATES = ("visit_to_signup", "signup_to_checkout", "checkout_to_paid")
# key -> (label, unit, lowest, highest, lowest allowed itself)
FIGURES = {
    "price_gbp": ("Price", "gbp", 0.0, 100_000.0, False),
    "months_paid": ("Months paid (1 = one-off)", "months", 1.0, 120.0, True),
    "payment_fee_pct": ("Payment fees", "pct", 0.0, 100.0, True),
    "revenue_per_1000_visits_gbp": ("Revenue per 1,000 visits", "gbp", 0.0, 100_000.0, True),
    "cost_per_visit_gbp": ("Cost per visit", "gbp", 0.0, 1_000.0, False),
    "visit_to_signup": ("Visit to sign-up", "rate", 0.0, 1.0, True),
    "signup_to_checkout": ("Sign-up to checkout", "rate", 0.0, 1.0, True),
    "checkout_to_paid": ("Checkout to paid", "rate", 0.0, 1.0, True),
}
NEEDED = {"paid": ("price_gbp", "months_paid", "payment_fee_pct", "cost_per_visit_gbp", *RATES),
          "ads": ("revenue_per_1000_visits_gbp", "cost_per_visit_gbp")}
OPTIONAL = {"paid": (), "ads": RATES}
BEST_KEYS = ("cost_per_visit_gbp", "revenue_per_1000_visits_gbp", *RATES)
CASE_KEYS = {"revenue_model", "kind", "unlocks", "best", "results_needed", "small_trial_reason", *FIGURES}
FIGURE_KEYS = {"value", "basis", "source", "dates", "reason"}
PENNY = 0.005


class Incomplete(Exception):
    """A proposal that cannot go to the owner as it is: `problems` names each missing or wrong field."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# ---- formatting ----

def gbp(value) -> str:
    return "n/a" if value is None else f"£{value:,.2f}"


def rate(value) -> str:
    if value is None:
        return "n/a"
    share = value * 100
    return f"{share:.2f}%" if 0 < share < 1 else f"{share:.1f}%"


def count(value) -> str:
    if value is None:
        return "n/a"
    return f"{value:,.0f}" if value >= 100 or float(value).is_integer() else f"{value:,.1f}"


def ratio_pct(value) -> str:
    return "n/a" if value is None else f"{value * 100:+.0f}%"


def show(unit: str, value) -> str:
    return {"gbp": gbp, "rate": rate, "pct": lambda v: f"{v:g}%", "months": lambda v: f"{v:g}"}[unit](value)


def cell(text) -> str:
    """Safe inside a Markdown table cell."""
    return str(text).replace("|", "/").replace("\n", " ").strip()


def threshold_text(metric: str, threshold: float) -> str:
    if metric == "click_through":
        return f"a click-through rate of at least {threshold:g}%"
    return f"a {METRICS[metric]['label']} of at most {gbp(threshold)}"


# ---- the trial's own fields ----

def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def window_days(starts_on: str, ends_on: str) -> int:
    return (date.fromisoformat(ends_on) - date.fromisoformat(starts_on)).days


def trial_problems(body: dict) -> list[str]:
    """What a trial of this kind is missing. Ads, listings and sponsorships buy visits, so they need the complete
    creative, the landing page and the targeting; a tool or other spend may leave those out."""
    if body["kind"] not in VISIT_KINDS:
        return []
    problems = []
    creative = body.get("creative") or {}
    if not creative.get("variants"):
        problems.append("creative.variants is missing: each ad copy variant exactly as it will run")
    if not text(body.get("landing_url")):
        problems.append("landing_url is missing: the page the trial sends visitors to (the tracking tags are added "
                        "for you)")
    if not text(body.get("targeting")):
        problems.append("targeting is missing: the keywords, audience or placements")
    return problems


def platform_slug(vendor: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", vendor.lower()).strip("-")[:40] or "paid"


def tracked_url(landing_url: str, platform: str, item_id: int) -> str:
    """The landing URL with the trial's own tags, replacing any utm_* it already had."""
    if not landing_url:
        return ""
    parts = urlsplit(landing_url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    query += [("utm_source", platform), ("utm_medium", "paid"), ("utm_campaign", f"trial-{item_id}")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query), parts.fragment))


def trial_markdown(item: dict, creative: dict) -> str:
    """The trial as the owner approves it (and as the set-up sheet repeats it)."""
    days = window_days(item["starts_on"], item["ends_on"]) if item.get("starts_on") and item.get("ends_on") else None
    variants = creative.get("variants") or []
    lines = [
        f"**Hypothesis:** {item['hypothesis']}",
        f"**Window:** {item['starts_on']} to {item['ends_on']}, both included (it ends {days} "
        f"day{'s' if days != 1 else ''} after it starts; at most {MAX_DAYS}) · **Daily cap:** "
        f"{gbp(item['daily_cap_gbp'])} · **Total:** {gbp(item['amount_gbp'])}",
        f"**Success:** {threshold_text(item['metric'], item['success_threshold'])}",
        f"**Stop rules:** {item['stop_rule']}",
    ]
    if variants:
        lines.append("**Creative:**\n" + "\n".join(f"- **{v['id']}:** {v['text']}" for v in variants))
    if creative.get("image"):
        lines.append(f"**Image:** {creative['image']}")
    if item.get("tracked_url"):
        lines.append(f"**Landing URL:** {item['tracked_url']}")
    if item.get("targeting"):
        lines.append(f"**Targeting:** {item['targeting']}")
    lines.append(f"**Mode:** {item['mode']}" + (
        f": no ad platform is connected, so after approval {config.OWNER_REF} sets it up from the set-up sheet and marks it live, and "
        "each change during the week is a task for them" if item["mode"] == "manual" else
        ": the owner manages it through the platform's API"))
    return "\n\n".join(lines)


# ---- the business case ----

def figure(case: dict, key: str, problems: list[str], prefix: str = "business_case") -> dict | None:
    """One figure, checked. Problems are added for everything missing; None unless it is complete."""
    label, unit, low, high, low_ok = FIGURES[key]
    path = f"{prefix}.{key}"
    raw = case.get(key)
    if raw is None:
        problems.append(f"{path} is missing ({label.lower()}: an object with value and basis)")
        return None
    if not isinstance(raw, dict):
        problems.append(f"{path} must be an object with value and basis")
        return None
    before = len(problems)
    problems += [f"{path}.{extra} is not a field" for extra in sorted(set(raw) - FIGURE_KEYS)]
    value, basis = raw.get("value"), raw.get("basis")
    if not number(value):
        problems.append(f"{path}.value is missing (a number)")
    elif value < low or value > high or (value == low and not low_ok):
        hint = " (a share between 0 and 1: 0.04 for 4%)" if unit == "rate" else ""
        problems.append(f"{path}.value must be {'from' if low_ok else 'above'} {low:g} {'to' if low_ok else 'and at most'} "
                        f"{high:g}{hint}")
    if basis not in ("measured", "assumed"):
        problems.append(f"{path}.basis is missing (measured or assumed)")
    elif basis == "measured":
        if not text(raw.get("source")):
            problems.append(f"{path}.source is missing (where it was measured)")
        if not text(raw.get("dates")):
            problems.append(f"{path}.dates is missing (the days it was measured over)")
    elif not text(raw.get("reason")):
        problems.append(f"{path}.reason is missing (why this is the assumption)")
    if key == "cost_per_visit_gbp" and not text(raw.get("source")):
        problems.append(f"{path}.source is missing (the platform's own cost-per-click estimate it came from)")
    if len(problems) > before:
        return None
    return {"value": float(value), "basis": basis, "source": (raw.get("source") or "").strip(),
            "dates": (raw.get("dates") or "").strip(), "reason": (raw.get("reason") or "").strip()}


def basis_text(found: dict) -> str:
    if found["basis"] == "measured":
        return f"measured: {found['source']}, {found['dates']}"
    return f"assumed: {found['reason']}" + (f" ({found['source']})" if found["source"] else "")


def outcome(model: str, values: dict, amount: float) -> dict:
    """What `amount` buys under these figures."""
    cpv = values["cost_per_visit_gbp"]
    visits = amount / cpv
    v2s, s2c, c2p = (values.get(key) for key in RATES)
    signups = visits * v2s if v2s is not None else None
    checkouts = signups * s2c if signups is not None and s2c is not None else None
    paid = checkouts * c2p if checkouts is not None and c2p is not None else None
    out = {"visits": visits, "signups": signups, "checkouts": checkouts, "paid": paid}
    if model == "paid":
        net = values["price_gbp"] * (1 - values["payment_fee_pct"] / 100)
        months = values["months_paid"]
        ltv = net * months
        monthly = (paid or 0.0) * net
        to_paid = v2s * s2c * c2p
        payback = amount / monthly if monthly > 0 and amount / monthly <= months + 1e-9 else None
        out.update(lifetime_value_gbp=ltv, value_per_visit_gbp=None, revenue_90d_gbp=monthly * min(months, 3.0),
                   lifetime_revenue_gbp=(paid or 0.0) * ltv, payback_months=payback,
                   break_even_visit_to_paid=cpv / ltv if ltv > 0 else None,
                   break_even_cost_per_visit_gbp=to_paid * ltv)
    else:
        per_visit = values["revenue_per_1000_visits_gbp"] / 1000
        revenue = visits * per_visit
        out.update(lifetime_value_gbp=None, value_per_visit_gbp=per_visit, revenue_90d_gbp=revenue,
                   lifetime_revenue_gbp=revenue, payback_months=0.0 if revenue >= amount else None,
                   break_even_visit_to_paid=None, break_even_cost_per_visit_gbp=per_visit)
    out["roi"] = (out["lifetime_revenue_gbp"] - amount) / amount
    return out


def size(metric: str, threshold: float, amount: float, cpv: float, results_needed: int) -> dict:
    """Is the trial big enough to tell? The visits it buys against the visits needed to see `results_needed` results
    if the trial were exactly at its success threshold."""
    meta = METRICS[metric]
    visits = amount / cpv
    if metric == "click_through":
        spend_needed, visits_needed = results_needed * cpv, float(results_needed)
        need = (f"reading a click-through rate needs at least {results_needed} clicks (about "
                f"{count(results_needed / (threshold / 100))} impressions at {threshold:g}%)")
    else:
        spend_needed = results_needed * threshold
        visits_needed = spend_needed / cpv
        need = (f"seeing {results_needed} {meta['noun']}s at the {gbp(threshold)} threshold takes "
                f"{gbp(spend_needed)} (about {count(visits_needed)} visits)")
    enough = amount + PENNY >= spend_needed
    verdict = "big enough to tell" if enough else "too small to tell anything on its own"
    return {"visits_bought": visits, "results_needed": results_needed, "spend_needed_gbp": spend_needed,
            "visits_needed": visits_needed, "enough": enough,
            "text": f"It buys about {count(visits)} visits; {need}: {verdict}."}


def evaluate(case, amount: float, metric: str, threshold: float) -> dict:
    """The business case checked and worked out. Raises Incomplete naming every missing or wrong field."""
    if not isinstance(case, dict):
        raise Incomplete(["business_case must be an object (see docs/API.md, Spend)"])
    problems = [f"business_case.{extra} is not a field" for extra in sorted(set(case) - CASE_KEYS)]
    model, kind = case.get("revenue_model"), case.get("kind")
    if model not in ("paid", "ads"):
        problems.append("business_case.revenue_model is missing (paid: customers pay; ads: the site earns per visit)")
        model = None
    if kind not in ("return", "learning"):
        problems.append("business_case.kind is missing (return or learning)")
    inputs = {}
    for key in (NEEDED[model] if model else ("cost_per_visit_gbp",)):
        inputs[key] = figure(case, key, problems)
    for key in OPTIONAL.get(model, ()):
        if case.get(key) is not None:
            inputs[key] = figure(case, key, problems)
    best_raw = case.get("best")
    best = {}
    if not isinstance(best_raw, dict) or not best_raw:
        problems.append("business_case.best is missing: at least one figure as it would be in the best case (for "
                        "example a higher visit_to_signup), each with its basis")
    else:
        problems += [f"business_case.best.{extra} is not a field" for extra in sorted(set(best_raw) - set(BEST_KEYS))]
        for key in BEST_KEYS:
            if key in best_raw:
                best[key] = figure(best_raw, key, problems, "business_case.best")
    needed = case.get("results_needed", DEFAULT_RESULTS_NEEDED)
    if not isinstance(needed, int) or isinstance(needed, bool) or not 1 <= needed <= 1000:
        problems.append("business_case.results_needed must be a whole number from 1 to 1000")
        needed = DEFAULT_RESULTS_NEEDED
    if problems:
        raise Incomplete(problems)

    values = {key: found["value"] for key, found in inputs.items()}
    expected = outcome(model, values, amount)
    best_case = outcome(model, {**values, **{key: found["value"] for key, found in best.items()}}, amount)
    worst = {"visits": None, "signups": None, "checkouts": None, "paid": None, "revenue_90d_gbp": 0.0,
             "lifetime_revenue_gbp": 0.0, "roi": -1.0}
    roi = expected["roi"]
    if kind == "return" and roi <= 0:
        problems.append(f"business_case.kind is return, but the expected ROI is {ratio_pct(roi)}: label it learning "
                        "and name the decision its result unlocks in business_case.unlocks")
    if kind == "learning" and roi > 0:
        problems.append(f"business_case.kind is learning, but the expected ROI is {ratio_pct(roi)}: label it return")
    if kind == "learning" and not text(case.get("unlocks")):
        problems.append("business_case.unlocks is missing: the decision the result will unlock (for example \"if cost "
                        "per sign-up < £5, propose £100 for week 2\")")
    sized = size(metric, threshold, amount, values["cost_per_visit_gbp"], needed)
    if not sized["enough"] and not text(case.get("small_trial_reason")):
        problems.append(f"the trial is too small to tell: {sized['text']} Resize it, or say why it is still worth it "
                        "in business_case.small_trial_reason")
    if problems:
        raise Incomplete(problems)
    return {"revenue_model": model, "kind": kind, "unlocks": (case.get("unlocks") or "").strip(),
            "small_trial_reason": (case.get("small_trial_reason") or "").strip(), "amount_gbp": amount,
            "metric": metric, "threshold": threshold, "inputs": inputs, "best_inputs": best,
            "expected": expected, "best": best_case, "worst": worst, "size": sized}


def payback_text(model: str, months) -> str:
    if months is None:
        return "never within a customer's lifetime" if model == "paid" else "not within the trial"
    if model == "ads":
        return "within the trial (ad revenue comes with each visit)"
    return f"{months:.1f} months"


def case_markdown(ev: dict) -> str:
    """The business case as the table the owner reads in the approval request."""
    model, e = ev["revenue_model"], ev["expected"]
    rows = []
    for key, found in ev["inputs"].items():
        label, unit = FIGURES[key][0], FIGURES[key][1]
        rows.append((label, show(unit, found["value"]), basis_text(found)))
    if model == "paid":
        rows.append(("Lifetime value (after fees)", gbp(e["lifetime_value_gbp"]), "worked out"))
    else:
        rows.append(("Value of a visit", gbp(e["value_per_visit_gbp"]), "worked out"))
    rows += [("Visits", count(e["visits"]), "worked out: total / cost per visit")]
    if e["signups"] is not None:
        rows.append(("Sign-ups", count(e["signups"]), "worked out"))
    if e["paid"] is not None:
        rows += [("Checkouts", count(e["checkouts"]), "worked out"), ("Paying customers", count(e["paid"]), "worked out")]
    rows += [("Revenue within 90 days", gbp(e["revenue_90d_gbp"]), "worked out"),
             ("Revenue over a customer's lifetime" if model == "paid" else "Revenue", gbp(e["lifetime_revenue_gbp"]),
              "worked out"),
             ("ROI", ratio_pct(e["roi"]), "(lifetime revenue - spend) / spend"),
             ("Payback", payback_text(model, e["payback_months"]), "worked out")]
    if e["break_even_visit_to_paid"] is not None:
        rows.append(("Break-even conversion (visit to paid)", rate(e["break_even_visit_to_paid"]), "worked out"))
    rows.append(("Break-even cost per visit", gbp(e["break_even_cost_per_visit_gbp"]), "worked out"))
    table = ["| Line | Plan | Basis |", "|---|---:|---|"] + [f"| {cell(a)} | {cell(b)} | {cell(c)} |" for a, b, c in rows]
    cases = ["| Case | Revenue | ROI |", "|---|---:|---:|",
             f"| Worst: the whole {gbp(ev['amount_gbp'])} is lost | {gbp(0)} | {ratio_pct(-1.0)} |",
             f"| Expected | {gbp(e['lifetime_revenue_gbp'])} | {ratio_pct(e['roi'])} |",
             f"| Best: {cell(', '.join(f'{FIGURES[k][0].lower()} {show(FIGURES[k][1], v['value'])}' for k, v in ev['best_inputs'].items()))} "
             f"| {gbp(ev['best']['lifetime_revenue_gbp'])} | {ratio_pct(ev['best']['roi'])} |"]
    kind = ("**Kind:** return (expected ROI above 0)." if ev["kind"] == "return" else
            f"**Kind:** learning (expected ROI {ratio_pct(e['roi'])}). **It unlocks:** {ev['unlocks']}")
    big = f"**Big enough to tell?** {ev['size']['text']}" + (
        f" Why it is still worth it: {ev['small_trial_reason']}" if ev["small_trial_reason"] else "")
    return "\n\n".join(["**Business case**", "\n".join(table), "\n".join(cases), kind, big])


# ---- after the week: plan against actual ----

LINES = (
    ("cost_per_visit_gbp", "Cost per visit", "gbp"), ("visits", "Visits", "count"),
    ("visit_to_signup", "Visit to sign-up", "rate"), ("signup_to_checkout", "Sign-up to checkout", "rate"),
    ("checkout_to_paid", "Checkout to paid", "rate"), ("signups", "Sign-ups", "count"),
    ("checkouts", "Checkouts", "count"), ("paid", "Paying customers", "count"),
    ("lifetime_revenue_gbp", "Lifetime revenue (projected from actual conversion)", "gbp"),
)


def share(top, bottom):
    return top / bottom if top is not None and bottom else None


def review_numbers(ev: dict, metric: str, threshold: float, spend: float, seen: dict) -> dict:
    """The trial's result against its plan, line by line. `seen` holds impressions, clicks, visits, signups,
    checkouts, paid (None where not measured) and revenue_gbp (taken during the trial)."""
    meta = METRICS[metric]
    visits = seen.get("visits")
    clicks = seen.get("clicks") if seen.get("clicks") is not None else visits
    results = clicks if metric == "click_through" else seen.get(meta["count"])
    if metric == "click_through":
        result = share(clicks, seen.get("impressions"))
        result = None if result is None else result * 100
        meets = None if result is None else result + 1e-9 >= threshold
    else:
        result = spend / results if results else None
        meets = result is not None and result <= threshold + 1e-9 if spend > 0 else None
    model, plan, inputs = ev["revenue_model"], ev["expected"], ev["inputs"]
    scale = spend / ev["amount_gbp"] if ev["amount_gbp"] else 0.0
    values = {key: found["value"] for key, found in inputs.items()}
    if model == "paid":
        ltv = plan["lifetime_value_gbp"]
        projected = (seen.get("paid") or 0) * ltv if seen.get("paid") is not None else None
    else:
        projected = (visits or 0) * plan["value_per_visit_gbp"] if visits is not None else None
    actual = {
        "cost_per_visit_gbp": share(spend, visits), "visits": visits,
        "visit_to_signup": share(seen.get("signups"), visits),
        "signup_to_checkout": share(seen.get("checkouts"), seen.get("signups")),
        "checkout_to_paid": share(seen.get("paid"), seen.get("checkouts")),
        "signups": seen.get("signups"), "checkouts": seen.get("checkouts"), "paid": seen.get("paid"),
        "lifetime_revenue_gbp": projected,
    }
    planned = {
        "cost_per_visit_gbp": values["cost_per_visit_gbp"],
        **{key: values.get(key) for key in RATES},
        **{key: None if plan[key] is None else plan[key] * scale for key in ("visits", "signups", "checkouts", "paid")},
        "lifetime_revenue_gbp": plan["lifetime_revenue_gbp"] * scale,
    }
    lines = []
    for key, label, unit in LINES:
        if planned.get(key) is None:
            continue
        got = actual.get(key)
        ratio = got / planned[key] if got is not None and planned[key] else None
        lines.append({"line": key, "label": label, "unit": unit, "plan": planned[key], "actual": got,
                      "ratio": ratio, "error_pct": None if ratio is None else (ratio - 1) * 100})
    projected_roi = (projected - spend) / spend if projected is not None and spend > 0 else None
    lines.append({"line": "roi", "label": "ROI (projected lifetime)", "unit": "roi", "plan": plan["roi"],
                  "actual": projected_roi, "ratio": None, "error_pct": None,
                  "difference_pts": None if projected_roi is None else (projected_roi - plan["roi"]) * 100})
    revenue = seen.get("revenue_gbp") or 0.0
    return {"spend_gbp": spend, "result": result, "result_label": meta["label"], "results": results,
            "meets_threshold": meets, "threshold": threshold,
            "actual_roi": (revenue - spend) / spend if spend > 0 else None,
            "projected_lifetime_roi": projected_roi, "projected_lifetime_revenue_gbp": projected,
            "plan_scale": scale, "lines": lines}


def result_text(metric: str, value) -> str:
    if value is None:
        return "no result"
    return f"{value:.2f}% click-through" if metric == "click_through" else f"{gbp(value)} {METRICS[metric]['label']}"


def review_markdown(review: dict, metric: str) -> str:
    n = review["numbers"]
    plain = {"gbp": gbp, "count": count, "rate": rate, "roi": ratio_pct}
    head = (f"**Review:** {review['verdict']} · {result_text(metric, n['result'])} against "
            f"{threshold_text(metric, n['threshold'])} · spent {gbp(n['spend_gbp'])} · recommendation: "
            f"{review['recommendation']}")
    table = ["| Line | Plan | Actual | Forecast error |", "|---|---:|---:|---:|"]
    for line in n["lines"]:
        show_ = plain[line["unit"]]
        error = (f"{line['error_pct']:+.0f}%" if line["error_pct"] is not None else
                 f"{line['difference_pts']:+.0f} pts" if line.get("difference_pts") is not None else "n/a")
        table.append(f"| {cell(line['label'])} | {show_(line['plan'])} | {show_(line['actual'])} | {error} |")
    roi = (f"**Actual ROI so far:** {ratio_pct(n['actual_roi'])} · **Projected lifetime ROI:** "
           f"{ratio_pct(n['projected_lifetime_roi'])}")
    scale = "" if abs(n["plan_scale"] - 1) < 0.005 else (
        f"Volumes in the plan column are scaled to the {gbp(n['spend_gbp'])} actually spent.")
    return "\n\n".join(part for part in (head, "\n".join(table), roi, scale,
                                         f"**Learnings:** {review['learnings']}") if part)
