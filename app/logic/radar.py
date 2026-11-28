"""The demand radar: signals of demand from the radar's sources, the opportunities the weekly radar pass makes of
them, and the score each one earns from its evidence.

Fit with existing projects contributes a small bonus to the score.

How it fits together
- The sources (app/collectors/radar.py, and the Keyword Planner CSV import in radar_import.py) write `signals`: one
  row per thing found, updated in place when it is found again. Titles, links, counts and short excerpts only; never
  a username, an author or contact details (`scrub` takes out anything that looks like one).
- Each Monday at 06:30 UTC the runner's portfolio pass (as Gaffer) reads GET /api/demand/signals?since=..., clusters
  them into opportunities (a named need, who has it, the evidence) and sends the week's set with
  PUT /api/demand/opportunities. The set is keyed by each opportunity's `key`, so sending it twice changes nothing,
  and an opportunity that was tested or dismissed is never put back.
- The score has six parts, each 0 to 5 with its evidence, or unknown (null) when nothing backs it; an unknown is
  shown as unknown and never guessed. Where the tracker has measured figures of its own they replace the pass's
  judgement for that part: Keyword Planner volume (demand) and top-of-page bid (money), and the Wikipedia trend or
  Keyword Planner's year-on-year change (growth).
- `score` is what the evidence proves (an unknown part adds nothing); `ceiling` is what it would be if every unknown
  part turned out 5. They rank by `expected`, the midpoint of the two, so an idea with few measurements is neither
  sunk by its unknowns nor lifted by them; ties go to the one with more of the four measured parts measured
  (`measured`, 0-4).
- Each week, every opportunity has a lane, `modify` (an existing live project serves the need: `target_project`)
  or `new` (a separate product), and each lane ranks on its own: the top 3 changes and the top 5 new ideas are the
  week's eight. Growth is the strongest of its measured sources (a dated GOV.UK deadline, Keyword Planner's year on
  year, the Wikipedia trend); none lowers another.
- The eight each week get a model panel (agent/panel.py) on "could this make GBP 500 a month within 6 months",
  attached with POST /api/demand/opportunities/{id}/panel, and a brief of what to build or change (radar_briefs.py).
- Test this, Dismiss (with a reason) and Watch are in radar_tests.py and here; Hand to <Site> in radar_briefs.py.
"""
import json
import math
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

from .. import config, db
from .agent import Refused
from .util import clean_host, get_setting, insert, set_setting, slugify, update

# ---------------------------------------------------------------------------------------------- the sources

GOOGLE_ADS = "Google Ads > Tools > Planning > Keyword Planner"
SOURCES = [
    {"name": "gsc", "collector": "radar_gsc", "label": "Own Search Console", "kind": "live",
     "what": "Queries shown often where our site ranks 5th or worse (or has no page at all), clustered into themes. "
             "Reads what the gsc collector stored; makes no request of its own.",
     "setup": "Connected through the gsc collector (GSC_SERVICE_ACCOUNT_JSON). Its weaker queries are kept from the "
              "first gsc run after this build."},
    {"name": "hn", "collector": "radar_hn", "label": "Hacker News", "kind": "live",
     "what": "\"Is there a tool\", \"I'd pay for\", \"wish there was\" and \"Ask HN: alternative\" threads from the "
             "last 7 days, through Algolia's public search API. (The product-matched threads with drafted replies are "
             "the separate list further down.)",
     "setup": ""},
    {"name": "reddit", "collector": "radar_reddit", "label": "Reddit", "kind": "live",
     "what": "Public search of a list of subreddits (UK households, small business, side projects, \"is there an "
             "app\").",
     "setup": "Not connected: reddit.com's robots.txt disallows every path for automated clients (User-agent: *, "
              "Disallow: /), so the radar does not read it; it checks again each week. What would connect it: "
              f"Reddit's Data API with an OAuth app registered under {config.OWNER_REF}'s Reddit account (reddit.com/prefs/apps, under "
              "Reddit's Data API Terms; commercial use needs Reddit's approval), then REDDIT_CLIENT_ID and "
              f"REDDIT_CLIENT_SECRET in the app's secrets. That is a sign-up, so it is {config.OWNER_REF}'s call."},
    {"name": "govuk", "collector": "radar_govuk", "label": "GOV.UK", "kind": "live",
     "what": "Recent announcements, consultations and guidance that create a deadline or a new obligation (\"from "
             "<date>\", \"new rules\", \"must\"), UK-wide, through the public search API.",
     "setup": ""},
    {"name": "datagovuk", "collector": "radar_datagovuk", "label": "data.gov.uk", "kind": "live",
     "what": "Datasets published or updated in the last week, as raw material for data-driven sites. Read from "
             "www.data.gov.uk's search (most recent first): the CKAN API now lives on ckan.publishing.service.gov.uk, "
             "whose robots.txt disallows automated clients.",
     "setup": ""},
    {"name": "appstore", "collector": "radar_appstore", "label": "App Store reviews", "kind": "live",
     "what": "1 and 2 star review themes of the apps that rank for a list of terms (what rivals fail at), through "
             "the iTunes Search API and the public customer-review feed.",
     "setup": "Not connected: itunes.apple.com's robots.txt disallows /search* and /*/rss/* (the Search API and the "
              "review feeds) for every automated client, and Apple's site terms forbid scraping the app pages, so the "
              "radar does not read them. It checks robots.txt again each week and starts by itself if Apple allows "
              f"it. What would connect it otherwise: a licensed app-review data provider (paid; {config.OWNER_REF}'s account)."},
    {"name": "wikipedia", "collector": "radar_wikipedia", "label": "Wikipedia pageviews", "kind": "live",
     "what": "The interest trend of each opportunity's Wikipedia article (24 months of views: the change on a year "
             "ago, and the month it peaks), through the Wikimedia pageviews API. Measures the growth part.",
     "setup": ""},
    {"name": "keyword_planner", "collector": "", "label": "Keyword Planner", "kind": "import",
     "what": "Search volume and cost per click for keywords, from a Keyword Planner CSV export uploaded on the Demand "
             "page (POST /api/demand/import). Measures the demand and money parts of the themes it matches.",
     "setup": f"In {GOOGLE_ADS}, use Discover new keywords (or Get search volume and forecasts), then Download "
              "keyword ideas as CSV and upload the file on the Demand page. API access comes later: it needs a "
              "Google Ads developer token."},
    {"name": "google_trends", "collector": "", "label": "Google Trends API", "kind": "pluggable",
     "what": "Search interest over time and rising queries for a theme.",
     "setup": "Not connected: the Google Trends API is in alpha and access is by application "
              f"(developers.google.com/search/apis/trends, with {config.OWNER_REF}'s Google account). When it is granted, add "
              "GOOGLE_TRENDS_API_KEY to the app's secrets."},
    {"name": "serpapi", "collector": "", "label": "SerpApi", "kind": "pluggable",
     "what": "Google autocomplete, People also ask and the results that rank now (how weak they are).",
     "setup": f"Not connected: needs a paid SerpApi key (serpapi.com, {config.OWNER_REF}'s account and card). Then add SERPAPI_KEY to "
              "the app's secrets."},
    {"name": "dataforseo", "collector": "", "label": "DataForSEO", "kind": "pluggable",
     "what": "Search volumes, autocomplete, People also ask and the weakness of what ranks now, by API.",
     "setup": f"Not connected: needs a paid DataForSEO account (dataforseo.com, pay as you go; {config.OWNER_REF}'s account and "
              "card). Then add DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD to the app's secrets."},
    {"name": "producthunt", "collector": "", "label": "Product Hunt", "kind": "pluggable",
     "what": "New launches and what people ask for in their comments.",
     "setup": f"Not connected: the Product Hunt API needs a developer token from an application made under {config.OWNER_REF}'s "
              "account (producthunt.com/v2/oauth/applications); its terms ask before commercial use. Then add "
              "PRODUCTHUNT_TOKEN to the app's secrets."},
]
SOURCE_NAMES = tuple(s["name"] for s in SOURCES)
STATE_KEY = "radar_sources"
IMPORTS_KEY = "radar_imports"

