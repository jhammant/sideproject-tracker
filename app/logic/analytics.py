"""Analytics: where page views come from, where they land, what people search for, and which sites turn
traffic into anything. Two views of the same facts: the whole portfolio, and one project.

Read from what two collectors keep in `analytics_hosts` (see app/analytics_store.py): `breakdown` (PostHog, the
last 30 complete days per host) and `gsc` (Google Search Console). Visitor totals and revenue come from the
portfolio (`portfolio.load`), so they match every other page.

Three rules run through all of it:

- **Not measured is never 0.** A project PostHog has no page views for has `views: null`; one with no Search
  Console property has `search: null`; a part a collector could not read is `null`, not an empty list.
- **Page views, not people.** The shared loader is cookieless and gives every page view a new id. An "arrival"
  is a page view that did not come from one of the owner's own tracked sites; shares of channels and landing pages
  are shares of arrivals.
- **Weeks are compared only when both were measured**: a site whose first page view in the window falls inside
  the earlier week has no change figure.

`findings` are plain sentences worked out by the rules in `findings_for`, each with the numbers it rests on.
"""
import re
import sqlite3
from datetime import date

from .. import analytics_store, config, db
from . import campaigns, channels, portfolio as portfolio_logic
from .util import PROJECT_RANGE_SQL, pct_change, shift, span

