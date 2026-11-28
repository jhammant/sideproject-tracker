"""radar_*: the demand radar's sources (app/logic/radar.py). Each is a collector of its own, so each has a row and a
status on the Sources page.

| collector        | source                         | how often                                                  |
|------------------|--------------------------------|------------------------------------------------------------|
| radar_gsc        | own Search Console             | weekly (reads what the gsc collector stored: no request)   |
| radar_hn         | Hacker News (Algolia API)      | weekly                                                     |
| radar_reddit     | Reddit public search           | weekly: not connected while robots.txt disallows it        |
| radar_govuk      | GOV.UK search API              | weekly                                                     |
| radar_datagovuk  | www.data.gov.uk search         | daily (it lists by most recent only, so a week is 7 looks) |
| radar_appstore   | iTunes Search API + review RSS | weekly: not connected while robots.txt disallows it        |
| radar_wikipedia  | Wikimedia pageviews API        | each opportunity's article, once a week                    |

The scheduler looks every 3 hours; a source collects once per week (the first look on or after Monday 00:00 UTC), so
the runner's radar pass at 06:30 on Monday reads a fresh week. "Collect now" on the Demand page forces one.

Rules for every source: robots.txt is read first and obeyed (with `*` and `$` patterns, RFC 9309; a robots.txt that
is missing allows everything, one that does not answer allows nothing this run); no login, no bot-wall evasion; the
app's generic User-Agent (config.USER_AGENT, never the owner's name or address); a pause between requests to one service;
only titles, links, counts and short excerpts are kept, never an author or a username. A source that is refused is
recorded as "not connected" with what would connect it (radar.SOURCES).
"""
import html
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urlsplit

from .. import analytics_store, config, db
from ..logic import demand, radar
from . import common, net

PAUSE = 0.6                       # seconds between two requests to one service (tests set 0)
UA_TOKEN = config.USER_AGENT.split("/", 1)[0].lower()


def pause() -> None:
    if PAUSE:
        time.sleep(PAUSE)


# ---------------------------------------------------------------------------------------------- robots.txt

def robots_rules(text: str, token: str = UA_TOKEN) -> list[tuple[bool, str]]:
    """(allow, pattern) for the group that names our product token, else the `*` group (RFC 9309)."""
    groups, current, in_agents = [], None, False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, value = (part.strip() for part in line.split(":", 1))
        field = field.lower()
        if field == "user-agent":
            if not in_agents:
                current = {"agents": [], "rules": []}
                groups.append(current)
            current["agents"].append(value.lower())
            in_agents = True
        elif field in ("allow", "disallow") and current is not None:
            in_agents = False
            current["rules"].append((field == "allow", value))      # an empty pattern matches nothing
        elif field != "sitemap":
            in_agents = False
    ours = [g for g in groups if any(a != "*" and a and a in token for a in g["agents"])]
    chosen = ours or [g for g in groups if "*" in g["agents"]]
    return [rule for g in chosen for rule in g["rules"]]