# ---------------------------------------------------------------------------------------------- the score

# part -> (label, weight). Fit is a bonus: the owner builds things "quite separate from what we do" too.
PARTS = {
    "demand": ("Demand volume", 3),
    "growth": ("Growth or seasonal window", 2),
    "money": ("Money signal (cost per click, B2B, \"I'd pay\")", 3),
    "weakness": ("Weakness of what ranks now", 2),
    "test_cost": ("Test cost (5 = a landing page and a search ad can test it)", 2),
    "fit": (f"Fit with {config.OWNER_REF}'s data or audiences (a small bonus)", 1),
}
OPEN_STATES = ("open", "watching")
DECIDED = ("testing", "handed", "dismissed", "passed", "killed")       # never put back by a later pass
STATES = OPEN_STATES + DECIDED
MAX_EVIDENCE = 20
MAX_KEYWORDS = 30
MAX_SEED_KEYWORDS = 200       # GET /api/demand/keywords.csv: for pasting into Keyword Planner

# The two lanes, each ranked on its own: the week's eight are the top 3 changes and the top 5 new ideas.
LANES = ("modify", "new")
LANE_TOP = {"modify": 3, "new": 5}
LANE_LABELS = {"modify": "Change what we have", "new": "Build something new"}
MEASURED_PARTS = ("demand", "growth", "money", "weakness")     # the parts a signal can measure (`measured` 0-4)
CONFIDENCE = {0: "low", 1: "low", 2: "medium", 3: "medium", 4: "high"}

EXCERPT = 300
WIKI_ARTICLE = re.compile(r"^[^#<>\[\]{}|\n]{1,200}$")

# Anything that looks like a person: taken out of every title and excerpt before it is stored.
PERSONAL = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"(?<![\w/@])@[A-Za-z0-9_]{2,30}\b"), "[handle]"),
    (re.compile(r"(?<![\w])/?u/[A-Za-z0-9_-]{3,30}\b"), "[user]"),
    (re.compile(r"(?:\+44\s?|\b0)\d(?:[\s-]?\d){8,9}\b"), "[number]"),
)
PERSONAL_KEYS = {"author", "user", "username", "user_name", "reviewer", "reviewer_name", "reviewername", "email",
                 "by", "handle", "name_of_reviewer"}


def week_of(moment: datetime | None = None) -> str:
    """The Monday (UTC) of the week `moment` falls in, as YYYY-MM-DD."""
    moment = moment or datetime.now(timezone.utc)
    return (moment - timedelta(days=moment.weekday())).strftime("%Y-%m-%d")


def scrub(text, limit: int = EXCERPT) -> str:
    """One line of plain text with anything that looks like a person taken out, at most `limit` characters."""
    value = " ".join(str(text or "").split())
    for pattern, replacement in PERSONAL:
        value = pattern.sub(replacement, value)
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def clean_detail(detail) -> dict:
    """Figures and labels only: keys that name a person are dropped, at any depth, and text is scrubbed."""
    if isinstance(detail, dict):
        return {str(k): clean_detail(v) for k, v in detail.items() if str(k).lower() not in PERSONAL_KEYS}
    if isinstance(detail, list):
        return [clean_detail(v) for v in detail[:50]]
    if isinstance(detail, str):
        return scrub(detail, 200)
    if isinstance(detail, float) and not math.isfinite(detail):
        return None
    return detail


def loaded(text, default):
    try:
        found = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return found if isinstance(found, type(default)) else default


def safe_url(url) -> str:
    text = str(url or "").strip()
    return text[:600] if re.match(r"^https?://[^\s]+$", text, re.I) else ""


# ---------------------------------------------------------------------------------------------- signals

def put_signal(conn: sqlite3.Connection, source: str, key: str, kind: str, title: str, url: str = "",
               excerpt: str = "", count=None, detail: dict | None = None, theme: str = "",
               now: str | None = None) -> tuple[int, bool]:
    """Store one signal, or refresh it when the source found it before: (id, new)."""
    now = now or db.now()
    values = {"kind": kind, "title": scrub(title, 200) or "(untitled)", "url": safe_url(url),
              "excerpt": scrub(excerpt), "count": float(count) if isinstance(count, (int, float)) and
              not isinstance(count, bool) and math.isfinite(count) else None,
              "detail": json.dumps(clean_detail(detail or {}), sort_keys=True), "theme": scrub(theme, 120),
              "last_seen": now}
    found = db.row(conn, "SELECT id FROM signals WHERE source = ? AND key = ?", (source, key[:300]))
    if found:
        update(conn, "signals", found["id"], values)
        return found["id"], False
    return insert(conn, "signals", {"source": source, "key": key[:300], "first_seen": now, **values}), True


def signal_out(row: dict) -> dict:
    return {"id": row["id"], "source": row["source"], "kind": row["kind"], "title": row["title"], "url": row["url"],
            "excerpt": row["excerpt"], "count": row["count"], "detail": loaded(row["detail"], {}),
            "theme": row["theme"], "first_seen": row["first_seen"], "last_seen": row["last_seen"]}


def signals(conn: sqlite3.Connection, since: str | None = None, source: str | None = None,
            limit: int = 500) -> list[dict]:
    """Signals seen (found or found again) since `since`: at most `limit` from each source (so one large source, a
    Keyword Planner import of thousands of rows, never hides the sources after it), the biggest counts first."""
    rows = db.rows(conn, """SELECT * FROM (
                                SELECT s.*, ROW_NUMBER() OVER (PARTITION BY source
                                                               ORDER BY COALESCE(count, -1) DESC, id DESC) AS place
                                FROM signals s WHERE (:since IS NULL OR last_seen >= :since)
                                AND (:source IS NULL OR source = :source))
                            WHERE place <= :limit ORDER BY source, place""",
                   {"since": since, "source": source, "limit": limit})
    return [signal_out(r) for r in rows]


