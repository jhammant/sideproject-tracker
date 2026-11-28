"""breakdown: where each tracked host's page views came from over the last 30 complete days, from PostHog.

Per host it keeps (in analytics_hosts, source 'posthog'): the channel mix (search, social, AI assistants, other
sites, direct, own sites) with the last two weeks split out, the top referrers and utm sources, the visits by
utm_campaign (a paid trial's `trial-<id>` among them, with its count per day), the top landing pages, countries,
device types, custom events, and how long a page is looked at. Does nothing ("not connected") until
POSTHOG_API_KEY is set.

Six HogQL queries a run, each covering every host at once (the `posthog` collector asks per host; this one
never does). The first, the sources, has to work: without it there is nothing to say. The other five are each
allowed to fail: that part is then stored as null ("not measured") and named in the summary, never as an empty
list that would read as "none".

What the numbers are. The shared loader is cookieless and gives every page view a new id, so there are no
sessions: a "landing page" here is a page view that did not come from one of the owner's own tracked sites (an
"arrival"), and a custom event's rate is the share of page views on which it fired. Host names go into the SQL
only after passing `net.trackable`, and they come from project_hosts, never from a request.
"""
from datetime import date, timedelta

from .. import analytics_store, config, db
from ..logic import channels
from . import common, net
from .posthog import Query, _in, _n

DAYS = 30
TOP_REFERRERS = 15
TOP_UTM = 8
TOP_CAMPAIGNS = 20           # per host; a paid trial's campaign (trial-<id>) is always kept
CAMPAIGN_ROWS = 20000        # host x campaign x source x medium x day
TOP_PAGES = 15
TOP_COUNTRIES = 12
TOP_EVENTS = 12
SOURCE_ROWS = 50000          # host x referring domain x utm_source x week: a few hundred rows today
PAGE_ROWS = 20000            # host x path
MIN_LEAVES = 5               # fewer page-leave events than this say nothing about time on page


def window(today: str | None = None) -> dict:
    """The 30 complete days ending yesterday, and where the last two weeks inside it begin (all UTC days)."""
    end = date.fromisoformat(today or db.today())
    return {"from": (end - timedelta(days=DAYS)).isoformat(), "to": (end - timedelta(days=1)).isoformat(),
            "end": end.isoformat(), "week": (end - timedelta(days=7)).isoformat(),
            "previous_week": (end - timedelta(days=14)).isoformat()}


def _at(day: str) -> str:
    return f"toDateTime('{day} 00:00:00', 'UTC')"


def _rows(found: list, width: int) -> list:
    return [r for r in found if isinstance(r, (list, tuple)) and len(r) >= width]


def _float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None          # NaN is what PostHog sends for "no values"


def _top(counts: dict, limit: int) -> list[tuple]:
    return sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))[:limit]


def sources(q: Query, hosts: list[str], span: dict, where: str) -> dict:
    """host -> {"views", "arrivals", "first_day", "channels", "referrers", "utm"}; the query every host needs."""
    own = frozenset(hosts)
    found = q.run(
        "select properties.$host as host, properties.$referring_domain as referrer, properties.utm_source as utm, "
        f"multiIf(timestamp >= {_at(span['week'])}, 0, timestamp >= {_at(span['previous_week'])}, 1, 2) as bucket, "
        "count() as views, min(toDate(timestamp)) as first_day "
        f"from events where {where} group by host, referrer, utm, bucket order by views desc limit {SOURCE_ROWS}")
    out: dict = {}
    for host_raw, referrer, utm, bucket, views, first_day in (r[:6] for r in _rows(found, 6)):
        host, views = net.norm_host(host_raw), _n(views)
        if host not in own or views <= 0:
            continue
        site = out.setdefault(host, {"views": 0, "first_day": None, "referrers": {}, "utm": {},
                                     "channels": {name: {"views": 0, "week": 0, "previous_week": 0}
                                                  for name in channels.CHANNELS}})
        channel = channels.classify(referrer, utm, own)
        site["views"] += views
        mix = site["channels"][channel]
        mix["views"] += views
        if _n(bucket) == 0:
            mix["week"] += views
        elif _n(bucket) == 1:
            mix["previous_week"] += views
        day = str(first_day or "")[:10]
        if len(day) == 10 and (site["first_day"] is None or day < site["first_day"]):
            site["first_day"] = day
        name = channels.clean(referrer)
        if name not in channels.DIRECT and name != host:        # the page's own site is not a referrer worth listing
            site["referrers"][name] = site["referrers"].get(name, 0) + views
        tag = common.clip(utm, 80)
        if tag:
            site["utm"][tag] = site["utm"].get(tag, 0) + views
    for site in out.values():
        site["arrivals"] = site["views"] - site["channels"]["internal"]["views"]
        site["referrers"] = [{"referrer": common.clip(name, 120), "channel": channels.classify(name, None, own),
                              "views": views} for name, views in _top(site["referrers"], TOP_REFERRERS)]
        site["utm"] = [{"source": tag, "channel": channels.of_utm(tag) or "referral", "views": views}
                       for tag, views in _top(site["utm"], TOP_UTM)]
    return out