def robots_pattern(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = re.escape(pattern[:-1] if anchored else pattern).replace(r"\*", ".*")
    return re.compile(body + ("$" if anchored else ""))


def robots_allows(rules: list[tuple[bool, str]], path: str) -> bool:
    """The longest matching rule wins; on a tie, allow wins. No matching rule allows."""
    best_len, verdict = -1, True
    for allow, pattern in rules:
        if not pattern:
            continue
        if robots_pattern(pattern).match(path):
            size = len(pattern)
            if size > best_len or (size == best_len and allow):
                best_len, verdict = size, allow
    return verdict


class Robots:
    """robots.txt per host, read once per run."""

    def __init__(self, http):
        self.http = http
        self.cache: dict[str, list | None] = {}

    def rules(self, host: str) -> list | None:
        """The rules, or None when robots.txt could not be read at all (then nothing is fetched this run)."""
        if host not in self.cache:
            got = net.fetch(self.http, f"https://{host}/robots.txt", max_bytes=500_000)
            if got.error or got.status is None or got.status >= 500:
                self.cache[host] = None
            elif got.status >= 400:
                self.cache[host] = []                       # no robots.txt: everything is allowed
            else:
                self.cache[host] = robots_rules(got.text())
        return self.cache[host]

    def allows(self, url: str) -> tuple[bool, str]:
        """(allowed, why not)."""
        parts = urlsplit(url)
        rules = self.rules(parts.hostname or "")
        if rules is None:
            return False, f"{parts.hostname}'s robots.txt did not answer, so nothing is read there this run"
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if robots_allows(rules, path):
            return True, ""
        blocking = [p for allow, p in rules if not allow and p and robots_pattern(p).match(path)]
        return False, (f"{parts.hostname}'s robots.txt disallows {parts.path or '/'} for automated clients"
                       + (f" (Disallow: {max(blocking, key=len)})" if blocking else ""))


def disallowed(problem: str) -> bool:
    """A robots.txt refusal (the source is not connected), as against a service that did not answer (failing)."""
    return "robots.txt disallows" in problem


def refused_or_failing(conn, name: str, why: str, now: datetime | None) -> str:
    """robots.txt refused us: not connected. robots.txt did not answer: the run fails (and is tried again)."""
    if disallowed(why):
        return not_connected(conn, name, why, now)
    return finish(conn, name, 0, 0, [why], "robots.txt did not answer", now)


def get_json(http, robots: Robots, url: str, what: str) -> tuple[dict | list | None, str]:
    """(parsed JSON, problem). Never raises; checks robots.txt first."""
    allowed, why = robots.allows(url)
    if not allowed:
        return None, why
    got = net.fetch(http, url, headers={"Accept": "application/json"}, max_bytes=4 * 1024 * 1024)
    if got.error:
        return None, f"{what}: {got.error}"
    if not got.ok:
        return None, f"{what}: HTTP {got.status}"
    try:
        return json.loads(got.body.decode("utf-8", "replace")), ""
    except ValueError:
        return None, f"{what}: not JSON"


# ---------------------------------------------------------------------------------------------- weekly bookkeeping

def owed(conn, name: str, force: bool, now: datetime | None) -> str | None:
    """A summary line when this week's collection is already done (and not forced), else None."""
    if force:
        return None
    done = radar.collected_this_week(conn, name, now)
    if done:
        return f"already collected this week ({done['signals']} signals); next on Monday"
    return None


def finish(conn, name: str, found: int, new: int, problems: list[str], summary: str,
           now: datetime | None = None) -> str:
    status = "connected"
    if problems and not found:
        status = "failing"
    radar.record_source(conn, name, status, summary, signals_found=found, why="; ".join(problems[:3]), now=now)
    conn.commit()
    if status == "failing":
        raise common.CollectorError(f"{summary}: {common.clip('; '.join(problems), 300)}")
    return summary + (f"; {common.clip('; '.join(problems), 200)}" if problems else "")


def not_connected(conn, name: str, why: str, now: datetime | None = None) -> str:
    radar.record_source(conn, name, "not_connected", f"not connected: {why}", why=why, now=now)
    conn.commit()
    return f"not connected: {why}"


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------------------------- own Search Console

def collect_gsc(conn, force: bool = False, now: datetime | None = None) -> str:
    """Themes of the queries our sites are shown for but rank 5th or worse on (or have no page for)."""
    said = owed(conn, "gsc", force, now)
    if said:
        return said
    docs = analytics_store.read(conn, "gsc")
    if not docs:
        if analytics_store.state(conn, "gsc") is None:
            return not_connected(conn, "gsc", "the gsc collector has not read Search Console yet "
                                              "(GSC_SERVICE_ACCOUNT_JSON)", now)
        return finish(conn, "gsc", 0, 0, [], "Search Console has no property filed under a tracked host", now)
    at = stamp(now or datetime.now(timezone.utc))
    found = new = 0
    hosts = []
    for host, doc in sorted(docs.items()):
        rows = doc.get("query_weak")
        if not isinstance(rows, list):                  # stored before this build: the lists the gsc collector kept
            by_query = {}
            for r in (doc.get("queries") or []) + (doc.get("query_opportunities") or []):
                if isinstance(r, dict) and r.get("query"):
                    by_query[r["query"]] = r
            rows = list(by_query.values())
        weak = [r for r in rows if isinstance(r, dict) and (r.get("position") or 0) >= radar.WEAK_POSITION
                and (r.get("impressions") or 0) >= radar.MIN_IMPRESSIONS]
        themes = radar.cluster_queries(weak)
        for theme in themes:
            no_page = (theme["position"] or 0) > radar.NO_PAGE_POSITION
            _, made = radar.put_signal(
                conn, "gsc", f"{host}:{theme['theme']}", "query_theme", theme["theme"], url=f"https://{host}/",
                excerpt=f"{theme['queries']} quer{'ies' if theme['queries'] != 1 else 'y'}, e.g. "
                        + "; ".join(theme["examples"]),
                count=theme["impressions"],
                detail={"host": host, "queries": theme["queries"], "clicks": theme["clicks"],
                        "position": theme["position"], "examples": theme["examples"], "no_page": no_page,
                        "window": {"from": doc.get("first_day"), "to": doc.get("last_day")}},
                theme=host, now=at)
            found += 1
            new += made
        hosts.append(f"{host} {len(themes)}")
    return finish(conn, "gsc", found, new, [], f"{found} query themes ({new} new) from {len(docs)} "
                                               f"propert{'ies' if len(docs) != 1 else 'y'}: {', '.join(hosts)}", now)


# ---------------------------------------------------------------------------------------------- Hacker News

HN_SEARCH = demand.SEARCH_URL
HN_PHRASES = ("is there a tool", "is there an app", "is there a service", "is there anything that", "I would pay",
              "I'd pay", "would pay for", "wish there was", "wish there were", "looking for a tool",
              "looking for an app", "does anyone know of a")
HN_KEEP = 40
HN_WINDOW_DAYS = 7


def hn_candidate(hit: dict, phrase: str, ask_alternative: bool = False) -> dict | None:
    """A hit as a radar signal, or None when the phrase is not in its own words or it asks for nothing."""
    tags = hit.get("_tags") or []
    title = demand.plain(hit.get("title") or "")
    text = demand.plain(hit.get("comment_text") or hit.get("story_text") or "")
    words = f"{title} {text}".lower()
    if ask_alternative:
        if "ask_hn" not in tags or "alternative" not in title.lower():
            return None
    elif phrase.lower() not in words:
        return None
    asking = demand.asking_score(text, title, "ask_hn" in tags)
    if asking == 0:
        return None
    item_id = str(hit.get("objectID") or "")
    if not item_id.isdigit():
        return None
    story_title = demand.plain(hit.get("story_title") or "")
    return {"id": item_id, "title": title or (f"Comment on: {story_title}" if story_title else "A comment"),
            "url": demand.ITEM_URL + item_id, "text": text, "kind": "comment" if "comment" in tags else "story",
            "points": hit.get("points"), "comments": hit.get("num_comments"), "matched": phrase, "asking": asking,
            "created_at": hit.get("created_at"),
            "story_url": demand.ITEM_URL + str(hit["story_id"]) if hit.get("story_id") else ""}


def collect_hn(conn, force: bool = False, now: datetime | None = None) -> str:
    said = owed(conn, "hn", force, now)
    if said:
        return said
    moment = now or datetime.now(timezone.utc)
    since = int((moment - timedelta(days=HN_WINDOW_DAYS)).timestamp())
    found: dict[str, dict] = {}
    problems, searches = [], 0
    with net.client(timeout=20.0) as http:
        robots = Robots(http)
        asks = [(p, False, "(story,comment)") for p in HN_PHRASES] + [("alternative", True, "ask_hn")]
        for phrase, alternative, tags in asks:
            query = phrase if alternative else f'"{phrase}"'
            url = HN_SEARCH + "?" + urlencode({"query": query, "tags": tags, "hitsPerPage": 50,
                                               "numericFilters": f"created_at_i>{since}"})
            searches += 1
            data, problem = get_json(http, robots, url, f"“{phrase}”")
            if problem:
                problems.append(problem)
                if "robots.txt" in problem:
                    break
                continue
            for hit in (data.get("hits") if isinstance(data, dict) else None) or []:
                made = hn_candidate(hit, phrase, alternative) if isinstance(hit, dict) else None
                if made and (made["id"] not in found or made["asking"] > found[made["id"]]["asking"]):
                    found[made["id"]] = made
            pause()
    if searches and len(problems) == searches:
        if all(disallowed(p) for p in problems):
            return not_connected(conn, "hn", problems[0], now)
        return finish(conn, "hn", 0, 0, problems, "Hacker News search did not answer", now)
    kept = sorted(found.values(), key=lambda c: (-c["asking"], -(c["points"] or 0), c["id"]))[:HN_KEEP]
    at, new = stamp(moment), 0
    for c in kept:
        _, made = radar.put_signal(
            conn, "hn", c["id"], "ask", c["title"], url=c["url"], excerpt=c["text"],
            count=c["points"] if c["kind"] == "story" else c["comments"],
            detail={"kind": c["kind"], "points": c["points"], "comments": c["comments"], "matched": c["matched"],
                    "asking": c["asking"], "created_at": c["created_at"], "thread": c["story_url"]},
            theme=c["matched"], now=at)
        new += made
    return finish(conn, "hn", len(kept), new, problems,
                  f"{len(kept)} asks kept ({new} new) from {len(found)} candidates, {searches} searches", now)


# ---------------------------------------------------------------------------------------------- Reddit

REDDIT = "https://www.reddit.com"
SUBREDDITS = ("unitedkingdom", "AskUK", "UKPersonalFinance", "smallbusiness", "SideProject", "Entrepreneur", "apps")
REDDIT_QUERIES = ('"is there an app"', '"is there a tool"', '"I would pay"', '"wish there was"')
REDDIT_SETTING = "radar_reddit_subreddits"


def collect_reddit(conn, force: bool = False, now: datetime | None = None) -> str:
    """Public search of a list of subreddits, but only while reddit.com's robots.txt allows it (today it does not)."""
    said = owed(conn, "reddit", force, now)
    if said:
        return said
    chosen = common.get_setting(conn, REDDIT_SETTING, None)
    subreddits = [s for s in chosen if isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_]{2,30}", s)] \
        if isinstance(chosen, list) else list(SUBREDDITS)
    moment = now or datetime.now(timezone.utc)
    found, problems, searches = {}, [], 0
    with net.client(timeout=20.0) as http:
        robots = Robots(http)
        first = f"{REDDIT}/r/{subreddits[0]}/search.json" if subreddits else f"{REDDIT}/search.json"
        allowed, why = robots.allows(first)
        if not allowed:
            return refused_or_failing(conn, "reddit", why, now)
        for sub in subreddits:
            for query in REDDIT_QUERIES:
                url = f"{REDDIT}/r/{sub}/search.json?" + urlencode({"q": query, "restrict_sr": 1, "sort": "new",
                                                                    "t": "week", "limit": 25})
                searches += 1
                data, problem = get_json(http, robots, url, f"r/{sub} {query}")
                pause()
                if problem:
                    problems.append(problem)
                    continue
                children = ((data or {}).get("data") or {}).get("children") if isinstance(data, dict) else None
                for child in children or []:
                    post = child.get("data") if isinstance(child, dict) else None
                    if not isinstance(post, dict) or not post.get("id") or not post.get("permalink"):
                        continue
                    found[str(post["id"])] = {"title": post.get("title") or "", "url": REDDIT + post["permalink"],
                                              "text": post.get("selftext") or "", "score": post.get("score"),
                                              "comments": post.get("num_comments"), "subreddit": sub, "query": query}
    if searches and len(problems) == searches:
        return finish(conn, "reddit", 0, 0, problems, "Reddit search did not answer", now)
    at, new = stamp(moment), 0
    for post_id, post in found.items():
        _, made = radar.put_signal(conn, "reddit", post_id, "ask", post["title"], url=post["url"],
                                   excerpt=post["text"], count=post["score"],
                                   detail={"subreddit": post["subreddit"], "comments": post["comments"],
                                           "matched": post["query"]}, theme=post["subreddit"], now=at)
        new += made
    return finish(conn, "reddit", len(found), new, problems, f"{len(found)} posts ({new} new) from {searches} searches",
                  now)


# ---------------------------------------------------------------------------------------------- GOV.UK

GOVUK_SEARCH = "https://www.gov.uk/api/search.json"
GOVUK_QUERIES = ('"new rules"', '"comes into force"', '"come into force"', '"will need to"', '"must register"',
                 '"new requirement"', '"will be required"', '"mandatory"', '"deadline"', '"from April"')
GOVUK_FIELDS = "title,link,description,public_timestamp,content_store_document_type,organisations"
GOVUK_WINDOW_DAYS = 7
GOVUK_KEEP = 60
CUES = re.compile(r"\b(from \d{1,2} (january|february|march|april|may|june|july|august|september|october|november|"
                  r"december)|from (january|february|march|april|may|june|july|august|september|october|november|"
                  r"december)|new rules?|new requirements?|must|will need to|will have to|required to|requirement|"
                  r"comes? into force|deadline|mandatory|obligation|ban(ned)? on|consultation)\b", re.I)
DATE_MENTION = re.compile(r"\b(\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|"
                          r"November|December) \d{4}|(?:January|February|March|April|May|June|July|August|September|"
                          r"October|November|December) \d{4})\b")


def govuk_signal(result: dict) -> dict | None:
    link = str(result.get("link") or "")
    title = str(result.get("title") or "").strip()
    if not link.startswith("/") or not title:
        return None
    text = f"{title} {result.get('description') or ''}"
    kind = str(result.get("content_store_document_type") or "")
    if not CUES.search(text) and "consultation" not in kind:
        return None
    mentioned = DATE_MENTION.search(str(result.get("description") or ""))
    organisations = [str(o.get("acronym") or o.get("title") or "") for o in result.get("organisations") or []
                     if isinstance(o, dict)]
    return {"key": link, "title": title, "url": "https://www.gov.uk" + link,
            "excerpt": str(result.get("description") or ""),
            "detail": {"document_type": kind, "published": result.get("public_timestamp"),
                       "organisations": [o for o in organisations if o][:3],
                       "date_mentioned": mentioned.group(1) if mentioned else None,
                       "cue": (CUES.search(text).group(0).lower() if CUES.search(text) else kind)}}


def collect_govuk(conn, force: bool = False, now: datetime | None = None) -> str:
    said = owed(conn, "govuk", force, now)
    if said:
        return said
    moment = now or datetime.now(timezone.utc)
    since = (moment - timedelta(days=GOVUK_WINDOW_DAYS)).strftime("%Y-%m-%d")
    base = {"count": 50, "order": "-public_timestamp", "fields": GOVUK_FIELDS,
            "filter_public_timestamp": f"from:{since}"}
    asks = [{**base, "filter_content_store_document_type": "open_consultation"}] + \
        [{**base, "q": q} for q in GOVUK_QUERIES]
    found, problems = {}, []
    with net.client(timeout=25.0) as http:
        robots = Robots(http)
        for params in asks:
            what = params.get("q") or "open consultations"
            data, problem = get_json(http, robots, GOVUK_SEARCH + "?" + urlencode(params), what)
            pause()
            if problem:
                problems.append(problem)
                if "robots.txt" in problem:
                    break
                continue
            for result in (data.get("results") if isinstance(data, dict) else None) or []:
                made = govuk_signal(result) if isinstance(result, dict) else None
                if made and made["key"] not in found:
                    made["detail"]["query"] = what
                    found[made["key"]] = made
    if problems and not found and all(disallowed(p) for p in problems):
        return not_connected(conn, "govuk", problems[0], now)
    if len(problems) == len(asks):
        return finish(conn, "govuk", 0, 0, problems, "GOV.UK search did not answer", now)
    kept = sorted(found.values(), key=lambda s: str(s["detail"]["published"] or ""), reverse=True)[:GOVUK_KEEP]
    at, new = stamp(moment), 0
    for s in kept:
        _, made = radar.put_signal(conn, "govuk", s["key"], "deadline", s["title"], url=s["url"], excerpt=s["excerpt"],
                                   detail=s["detail"], theme=s["detail"]["query"], now=at)
        new += made
    return finish(conn, "govuk", len(kept), new, problems,
                  f"{len(kept)} announcements, consultations and guidance with a deadline or a new duty ({new} new), "
                  f"{len(asks)} searches", now)


# ---------------------------------------------------------------------------------------------- data.gov.uk

DGU_SEARCH = "https://www.data.gov.uk/search"
DGU_PAGES = 5
DGU_PER_PUBLISHER = 3
ITEM = re.compile(r'class="datagovuk-search-results__item"(.*?)</li>', re.S)
LINK = re.compile(r'<a href="(/dataset/([0-9a-f-]{36})/[^"]*)"[^>]*>(.*?)</a>', re.S)
FIELD = re.compile(r'item-label">\s*([^<]+?)\s*</div>\s*<div class="datagovuk-search-results__item-value">'
                   r'\s*(.*?)\s*</div>', re.S)
DESCRIPTION = re.compile(r'datagovuk-!-colour-grey">\s*(.*?)\s*</div>', re.S)


def text_of(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def dgu_items(page: str) -> list[dict]:
    """The datasets on one search results page: title, link, publisher, updated, description."""
    out = []
    for match in ITEM.finditer(page):
        block = match.group(1)
        link = LINK.search(block)
        if not link:
            continue
        fields = {text_of(k).lower(): text_of(v) for k, v in FIELD.findall(block)}
        described = DESCRIPTION.search(block)
        out.append({"id": link.group(2), "url": "https://www.data.gov.uk" + link.group(1),
                    "title": text_of(link.group(3)), "publisher": fields.get("publisher", ""),
                    "updated": fields.get("updated", ""),
                    "description": text_of(described.group(1)) if described else ""})
    return out


def collect_datagovuk(conn, force: bool = False, now: datetime | None = None) -> str:
    """The most recently published or updated datasets, a few per publisher (bulk updates crowd the list), daily."""
    moment = now or datetime.now(timezone.utc)
    entry = radar.source_states(conn).get("datagovuk")
    if not force and isinstance(entry, dict) and str(entry.get("collected_at") or "")[:10] == \
            moment.strftime("%Y-%m-%d") and entry.get("status") != "failing":
        return f"already collected today ({entry.get('signals', 0)} datasets); next tomorrow"
    seen, per, problems = {}, {}, []
    with net.client(timeout=25.0) as http:
        robots = Robots(http)
        for number in range(1, DGU_PAGES + 1):
            url = DGU_SEARCH + "?" + urlencode({"q": "", "sort": "recent", "page": number})
            allowed, why = robots.allows(url)
            if not allowed:
                return refused_or_failing(conn, "datagovuk", why, now)
            got = net.fetch(http, url, headers={"Accept": "text/html"})
            pause()
            if got.error or not got.ok:
                problems.append(f"page {number}: {got.error or f'HTTP {got.status}'}")
                continue
            for item in dgu_items(got.text()):
                publisher = item["publisher"] or "unknown"
                if item["id"] in seen or per.get(publisher, 0) >= DGU_PER_PUBLISHER:
                    continue
                per[publisher] = per.get(publisher, 0) + 1
                seen[item["id"]] = item
    if problems and not seen:
        return finish(conn, "datagovuk", 0, 0, problems, "data.gov.uk search did not answer", now)
    at, new = stamp(moment), 0
    for item in seen.values():
        _, made = radar.put_signal(conn, "datagovuk", item["id"], "dataset", item["title"], url=item["url"],
                                   excerpt=item["description"],
                                   detail={"publisher": item["publisher"], "updated": item["updated"]},
                                   theme=item["publisher"], now=at)
        new += made
    return finish(conn, "datagovuk", len(seen), new, problems,
                  f"{len(seen)} recently updated datasets from {len(per)} publishers ({new} new)", now)


# ---------------------------------------------------------------------------------------------- App Store

ITUNES_SEARCH = "https://itunes.apple.com/search"
REVIEWS = "https://itunes.apple.com/gb/rss/customerreviews/id={id}/sortby=mostrecent/json"
APPSTORE_TERMS = ("bin collection", "school term dates", "parking", "council tax", "recycling", "meal planner",
                  "habit tracker", "budget planner")
APPSTORE_SETTING = "radar_appstore_terms"
APPS_PER_TERM = 3


def review_entries(data) -> list[dict]:
    """The 1 and 2 star reviews in a customer-review feed: title, a short excerpt and the rating (no author)."""
    entries = ((data or {}).get("feed") or {}).get("entry") if isinstance(data, dict) else None
    if isinstance(entries, dict):
        entries = [entries]
    out = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        try:
            rating = int(((e.get("im:rating") or {}).get("label")))
        except (TypeError, ValueError):
            continue
        if rating > 2:
            continue
        review_id = str((e.get("id") or {}).get("label") or "")
        out.append({"id": review_id, "rating": rating, "title": str((e.get("title") or {}).get("label") or ""),
                    "text": str((e.get("content") or {}).get("label") or "")})
    return out


def collect_appstore(conn, force: bool = False, now: datetime | None = None) -> str:
    """Rivals' 1 and 2 star reviews, but only while Apple's robots.txt allows the Search API and the review feed
    (today it disallows both)."""
    said = owed(conn, "appstore", force, now)
    if said:
        return said
    chosen = common.get_setting(conn, APPSTORE_SETTING, None)
    terms = [t for t in chosen if isinstance(t, str) and t.strip()] if isinstance(chosen, list) else \
        list(APPSTORE_TERMS)
    moment = now or datetime.now(timezone.utc)
    reviews, problems, apps = {}, [], {}
    with net.client(timeout=20.0) as http:
        robots = Robots(http)
        for probe in (ITUNES_SEARCH + "?" + urlencode({"term": terms[0] if terms else "app", "country": "gb",
                                                       "entity": "software"}), REVIEWS.format(id=1)):
            allowed, why = robots.allows(probe)
            if not allowed:
                return refused_or_failing(conn, "appstore", why, now)
        for term in terms:
            data, problem = get_json(http, robots, ITUNES_SEARCH + "?" + urlencode(
                {"term": term, "country": "gb", "entity": "software", "limit": APPS_PER_TERM}), f"“{term}”")
            pause()
            if problem:
                problems.append(problem)
                continue
            for app in (data.get("results") if isinstance(data, dict) else None) or []:
                if isinstance(app, dict) and app.get("trackId") and app["trackId"] not in apps:
                    apps[app["trackId"]] = {"name": app.get("trackName") or "", "url": app.get("trackViewUrl") or "",
                                            "rating": app.get("averageUserRating"),
                                            "ratings": app.get("userRatingCount"), "term": term}
        for app_id, app in apps.items():
            data, problem = get_json(http, robots, REVIEWS.format(id=int(app_id)), f"reviews of {app['name']}")
            pause()
            if problem:
                problems.append(problem)
                continue
            for review in review_entries(data):
                reviews[f"{app_id}:{review['id']}"] = {**review, "app": app, "app_id": app_id}
    if problems and not apps:
        return finish(conn, "appstore", 0, 0, problems, "the App Store did not answer", now)
    at, new = stamp(moment), 0
    for key, r in reviews.items():
        _, made = radar.put_signal(conn, "appstore", key, "review", f"{r['app']['name']}: {r['title']}",
                                   url=r["app"]["url"], excerpt=r["text"], count=r["rating"],
                                   detail={"app": r["app"]["name"], "app_rating": r["app"]["rating"],
                                           "app_ratings": r["app"]["ratings"], "rating": r["rating"],
                                           "term": r["app"]["term"]}, theme=r["app"]["term"], now=at)
        new += made
    return finish(conn, "appstore", len(reviews), new, problems,
                  f"{len(reviews)} one and two star reviews ({new} new) of {len(apps)} apps", now)


# ---------------------------------------------------------------------------------------------- Wikipedia

PAGEVIEWS = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
             "{article}/monthly/{start}/{end}")
WIKI_MONTHS = 24
REMEASURE_DAYS = 6
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")


def article_key(article: str) -> str:
    text = " ".join(str(article or "").replace("_", " ").split())
    return (text[:1].upper() + text[1:]).replace(" ", "_")


def month_span(today: date, months: int = WIKI_MONTHS) -> tuple[str, str]:
    """(first day of the month `months` complete months ago, last day of the last complete month), as YYYYMMDD00."""
    first_this = today.replace(day=1)
    end = first_this - timedelta(days=1)
    year, month = first_this.year, first_this.month - months
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1).strftime("%Y%m%d00"), end.strftime("%Y%m%d00")