def signal_counts(conn: sqlite3.Connection, since: str | None = None) -> dict:
    return {r["source"]: r["n"] for r in db.rows(conn, """SELECT source, COUNT(*) AS n FROM signals
                                                         WHERE (:since IS NULL OR last_seen >= :since)
                                                         GROUP BY source""", {"since": since})}


# ---------------------------------------------------------------------------------------------- source state

def source_states(conn: sqlite3.Connection) -> dict:
    found = get_setting(conn, STATE_KEY, {}) or {}
    return found if isinstance(found, dict) else {}


def record_source(conn: sqlite3.Connection, name: str, status: str, summary: str, *, signals_found: int = 0,
                  why: str = "", week: str | None = None, now: datetime | None = None) -> dict:
    """What a source's last collection found. status: connected | not_connected | failing."""
    now = now or datetime.now(timezone.utc)
    states = source_states(conn)
    entry = {"status": status, "summary": summary[:500], "signals": signals_found, "why": why[:500],
             "week": week or week_of(now), "collected_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    states[name] = entry
    set_setting(conn, STATE_KEY, states)
    return entry


def collected_this_week(conn: sqlite3.Connection, name: str, now: datetime | None = None) -> dict | None:
    """This week's finished collection of a source, or None when it is still owed."""
    entry = source_states(conn).get(name)
    if isinstance(entry, dict) and entry.get("week") == week_of(now) and entry.get("status") != "failing":
        return entry
    return None


def sources_view(conn: sqlite3.Connection) -> list[dict]:
    """Every source with its status: connected, not connected (with the exact setup step) or failing, and what
    its last collection found. A source that has never run is "not run yet"."""
    states = source_states(conn)
    last = {r["collector"]: r for r in db.rows(conn, """
        SELECT cr.* FROM collector_runs cr JOIN (SELECT collector, MAX(id) AS id FROM collector_runs
        WHERE collector LIKE 'radar_%' GROUP BY collector) newest ON newest.id = cr.id""")}
    counts = signal_counts(conn, (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    imports = get_setting(conn, IMPORTS_KEY, []) or []
    out = []
    for source in SOURCES:
        entry = states.get(source["name"]) if isinstance(states.get(source["name"]), dict) else None
        run = last.get(source["collector"]) if source["collector"] else None
        if source["kind"] == "pluggable":
            status = "not_connected"
        elif source["kind"] == "import":
            status = "connected" if imports else "not_connected"
        elif run and run["ok"] == 0:
            status = "failing"
        elif entry:
            status = entry["status"]
        else:
            status = "not_run"
        shown_setup = source["setup"] if status in ("not_connected", "failing", "not_run") or source["kind"] == \
            "import" else ""
        out.append({**{k: source[k] for k in ("name", "collector", "label", "kind", "what")},
                    "status": status, "setup": shown_setup,
                    "why": (run["error"] if run and run["ok"] == 0 else (entry or {}).get("why", "")),
                    "summary": (entry or {}).get("summary", ""), "collected_at": (entry or {}).get("collected_at"),
                    "week": (entry or {}).get("week"), "signals_week": counts.get(source["name"], 0),
                    "last_import": imports[0] if source["kind"] == "import" and imports else None})
    return out


# ---------------------------------------------------------------------------------------------- Search Console themes

STOP = {"the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "my", "near", "me", "is", "are", "it", "be",
        "what", "when", "where", "which", "how", "do", "does", "can", "will", "there", "i", "you", "your", "we", "our",
        "uk", "www", "com", "co", "by", "with", "at", "from", "this", "that", "get"}
MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
WEAK_POSITION = 5.0           # "ranks 5th or worse"
NO_PAGE_POSITION = 20.0       # beyond the second page: as good as no page for it
MIN_IMPRESSIONS = 30          # a query shown fewer times than this in 30 days is noise
MIN_THEME_QUERIES = 2
MAX_THEMES = 25


def tokens(query: str) -> list[str]:
    """A search query's words without stop words, years, months or bare numbers."""
    words = re.findall(r"[a-z0-9']+", str(query or "").lower())
    return [w.strip("'") for w in words
            if w.strip("'") and w.strip("'") not in STOP and w not in MONTHS and not w.isdigit()]


def grams(words: list[str]) -> list[str]:
    return [" ".join(words[i:i + n]) for n in (3, 2) for i in range(len(words) - n + 1)]


def cluster_queries(rows: list[dict], min_queries: int = MIN_THEME_QUERIES, limit: int = MAX_THEMES) -> list[dict]:
    """Search Console query rows ({"query", "impressions", "clicks", "position"}) as themes.

    A theme is the longest run of two or three words that at least `min_queries` of the queries share (place names
    and years fall away because they are not shared): "darlington garden waste collection dates 2026" and "leeds
    garden waste collection" are both "garden waste collection". A query that shares nothing stays a theme of its
    own. Returns [{"theme", "queries", "impressions", "clicks", "position", "examples"}], most impressions first;
    position is weighted by impressions."""
    rows = [r for r in rows if isinstance(r, dict) and str(r.get("query") or "").strip()]
    seen: dict[str, set] = {}
    shown: dict[str, float] = {}
    words_of = {}
    for at, r in enumerate(rows):
        words_of[at] = tokens(r["query"])
        for gram in set(grams(words_of[at])):
            seen.setdefault(gram, set()).add(at)
            shown[gram] = shown.get(gram, 0.0) + float(r.get("impressions") or 0)
    themes: dict[str, list[int]] = {}
    for at, r in enumerate(rows):
        shared = [g for g in set(grams(words_of[at])) if len(seen[g]) >= min_queries]
        if shared:
            theme = max(shared, key=lambda g: (len(g.split()), len(seen[g]), shown[g], g))
        else:
            theme = " ".join(words_of[at]) or str(r["query"]).strip().lower()
        themes.setdefault(theme, []).append(at)
    out = []
    for theme, members in themes.items():
        group = [rows[i] for i in members]
        impressions = sum(int(r.get("impressions") or 0) for r in group)
        weighted = sum(float(r.get("position") or 0) * int(r.get("impressions") or 0) for r in group)
        best = sorted(group, key=lambda r: (-int(r.get("impressions") or 0), str(r["query"])))
        out.append({"theme": theme, "queries": len(group), "impressions": impressions,
                    "clicks": sum(int(r.get("clicks") or 0) for r in group),
                    "position": round(weighted / impressions, 1) if impressions else None,
                    "examples": [str(r["query"]) for r in best[:3]]})
    out.sort(key=lambda t: (-t["impressions"], t["theme"]))
    return out[:limit]


# ---------------------------------------------------------------------------------------------- the score

def clean_parts(raw) -> tuple[dict, list[str]]:
    """{part: {"value": 0-5 or None, "evidence"}} from what the pass sent, and the problems with it."""
    problems, out = [], {}
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return {}, ["parts: an object of part -> {value, evidence}"]
    for name, given in raw.items():
        if name not in PARTS:
            problems.append(f"parts.{name}: not a part (use {', '.join(PARTS)})")
            continue
        if isinstance(given, (int, float)) and not isinstance(given, bool) or given is None:
            given = {"value": given}
        if not isinstance(given, dict):
            problems.append(f"parts.{name}: {{\"value\": 0-5 or null, \"evidence\": \"...\"}}")
            continue
        value = given.get("value")
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not 0 <= value <= 5 or not math.isfinite(value)):
            problems.append(f"parts.{name}.value: 0 to 5, or null when nothing backs it")
            continue
        evidence = scrub(given.get("evidence") or "", 500)
        if value is not None and not evidence:
            problems.append(f"parts.{name}.evidence: a value needs its evidence (null the value when there is none)")
            continue
        out[name] = {"value": None if value is None else round(float(value), 1), "evidence": evidence}
    return out, problems


def score(parts: dict) -> dict:
    """{"score", "ceiling", "known", "unknown"}: out of 100, weighted. An unknown part adds nothing to `score` and
    the most it could to `ceiling`; it is never filled in."""
    total = sum(weight * 5 for _, weight in PARTS.values())
    got = could = 0.0
    known, unknown = [], []
    for name, (_, weight) in PARTS.items():
        value = (parts.get(name) or {}).get("value")
        if value is None:
            unknown.append(name)
            could += weight * 5
        else:
            known.append(name)
            got += weight * value
            could += weight * value
    return {"score": round(got / total * 100), "ceiling": round(could / total * 100), "known": known,
            "unknown": unknown}


def step(value: float, steps: list[tuple[float, int]]) -> int:
    """The level of the highest step `value` reaches."""
    level = 0
    for threshold, at in steps:
        if value >= threshold:
            level = at
    return level


VOLUME_STEPS = [(50, 1), (500, 2), (2000, 3), (10000, 4), (50000, 5)]          # searches a month
BID_STEPS = [(0.01, 1), (0.5, 2), (1.0, 3), (2.0, 4), (4.0, 5)]                  # top-of-page bid, high end, GBP
GROWTH_STEPS = [(-1e9, 0), (-30, 1), (-10, 2), (5, 3), (20, 4), (50, 5)]         # % change on a year ago


def phrases_of(opportunity: dict) -> list[list[str]]:
    """The opportunity's keywords (and name) as word lists, for matching keyword rows."""
    found = []
    for phrase in [opportunity.get("name") or ""] + list(opportunity.get("keywords") or []):
        words = tokens(phrase)
        if words and words not in found:
            found.append(words)
    return found


def matching_keywords(opportunity: dict, keyword_rows: list[dict]) -> list[dict]:
    """Keyword Planner rows whose words include every word of one of the opportunity's phrases."""
    phrases = phrases_of(opportunity)
    out = []
    for row in keyword_rows:
        words = set(tokens(row["title"]))
        if any(set(p) <= words for p in phrases):
            out.append(row)
    return out


MONTH_NUMBERS = {name: number for number, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"), start=1)}
# A dated deadline in a GOV.UK signal: days ahead -> growth. 0-6 months 5, 6-12 months 4, 12-24 months 3; a past date
# or one further out gives no window.
DEADLINE_STEPS = ((183, 5), (365, 4), (730, 3))


def deadline_day(text) -> date | None:
    """"1 April 2027" or "April 2027" (the first of that month) as a date; None when it cannot be read."""
    found = re.fullmatch(r"\s*(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([A-Za-z]+)\s+(\d{4})\s*", str(text or ""))
    if not found or found.group(2).lower() not in MONTH_NUMBERS:
        return None
    try:
        return date(int(found.group(3)), MONTH_NUMBERS[found.group(2).lower()], int(found.group(1) or 1))
    except ValueError:
        return None


def months_ahead(days: int) -> str:
    months = round(days / 30.44)
    return "this month" if months < 1 else f"{months} month{'s' if months != 1 else ''} ahead"


def deadline_growth(behind: list[dict], today: str | None = None) -> dict | None:
    """The growth part from the nearest dated rule among the GOV.UK signals behind an opportunity (their
    `date_mentioned`), or None when none has a date from today to 24 months ahead."""
    today_day = date.fromisoformat(today or db.today())
    best = None
    for signal in behind:
        if signal.get("source") != "govuk":
            continue
        when = deadline_day((signal.get("detail") or {}).get("date_mentioned"))
        if when is None:
            continue
        ahead = (when - today_day).days
        value = next((at for limit, at in DEADLINE_STEPS if 0 <= ahead <= limit), None)
        if value is None or (best and (value, -ahead) <= (best["value"], -best["days_ahead"])):
            continue
        best = {"value": value, "source": "govuk", "days_ahead": ahead, "signal_id": signal.get("id"),
                "evidence": f"GOV.UK \"{scrub(signal.get('title'), 120)}\": a dated rule on "
                            f"{when.day} {when.strftime('%B %Y')}, {months_ahead(ahead)}"}
    return best


def keyword_growth(matched: list[dict]) -> dict | None:
    changes = [r["detail"].get("yoy_pct") for r in matched if isinstance(r["detail"].get("yoy_pct"), (int, float))]
    if not changes:
        return None
    weights = [r["detail"].get("searches_low") or 0 for r in matched
               if isinstance(r["detail"].get("yoy_pct"), (int, float))]
    change = (sum(c * w for c, w in zip(changes, weights)) / sum(weights)) if sum(weights) else \
        sum(changes) / len(changes)
    return {"value": step(change, GROWTH_STEPS), "source": "keyword_planner",
            "evidence": f"Keyword Planner: searches {change:+.0f}% on a year ago"}


def wiki_growth(wiki: dict | None) -> dict | None:
    if not (wiki and isinstance(wiki.get("yoy_pct"), (int, float))):
        return None
    value = step(wiki["yoy_pct"], GROWTH_STEPS)
    window = ""
    if wiki.get("peak_month") and wiki.get("peak_ratio") and wiki["peak_ratio"] >= 1.3:
        window = f"; peaks in {wiki['peak_month']} ({wiki['peak_ratio']:.1f}x its average month)"
        if wiki.get("peak_soon"):
            value = min(5, value + 1)
            window += ", now or within the next three months"
    return {"value": value, "source": "wikipedia",
            "evidence": f"Wikipedia \"{wiki['article']}\": {wiki['recent']:,.0f} views in the last three months, "
                        f"{wiki['yoy_pct']:+.0f}% on a year ago{window}"}


GROWTH_ORDER = ("govuk", "keyword_planner", "wikipedia")      # on a tie, the first named wins


def measured_parts(opportunity: dict, keyword_rows: list[dict], wiki: dict | None,
                   deadline: dict | None = None) -> dict:
    """The parts the tracker measured itself: {part: {"value", "evidence", "source"}}. Growth is the strongest of its
    measured sources (a dated GOV.UK deadline, Keyword Planner's year on year, the Wikipedia trend and its seasonal
    peak), each kept in `sources`: none lowers another."""
    out = {}
    matched = matching_keywords(opportunity, keyword_rows)
    if matched:
        lows = [r["detail"].get("searches_low") for r in matched if isinstance(r["detail"].get("searches_low"),
                                                                                (int, float))]
        if lows:
            volume = sum(lows)
            ranged = any(r["detail"].get("searches_high") not in (None, r["detail"].get("searches_low"))
                         for r in matched)
            out["demand"] = {"value": step(volume, VOLUME_STEPS), "source": "keyword_planner",
                             "evidence": f"Keyword Planner: {volume:,.0f} searches a month"
                                         f"{' at least (the export gave ranges)' if ranged else ''} across "
                                         f"{len(matched)} matching keyword{'s' if len(matched) != 1 else ''}"}
        bids = [r["detail"].get("bid_high") for r in matched if isinstance(r["detail"].get("bid_high"), (int, float))
                and r["detail"].get("bid_high") > 0]
        if bids:
            currency = next((r["detail"].get("currency") for r in matched if r["detail"].get("currency")), "GBP")
            top_bid = max(bids)
            value = step(top_bid, BID_STEPS) if currency == "GBP" else None
            if value is not None:
                out["money"] = {"value": value, "source": "keyword_planner",
                                "evidence": f"Keyword Planner: top-of-page bid up to £{top_bid:,.2f} a click"}
    growth = [found for found in (deadline, keyword_growth(matched), wiki_growth(wiki)) if found]
    if growth:
        sources = [{k: g[k] for k in ("source", "value", "evidence")} for g in growth]
        best = max(growth, key=lambda g: (g["value"], -GROWTH_ORDER.index(g["source"])))
        out["growth"] = {"value": best["value"], "source": best["source"], "evidence": best["evidence"],
                         "sources": sources}
    return out


def merged_parts(said: dict, measured: dict) -> dict:
    """Each part as shown: the measured figure where there is one (keeping what the pass said beside it, and every
    measured source of growth in `sources`), else what the pass said, else unknown. Growth is the strongest of its
    sources and none lowers another, the pass's own reasoned value among them (`radar` in `sources`): a weaker
    measure, such as a falling Wikipedia trend, never lowers a window the pass read in the signals."""
    out = {}
    for name, (label, weight) in PARTS.items():
        given = said.get(name) or {"value": None, "evidence": ""}
        found = measured.get(name)
        if name == "growth" and found and given.get("value") is not None and given["value"] > found["value"]:
            out[name] = {"label": label, "weight": weight, "value": given["value"],
                         "evidence": given.get("evidence") or "", "measured": None, "said": None,
                         "sources": [{"source": "radar", "value": given["value"],
                                      "evidence": given.get("evidence") or ""}, *(found.get("sources") or [])]}
        elif name in measured:
            out[name] = {"label": label, "weight": weight, "value": measured[name]["value"],
                         "evidence": measured[name]["evidence"], "measured": measured[name]["source"],
                         "said": given if given.get("value") is not None or given.get("evidence") else None}
            if measured[name].get("sources"):
                out[name]["sources"] = measured[name]["sources"]
        else:
            out[name] = {"label": label, "weight": weight, "value": given.get("value"),
                         "evidence": given.get("evidence") or "", "measured": None, "said": None}
    return out


def expected(scored: dict) -> int:
    """The ranking figure: the midpoint of what the evidence proves (`score`) and what it could reach (`ceiling`)."""
    return round((scored["score"] + scored["ceiling"]) / 2)


def measured_count(parts: dict) -> int:
    """How many of the four measured parts (demand, growth, money, weakness) have a measurement."""
    return sum(1 for name in MEASURED_PARTS if (parts.get(name) or {}).get("value") is not None)


# ---------------------------------------------------------------------------------------------- opportunities

KEY_CHARS = 63               # a key names its panel (demand:<key>), and the runner's panel subject allows 63


def opportunity_key(value) -> str:
    return slugify(str(value or ""))[:KEY_CHARS].strip("-")


def by_id(conn: sqlite3.Connection, opportunity_id: int) -> dict | None:
    return db.row(conn, "SELECT * FROM opportunities WHERE id = ?", (opportunity_id,))


def clean_evidence(raw) -> list[dict]:
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            item = {"title": item, "url": item}
        if not isinstance(item, dict):
            continue
        url = safe_url(item.get("url"))
        title = scrub(item.get("title") or url, 200)
        if title and not any(e["url"] == url and e["title"] == title for e in out):
            out.append({"title": title, "url": url})
    return out[:MAX_EVIDENCE]


# ---------------------------------------------------------------------------------------------- lanes

def hosts_to_projects(conn: sqlite3.Connection) -> dict:
    """host -> the project it belongs to ({"id", "slug", "name", "status"})."""
    return {r["host"]: r for r in db.rows(conn, """SELECT ph.host, p.id, p.slug, p.name, p.status FROM project_hosts ph
                                                    JOIN projects p ON p.id = ph.project_id""")}


def signal_host(signal: dict) -> str | None:
    """The site a Search Console signal is about: its detail's host, else its theme, else its link's host."""
    detail = signal.get("detail") if isinstance(signal.get("detail"), dict) else loaded(signal.get("detail"), {})
    for value in (detail.get("host"), signal.get("theme"), signal.get("url")):
        if isinstance(value, str) and value.strip():
            host = clean_host(value.strip().removeprefix("sc-domain:"))
            if host:
                return host
    return None


def default_lane(behind: list[dict], hosts: dict) -> tuple[str, str]:
    """('modify', slug) when every Search Console signal behind it comes from the hosts of one live project;
    ('new', '') otherwise (no Search Console signal, several projects, or a project that is not live)."""
    gsc = [s for s in behind if s.get("source") == "gsc"]
    owners = [hosts.get(signal_host(s) or "") for s in gsc]
    if not gsc or any(o is None for o in owners) or len({o["slug"] for o in owners}) != 1:
        return "new", ""
    return ("modify", owners[0]["slug"]) if owners[0]["status"] == "live" else ("new", "")


def check_lane(conn: sqlite3.Connection, lane: str, target: str, behind: list[dict], hosts: dict,
               where: str) -> tuple[str, str, list[str]]:
    """The lane and target project the pass sent, checked: (lane, target slug, problems). Left out, the tracker's
    default (`default_lane`); a target project alone means modify; modify needs a live project."""
    lane, target = (lane or "").strip().lower(), slugify(target or "")
    if lane not in ("",) + LANES:
        return "", "", [f"{where}.lane: modify, new, or left out for the tracker's default"]
    if lane == "new":
        return "new", "", []
    if not lane and not target:
        found_lane, found_target = default_lane(behind, hosts)
        return found_lane, found_target, []
    target = target or default_lane(behind, hosts)[1]
    if not target:
        return "", "", [f"{where}.target_project: a modify opportunity names the live project it changes (its slug)"]
    project = db.row(conn, "SELECT slug, status FROM projects WHERE slug = ?", (target,))
    if not project:
        return "", "", [f"{where}.target_project: no project with the slug '{target}'"]
    if project["status"] != "live":
        shown = "archived" if project["status"] == "retired" else project["status"]
        return "", "", [f"{where}.target_project: '{target}' is {shown}: only a live project is changed "
                        "(send lane new for a separate product)"]
    return "modify", target, []


def put_opportunities(conn: sqlite3.Connection, items: list[dict], week: str | None = None,
                      run_id: int | None = None, author: str = "agent") -> dict:
    """The radar pass's weekly set. Each is matched on its key: a new key is added, a known one is brought up to date
    (its state, Watch included, stays as it is). One already tested, handed or dismissed is skipped, and so is a new
    key whose name is the same as one of those. Sending the same set again changes nothing. Each item's lane and
    target project are checked (check_lane), or defaulted when left out."""
    week = week or week_of()
    problems = []
    wanted = sorted({v for i in items for v in (i.get("signal_ids") or [])
                     if isinstance(v, int) and not isinstance(v, bool)})
    known = {r["id"]: r for r in db.rows(
        conn, f"SELECT id, source, theme, url, detail FROM signals WHERE id IN ({','.join('?' * len(wanted))})",
        tuple(wanted))} if wanted else {}
    hosts = hosts_to_projects(conn)
    lanes = []
    for at, item in enumerate(items):
        _, part_problems = clean_parts(item.get("parts"))
        problems += [f"opportunities[{at}].{p}" for p in part_problems]
        if not opportunity_key(item.get("key") or item.get("name")):
            problems.append(f"opportunities[{at}].key: letters or digits to make a key from")
        article = str(item.get("wiki_article") or "").strip()
        if article and not WIKI_ARTICLE.fullmatch(article):
            problems.append(f"opportunities[{at}].wiki_article: an article title like \"Waste collection\"")
        behind = [known[v] for v in item.get("signal_ids") or [] if isinstance(v, int) and v in known]
        lane, target, lane_problems = check_lane(conn, item.get("lane") or "", item.get("target_project") or "",
                                                 behind, hosts, f"opportunities[{at}]")
        lanes.append((lane, target))
        problems += lane_problems
    keys = [opportunity_key(i.get("key") or i.get("name")) for i in items]
    repeated = sorted({k for k in keys if k and keys.count(k) > 1})
    if repeated:
        problems.append(f"opportunities: each key once (repeated: {', '.join(repeated)})")
    if problems:
        raise Refused(422, "; ".join(problems))
    decided_names = {opportunity_key(r["name"]): r for r in db.rows(
        conn, f"SELECT id, key, name, state FROM opportunities WHERE state IN ({','.join('?' * len(DECIDED))})",
        DECIDED)}
    now = db.now()
    created, updated, unchanged, skipped, unknown_signals, put = 0, 0, 0, [], set(), []
    for rank, (item, key, (lane, target)) in enumerate(zip(items, keys, lanes), start=1):
        parts, _ = clean_parts(item.get("parts"))
        ids = []
        for value in item.get("signal_ids") or []:
            if isinstance(value, int) and not isinstance(value, bool) and value in known:
                ids.append(value)
            else:
                unknown_signals.add(str(value))
        values = {"name": scrub(item.get("name") or key, 200), "who": scrub(item.get("who"), 300),
                  "summary": scrub(item.get("summary"), 1000), "why_now": scrub(item.get("why_now"), 500),
                  "keywords": json.dumps([scrub(k, 80) for k in (item.get("keywords") or []) if
                                          isinstance(k, str) and k.strip()][:MAX_KEYWORDS]),
                  "wiki_article": str(item.get("wiki_article") or "").strip()[:200],
                  "evidence": json.dumps(clean_evidence(item.get("evidence"))),
                  "signal_ids": json.dumps(sorted(set(ids))), "parts": json.dumps(parts, sort_keys=True),
                  "week": week, "rank": rank, "lane": lane, "target_project": target}
        existing = db.row(conn, "SELECT * FROM opportunities WHERE key = ?", (key,))
        twin = decided_names.get(opportunity_key(values["name"]))
        if existing and existing["state"] in DECIDED:
            skipped.append({"key": key, "id": existing["id"], "state": existing["state"],
                            "why": f"already {existing['state']}: an opportunity is never put back once tested, "
                                   f"handed or dismissed ({config.OWNER_REF} can reopen a dismissed one)"})
            continue
        if not existing and twin:
            skipped.append({"key": key, "id": twin["id"], "state": twin["state"],
                            "why": f"the same need as \"{twin['name']}\" ({twin['key']}), already {twin['state']}"})
            continue
        if existing:
            if all(str(existing[k]) == str(v) for k, v in values.items()):
                unchanged += 1
            else:
                update(conn, "opportunities", existing["id"], {**values, "run_id": run_id, "updated_at": now})
                updated += 1
            put.append(existing["id"])
        else:
            put.append(insert(conn, "opportunities", {"key": key, **values, "state": "open", "author": author,
                                                      "run_id": run_id, "first_seen": now, "updated_at": now}))
            created += 1
    return {"week": week, "ids": put, "created": created, "updated": updated, "unchanged": unchanged,
            "skipped": skipped, "unknown_signal_ids": sorted(unknown_signals)}


def keyword_rows(conn: sqlite3.Connection) -> list[dict]:
    return signals(conn, source="keyword_planner", limit=20000)


def wiki_trends(conn: sqlite3.Connection) -> dict:
    """article (lowercase) -> its measured trend (the wikipedia source's signal detail)."""
    out = {}
    for s in signals(conn, source="wikipedia", limit=5000):
        detail = s["detail"]
        if isinstance(detail.get("article"), str):
            out[detail["article"].replace("_", " ").lower()] = detail
    return out


class Context:
    """What every opportunity on a page is shown with, read once: Keyword Planner rows, Wikipedia trends, the newest
    test and brief of each, which project each host belongs to, the projects' owners, and today."""

    def __init__(self, conn: sqlite3.Connection, today: str | None = None):
        from . import radar_briefs, radar_tests
        self.today = today or db.today()
        self.keywords = keyword_rows(conn)
        self.wiki = wiki_trends(conn)
        self.tests = radar_tests.newest_by_opportunity(conn)
        self.briefs = radar_briefs.newest_by_opportunity(conn)
        self.hosts = hosts_to_projects(conn)
        self.projects = {r["slug"]: r for r in db.rows(
            conn, """SELECT p.id, p.slug, p.name, p.status, p.url, p.agent_mode, p.local_path,
                            COALESCE(o.owner_enabled, 0) AS owner_enabled, COALESCE(o.level, 1) AS level
                     FROM projects p LEFT JOIN owners o ON o.project_id = p.id""")}


def target_of(context: Context, slug: str) -> dict | None:
    """The project a modify opportunity changes, with its owner: Hand to <Site> gives the task to Gaffer · <Site>
    when the owner is on, else to the owner."""
    from . import identity
    project = context.projects.get(slug) if slug else None
    if not project:
        return None
    owner_on = bool(project["owner_enabled"]) and project["agent_mode"] != "off"
    return {"slug": project["slug"], "name": project["name"], "status": project["status"], "url": project["url"],
            "owner_on": owner_on, "level": project["level"] if owner_on else None,
            "agent_name": identity.for_site(project["name"]) if owner_on else None,
            "hand_to": identity.for_site(project["name"]) if owner_on else f"{config.OWNER_NAME} (no owner on)"}


def lane_of(row: dict, behind: list[dict], hosts: dict) -> tuple[str, str]:
    """The stored lane and target, or the tracker's default for one stored before lanes (part 1)."""
    if row.get("lane") in LANES:
        return row["lane"], row.get("target_project") or ""
    return default_lane(behind, hosts)


def behind_of(conn: sqlite3.Connection, row: dict) -> list[dict]:
    """The signals behind an opportunity, with their figures."""
    signal_ids = loaded(row["signal_ids"], [])
    if not signal_ids:
        return []
    found = db.rows(conn, f"SELECT id, source, title, url, excerpt, theme, count, detail FROM signals "
                          f"WHERE id IN ({','.join('?' * len(signal_ids))}) ORDER BY id", tuple(signal_ids))
    for signal in found:
        signal["detail"] = loaded(signal["detail"], {})
    return found


def handoff_of(conn: sqlite3.Connection, row: dict) -> dict | None:
    """Hand to <Site>: the task as it stands now, and the day its outcome is due (4 weeks after the task closed)."""
    from . import radar_briefs
    handoff = loaded(row.get("handoff"), {})
    if not handoff:
        return None
    task = db.row(conn, "SELECT id, title, lane, owner, done_at, project_id FROM tasks WHERE id = ?",
                  (handoff.get("task_id"),)) if handoff.get("task_id") else None
    shown = None
    if task:
        from . import sessions
        project = db.row(conn, "SELECT local_path FROM projects WHERE id = ?", (task["project_id"],))
        live = sessions.live_map(conn).get(("task", task["id"]))
        shown = {k: task[k] for k in ("id", "title", "lane", "owner", "done_at")}
        shown["open_in_claude"] = sessions.for_task(task, project["local_path"] if project else None, live)
    due_on = radar_briefs.outcome_due_on(task)
    return {**handoff, "task": shown, "outcome_due_on": due_on}


def opportunity_out(conn: sqlite3.Connection, row: dict, context: Context | None = None) -> dict:
    context = context or Context(conn)
    opportunity = {**row, "keywords": loaded(row["keywords"], [])}
    trend = context.wiki.get(row["wiki_article"].replace("_", " ").lower()) if row["wiki_article"] else None
    behind = behind_of(conn, row)
    parts = merged_parts(loaded(row["parts"], {}), measured_parts(opportunity, context.keywords, trend,
                                                                  deadline_growth(behind, context.today)))
    from . import panels, radar_briefs
    panel = panels.summary(conn, row["panel_id"]) if row["panel_id"] else None
    matched = matching_keywords(opportunity, context.keywords)
    lane, target = lane_of(row, behind, context.hosts)
    scored = score(parts)
    measured = measured_count(parts)
    brief = context.briefs.get(row["id"])
    due_why = radar_briefs.due_why(brief, radar_briefs.basis(row, lane, target))
    return {
        "id": row["id"], "key": row["key"], "name": row["name"], "who": row["who"], "summary": row["summary"],
        "why_now": row["why_now"], "keywords": opportunity["keywords"], "wiki_article": row["wiki_article"],
        "evidence": loaded(row["evidence"], []),
        "signals": [{k: s[k] for k in ("id", "source", "title", "url")} for s in behind], "parts": parts,
        **scored, "expected": expected(scored), "measured": measured, "confidence": CONFIDENCE[measured],
        "lane": lane, "lane_label": LANE_LABELS[lane], "target_project": target,
        "target": target_of(context, target) if lane == "modify" else None,
        "keyword_matches": len(matched), "week": row["week"], "rank": row["rank"], "state": row["state"],
        "reason": row["reason"], "decided_at": row["decided_at"], "decided_by": row["decided_by"],
        "panel_id": row["panel_id"], "panel": panel_brief(panel), "outcome": loaded(row["outcome"], {}) or None,
        "brief": brief, "brief_due": bool(due_why), "brief_due_why": due_why,
        "handoff": handoff_of(conn, row), "test": context.tests.get(row["id"]),
        "first_seen": row["first_seen"], "updated_at": row["updated_at"], "author": row["author"],
    }


def panel_brief(panel: dict | None) -> dict | None:
    """What the Demand page shows of a panel: each line's low / expected / high, the diversity, the assumptions."""
    if not panel:
        return None
    lines = []
    for name, line in (panel.get("combined") or {}).items():
        lines.append({"line": name, "low": line.get("range_low"), "expected": line.get("median"),
                      "high": line.get("range_high"), "views": line.get("views"), "disagree": line.get("disagree")})
    assumptions = [{"engine": v.get("engine"), "model": v.get("model"), "role": v.get("role"),
                    "assumes": v.get("key_assumption"), "would_change_mind": v.get("would_change_mind")}
                   for v in panel.get("views") or [] if v.get("key_assumption") or v.get("would_change_mind")]
    return {"id": panel["id"], "question": panel.get("question"), "lines": lines, "diversity": panel.get("diversity"),
            "engines": panel.get("engines"), "skipped": panel.get("skipped"), "disagree": panel.get("disagree"),
            "assumptions": assumptions, "table_md": panel.get("table_md"), "created_at": panel.get("created_at")}


def ranked(found: list[dict]) -> list[dict]:
    """Best first: expected (the midpoint of what is proven and what could be), then the more measured parts."""
    return sorted(found, key=lambda o: (-o["expected"], -o["measured"], -o["score"], o["rank"] or 999, o["id"]))


def latest_week(conn: sqlite3.Connection) -> str | None:
    found = db.row(conn, "SELECT MAX(week) AS week FROM opportunities")
    return found["week"] if found else None


def opportunities(conn: sqlite3.Connection, state: str | None = None, week: str | None = None,
                  context: Context | None = None) -> list[dict]:
    """Every opportunity (or those in one state, or of one week), ranked, each with its newest test and brief."""
    rows = db.rows(conn, """SELECT * FROM opportunities WHERE (:state IS NULL OR state = :state)
                            AND (:week IS NULL OR week = :week) ORDER BY id""", {"state": state, "week": week})
    context = context or Context(conn)
    return ranked([opportunity_out(conn, r, context) for r in rows])


def top_by_lane(conn: sqlite3.Connection, found: list[dict] | None = None) -> dict:
    """This week's best in each lane: the newest pass's open and watched opportunities, the top 3 changes to what we
    have (modify) and the top 5 new ideas (new), each ranked on its own."""
    week = latest_week(conn)
    found = opportunities(conn) if found is None else found
    live = [o for o in found if o["week"] == week and o["state"] in OPEN_STATES]
    return {lane: [o for o in live if o["lane"] == lane][:count] for lane, count in LANE_TOP.items()}


def top(conn: sqlite3.Connection, found: list[dict] | None = None) -> list[dict]:
    """The week's eight: the top 3 changes, then the top 5 new ideas. The panel and the brief go to these."""
    lanes = top_by_lane(conn, found)
    return [o for lane in LANES for o in lanes[lane]]


def one(conn: sqlite3.Connection, opportunity_id: int) -> dict | None:
    row = by_id(conn, opportunity_id)
    return opportunity_out(conn, row) if row else None


def seed_keywords(conn: sqlite3.Connection, found: list[dict] | None = None) -> list[str]:
    """Every open (or watched) opportunity's keywords, best opportunity first, each once (case aside), at most
    MAX_SEED_KEYWORDS: what to paste into Keyword Planner's Discover new keywords."""
    found = opportunities(conn) if found is None else found
    out, seen = [], set()
    for o in found:
        if o["state"] not in OPEN_STATES:
            continue
        for keyword in o["keywords"]:
            text = " ".join(str(keyword).replace(",", " ").split())
            if text and text.lower() not in seen:
                seen.add(text.lower())
                out.append(text)
    return out[:MAX_SEED_KEYWORDS]


def attach_panel(conn: sqlite3.Connection, opportunity_id: int, panel_id: int) -> dict:
    """The panel made for this opportunity: its subject must be demand:<this opportunity's key>, so a spend or
    forecast panel is never shown as its GBP 500 range."""
    from . import panels
    found = panels.row(conn, panel_id)
    if not found:
        raise Refused(422, f"panel_id: no model panel with the id {panel_id} (POST /api/panels first)")
    opportunity = by_id(conn, opportunity_id)
    subject = f"demand:{opportunity['key']}"
    if found["subject"] != subject:
        raise Refused(409, f"panel_id: panel {panel_id} is about {found['subject']}, not this opportunity ({subject})")
    update(conn, "opportunities", opportunity_id, {"panel_id": panel_id, "updated_at": db.now()})
    return one(conn, opportunity_id)


def decide(conn: sqlite3.Connection, opportunity_id: int, state: str, reason: str, who: str) -> None:
    update(conn, "opportunities", opportunity_id, {"state": state, "reason": reason, "decided_at": db.now(),
                                                   "decided_by": who, "updated_at": db.now()})


def dismiss(conn: sqlite3.Connection, found: dict, reason: str, who: str) -> dict:
    """Dismissed with a reason, for good: a later pass never puts it back (the owner can reopen it)."""
    reason = scrub(reason, 500)
    if len(reason) < 3:
        raise Refused(422, "reason: say why it is dismissed")
    if found["state"] not in OPEN_STATES:
        raise Refused(409, f"it is {found['state']}: only an open or watched opportunity can be dismissed")
    decide(conn, found["id"], "dismissed", reason, who)
    return one(conn, found["id"])


def watch(conn: sqlite3.Connection, found: dict, on: bool) -> dict:
    """Watch keeps it on the list, marked, and the weekly pass keeps it up to date; unwatching makes it open again."""
    if found["state"] not in OPEN_STATES:
        raise Refused(409, f"it is {found['state']}: only an open opportunity can be watched")
    update(conn, "opportunities", found["id"], {"state": "watching" if on else "open", "updated_at": db.now()})
    return one(conn, found["id"])


def reopen(conn: sqlite3.Connection, found: dict, who: str) -> dict:
    """the owner's alone: a dismissed or killed opportunity back on the list."""
    if found["state"] not in ("dismissed", "killed"):
        raise Refused(409, f"it is {found['state']}: only a dismissed or killed opportunity can be reopened")
    update(conn, "opportunities", found["id"], {"state": "open", "reason": "", "decided_at": db.now(),
                                                "decided_by": who, "updated_at": db.now()})
    return one(conn, found["id"])


# ---------------------------------------------------------------------------------------------- the page and summary

def view(conn: sqlite3.Connection) -> dict:
    """Everything the Demand page shows."""
    from . import radar_tests
    found = opportunities(conn)
    lanes = top_by_lane(conn, found)
    return {"this_week": week_of(), "week": latest_week(conn), "top": [o for lane in LANES for o in lanes[lane]],
            "top_by_lane": lanes, "lanes": [{"name": lane, "label": LANE_LABELS[lane], "top": LANE_TOP[lane]}
                                            for lane in LANES],
            "opportunities": found, "tests": radar_tests.tests(conn), "sources": sources_view(conn),
            "imports": (get_setting(conn, IMPORTS_KEY, []) or [])[:5],
            "seed_keywords": seed_keywords(conn, found),
            "parts": [{"name": k, "label": v[0], "weight": v[1]} for k, v in PARTS.items()],
            "defaults": {"bar_signup_pct": radar_tests.BAR_SIGNUP_PCT, "bar_preorders": radar_tests.BAR_PREORDERS,
                         "days": radar_tests.DAYS, "trial_gbp": radar_tests.TRIAL_GBP},
            "signals_week": signal_counts(conn, (datetime.now(timezone.utc) - timedelta(days=7))
                                          .strftime("%Y-%m-%dT%H:%M:%SZ"))}


def short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def summary_lines(conn: sqlite3.Connection, site_url: str) -> list[str]:
    """For the Monday message: the week's top change to what we have and its top new idea, each with its link."""
    week = latest_week(conn)
    if not week:
        return []
    lanes = top_by_lane(conn)
    if not lanes["modify"] and not lanes["new"]:
        return []
    stale = "" if week == week_of() else f" (pass of {week})"
    lines = [f"Demand radar{stale}: {len(lanes['modify'])} change{'s' if len(lanes['modify']) != 1 else ''} and "
             f"{len(lanes['new'])} new idea{'s' if len(lanes['new']) != 1 else ''} ({site_url}/#/demand)"]
    for lane, word in (("modify", "Top change"), ("new", "Top new idea")):
        if lanes[lane]:
            o = lanes[lane][0]
            where = f" on {o['target']['name']}" if o.get("target") else ""
            lines.append(f"• {word}{where}: {short(o['name'])}, expected {o['expected']} "
                         f"({site_url}/#/demand/{o['id']})")
    return lines