def campaigns(q: Query, hosts: list[str], span: dict, where: str) -> dict:
    """host -> [{"campaign", "views", "week", "first_day", "last_day", "sources", "mediums", "days"}]: the page views
    that arrived carrying each utm_campaign (the loader has no sessions, so a "visit" is the tagged arrival), most
    first, with the count per day. The top TOP_CAMPAIGNS per host, plus every paid trial's campaign."""
    found = q.run(
        "select properties.$host as host, properties.utm_campaign as campaign, properties.utm_source as source, "
        "properties.utm_medium as medium, toDate(timestamp) as day, count() as views "
        f"from events where {where} and isNotNull(properties.utm_campaign) and properties.utm_campaign != '' "
        f"group by host, campaign, source, medium, day order by views desc limit {CAMPAIGN_ROWS}")
    own = set(hosts)
    seen: dict = {}
    for host_raw, campaign, source, medium, day, views in (r[:6] for r in _rows(found, 6)):
        host, views, name = net.norm_host(host_raw), _n(views), common.clip(campaign, 80)
        if host not in own or not name or views <= 0:
            continue
        entry = seen.setdefault(host, {}).setdefault(name, {"campaign": name, "views": 0, "week": 0,
                                                            "first_day": None, "last_day": None, "sources": {},
                                                            "mediums": {}, "days": {}})
        entry["views"] += views
        day = str(day or "")[:10]
        if len(day) == 10:
            entry["days"][day] = entry["days"].get(day, 0) + views
            entry["first_day"] = day if entry["first_day"] is None else min(entry["first_day"], day)
            entry["last_day"] = day if entry["last_day"] is None else max(entry["last_day"], day)
            if day >= span["week"]:
                entry["week"] += views
        for key, label in (("sources", common.clip(source, 80)), ("mediums", common.clip(medium, 40))):
            if label:
                entry[key][label] = entry[key].get(label, 0) + views
    out = {}
    for host, named in seen.items():
        ranked = sorted(named.values(), key=lambda e: (-e["views"], e["campaign"]))
        kept = ranked[:TOP_CAMPAIGNS] + [e for e in ranked[TOP_CAMPAIGNS:] if e["campaign"].startswith("trial-")]
        out[host] = [{**e, "days": dict(sorted(e["days"].items()))} for e in kept]
    return out


def landing(q: Query, hosts: list[str], where: str) -> dict:
    """host -> {"pages": distinct paths seen, "pages_capped", "landing": the top pages by arrivals}."""
    found = q.run(
        "select properties.$host as host, properties.$pathname as path, count() as views, "
        f"countIf(ifNull(properties.$referring_domain, '$direct') not in ({_in(hosts)})) as arrivals "
        f"from events where {where} group by host, path order by arrivals desc, views desc limit {PAGE_ROWS}")
    capped = len(found) >= PAGE_ROWS
    own = set(hosts)
    pages: dict = {}
    for host_raw, path, views, arrivals in (r[:4] for r in _rows(found, 4)):
        host = net.norm_host(host_raw)
        if host not in own or not path:
            continue
        seen = pages.setdefault(host, {})                       # www and bare host are one site
        entry = seen.setdefault(str(path), {"views": 0, "arrivals": 0})
        entry["views"] += _n(views)
        entry["arrivals"] += _n(arrivals)
    out = {}
    for host, seen in pages.items():
        best = sorted(seen.items(), key=lambda item: (-item[1]["arrivals"], -item[1]["views"], item[0]))[:TOP_PAGES]
        out[host] = {"pages": len(seen), "pages_capped": capped,
                     "landing": [{"path": common.clip(path, 300), **numbers} for path, numbers in best]}
    return out


def places(q: Query, hosts: list[str], where: str) -> dict:
    """host -> {"countries": [{"code", "views"}], "devices": {"Mobile": n, ...}}."""
    found = q.run(
        "select properties.$host as host, properties.$geoip_country_code as country, "
        f"properties.$device_type as device, count() as views from events where {where} "
        "group by host, country, device order by views desc limit 20000")
    countries: dict = {}
    devices: dict = {}
    for host_raw, country, device, views in (r[:4] for r in _rows(found, 4)):
        host, views = net.norm_host(host_raw), _n(views)
        if host not in hosts:
            continue
        code = str(country or "").upper()
        code = code if len(code) == 2 and code.isalpha() else "??"          # ?? = PostHog could not place the address
        by_country = countries.setdefault(host, {})
        by_country[code] = by_country.get(code, 0) + views
        kind = common.clip(device, 20) or "Unknown"
        by_device = devices.setdefault(host, {})
        by_device[kind] = by_device.get(kind, 0) + views
    out = {}
    for host in countries:
        top = _top(countries[host], TOP_COUNTRIES)
        rest = sum(countries[host].values()) - sum(views for _, views in top)
        out[host] = {"countries": [{"code": code, "views": views} for code, views in top],
                     "countries_other": rest, "devices": devices.get(host, {})}
    return out