def trend(items: list[dict], today: date) -> dict | None:
    """The interest trend from monthly views: the last three complete months against the same three a year before,
    and the calendar month the article peaks in (its average over the years seen, against the average month)."""
    months = []
    for item in items:
        stamp_text, views = str(item.get("timestamp") or ""), item.get("views")
        if len(stamp_text) >= 6 and isinstance(views, (int, float)):
            months.append((f"{stamp_text[:4]}-{stamp_text[4:6]}", int(views)))
    months.sort()
    if len(months) < 3:
        return None
    recent = sum(v for _, v in months[-3:])
    by_month = dict(months)
    year_ago = []
    for key, _ in months[-3:]:
        year, month = int(key[:4]), int(key[5:])
        year_ago.append(by_month.get(f"{year - 1}-{month:02d}"))
    earlier = sum(v for v in year_ago if v is not None) if all(v is not None for v in year_ago) else None
    per_calendar: dict[int, list[int]] = {}
    for key, views in months:
        per_calendar.setdefault(int(key[5:]), []).append(views)
    averages = {m: sum(v) / len(v) for m, v in per_calendar.items()}
    mean = sum(averages.values()) / len(averages) if averages else 0
    peak = max(averages, key=lambda m: (averages[m], -m)) if averages else None
    ahead = {(today.month - 1 + n) % 12 + 1 for n in range(0, 4)}
    return {"months": [[k, v] for k, v in months], "recent": recent, "year_ago": earlier,
            "yoy_pct": round((recent / earlier - 1) * 100, 1) if earlier else None,
            "peak_month": MONTH_NAMES[peak - 1] if peak else None,
            "peak_ratio": round(averages[peak] / mean, 2) if peak and mean else None,
            "peak_soon": bool(peak and peak in ahead and len(per_calendar) >= 12)}