EARNING_MODELS = ("ads", "subscriptions", "one-off", "affiliate")
MODEL_WORDS = {"ads": "ads", "subscriptions": "subscriptions", "one-off": "one-off payments", "affiliate": "affiliate links"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EXTERNAL = tuple(c for c in channels.CHANNELS if c != "internal")

# Thresholds for the findings. Below MIN_ARRIVALS a share is noise, not a pattern.
MIN_ARRIVALS = 50
WORTH_EARNING_FROM = 100          # page views (or visitors) in the window
ONE_PAGE_SHARE = 50.0             # % of arrivals on a single landing page
ONE_CHANNEL_SHARE = 70.0          # % of arrivals through a single channel
SECOND_COUNTRY_SHARE = 25.0
LOW_CLICK_RATE = 1.0              # % of search impressions clicked
MIN_IMPRESSIONS = 1000
NEAR_MISS_IMPRESSIONS = 500
SEARCH_MOVE = 25.0                # % week on week in search clicks
CHANNEL_MOVE = 40.0               # % week on week in one channel
SHORT_VISIT_SECONDS = 10
MIN_LEAVES = 100
MIN_AI_VIEWS = 5
WEEKDAY_DAYS = 14                 # days of numbers needed before a day-of-week pattern means anything

TOP_REFERRERS = 20
TOP_COUNTRIES = 15
TOP_LANDING = 25
TOP_QUERIES = 20
TOP_SITES_PER_CHANNEL = 5

# An event whose name says somebody committed to something. Everything else is an "action" (use of the product).
CONVERSION = re.compile(r"(sign_?up|subscribe|purchase|checkout|order|paid|payment|offer_accepted|trial|register|"
                        r"lead|contact|book(?:ed|ing)|donat|upgrade|install|download|waitlist|join|buy|cart|"
                        r"claim|redeem|vote|demo_request)")
FINDING_ORDER = ("search_drop", "low_click_rate", "earning_nothing", "no_way_to_earn", "near_miss", "one_channel",
                 "mostly_direct", "one_page", "no_search", "ai", "conversion", "search_rise", "channel_move",
                 "short_visits", "second_country", "revenue_rate")


def share(part, whole) -> float | None:
    """`part` as a percentage of `whole`, one decimal; None when there is no whole."""
    return round(part / whole * 100, 1) if whole else None


def count(n) -> str:
    return f"{n:,.0f}"


def pounds(amount: float) -> str:
    return f"£{amount:,.2f}"


def nice_day(day: str | None) -> str:
    """'2026-11-19' -> '19 Nov' (with the year when it is not this one's)."""
    try:
        d = date.fromisoformat(str(day)[:10])
    except ValueError:
        return str(day or "")
    return f"{d.day} {d:%b}" + ("" if d.year == date.today().year else f" {d.year}")


def between(start: str | None, end: str | None) -> str:
    return f"{nice_day(start)} to {nice_day(end)}"


def event_kind(name: str) -> str:
    lowered = name.lower()
    return "conversion" if CONVERSION.search(lowered) and not lowered.startswith("un") else "action"


# ---- what the collectors know ----

def sources(conn: sqlite3.Connection, gsc_configured: bool | None = None) -> dict:
    """What each collector last read, and the step that connects one that has read nothing."""
    posthog, gsc = analytics_store.state(conn, "posthog"), analytics_store.state(conn, "gsc")
    return {
        "posthog": {
            "collector": "breakdown", "connected": bool(config.POSTHOG_API_KEY), "collected": posthog is not None,
            **{key: (posthog or {}).get(key) for key in ("from", "to", "updated_at", "hosts")},
            "failed": (posthog or {}).get("failed") or [],
            "step": None if posthog else (
                "Run the breakdown collector on the Sources page." if config.POSTHOG_API_KEY
                else "Add POSTHOG_API_KEY (see the Sources page), then run the breakdown collector."),
        },
        "gsc": {
            "collector": "gsc", "connected": bool(gsc) if gsc_configured is None else bool(gsc_configured),
            "collected": gsc is not None,
            **{key: (gsc or {}).get(key) for key in ("from", "to", "updated_at", "hosts")},
            "properties": (gsc or {}).get("properties") or [], "not_filed": (gsc or {}).get("not_filed") or [],
            "failed": (gsc or {}).get("failed") or [],
            "step": None if gsc else (
                "Run the gsc collector on the Sources page." if gsc_configured
                else "Give the app a Google service-account key (GSC_SERVICE_ACCOUNT_JSON, or a file at "
                     "GSC_SERVICE_ACCOUNT_FILE), add that account as a user of each Search Console property, "
                     "then run the gsc collector."),
        },
    }


def merge_traffic(found: list[tuple[str, dict]]) -> dict | None:
    """One site's PostHog numbers from the documents of its hosts; None when PostHog saw none of them."""
    if not found:
        return None
    mix = {name: {"views": 0, "week": 0, "previous_week": 0} for name in channels.CHANNELS}
    referrers: dict = {}
    tags: dict = {}
    countries: dict = {}
    devices: dict = {}
    landing, events, engagement = [], [], []
    measured = {"landing": False, "countries": False, "devices": False, "events": False}
    pages, pages_known, capped, other = 0, False, False, 0
    for host, doc in found:
        for name in channels.CHANNELS:
            for key in mix[name]:
                mix[name][key] += ((doc.get("channels") or {}).get(name) or {}).get(key) or 0
        for r in doc.get("referrers") or []:
            entry = referrers.setdefault(r["referrer"], {"referrer": r["referrer"], "channel": r["channel"], "views": 0})
            entry["views"] += r["views"]
        for t in doc.get("utm") or []:
            entry = tags.setdefault(t["source"], {"source": t["source"], "channel": t["channel"], "views": 0})
            entry["views"] += t["views"]
        if doc.get("landing") is not None:
            measured["landing"] = True
            landing += [{"host": host, **page} for page in doc["landing"]]
        if doc.get("pages") is not None:
            pages, pages_known, capped = pages + doc["pages"], True, capped or bool(doc.get("pages_capped"))
        if doc.get("countries") is not None:
            measured["countries"] = True
            other += doc.get("countries_other") or 0
            for c in doc["countries"]:
                countries[c["code"]] = countries.get(c["code"], 0) + c["views"]
        if doc.get("devices") is not None:
            measured["devices"] = True
            for kind, views in doc["devices"].items():
                devices[kind] = devices.get(kind, 0) + views
        if doc.get("events") is not None:
            measured["events"] = True
            for e in doc["events"]:
                loads = min(e["loads"], doc.get("views") or 0)
                events.append({"host": host, "event": e["event"], "count": e["count"], "loads": e["loads"],
                               "views": doc.get("views") or 0, "rate_pct": share(loads, doc.get("views")),
                               "kind": event_kind(e["event"])})
        if doc.get("engagement"):
            engagement.append({"host": host, **doc["engagement"]})
    views = sum(doc.get("views") or 0 for _, doc in found)
    arrivals = views - mix["internal"]["views"]
    first_days = [doc["first_day"] for _, doc in found if doc.get("first_day")]
    return {
        "views": views, "arrivals": arrivals, "internal": mix["internal"]["views"],
        "first_day": min(first_days) if first_days else None,
        "pages": pages if pages_known else None, "pages_capped": capped,
        "channels": mix,
        "referrers": sorted(referrers.values(), key=lambda r: (-r["views"], r["referrer"])),
        "utm": sorted(tags.values(), key=lambda t: (-t["views"], t["source"])),
        "landing": sorted(landing, key=lambda p: (-p["arrivals"], -p["views"], p["path"])) if measured["landing"] else None,
        "countries": ([{"code": code, "views": n} for code, n in sorted(countries.items(), key=lambda c: (-c[1], c[0]))]
                      if measured["countries"] else None),
        "countries_other": other,
        "devices": ([{"device": kind, "views": n} for kind, n in sorted(devices.items(), key=lambda d: (-d[1], d[0]))]
                    if measured["devices"] else None),
        "events": sorted(events, key=lambda e: (-e["count"], e["event"])) if measured["events"] else None,
        "engagement": sorted(engagement, key=lambda e: -e["leaves"]) or None,      # None: no page-leave data
        "campaigns": campaigns.merge(found),                 # visits by utm_campaign; None: not measured yet
    }


def week_totals(days: list) -> dict | None:
    """Clicks and impressions in the last 7 days of a daily series against the 7 before; None under 14 days."""
    if len(days) < 14:
        return None
    week, previous = days[-7:], days[-14:-7]
    return {"to": week[-1][0], "from": week[0][0],
            "clicks": sum(d[1] for d in week), "previous_clicks": sum(d[1] for d in previous),
            "impressions": sum(d[2] for d in week), "previous_impressions": sum(d[2] for d in previous),
            "clicks_change_pct": pct_change(sum(d[1] for d in week), sum(d[1] for d in previous))}


def merge_search(found: list[tuple[str, dict]]) -> dict | None:
    """One site's Search Console numbers from the documents of its hosts; None when none has a property."""
    if not found:
        return None
    by_day: dict = {}
    queries, pages, query_near, page_near = [], [], [], []
    known = {"queries": False, "pages": False}
    for host, doc in found:
        for day, clicks, shown, position in doc.get("days") or []:
            entry = by_day.setdefault(day, [day, 0, 0, 0.0])
            entry[1] += clicks
            entry[2] += shown
            entry[3] += position * shown
        for name, top, near, top_out, near_out in (("queries", "queries", "query_opportunities", queries, query_near),
                                                   ("pages", "pages", "page_opportunities", pages, page_near)):
            if doc.get(top) is not None:
                known[name] = True
                top_out += [{"host": host, **row} for row in doc[top]]
                near_out += [{"host": host, **row} for row in doc.get(near) or []]
    days = [[day, clicks, shown, round(weighted / shown, 1) if shown else None]
            for day, clicks, shown, weighted in sorted(by_day.values())]
    clicks, shown = sum(d[1] for d in days), sum(d[2] for d in days)
    weighted = sum((d[3] or 0) * d[2] for d in days)
    return {
        "properties": [doc.get("property") for _, doc in found],
        "clicks": clicks, "impressions": shown, "ctr_pct": round(clicks / shown * 100, 2) if shown else None,
        "position": round(weighted / shown, 1) if shown else None,
        "from": days[0][0] if days else None, "to": days[-1][0] if days else None,
        "weeks": week_totals(days),
        "days": {"dates": [d[0] for d in days], "clicks": [d[1] for d in days], "impressions": [d[2] for d in days],
                 "position": [d[3] for d in days]},
        "queries": sorted(queries, key=lambda q: (-q["clicks"], -q["impressions"]))[:TOP_QUERIES] if known["queries"] else None,
        "query_opportunities": sorted(query_near, key=lambda q: -q["impressions"])[:TOP_QUERIES] if known["queries"] else None,
        "queries_capped": any(doc.get("queries_capped") for _, doc in found),
        "pages": sorted(pages, key=lambda p: (-p["clicks"], -p["impressions"]))[:TOP_QUERIES] if known["pages"] else None,
        "page_opportunities": sorted(page_near, key=lambda p: -p["impressions"])[:TOP_QUERIES] if known["pages"] else None,
    }


def revenue_days(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """project id -> day -> pounds, for the days a revenue figure exists."""
    out: dict = {}
    for r in db.rows(conn, f"""
            SELECT project_id, day, value FROM project_metrics
            WHERE metric = 'revenue_gbp' AND day BETWEEN ? AND ? AND value {PROJECT_RANGE_SQL}""", (start, end)):
        out.setdefault(r["project_id"], {})[r["day"]] = r["value"] or 0.0
    return out


def revenue_rate(facts: dict, visitors: dict, takings: dict) -> dict:
    """Revenue per 1,000 visitors, over the days that have both a visitor number and a revenue figure. A site
    measured for 4 days and paid for 30 would otherwise look seven times better than it is."""
    both = sorted(day for day in visitors if day in takings)
    seen, earned = sum(visitors[d] for d in both), sum(takings[d] for d in both)
    return {
        "revenue_30d": facts["revenue_30d"], "revenue_model": facts["revenue_model"],
        "unit": "page views" if facts["visitors_source"] == "posthog" else "visitors",
        "days": len(both), "from": both[0] if both else None, "to": both[-1] if both else None,
        "visitors": int(seen) if both else None, "revenue": round(earned, 2) if both else None,
        "per_1000": round(earned / seen * 1000, 2) if seen and earned else None,
    }


def channel_rows(mix: dict, arrivals: int, comparable: bool) -> list[dict]:
    """The six channels in their fixed order. Shares are of arrivals, so the row for the owner's own sites has none."""
    out = []
    for name in channels.CHANNELS:
        numbers = mix[name]
        out.append({
            "channel": name, "label": channels.LABELS[name], "views": numbers["views"],
            "share_pct": share(numbers["views"], arrivals) if name != "internal" else None,
            "week": numbers["week"] if comparable else None,
            "previous_week": numbers["previous_week"] if comparable else None,
            "change_pct": pct_change(numbers["week"], numbers["previous_week"]) if comparable else None,
        })
    return out


def build_site(facts: dict, traffic: dict | None, search: dict | None, rate: dict, window: dict | None) -> dict:
    """Everything known about one project, in the shape both views and the findings read."""
    comparable = bool(traffic and window and traffic["first_day"] and traffic["first_day"] <= window["previous_week"])
    site = {
        "project": facts["slug"], "name": facts["name"], "status": facts["status"], "kind": facts["kind"],
        "category": facts.get("category") or "", "revenue_model": facts["revenue_model"],
        "hosts": [h["host"] for h in facts["hosts"]],
        "visitors_30d": facts["visitors_30d"], "visitors_source": facts["visitors_source"],
        "measured": traffic is not None,
        "views": None, "arrivals": None, "internal": None, "first_day": None, "pages": None, "pages_capped": False,
        "weeks_comparable": comparable, "channels": None, "top_channel": None, "top_page": None,
        "top_country": None, "second_country": None, "mobile_pct": None, "median_seconds": None,
        "search_views": None, "search": None, "revenue": rate,
        "_traffic": traffic, "_search": search,
    }
    if traffic:
        arrivals = traffic["arrivals"]
        rows = channel_rows(traffic["channels"], arrivals, comparable)
        outside = [r for r in rows if r["channel"] != "internal" and r["views"]]
        best = max(outside, key=lambda r: r["views"], default=None)
        site.update({key: traffic[key] for key in ("views", "arrivals", "internal", "first_day", "pages", "pages_capped")})
        site["channels"] = rows
        site["top_channel"] = {key: best[key] for key in ("channel", "label", "views", "share_pct")} if best else None
        site["search_views"] = traffic["channels"]["search"]["views"]
        if traffic["landing"]:
            page = traffic["landing"][0]
            site["top_page"] = {"host": page["host"], "path": page["path"], "arrivals": page["arrivals"],
                                "share_pct": share(page["arrivals"], arrivals)}
        placed = [c for c in traffic["countries"] or [] if c["code"] != "??"]
        for key, at in (("top_country", 0), ("second_country", 1)):
            if len(placed) > at:
                site[key] = {"code": placed[at]["code"], "views": placed[at]["views"],
                             "share_pct": share(placed[at]["views"], traffic["views"])}
        if traffic["devices"]:
            total = sum(d["views"] for d in traffic["devices"])
            site["mobile_pct"] = share(sum(d["views"] for d in traffic["devices"] if d["device"] in ("Mobile", "Tablet")), total)
        if traffic["engagement"]:
            site["median_seconds"] = traffic["engagement"][0]["median_seconds"]
    if search:
        site["search"] = {key: search[key] for key in ("clicks", "impressions", "ctr_pct", "position", "from", "to", "weeks")}
    return site


def load(conn: sqlite3.Connection, today: str | None = None, retired: bool = False) -> dict:
    """Every project (the retired ones only when asked), with its traffic, search and revenue facts."""
    portfolio = portfolio_logic.load(conn, today)
    state = analytics_store.state(conn, "posthog")
    window = None
    if state and state.get("from") and state.get("to"):
        end = shift(state["to"], 1)
        window = {"from": state["from"], "to": state["to"], "updated_at": state.get("updated_at"),
                  "week": shift(end, -7), "previous_week": shift(end, -14)}
    posthog, gsc = analytics_store.read(conn, "posthog"), analytics_store.read(conn, "gsc")
    takings = revenue_days(conn, portfolio["month"][0], portfolio["as_of"])
    sites = []
    for facts in portfolio["projects"]:
        if facts["status"] == "retired" and not retired:
            continue
        hosts = [h["host"] for h in facts["hosts"]]
        traffic = merge_traffic([(h, posthog[h]) for h in hosts if h in posthog])
        search = merge_search([(h, gsc[h]) for h in hosts if h in gsc])
        visitors = portfolio["traffic"].get(facts["id"], {}).get("visitors", {})
        rate = revenue_rate(facts, visitors, takings.get(facts["id"], {}))
        sites.append(build_site(facts, traffic, search, rate, window))
    return {"today": portfolio["today"], "as_of": portfolio["as_of"], "window": window, "sites": sites,
            "visitors": {p["id"]: portfolio["traffic"].get(p["id"], {}).get("visitors", {}) for p in portfolio["projects"]},
            "ids": {p["slug"]: p["id"] for p in portfolio["projects"]}}


# ---- findings: plain sentences, each from one rule ----

def findings_for(site: dict, window: dict | None, benchmark: dict | None = None) -> list[dict]:
    """What is worth knowing about one site. Each finding: {"kind", "project", "name", "text", "detail", "size"}.
    `size` orders findings of one kind (bigger matters more). `benchmark` is the best revenue per 1,000 in the
    portfolio ({"name", "per_1000", "unit"}), used to size traffic that earns nothing."""
    out = []
    name, traffic, search = site["name"], site["_traffic"], site["_search"]
    when = between(window["from"], window["to"]) if window else ""

    def add(kind: str, text: str, detail: str = "", size: float = 0) -> None:
        out.append({"kind": kind, "project": site["project"], "name": name, "text": text, "detail": detail, "size": size})

    # -- search (Search Console) --
    if search and search["impressions"]:
        weeks = search["weeks"]
        if weeks and weeks["clicks_change_pct"] is not None and abs(weeks["clicks_change_pct"]) >= SEARCH_MOVE \
                and max(weeks["clicks"], weeks["previous_clicks"]) >= MIN_ARRIVALS:
            fell = weeks["clicks_change_pct"] < 0
            add("search_drop" if fell else "search_rise",
                f"{name}'s clicks from Google {'fell' if fell else 'rose'} {abs(weeks['clicks_change_pct']):.0f}%: "
                f"{count(weeks['clicks'])} in the 7 days to {nice_day(weeks['to'])}, {count(weeks['previous_clicks'])} in the 7 before.",
                f"It was shown {count(weeks['impressions'])} times this week and {count(weeks['previous_impressions'])} the week before.",
                abs(weeks["clicks"] - weeks["previous_clicks"]))
        if search["impressions"] >= MIN_IMPRESSIONS and (search["ctr_pct"] or 0) < LOW_CLICK_RATE:
            add("low_click_rate",
                f"{name} was shown {count(search['impressions'])} times in Google from {between(search['from'], search['to'])} "
                f"and clicked {count(search['clicks'])} times: a {search['ctr_pct']:g}% click rate at an average position of {search['position']:g}.",
                f"Every extra 0.1 points of click rate is about {count(search['impressions'] / 1000)} more visits over the same period.",
                search["impressions"])
        near = [q for q in search["query_opportunities"] or [] if q["impressions"] >= NEAR_MISS_IMPRESSIONS]
        if near:
            every = len(near) == len(search["query_opportunities"]) and len(near) > 1      # the kept list is full of them
            add("near_miss",
                f"{name} ranks 4th to 20th for {'at least ' if every else ''}{len(near)} "
                f"{'search' if len(near) == 1 else 'searches'} that {'is' if len(near) == 1 else 'are each'} shown "
                f"{count(NEAR_MISS_IMPRESSIONS)} times or more.",
                "; ".join(f"\"{q['query']}\": shown {count(q['impressions'])} times at position {q['position']:g}, "
                          f"clicked {count(q['clicks'])}" for q in near[:3]) + ".",
                sum(q["impressions"] for q in near))

    # -- money --
    seen = site["views"] if site["views"] is not None else site["visitors_30d"]
    unit = "page views" if site["views"] is not None or site["visitors_source"] == "posthog" else "visitors"
    seen_when = when if site["views"] is not None else "the last 30 days"
    rate = site["revenue"]
    if site["status"] == "live" and (seen or 0) >= WORTH_EARNING_FROM:
        sized = ""
        if benchmark and benchmark["name"] != name and benchmark["unit"] == unit:
            sized = (f" At {benchmark['name']}'s rate ({pounds(benchmark['per_1000'])} per 1,000 {unit}) that traffic "
                     f"would have earned about {pounds(seen / 1000 * benchmark['per_1000'])} in the same period.")
        if site["revenue_model"] in ("", "none"):
            add("no_way_to_earn", f"{name} had {count(seen)} {unit} ({seen_when}) and no way to earn.",
                ("No revenue model is set for it." if not site["revenue_model"] else "Its revenue model is \"none\".") + sized, seen)
        elif site["revenue_model"] in EARNING_MODELS and not rate["revenue_30d"]:
            add("earning_nothing",
                f"{name} is set to earn from {MODEL_WORDS[site['revenue_model']]} and had {count(seen)} {unit} ({seen_when}), "
                f"but {'no revenue has ever been recorded for it' if rate['revenue_30d'] is None else 'it took £0 in the last 30 days'}.",
                "Either the money source is not connected (see the Sources page) or nothing on the site takes money yet." + sized, seen)
    if rate["per_1000"] is not None:
        add("revenue_rate",
            f"{name} earned {pounds(rate['per_1000'])} per 1,000 {rate['unit']}: {pounds(rate['revenue'])} from "
            f"{count(rate['visitors'])} {rate['unit']} over the {rate['days']} days both were measured ({between(rate['from'], rate['to'])}).",
            "", rate["revenue"])

    if not traffic:
        return out
    arrivals = traffic["arrivals"]
    rows = {r["channel"]: r for r in site["channels"]}

    # -- where arrivals come from --
    if arrivals >= MIN_ARRIVALS:
        top = site["top_channel"]
        if top and top["channel"] != "direct" and (top["share_pct"] or 0) >= ONE_CHANNEL_SHARE:
            biggest = next((r["referrer"] for r in traffic["referrers"] if r["channel"] == top["channel"]), None)
            add("one_channel",
                f"{name} gets {top['share_pct']:g}% of its arrivals from {top['label'].lower()}: {count(top['views'])} of {count(arrivals)} ({when}).",
                f"The biggest single source is {biggest}." if biggest else "", top["views"])
        if (rows["direct"]["share_pct"] or 0) >= ONE_CHANNEL_SHARE:
            add("mostly_direct",
                f"{rows['direct']['share_pct']:g}% of arrivals at {name} carry no referrer: {count(rows['direct']['views'])} of {count(arrivals)} ({when}).",
                "They are typed addresses, bookmarks and links opened from apps and messages. Tagging shared links "
                "with utm_source would show which.", rows["direct"]["views"])
        page = site["top_page"]
        if page and (page["share_pct"] or 0) >= ONE_PAGE_SHARE and (traffic["pages"] or 0) >= 5:
            add("one_page",
                f"{name} gets {page['share_pct']:g}% of its arrivals on one page ({page['path']}): {count(page['arrivals'])} of {count(arrivals)} ({when}).",
                f"PostHog saw {count(traffic['pages'])} different pages on the site.", page["arrivals"])
        clicked = search["clicks"] if search else None
        if not rows["search"]["views"] and not clicked:
            add("no_search", f"{name} had {count(arrivals)} arrivals ({when}) and none came from a search engine.",
                (f"Search Console shows it {count(search['impressions'])} times with no click." if search
                 else "It has no Search Console property here, so impressions are not known."), arrivals)
    if rows["ai"]["views"] >= MIN_AI_VIEWS:
        named = [r["referrer"] for r in traffic["referrers"] if r["channel"] == "ai"] + \
                [t["source"] for t in traffic["utm"] if t["channel"] == "ai"]
        add("ai", f"AI assistants sent {count(rows['ai']['views'])} page views to {name} ({when}).",
            f"Seen: {', '.join(dict.fromkeys(named))}." if named else "", rows["ai"]["views"])
    if site["weeks_comparable"]:
        for row in (rows[c] for c in ("search", "social", "ai", "referral")):
            if row["change_pct"] is not None and abs(row["change_pct"]) >= CHANNEL_MOVE \
                    and max(row["week"], row["previous_week"]) >= MIN_ARRIVALS / 2:
                add("channel_move",
                    f"Arrivals at {name} from {row['label'].lower()} went from {count(row['previous_week'])} to {count(row['week'])} "
                    f"week on week ({row['change_pct']:+.0f}%).", f"The 7 days to {nice_day(window['to'])} against the 7 before.",
                    abs(row["week"] - row["previous_week"]))

    # -- what they do when they get there --
    for event in traffic["events"] or []:
        if event["kind"] == "conversion" and event["views"]:
            add("conversion",
                f"{name}: \"{event['event']}\" happened on {count(min(event['loads'], event['views']))} of {count(event['views'])} "
                f"page views of {event['host']} ({event['rate_pct']:g}%, {when}).",
                f"It fired {count(event['count'])} times in all.", event["loads"])
    for stay in traffic["engagement"] or []:
        if stay["leaves"] >= MIN_LEAVES and stay["median_seconds"] < SHORT_VISIT_SECONDS:
            add("short_visits",
                f"Half of the page views of {stay['host']} last under {stay['median_seconds']:g} seconds ({count(stay['leaves'])} measured, {when}).",
                f"On average {stay['scroll_pct']}% of the page is scrolled." if stay["scroll_pct"] is not None else "", stay["leaves"])
    second = site["second_country"]
    if second and (second["share_pct"] or 0) >= SECOND_COUNTRY_SHARE and traffic["views"] >= WORTH_EARNING_FROM:
        add("second_country",
            f"{second['share_pct']:g}% of {name}'s page views come from {second['code']}, its second country after {site['top_country']['code']} ({when}).",
            "", second["views"])
    return out


def rank(findings: list[dict]) -> list[dict]:
    """Money and search first, then where traffic comes from; the bigger of each kind first."""
    def key(finding: dict) -> tuple:
        kind = finding["kind"]
        return (FINDING_ORDER.index(kind) if kind in FINDING_ORDER else len(FINDING_ORDER), -finding["size"], finding["name"].lower())
    return [{k: v for k, v in f.items() if k != "size"} for f in sorted(findings, key=key)]


def best_rate(sites: list[dict]) -> dict | None:
    """The site that earns the most per 1,000, among those with enough traffic to trust it."""
    able = [s for s in sites if s["revenue"]["per_1000"] is not None and (s["revenue"]["visitors"] or 0) >= 500]
    best = max(able, key=lambda s: s["revenue"]["per_1000"], default=None)
    return {"name": best["name"], "per_1000": best["revenue"]["per_1000"], "unit": best["revenue"]["unit"]} if best else None


def public(site: dict) -> dict:
    return {key: value for key, value in site.items() if not key.startswith("_")}


# ---- the two views ----

def portfolio(conn: sqlite3.Connection, today: str | None = None, gsc_configured: bool | None = None) -> dict:
    facts = load(conn, today)
    sites, window = facts["sites"], facts["window"]
    measured = [s for s in sites if s["_traffic"]]
    views = sum(s["views"] for s in measured)
    arrivals = sum(s["arrivals"] for s in measured)
    comparable = [s for s in measured if s["weeks_comparable"]]

    mix = []
    for name in channels.CHANNELS:
        total = sum(s["_traffic"]["channels"][name]["views"] for s in measured)
        week = sum(s["_traffic"]["channels"][name]["week"] for s in comparable)
        previous = sum(s["_traffic"]["channels"][name]["previous_week"] for s in comparable)
        leaders = sorted((s for s in measured if s["_traffic"]["channels"][name]["views"]),
                         key=lambda s: (-s["_traffic"]["channels"][name]["views"], s["name"].lower()))
        mix.append({
            "channel": name, "label": channels.LABELS[name], "views": total,
            "share_pct": share(total, arrivals) if name != "internal" else None,
            "sites_with_any": len(leaders),
            # week on week only over the sites measured through both weeks: `weeks.sites` says how many
            "week": week if comparable else None, "previous_week": previous if comparable else None,
            "change_pct": pct_change(week, previous) if comparable else None,
            "sites": [{"project": s["project"], "name": s["name"], "views": s["_traffic"]["channels"][name]["views"],
                       "share_of_site_pct": (share(s["_traffic"]["channels"][name]["views"], s["arrivals"])
                                             if name != "internal" else None)}
                      for s in leaders[:TOP_SITES_PER_CHANNEL]],
        })

    referrers: dict = {}
    countries: dict = {}
    devices: dict = {}
    landing, conversions = [], []
    for s in measured:
        traffic = s["_traffic"]
        for r in traffic["referrers"]:
            if r["channel"] == "internal":
                continue
            entry = referrers.setdefault(r["referrer"], {"referrer": r["referrer"], "channel": r["channel"], "views": 0, "sites": []})
            entry["views"] += r["views"]
            entry["sites"].append({"project": s["project"], "name": s["name"], "views": r["views"]})
        for c in traffic["countries"] or []:
            countries[c["code"]] = countries.get(c["code"], 0) + c["views"]
        for d in traffic["devices"] or []:
            devices[d["device"]] = devices.get(d["device"], 0) + d["views"]
        for page in traffic["landing"] or []:
            landing.append({"project": s["project"], "name": s["name"], **page,
                            "share_of_site_pct": share(page["arrivals"], s["arrivals"])})
        for event in traffic["events"] or []:
            conversions.append({"project": s["project"], "name": s["name"], **event})
    placed = sum(countries.values())
    device_total = sum(devices.values())

    searched = [s for s in sites if s["_search"]]
    queries, near = [], []
    by_day: dict = {}
    for s in searched:
        found = s["_search"]
        tag = {"project": s["project"], "name": s["name"]}
        queries += [{**tag, **q} for q in found["queries"] or []]
        near += [{**tag, **q} for q in found["query_opportunities"] or []]
        for day, clicks, shown in zip(found["days"]["dates"], found["days"]["clicks"], found["days"]["impressions"]):
            entry = by_day.setdefault(day, [0, 0])
            entry[0] += clicks
            entry[1] += shown
    clicks = sum(s["_search"]["clicks"] for s in searched)
    shown = sum(s["_search"]["impressions"] for s in searched)
    dates = sorted(by_day)

    no_search = []
    for s in measured:
        clicked = s["_search"]["clicks"] if s["_search"] else None
        if s["arrivals"] >= MIN_ARRIVALS / 2 and not s["search_views"] and not clicked:
            no_search.append({"project": s["project"], "name": s["name"], "views": s["views"], "arrivals": s["arrivals"],
                              "top_channel": s["top_channel"],
                              "search_console": None if not s["_search"] else {"impressions": s["_search"]["impressions"], "clicks": clicked}})

    benchmark = best_rate(sites)
    findings = rank([f for s in sites for f in findings_for(s, window, benchmark)])
    rows = [public(s) for s in sites if s["_traffic"] or s["_search"] or s["visitors_30d"]]
    rows.sort(key=lambda s: (-(s["views"] if s["views"] is not None else -1), -(s["visitors_30d"] or 0), s["name"].lower()))
    return {
        "today": facts["today"], "window": window and {key: window[key] for key in ("from", "to", "updated_at")},
        "sources": sources(conn, gsc_configured),
        "totals": {
            "views": views if measured else None, "arrivals": arrivals if measured else None,
            "internal": views - arrivals if measured else None,
            "sites_measured": len(measured), "sites": len(sites),
            "search_clicks": clicks if searched else None, "search_impressions": shown if searched else None,
            "search_ctr_pct": round(clicks / shown * 100, 2) if shown else None, "search_sites": len(searched),
        },
        "weeks": {"sites": len(comparable), "of": len(measured),
                  "week_from": window["week"] if window else None, "previous_week_from": window["previous_week"] if window else None},
        "channels": mix if measured else None,
        "referrers": [{**r, "sites": sorted(r["sites"], key=lambda x: -x["views"])[:3], "site_count": len(r["sites"])}
                      for r in sorted(referrers.values(), key=lambda r: (-r["views"], r["referrer"]))[:TOP_REFERRERS]],
        "countries": [{"code": code, "views": n, "share_pct": share(n, placed)}
                      for code, n in sorted(countries.items(), key=lambda c: (-c[1], c[0]))[:TOP_COUNTRIES]],
        "devices": [{"device": kind, "views": n, "share_pct": share(n, device_total)}
                    for kind, n in sorted(devices.items(), key=lambda d: (-d[1], d[0]))],
        "landing_pages": sorted(landing, key=lambda p: (-p["arrivals"], -p["views"], p["path"]))[:TOP_LANDING],
        "sites": rows,
        "search": {
            "sites": sorted(({"project": s["project"], "name": s["name"], "properties": s["_search"]["properties"], **s["search"]}
                             for s in searched), key=lambda s: -s["impressions"]),
            "queries": sorted(queries, key=lambda q: (-q["clicks"], -q["impressions"]))[:TOP_QUERIES],
            "opportunities": sorted(near, key=lambda q: -q["impressions"])[:TOP_QUERIES],
            "days": {"dates": dates, "clicks": [by_day[d][0] for d in dates], "impressions": [by_day[d][1] for d in dates]},
        } if searched else None,
        "no_search": sorted(no_search, key=lambda s: -s["arrivals"]),
        "revenue": sorted(({"project": s["project"], "name": s["name"], **s["revenue"]} for s in sites
                           if s["revenue"]["revenue_30d"] is not None or s["revenue"]["per_1000"] is not None),
                          key=lambda r: (-(r["per_1000"] or 0), -(r["revenue_30d"] or 0), r["name"].lower())),
        "conversions": sorted(conversions, key=lambda e: (e["kind"] != "conversion", -e["count"]))[:TOP_LANDING],
        "findings": findings,
    }


def weekdays(visitors: dict, as_of: str) -> dict:
    """The average count on each day of the week over the last 28 complete days, from the days that have a
    number. `enough` is False (and nothing should be read into it) with under two weeks of numbers."""
    days = [d for d in span(as_of, 28) if d in visitors]
    by_weekday: dict = {}
    for day in days:
        by_weekday.setdefault(date.fromisoformat(day).weekday(), []).append(visitors[day])
    return {"enough": len(days) >= WEEKDAY_DAYS, "days": len(days), "from": days[0] if days else None, "to": days[-1] if days else None,
            "rows": [{"weekday": WEEKDAYS[n], "average": round(sum(by_weekday[n]) / len(by_weekday[n]), 1) if n in by_weekday else None,
                      "days": len(by_weekday.get(n, []))} for n in range(7)]}


def project(conn: sqlite3.Connection, slug: str, today: str | None = None, gsc_configured: bool | None = None) -> dict | None:
    """One project's analytics; None when there is no such project."""
    facts = load(conn, today, retired=True)
    site = next((s for s in facts["sites"] if s["project"] == slug), None)
    if site is None:
        return None
    window, traffic, search = facts["window"], site["_traffic"], site["_search"]
    where = sources(conn, gsc_configured)
    why_not = None
    if not traffic:
        if not site["hosts"]:
            why_not = "This project has no host, so there is no site to count."
        elif not window:
            why_not = where["posthog"]["step"]
        else:
            why_not = (f"PostHog recorded no page views for {', '.join(site['hosts'])} from {between(window['from'], window['to'])}. "
                       "Either nobody came, or the shared analytics loader is not on the site.")
    search_why = None
    if not search:
        if not where["gsc"]["collected"]:
            search_why = where["gsc"]["step"]
        elif site["hosts"]:
            search_why = (f"The service account can read no Search Console property for {', '.join(site['hosts'])}. "
                          "Add the site in Search Console and add the service account as a user of it.")
        else:
            search_why = "This project has no host."
    placed = sum(c["views"] for c in (traffic or {}).get("countries") or []) + ((traffic or {}).get("countries_other") or 0)
    device_total = sum(d["views"] for d in (traffic or {}).get("devices") or [])
    return {
        "today": facts["today"], "window": window and {key: window[key] for key in ("from", "to", "updated_at")},
        "sources": where, **public(site),
        "why_not_measured": why_not,
        "referrers": traffic["referrers"] if traffic else None,
        "utm": traffic["utm"] if traffic else None,
        "campaigns": traffic["campaigns"] if traffic else None,
        "landing_pages": ([{**page, "share_pct": share(page["arrivals"], traffic["arrivals"])} for page in traffic["landing"]]
                          if traffic and traffic["landing"] is not None else None),
        "countries": ([{**c, "share_pct": share(c["views"], placed)} for c in traffic["countries"]]
                      if traffic and traffic["countries"] is not None else None),
        "devices": ([{**d, "share_pct": share(d["views"], device_total)} for d in traffic["devices"]]
                    if traffic and traffic["devices"] is not None else None),
        "events": traffic["events"] if traffic else None,
        "engagement": traffic["engagement"] if traffic else None,
        "weekdays": weekdays(facts["visitors"].get(facts["ids"][slug], {}), facts["as_of"]),
        "search": search and {**search, "weekdays": weekdays(dict(zip(search["days"]["dates"], search["days"]["clicks"])),
                                                              search["to"] or facts["as_of"])},
        "why_no_search": search_why,
        "findings": rank(findings_for(site, window, best_rate([s for s in facts["sites"] if s["status"] != "retired"]))),
    }


def findings(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """Only the findings: the short list the growth agent reads."""
    facts = load(conn, today)
    benchmark = best_rate(facts["sites"])
    window = facts["window"]
    return {"today": facts["today"], "window": window and {key: window[key] for key in ("from", "to", "updated_at")},
            "findings": rank([f for s in facts["sites"] for f in findings_for(s, window, benchmark)])}