def events(q: Query, hosts: list[str], span: dict) -> dict:
    """host -> its custom events (names PostHog did not make up itself): how often, and on how many page views."""
    found = q.run(
        "select properties.$host as host, event, count() as times, uniq(distinct_id) as ids from events "
        f"where timestamp >= {_at(span['from'])} and timestamp < {_at(span['end'])} "
        f"and properties.$host in ({_in(hosts)}) and not startsWith(event, '$') "
        "group by host, event order by times desc limit 5000")
    seen: dict = {}
    for host_raw, event, times, ids in (r[:4] for r in _rows(found, 4)):
        host = net.norm_host(host_raw)
        if host not in hosts or not event:
            continue
        entry = seen.setdefault(host, {}).setdefault(common.clip(event, 80), {"count": 0, "loads": 0})
        entry["count"] += _n(times)
        entry["loads"] += _n(ids)
    return {host: [{"event": name, **numbers}
                   for name, numbers in sorted(named.items(), key=lambda item: (-item[1]["count"], item[0]))[:TOP_EVENTS]]
            for host, named in seen.items()}


def engagement(q: Query, hosts: list[str], span: dict) -> dict:
    """host -> {"leaves", "median_seconds", "scroll_pct"} from PostHog's page-leave events."""
    found = q.run(
        "select properties.$host as host, count() as leaves, "
        "quantile(0.5)(toFloat(properties.$prev_pageview_duration)) as median_seconds, "
        "avg(toFloat(properties.$prev_pageview_max_scroll_percentage)) as scroll from events "
        f"where event = '$pageleave' and timestamp >= {_at(span['from'])} and timestamp < {_at(span['end'])} "
        f"and properties.$host in ({_in(hosts)}) group by host order by leaves desc limit 5000")
    best: dict = {}
    for host_raw, leaves, median, scroll in (r[:4] for r in _rows(found, 4)):
        host, leaves, median, scroll = net.norm_host(host_raw), _n(leaves), _float(median), _float(scroll)
        if host not in hosts or leaves < MIN_LEAVES or median is None:
            continue
        if host in best and best[host]["leaves"] >= leaves:     # www and bare host: a median cannot be merged,
            continue                                            # so the busier of the two speaks for the site
        best[host] = {"leaves": leaves, "median_seconds": round(median, 1),
                      "scroll_pct": None if scroll is None else round(max(0.0, min(1.0, scroll)) * 100)}
    return best


def collect(conn) -> str:
    if not config.POSTHOG_API_KEY:
        return "not connected"
    hosts = sorted({h for h in common.host_projects(conn) if net.trackable(h)})
    if not hosts:
        return "no tracked hosts"
    span = window()
    where = (f"event = '$pageview' and timestamp >= {_at(span['from'])} and timestamp < {_at(span['end'])} "
             f"and properties.$host in ({_in(hosts)})")

    failed = []
    with net.client(timeout=40.0) as http:
        q = Query(http)
        found = sources(q, hosts, span, where)                  # a failure here fails the run: nothing is replaced
        optional = {}
        for name, ask in (("campaigns", lambda: campaigns(q, hosts, span, where)),
                          ("landing pages", lambda: landing(q, hosts, where)),
                          ("countries and devices", lambda: places(q, hosts, where)),
                          ("events", lambda: events(q, hosts, span)),
                          ("time on page", lambda: engagement(q, hosts, span))):
            try:
                optional[name] = ask() if found else {}
            except common.CollectorError as e:
                optional[name] = None
                failed.append(f"{name} ({str(e).removeprefix('PostHog: ')})")

    documents = {}
    for host, site in found.items():
        pages, where_from = optional["landing pages"], optional["countries and devices"]
        happened, stayed = optional["events"], optional["time on page"]
        tagged = optional["campaigns"]
        documents[host] = {
            **site,
            "campaigns": None if tagged is None else tagged.get(host, []),
            "pages": None if pages is None else pages.get(host, {}).get("pages", 0),
            "pages_capped": bool(pages and pages.get(host, {}).get("pages_capped")),
            "landing": None if pages is None else pages.get(host, {}).get("landing", []),
            "countries": None if where_from is None else where_from.get(host, {}).get("countries", []),
            "countries_other": 0 if where_from is None else where_from.get(host, {}).get("countries_other", 0),
            "devices": None if where_from is None else where_from.get(host, {}).get("devices", {}),
            "events": None if happened is None else happened.get(host, []),
            "engagement": None if stayed is None else stayed.get(host),
        }
    analytics_store.replace(conn, "posthog", span["from"], span["to"], documents, {"days": DAYS, "failed": failed})
    conn.commit()

    views = sum(site["views"] for site in found.values())
    summary = (f"{len(found)} of {len(hosts)} hosts have page views from {span['from']} to {span['to']} "
               f"({views} page views, {q.calls} queries)")
    return summary + (f"; not measured this run: {common.clip('; '.join(failed), 240)}" if failed else "")