def collect_wikipedia(conn, force: bool = False, now: datetime | None = None) -> str:
    """Each opportunity's Wikipedia article, measured once a week: views over 24 months, the change on a year ago
    and the month it peaks in."""
    moment = now or datetime.now(timezone.utc)
    rows = [r for r in db.rows(conn, "SELECT wiki_article FROM opportunities WHERE wiki_article != '' AND "
                                           "state IN ('open', 'watching', 'testing')")]
    articles = sorted({article_key(r["wiki_article"]) for r in rows if article_key(r["wiki_article"])})
    if not articles:
        radar.record_source(conn, "wikipedia", "connected", "no opportunity names a Wikipedia article yet", now=now)
        conn.commit()
        return "no opportunity names a Wikipedia article yet"
    fresh_after = stamp(moment - timedelta(days=REMEASURE_DAYS))
    measured = {r["key"]: r["last_seen"] for r in db.rows(conn, "SELECT key, last_seen FROM signals WHERE "
                                                                      "source = 'wikipedia'")}
    due = [a for a in articles if force or measured.get(a, "") < fresh_after]
    if not due:
        return f"every article was measured in the last {REMEASURE_DAYS} days ({len(articles)})"
    start, end = month_span(moment.date())
    found, new, problems, missing = 0, 0, [], []
    with net.client(timeout=20.0) as http:
        robots = Robots(http)
        for article in due:
            url = PAGEVIEWS.format(article=quote(article, safe=""), start=start, end=end)
            data, problem = get_json(http, robots, url, f"“{article}”")
            pause()
            if problem:
                if "robots.txt" in problem:
                    return refused_or_failing(conn, "wikipedia", problem, now)
                if problem.endswith("HTTP 404"):
                    missing.append(article)
                else:
                    problems.append(problem)
                continue
            measured_trend = trend((data or {}).get("items") or [] if isinstance(data, dict) else [], moment.date())
            if not measured_trend:
                missing.append(article)
                continue
            _, made = radar.put_signal(
                conn, "wikipedia", article, "trend", article.replace("_", " "),
                url=f"https://en.wikipedia.org/wiki/{quote(article)}", count=measured_trend["recent"],
                detail={"article": article.replace("_", " "), **measured_trend}, theme=article.replace("_", " "),
                now=stamp(moment))
            found += 1
            new += made
    summary = f"{found} of {len(due)} articles measured ({new} new)" + (
        f"; no views for {', '.join(a.replace('_', ' ') for a in missing[:5])} (no such article?)" if missing else "")
    return finish(conn, "wikipedia", found, new, problems, summary, now)


# ---------------------------------------------------------------------------------------------- registry

SOURCES = {"radar_gsc": collect_gsc, "radar_hn": collect_hn, "radar_reddit": collect_reddit,
           "radar_govuk": collect_govuk, "radar_datagovuk": collect_datagovuk, "radar_appstore": collect_appstore,
           "radar_wikipedia": collect_wikipedia}


def forced(name: str):
    """The Demand page's "Collect now": this week's collection again, recorded like any run."""
    fn = SOURCES[name]

    def collect(conn) -> str:
        return fn(conn, force=True)
    return collect
