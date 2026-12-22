"""The brief: what to build or change for one of the demand radar's top eight (radar part 2, 24 Nov 2026).

- Gaffer writes it in the runner (POST /api/demand/opportunities/{id}/brief), once for each of the eight when there is
  none, and again only when the opportunity's evidence or lane changed since the newest one (`basis`, `is_due`). It
  works from GET .../brief-pack: the figures the tracker measured, the evidence it may cite (s<signal id>, e<n>), the
  shape of the body for the opportunity's lane and the rules below.
- The tracker checks every brief before it is stored, and refuses it (422, a list of reasons) when a required field is
  missing, when a claim does not cite a signal or an evidence link behind the opportunity, when a number in its text is
  in none of its sources nor the tracker's own measured figures (no invented numbers: `Pool`), or when its text links
  anywhere but the opportunity's own sources (no outside links into a task an agent works).
- The figures the tracker can measure are its own, whatever the model sent: for a change (modify), the Search Console
  queries behind it with their impressions, clicks and positions, the clicks a month to gain by reaching position 3 (a
  stated click-through table), the target project's visits and revenue in the last 28 days and so its revenue per
  visit, who does the work, and how it is measured; for a new product, the bar of its validation test and the trial's
  budget. The markdown is the tracker's rendering of the checked body, so a figure in it is always the tracker's.
- A change knows what the site already has: the pack's
  `measured.existing_pages` is the target's live pages from its own sitemap (radar_pages.py), grouped by path pattern,
  and each of the brief's `pages` is `improve` (a page it has) or `add` (one it has not). The check refuses an `add`
  whose path names pages that exist, an `improve` whose path names none, and any `add` when every Search Console query
  behind the change already reaches the site (`no_page` false) unless its path is genuinely absent from the sitemap.
  A change brief written before this (no `existing_pages` in its body), or when the sitemap could not be read, is due.
- Hand to <Site> (the owner's, from the console) turns a modify brief into a task on the target project: Gaffer · <Site>'s
  when the project's owner is on, else the owner's (with the Open in Claude Code button). Four weeks after the task is done,
  the radar pass writes the outcome (Search Console clicks for the brief's queries, before and after) into the
  opportunity and the project's notes, which the owner brief carries.
"""
import hashlib
import json
import math
import re
import sqlite3
from datetime import date, timedelta

from .. import analytics_store, config, db
from . import planning, portfolio
from . import radar, radar_pages
from .agent import Refused, check_write_id
from .radar import loaded, scrub
from .util import clean_host, days_between, insert, span, update

OUTCOME_AFTER_DAYS = 28          # the outcome is read four weeks after the handed task is done
MONEY_DAYS = 28                  # the target project's visits and revenue: the last 28 complete days
TARGET_POSITION = 3
# A typical organic click-through curve, by position (an assumption, stated in every brief so it can be checked
# against the site's own clicks).
CTR_TABLE = ((1, 27.6), (2, 15.8), (3, 11.0), (4, 8.4), (5, 6.3), (6, 4.9), (7, 3.9), (8, 3.3), (9, 2.7), (10, 2.4))
CTR_PAGE_TWO = 1.0               # positions 11-20
CTR_BEYOND = 0.3                 # 21 and further
CTR_SOURCE = ("a typical organic click-through curve by position (an assumption: check it against the site's own "
              "clicks)")
MONEY_MODELS = ("subscription", "one-off", "lead fee", "ads")
SIZES = {"S": "under a day of agent work", "M": "a few days of agent work", "L": "a week or more of agent work"}
PRICE_NOTE = f"suggestion: prices are {config.OWNER_REF}'s"
SMALL_NUMBER = 10                # a whole number this small ("three pages", "next 2 dates") is never a figure to cite


class BriefRefused(Refused):
    """A brief that fails the checks: 422 with every reason."""

    def __init__(self, reasons: list[str]):
        super().__init__(422, "; ".join(reasons))
        self.reasons = reasons


# ---------------------------------------------------------------------------------------------- stored briefs

def brief_out(row: dict, slug: str = "") -> dict:
    body = loaded(row["body"], {})
    return {"id": row["id"], "opportunity_id": row["opportunity_id"], "version": row["version"], "lane": row["lane"],
            "target_project": slug or (body.get("target") or {}).get("slug", ""), "line": line_of(row["lane"], body),
            "body": body, "markdown": row["markdown"], "engine": row["engine"], "cost_usd": row["cost_usd"],
            "run_id": row["run_id"], "basis": row["basis"], "created_at": row["created_at"]}


def line_of(lane: str, body: dict) -> str:
    """The one line the Demand page shows collapsed: the change, or the product."""
    text = body.get("change") if lane == "modify" else body.get("product")
    return str(text or "")


def newest_by_opportunity(conn: sqlite3.Connection) -> dict:
    """opportunity id -> its newest brief."""
    found = db.rows(conn, """SELECT b.*, p.slug FROM opportunity_briefs b
                             JOIN (SELECT opportunity_id, MAX(version) AS version FROM opportunity_briefs
                                   GROUP BY opportunity_id) newest
                               ON newest.opportunity_id = b.opportunity_id AND newest.version = b.version
                             LEFT JOIN projects p ON p.id = b.target_project_id""")
    return {r["opportunity_id"]: brief_out(r, r["slug"] or "") for r in found}


def newest(conn: sqlite3.Connection, opportunity_id: int) -> dict | None:
    found = db.row(conn, """SELECT b.*, p.slug FROM opportunity_briefs b
                            LEFT JOIN projects p ON p.id = b.target_project_id
                            WHERE b.opportunity_id = ? ORDER BY b.version DESC LIMIT 1""", (opportunity_id,))
    return brief_out(found, found["slug"] or "") if found else None


def basis(row: dict, lane: str, target: str) -> str:
    """What a brief is written from: the lane, the target and the evidence. A brief is due again when it changes."""
    evidence = sorted((e.get("url") or "", e.get("title") or "") for e in loaded(row["evidence"], []))
    text = json.dumps({"lane": lane, "target": target if lane == "modify" else "",
                       "signals": sorted(loaded(row["signal_ids"], [])), "evidence": evidence}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def due_why(brief: dict | None, current: str) -> str:
    """Why a new brief is owed ('' when it is not): there is none; the evidence or lane changed since the newest one;
    or the newest is a change brief that was not checked against the site's own pages (written before the brief pack
    carried `existing_pages`, or when the site's sitemap could not be read)."""
    if brief is None:
        return "it has no brief yet"
    if brief.get("basis") != current:
        return "its evidence or lane changed since its brief"
    if brief.get("lane") == "modify":
        seen = (brief.get("body") or {}).get("existing_pages")
        if not isinstance(seen, dict):
            return ("its brief was written without the site's existing pages, so it may propose pages the site "
                    "already has")
        if seen.get("status") == "failed":
            return ("the site's sitemap could not be read when its brief was written, so the brief was not checked "
                    "against the pages the site has")
    return ""


def is_due(brief: dict | None, current: str) -> bool:
    """A brief is owed when due_why() gives a reason."""
    return bool(due_why(brief, current))


def outcome_due_on(task: dict | None) -> str | None:
    """The day a handed task's outcome can be read: four weeks after it was done."""
    if not task or not task.get("done_at"):
        return None
    return (date.fromisoformat(task["done_at"][:10]) + timedelta(days=OUTCOME_AFTER_DAYS)).isoformat()


# ---------------------------------------------------------------------------------------------- the tracker's figures

def ctr_at(position: float) -> float:
    place = max(1, round(position))
    if place <= len(CTR_TABLE):
        return dict(CTR_TABLE)[place]
    return CTR_PAGE_TWO if place <= 20 else CTR_BEYOND


def ctr_table() -> list[dict]:
    return ([{"position": str(p), "ctr_pct": c} for p, c in CTR_TABLE]
            + [{"position": "11-20", "ctr_pct": CTR_PAGE_TWO}, {"position": "21+", "ctr_pct": CTR_BEYOND}])


def project_money(conn: sqlite3.Connection, project_id: int, today: str) -> dict:
    """The project's visits and revenue over the last MONEY_DAYS complete days, and so its revenue per visit. A figure
    not measured is None (never 0), and `missing` says why."""
    days = span(portfolio.as_of_day(conn, today), MONEY_DAYS)
    start, end = days[0], days[-1]
    visits = portfolio.window_sum(portfolio.traffic_by_project(conn, start, end).get(project_id, {})
                                  .get("visitors", {}), days)
    revenue = portfolio.project_metric_sums(conn, "revenue_gbp", start, end).get(project_id)
    missing = []
    if visits is None:
        missing.append("visits are not measured for it")
    if revenue is None:
        missing.append("no revenue is recorded for it")
    per_visit = round(revenue / visits, 4) if revenue is not None and visits else None
    return {"from": start, "to": end, "visits": int(visits) if visits is not None else None,
            "revenue_gbp": round(float(revenue), 2) if revenue is not None else None,
            "revenue_per_visit_gbp": per_visit, "missing": "; ".join(missing)}


def figure(value) -> float | None:
    """A measured figure, or None when it is not one (missing, text, not finite): never 0 for an unknown."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
        else None


def query_themes(behind: list[dict], slug: str, hosts: dict) -> list[dict]:
    """The Search Console themes behind a change on the target project's hosts, with what to gain by position 3. A
    theme without impressions or an average position has no gain worked out (None, never 0)."""
    out = []
    for signal in behind:
        if signal["source"] != "gsc":
            continue
        host = radar.signal_host(signal)
        if (hosts.get(host or "") or {}).get("slug") != slug:
            continue
        detail = signal["detail"]
        window = detail.get("window") if isinstance(detail.get("window"), dict) else {}
        days = days_between(window.get("from") or "", window.get("to") or "")
        per_month = 30 / (days + 1) if days is not None and days >= 0 else 1.0
        impressions = figure(signal["count"])
        clicks = detail.get("clicks") if figure(detail.get("clicks")) is not None else None
        position = detail.get("position") if (figure(detail.get("position")) or 0) > 0 else None
        shown = impressions * per_month if impressions is not None else None
        if shown is None or position is None:
            gain = None
        else:
            gain = round(max(shown * (ctr_at(TARGET_POSITION) - ctr_at(position)) / 100, 0.0)) \
                if position > TARGET_POSITION else 0
        no_page = detail.get("no_page") if isinstance(detail.get("no_page"), bool) else None
        out.append({"cite": f"s{signal['id']}", "signal_id": signal["id"], "theme": signal["title"], "host": host,
                    "impressions": round(impressions) if impressions is not None else None, "clicks": clicks,
                    "position": position, "no_page": no_page,
                    "queries": [str(q) for q in detail.get("examples") or []][:5],
                    "window": {"from": window.get("from"), "to": window.get("to")},
                    "impressions_month": round(shown) if shown is not None else None, "gain_clicks_month": gain})
    return out


def who_does_it(target: dict) -> dict:
    """The project's owner when it is on (it ships within its level, else proposes), else a session with the owner."""
    if target.get("owner_on"):
        level = target.get("level") or 1
        how = (f"ships it within its level-2 fence, else proposes it for {config.OWNER_REF}'s approval" if level >= 2 else
               f"proposes it for {config.OWNER_REF}'s approval (level 1)")
        return {"who": target["agent_name"], "owner": "agent", "level": level, "how": how}
    return {"who": f"a session with {config.OWNER_REF}", "owner": "owner", "level": None,
            "how": f"{target['name']} has no owner on, so the task is {config.OWNER_REF}'s, with the Open in Claude Code button"}


def modify_figures(conn: sqlite3.Connection, row: dict, slug: str, behind: list[dict], today: str) -> dict:
    """What the tracker measured for a change to `slug`: the queries, the gain at position 3 and what it is worth."""
    context = radar.Context(conn, today)
    target = radar.target_of(context, slug)
    if not target:
        raise Refused(409, f"the target project '{slug}' does not exist")
    themes = query_themes(behind, slug, context.hosts)
    project = context.projects[slug]
    money = project_money(conn, project["id"], today)
    shown = [t["impressions_month"] for t in themes if t["impressions_month"] is not None]
    impressions = sum(shown) if shown else None
    weighted = [t for t in themes if t["position"] is not None and t["impressions"]]
    position = (round(sum(t["position"] * t["impressions"] for t in weighted) / sum(t["impressions"] for t in weighted),
                      1) if weighted else None)
    gains = [t["gain_clicks_month"] for t in themes if t["gain_clicks_month"] is not None]
    gain = sum(gains) if gains else None
    clicks = [t["clicks"] for t in themes if t["clicks"] is not None]
    per_visit = money["revenue_per_visit_gbp"]
    froms = [t["window"]["from"] for t in themes if t["window"]["from"]]
    tos = [t["window"]["to"] for t in themes if t["window"]["to"]]
    expected_gain = {
        "clicks_month": gain, "from_position": position, "to_position": TARGET_POSITION,
        "line": (f"about {gain:,} clicks a month if the existing pages move from position {position} to "
                 f"{TARGET_POSITION}" if gain is not None and position is not None else None),
        "impressions_month": impressions, "ctr_table": ctr_table(), "ctr_source": CTR_SOURCE,
        "how": f"For each theme: impressions a month x (the click-through at position {TARGET_POSITION} - the "
               "click-through at its position now, where the site's existing pages rank), by the table.",
        "revenue_per_visit_gbp": per_visit,
        "revenue_gbp_month": round(gain * per_visit, 2) if gain is not None and per_visit is not None else None,
        "revenue_why": "" if per_visit is not None else f"not worked out: {money['missing'] or 'no visits'} "
                                                        f"({money['from']} to {money['to']})"}
    if not themes:
        expected_gain["why_none"] = ("no Search Console theme behind it is on the project's hosts, so there are no "
                                     "impressions to work the gain from")
    elif gain is None:
        expected_gain["why_none"] = ("Search Console gave no impressions or no average position for its themes, so "
                                     "there is no gain to work out")
    measure = {"metric": "Search Console clicks for the queries above",
               "before": {"clicks": sum(clicks) if clicks else None, "from": min(froms) if froms else None,
                          "to": max(tos) if tos else None},
               "after": "the same queries' clicks over the 4 weeks after the change ships (the radar pass writes them "
                        "into this opportunity and the project's notes)"}
    return {"lane": "modify", "target": {k: target[k] for k in ("slug", "name", "url", "status")},
            "queries": themes, "impressions_month": impressions, "position": position,
            "clicks": sum(clicks) if clicks else None, "expected_gain": expected_gain,
            "project_28d": money, "who": who_does_it(target), "measure": measure}


def new_figures(conn: sqlite3.Connection, opportunity: dict) -> dict:
    """What the tracker holds for a new product: its validation test's bar and trial, and the panel's range."""
    from . import radar_tests
    panel = opportunity.get("panel") or {}
    return {"lane": "new",
            "bar": f"at least {radar_tests.BAR_SIGNUP_PCT:g}% of visitors join the waiting list, or "
                   f"{radar_tests.BAR_PREORDERS} pre-order (the default)",
            "bar_signup_pct": radar_tests.BAR_SIGNUP_PCT, "bar_preorders": radar_tests.BAR_PREORDERS,
            "days": radar_tests.DAYS, "trial_gbp": radar_tests.TRIAL_GBP, "price_note": PRICE_NOTE,
            "panel": {"lines": panel.get("lines") or [], "question": panel.get("question")} if panel else None}


# ---------------------------------------------------------------------------------------------- what may be cited

def sources_of(row: dict, behind: list[dict]) -> list[dict]:
    """What a brief may cite: the signals behind the opportunity (s<id>) and its evidence links (e<n>)."""
    out = [{"cite": f"s{s['id']}", "kind": "signal", "source": s["source"], "title": s["title"], "url": s["url"],
            "excerpt": s.get("excerpt") or "", "count": s["count"], "figures": s["detail"]} for s in behind]
    for n, item in enumerate(loaded(row["evidence"], []), start=1):
        out.append({"cite": f"e{n}", "kind": "evidence", "source": "evidence", "title": item.get("title") or "",
                    "url": item.get("url") or "", "excerpt": "", "count": None, "figures": {}})
    return out


def plain_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


URLS = re.compile(r"https?://[^\s<>\[\]\"'`]+", re.I)
LINK_TAIL = ".,;:!?*_)'\""          # what can follow a link in a sentence or close a Markdown link: "(see https://x/y)."
NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(k|m|bn|x)?(?:st|nd|rd|th)?(?!\w)", re.I)
SCALE = {"k": 1e3, "m": 1e6, "bn": 1e9, "x": 1.0, "": 1.0}
YEARS = (1900, 2100)                # a bare four-digit whole number in this range, in a text, is a year
ROUNDING_SLACK = 0.1                # a rounded figure is within 10% of the one it rounds ("5,000" for 5,400, not 2,000
                                    # for 1,600)
MONTHS = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
MONTHS_NOT_MAY = MONTHS.replace("|may|", "|")     # without a year, "20 may join" is not a date
DAY = r"(?:[12]\d|3[01]|0?[1-9])(?:st|nd|rd|th)?"
DATES = re.compile("|".join((
    r"(?<!\d)\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?(?!\d)",  # 2026-11-24T06:30Z
    r"(?<!\d)\d{4}-\d{2}(?![\d-])",                                                               # 2026-11
    rf"\b{DAY}\s+(?:of\s+)?{MONTHS}\.?,?\s+\d{{4}}\b",                                             # 1 April 2027
    rf"\b{MONTHS}\.?\s+(?:{DAY},?\s+)?\d{{4}}\b",                                                  # April 2027, April 1, 2027
    rf"\b{DAY}\s+(?:of\s+)?{MONTHS_NOT_MAY}\b\.?",                                                 # 6 April
    rf"\b{MONTHS_NOT_MAY}\.?\s+{DAY}\b(?![\d%.,])",                                                # April 6
    r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])",                                                # 06:30
)), re.I)


def tokens(text) -> list[tuple[str, float, bool]]:
    """Every figure in a text, in order, links left out: (as written, its value, is it a year). ("9,842", 9842.0),
    ("9.8k", 9800.0), ("£1.60" -> 1.6). A date counts only by its year ("1 April 2027" and "2026-11-24" -> the year;
    "6 April" and "06:30" -> nothing), and a bare "2027" is a year too: a day, a month or a time is not a figure."""
    text = URLS.sub(lambda found: " " * len(found.group(0)), str(text or ""))
    out = []

    def lift(found):
        year = re.search(r"\d{4}", found.group(0))
        if year:
            out.append((found.start(), year.group(0), float(year.group(0)), True))
        return " " * len(found.group(0))
    text = DATES.sub(lift, text)
    for found in NUMBER.finditer(text):
        whole = float(found.group(1).replace(",", "") + (f".{found.group(2)}" if found.group(2) else ""))
        value = whole * SCALE[(found.group(3) or "").lower()]
        year = bool(re.fullmatch(r"\d{4}", found.group(0))) and YEARS[0] <= value <= YEARS[1]
        out.append((found.start(), found.group(0), value, year))
    return [(shown, value, year) for _, shown, value, year in sorted(out, key=lambda t: t[0])]


def rounded(value: float, digits: int) -> float:
    return round(value, digits - 1 - int(math.floor(math.log10(abs(value))))) if value else 0.0


class Pool:
    """The figures a text may use: `values` (each as it is, or fairly rounded) and `years` (only as they are). Built
    from what can be cited (a signal's title, excerpt, count and figures; an evidence link's title) and what the
    tracker measured, never from incidental figures (the dates of a window, the click-through table)."""

    def __init__(self):
        self.values: set[float] = set()
        self.years: set[float] = set()

    def add(self, value) -> "Pool":
        if isinstance(value, bool) or value is None:
            return self
        if isinstance(value, (int, float)):
            if math.isfinite(value):
                self.values.add(float(value))
        elif isinstance(value, str):
            for _, found, year in tokens(value):
                (self.years if year else self.values).add(found)
        elif isinstance(value, dict):
            for item in value.values():
                self.add(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.add(item)
        return self

    def __or__(self, other: "Pool") -> "Pool":
        out = Pool()
        out.values, out.years = self.values | other.values, self.years | other.years
        return out

    def knows(self, value: float, year: bool = False) -> bool:
        """Is this number one of the figures, or one rounded to 1-3 significant digits and within ROUNDING_SLACK of
        it? A year only as it is. Small whole numbers always are: "three pages" or "the next 2 dates" are not figures
        to cite."""
        if value in self.years or value in self.values:
            return True
        if year:
            return False
        if value == int(value) and 0 <= value <= SMALL_NUMBER:
            return True
        for figure in self.values:
            if math.isclose(value, figure, rel_tol=0.005, abs_tol=0.005):
                return True
            if abs(value - figure) <= ROUNDING_SLACK * abs(figure) and \
                    any(math.isclose(value, rounded(figure, d), rel_tol=1e-9, abs_tol=1e-9) for d in (1, 2, 3)):
                return True
        return False


def tracker_pool(figures: dict) -> Pool:
    """The figures the tracker measured that a brief may restate: the queries' impressions, clicks and positions, the
    gain, the target's visits and revenue (a change); the bar, the trial and the panel's range (a new product); the
    score parts it measured itself. Not the dates of its windows nor the click-through table (an assumption)."""
    pool = Pool()
    if figures["lane"] == "modify":
        gain, money = figures["expected_gain"], figures["project_28d"]
        for q in figures["queries"]:
            pool.add([q[k] for k in ("theme", "queries", "impressions", "clicks", "position", "impressions_month",
                                     "gain_clicks_month")])
        pool.add([figures[k] for k in ("impressions_month", "position", "clicks")])
        pool.add([gain[k] for k in ("clicks_month", "from_position", "to_position", "impressions_month",
                                    "revenue_per_visit_gbp", "revenue_gbp_month")])
        pool.add([money[k] for k in ("visits", "revenue_gbp", "revenue_per_visit_gbp")])
        pool.add(figures["measure"]["before"]["clicks"])
        pages = figures.get("existing_pages") or {}
        pool.add([pages.get("pages"), pages.get("relevant_pages")])
        for pattern in (pages.get("patterns") or []) + (pages.get("site_patterns") or []):
            # its counts, and the figures in its paths (/christmas-bin-collections-2026/{slug}): the site's own
            pool.add([pattern.get("pages"), pattern.get("relevant_pages"), pattern.get("pattern"),
                      pattern.get("examples")])
    else:
        pool.add([figures[k] for k in ("bar_signup_pct", "bar_preorders", "days", "trial_gbp")])
        for line in (figures.get("panel") or {}).get("lines") or []:
            pool.add([line.get(k) for k in ("low", "expected", "high")])
    for part in (figures.get("measured_parts") or {}).values():
        pool.add(part.get("evidence"))
        pool.add([source.get("evidence") for source in part.get("sources") or []])
    return pool


class Checker:
    """Checks one brief body: required fields, citations, numbers and links. `reasons` collects every problem.
    `own_hosts`: the target project's own hosts, which a change brief may link to (its own pages)."""

    def __init__(self, sources: list[dict], figures: dict, own_hosts: set[str] | None = None):
        self.reasons: list[str] = []
        self.by_cite = {s["cite"]: s for s in sources}
        self.by_url: dict[str, str] = {}
        for source in sources:
            if source["url"]:
                self.by_url.setdefault(plain_url(source["url"]), source["cite"])
        self.own_hosts = own_hosts or set()
        self.tracker = tracker_pool(figures)
        self.pools = {s["cite"]: Pool().add([s[k] for k in ("title", "excerpt", "count", "figures")])
                      for s in sources}
        self.everything = self.tracker
        for pool in self.pools.values():
            self.everything = self.everything | pool

    def need(self, condition: bool, reason: str) -> bool:
        if not condition:
            self.reasons.append(reason)
        return condition

    def resolve(self, value) -> str | None:
        """s<id>, e<n>, a bare signal id, or a link to one of them -> its cite; None when it is not behind it."""
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return f"s{value}" if f"s{value}" in self.by_cite else None
        if not isinstance(value, str):
            return None
        text = value.strip().strip("[]()")
        if re.match(r"^https?://", text, re.I):
            return self.by_url.get(plain_url(text))
        found = re.fullmatch(r"(?:(s|signal|e|evidence)\s*[:#-]?\s*)?(\d+)", text, re.I)
        if not found:
            return None
        cite = f"{(found.group(1) or 's')[0].lower()}{int(found.group(2))}"
        return cite if cite in self.by_cite else None

    def cites(self, where: str, raw, required: bool = True) -> list[str]:
        given = raw if isinstance(raw, list) else [raw] if raw not in (None, "") else []
        if required and not given:
            self.reasons.append(f"{where}.cites: a claim cites a signal (s<id>) or an evidence link (e<n>) behind this "
                                "opportunity")
            return []
        out = []
        for value in given[:12]:
            cite = self.resolve(value)
            if cite is None:
                self.reasons.append(f"{where}.cites: {str(value)[:80]!r} is not a signal or an evidence link behind "
                                    "this opportunity")
            elif cite not in out:
                out.append(cite)
        return out

    def numbers(self, where: str, text: str, cites: list[str] | None = None, extra: Pool | None = None) -> None:
        """Every figure in `text` must be in the sources it cites (all the sources behind the opportunity when the
        field carries no citations), in the tracker's own figures, or in `extra` (the brief's own suggestion it
        explains: the price range for money.why, the build days and token cost for effort.why)."""
        pool = self.everything
        if cites:
            pool = self.tracker
            for cite in cites:
                pool = pool | self.pools[cite]
        if extra:
            pool = pool | extra
        invented = [shown for shown, value, year in tokens(text) if not pool.knows(value, year)]
        if invented:
            whose = "the sources it cites" if cites else "the sources behind this opportunity"
            self.reasons.append(f"{where}: {', '.join(dict.fromkeys(invented))} is in none of {whose} nor the "
                                "tracker's figures (no invented numbers: cite where it comes from, or leave it out)")

    def link_known(self, url: str) -> bool:
        """A link to one of the opportunity's sources (as written, or without what closes the sentence or the
        Markdown link around it), or to the target project's own site."""
        candidate = url
        while candidate:
            if plain_url(candidate) in self.by_url:
                return True
            if candidate[-1] not in LINK_TAIL:
                break
            candidate = candidate[:-1]
        host = clean_host(url.rstrip(LINK_TAIL))
        return bool(host and host in self.own_hosts)

    def links(self, where: str, text: str) -> None:
        """Signals are text from the internet: a brief carries no link that is not one of the opportunity's own
        signals or evidence (or the target's own pages) into a task an agent works or a page the owner clicks."""
        outside = [found.group(0).rstrip(LINK_TAIL) for found in URLS.finditer(text)
                   if not self.link_known(found.group(0))]
        if outside:
            self.reasons.append(f"{where}: {', '.join(dict.fromkeys(u[:100] for u in outside))} is not a signal or an "
                                "evidence link behind this opportunity (cite a source as s<id> or e<n>, or leave the "
                                "link out)")

    def text(self, where: str, value, limit: int, required: bool = True, claim: bool = False,
             extra: Pool | None = None) -> str:
        """A free-text field: scrubbed, every link one of the opportunity's own, and (a claim) no invented number."""
        found = scrub(value, limit) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""
        if required:
            self.need(bool(found), f"{where}: required")
        if found:
            self.links(where, found)
        if found and claim:
            self.numbers(where, found, extra=extra)
        return found

    def texts(self, where: str, value, limit: int, least: int = 0, most: int = 20, claim: bool = False) -> list[str]:
        items = value if isinstance(value, list) else []
        if value is not None and not isinstance(value, list):
            self.reasons.append(f"{where}: a list")
        out = [self.text(f"{where}[{n}]", item, limit, claim=claim) for n, item in enumerate(items[:most])]
        out = [item for item in out if item]
        self.need(len(out) >= least and len(items) <= most,
                  f"{where}: {least}{f' to {most}' if most != least else ''} item{'s' if most != 1 else ''}"
                  f" (got {len(items)})")
        return out

    def claims(self, raw) -> list[dict]:
        """Optional: any other factual claim, each with what it cites."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            self.reasons.append("claims: a list of {\"text\", \"cites\"}")
            return []
        out = []
        for n, item in enumerate(raw[:12]):
            item = {"text": item} if isinstance(item, str) else item
            if not isinstance(item, dict):
                self.reasons.append(f"claims[{n}]: {{\"text\", \"cites\"}}")
                continue
            text = self.text(f"claims[{n}].text", item.get("text") or item.get("claim"), 500)
            cites = self.cites(f"claims[{n}]", item.get("cites"))
            if text and cites:
                self.numbers(f"claims[{n}].text", text, cites)
            out.append({"text": text, "cites": cites})
        return out


def size_of(value) -> str:
    word = str(value or "").strip().upper().split(" ")[0].rstrip(".,:;(")
    return {"S": "S", "SMALL": "S", "M": "M", "MEDIUM": "M", "L": "L", "LARGE": "L"}.get(word, "")


KINDS = {"improve": "improve", "improved": "improve", "change": "improve", "update": "improve", "existing": "improve",
         "add": "add", "new": "add", "create": "add"}


def kind_of(value) -> str:
    """A page item's kind: improve (a page the site has) or add (one it has not); '' for anything else."""
    return KINDS.get(str(value or "").strip().lower(), "")


def ranked_already(queries: list[dict]) -> tuple[bool, str]:
    """(every Search Console query behind the change already reaches the site, i.e. each says no_page false; its
    positions as words: 'positions 6.4 to 9.6')."""
    reached = [q for q in queries if q.get("no_page") is False]
    every = bool(queries) and len(reached) == len(queries)
    positions = sorted(float(q["position"]) for q in reached if figure(q.get("position")) is not None)
    where = ("" if not positions else f"position {positions[0]:g}" if positions[0] == positions[-1] else
             f"positions {positions[0]:g} to {positions[-1]:g}")
    return every, where


def check_pages(raw_pages, check: Checker, figures: dict, site: radar_pages.Site | None) -> list[dict]:
    """Each page or feature: its kind, its path on the site and what goes on it, held to what the site already has.
    With the sitemap read: an `add` whose path names pages that exist is refused (never propose a page that exists),
    and so is an `improve` whose path names none. When every Search Console query behind the change already reaches
    the site, an `add` stands only when its path is genuinely absent from a sitemap that was read, and at least one
    item improves the pages that rank."""
    name = figures["target"]["name"]
    every, where = ranked_already(figures.get("queries") or [])
    reached = f"every Search Console query behind this already reaches {name} (no_page false" + \
              (f", {where})" if where else ")")
    read = bool(site and site.read)
    pages = []
    for n, page in enumerate(raw_pages[:10] if isinstance(raw_pages, list) else []):
        page = page if isinstance(page, dict) else {}
        path = check.text(f"pages[{n}].path", page.get("path") or page.get("feature") or page.get("page"), 200)
        what = check.text(f"pages[{n}].what", page.get("what") or page.get("content"), 800, claim=True)
        kind = kind_of(page.get("kind"))
        check.need(bool(kind), f"pages[{n}].kind: \"improve\" (a page {name} already has) or \"add\" (a page it does "
                               "not have)")
        item = {"kind": kind, "path": path, "what": what}
        shown = radar_pages.brief_path(path, check.own_hosts) if path else None
        if path and not check.need(shown is not None, f"pages[{n}].path: a path on {name}'s site starting with / "
                                                       "(like /garden-waste/{slug})"):
            pages.append(item)
            continue
        found = site.matching(shown) if read and shown else None
        if found:
            item.update(existing_pages=len(found), pattern=site.pattern_of[found[0]])
        if kind == "add" and found:
            check.reasons.append(f"pages[{n}]: {path} already exists on {name} ({site.summary_of(found)}): never "
                                 "propose a page that exists; make it kind \"improve\" and say how to make those pages "
                                 "rank and convert better")
        elif kind == "improve" and read and shown and not found:
            check.reasons.append(f"pages[{n}]: kind \"improve\", but no page in {name}'s sitemap matches {path}: "
                                 "improve a page it has (measured.existing_pages), or make it kind \"add\" if it is "
                                 "genuinely new")
        elif kind == "add" and every and not read:
            check.reasons.append(f"pages[{n}]: kind \"add\", but {reached} and its sitemap could not be read to show "
                                 f"{path} is genuinely new: improve the pages that rank instead")
        pages.append(item)
    if every and pages and not any(item["kind"] == "improve" for item in pages):
        check.reasons.append(f"pages: {reached}, so the change is to make the pages that rank rank and convert better: "
                             "at least one item of kind \"improve\"")
    return pages


def check_modify(body: dict, check: Checker, figures: dict, site: radar_pages.Site | None = None) -> dict:
    target = figures["target"]
    given = body.get("target")
    given_slug = (given.get("slug") if isinstance(given, dict) else given) or ""
    check.need(not given_slug or str(given_slug).strip().lower() == target["slug"],
               f"target: this opportunity changes '{target['slug']}', not '{str(given_slug)[:63]}'")
    change = check.text("change", body.get("change"), 800, claim=True)
    raw_pages = body.get("pages")
    check.need(isinstance(raw_pages, list) and raw_pages,
               "pages: at least one page or feature to improve or add, each {\"kind\": \"improve\", \"path\": "
               "\"/garden-waste/{slug}\", \"what\": \"what to change on it\"}")
    pages = check_pages(raw_pages, check, figures, site)
    effort = body.get("effort") if isinstance(body.get("effort"), dict) else {"size": body.get("effort")}
    size = size_of(effort.get("size"))
    check.need(bool(size), "effort.size: S (under a day of agent work), M or L")
    return {"lane": "modify", "target": target, "change": change, "pages": pages,
            "effort": {"size": size, "means": SIZES.get(size, ""),
                       "why": check.text("effort.why", effort.get("why"), 300, required=False, claim=True),
                       **figures["who"]},
            "risks": check.texts("risks", body.get("risks"), 300, least=1, most=8, claim=True),
            "claims": check.claims(body.get("claims"))}


def money_model(value) -> str:
    word = re.sub(r"[\s_-]+", " ", str(value or "").strip().lower())
    return {"subscription": "subscription", "one off": "one-off", "oneoff": "one-off", "one time": "one-off",
            "lead fee": "lead fee", "lead fees": "lead fee", "ads": "ads", "advertising": "ads"}.get(word, "")


def number_in(check: Checker, where: str, value, low: float, high: float) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and \
        low <= value <= high
    check.need(ok, f"{where}: a number from {low:g} to {high:g}")
    return round(float(value), 2) if ok else None


def check_new(body: dict, check: Checker, figures: dict) -> dict:
    product = check.text("product", body.get("product"), 300, claim=True)
    who_pays = body.get("who_pays") if isinstance(body.get("who_pays"), dict) else {}
    check.need(isinstance(body.get("who_pays"), dict), "who_pays: {\"who\", \"why\", \"cites\"}")
    payer = {"who": check.text("who_pays.who", who_pays.get("who"), 300, claim=True),
             "why": check.text("who_pays.why", who_pays.get("why"), 600),
             "cites": check.cites("who_pays", who_pays.get("cites")) if isinstance(body.get("who_pays"), dict) else []}
    if payer["why"] and payer["cites"]:
        check.numbers("who_pays.why", payer["why"], payer["cites"])
    mvp = []
    raw_mvp = body.get("mvp") if isinstance(body.get("mvp"), list) else []
    check.need(3 <= len(raw_mvp) <= 6, f"mvp: 3 to 6 features (got {len(raw_mvp)})")
    for n, item in enumerate(raw_mvp[:6]):
        item = {"feature": item} if isinstance(item, str) else item if isinstance(item, dict) else {}
        mvp.append({"feature": check.text(f"mvp[{n}].feature", item.get("feature") or item.get("name"), 200),
                    "why": check.text(f"mvp[{n}].why", item.get("why") or item.get("detail"), 400, required=False,
                                      claim=True)})
    data_sources = []
    for n, item in enumerate((body.get("data_sources") if isinstance(body.get("data_sources"), list) else [])[:10]):
        item = item if isinstance(item, dict) else {"url": item}
        cite = check.resolve(item.get("url") or "") or (check.cites(f"data_sources[{n}]", item.get("cites"),
                                                                     required=False) or [None])[0]
        source = check.by_cite.get(cite) if cite else None
        check.need(bool(source and source["url"]),
                   f"data_sources[{n}].url: a link from this opportunity's signals or evidence (a data.gov.uk dataset, "
                   "GOV.UK guidance)")
        what = check.text(f"data_sources[{n}].what", item.get("what") or item.get("use"), 300, required=False)
        if what and cite:
            check.numbers(f"data_sources[{n}].what", what, [cite])
        data_sources.append({"name": check.text(f"data_sources[{n}].name", item.get("name") or
                                                (source or {}).get("title"), 200),
                             "url": (source or {}).get("url", ""), "what": what, "cites": [cite] if cite else []})
    check.need(body.get("data_sources") is not None, "data_sources: a list (empty when the evidence has none)")
    rivals = []
    check.need(body.get("rivals") is not None, "rivals: a list (empty when the evidence shows none)")
    for n, item in enumerate((body.get("rivals") if isinstance(body.get("rivals"), list) else [])[:10]):
        item = item if isinstance(item, dict) else {}
        cites = check.cites(f"rivals[{n}]", item.get("cites"))
        fails = check.text(f"rivals[{n}].fails_at", item.get("fails_at") or item.get("weakness"), 400)
        if fails and cites:
            check.numbers(f"rivals[{n}].fails_at", fails, cites)
        rivals.append({"name": check.text(f"rivals[{n}].name", item.get("name"), 120), "fails_at": fails,
                       "cites": cites})
    money = body.get("money") if isinstance(body.get("money"), dict) else {}
    model = money_model(money.get("model"))
    check.need(bool(model), f"money.model: one of {', '.join(MONEY_MODELS)}")
    channel = body.get("channel") if isinstance(body.get("channel"), dict) else {}
    effort = body.get("effort") if isinstance(body.get("effort"), dict) else {}
    validation = body.get("validation") if isinstance(body.get("validation"), dict) else {}
    trial = validation.get("trial") if isinstance(validation.get("trial"), dict) else {}
    ads = []
    raw_ads = trial.get("ads") if isinstance(trial.get("ads"), list) else []
    check.need(len(raw_ads) == 2, f"validation.trial.ads: two ad texts (got {len(raw_ads)})")
    for n, ad in enumerate(raw_ads[:2]):
        ad = {"headline": "", "text": ad} if isinstance(ad, str) else ad if isinstance(ad, dict) else {}
        ads.append({"headline": check.text(f"validation.trial.ads[{n}].headline", ad.get("headline"), 90,
                                           required=False, claim=True),
                    "text": check.text(f"validation.trial.ads[{n}].text", ad.get("text") or ad.get("description"),
                                       180, claim=True)})
    domains = check.texts("domain_ideas", body.get("domain_ideas"), 80, least=2, most=3)
    for n, name in enumerate(domains):
        check.need(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*(\.[a-z0-9-]+)+", name.lower())),
                   f"domain_ideas[{n}]: a domain name like example.co.uk")
    # The price range is a suggestion (the owner sets prices) and the build days and token cost an estimate: not checked
    # against the sources, but money.why and effort.why may restate them.
    price_range = check.text("money.price_range", money.get("price_range"), 120)
    build_days = number_in(check, "effort.build_days", effort.get("build_days"), 0.5, 90)
    token_cost = number_in(check, "effort.token_cost_usd", effort.get("token_cost_usd"), 0, 1000)
    return {
        "lane": "new", "product": product, "who_pays": payer, "mvp": mvp,
        "not_in_v1": check.texts("not_in_v1", body.get("not_in_v1"), 200, least=1, most=10, claim=True),
        "data_sources": data_sources, "rivals": rivals,
        "money": {"model": model, "price_range": price_range,
                  "why": check.text("money.why", money.get("why"), 300, required=False, claim=True,
                                    extra=Pool().add(price_range)),
                  "note": PRICE_NOTE},
        "channel": {"first": check.text("channel.first", channel.get("first"), 200, claim=True),
                    "keywords": check.texts("channel.keywords", channel.get("keywords"), 80, least=5, most=10)},
        "domain_ideas": [{"name": name.lower(), "status": "unchecked"} for name in domains],
        "effort": {"build_days": build_days, "token_cost_usd": token_cost,
                   "why": check.text("effort.why", effort.get("why"), 300, required=False, claim=True,
                                     extra=Pool().add([build_days, token_cost]))},
        "risks": check.texts("risks", body.get("risks"), 300, least=1, most=8, claim=True),
        "kill_rule": check.text("kill_rule", body.get("kill_rule"), 300, claim=True),
        "validation": {
            "headline": check.text("validation.headline", validation.get("headline"), 120, claim=True),
            "subhead": check.text("validation.subhead", validation.get("subhead"), 240, claim=True),
            "bullets": check.texts("validation.bullets", validation.get("bullets"), 200, least=3, most=3, claim=True),
            "cta": check.text("validation.cta", validation.get("cta"), 60, claim=True),
            "question": check.text("validation.question", validation.get("question"), 200),
            "bar": figures["bar"],
            "trial": {"budget_gbp": figures["trial_gbp"],
                      "keywords": check.texts("validation.trial.keywords", trial.get("keywords"), 80, least=1,
                                              most=20),
                      "ads": ads}},
        "claims": check.claims(body.get("claims")),
    }


# The fields the tracker fills itself: whatever the model sent for them is replaced.
TRACKER_FIELDS = {"modify": ("target", "queries", "expected_gain", "measure", "effort.who", "existing_pages"),
                  "new": ("validation.bar", "validation.trial.budget_gbp", "money.note", "domain_ideas.status")}
REQUIRED = {
    "modify": ("change", "pages", "pages.kind", "effort.size", "risks"),
    "new": ("product", "who_pays", "mvp", "not_in_v1", "data_sources", "rivals", "money.model", "money.price_range",
            "channel.first", "channel.keywords", "domain_ideas", "effort.build_days", "effort.token_cost_usd", "risks",
            "kill_rule", "validation.headline", "validation.subhead", "validation.bullets", "validation.cta",
            "validation.question", "validation.trial.keywords", "validation.trial.ads"),
}
SHAPES = {
    "modify": {
        "change": "1-3 sentences: which of the site's existing pages to improve and how (or, only where "
                  "existing_pages shows none, what to add)",
        "pages": [{"kind": "improve | add", "path": "/garden-waste/{slug}",
                   "what": "what to change on those pages so they rank and convert better (the title and description "
                           "for the queries, the answer on the page, internal links, structured data, speed, the "
                           "sign-up prompt), or for an add what goes on the new page"}],
        "effort": {"size": "S | M | L", "why": "..."},
        "risks": ["..."],
        "claims": [{"text": "a fact from the evidence", "cites": ["s12", "e1"]}],
    },
    "new": {
        "product": "one line",
        "who_pays": {"who": "...", "why": "why they would pay, from the evidence", "cites": ["s12"]},
        "mvp": [{"feature": "...", "why": "..."}, "3 to 6 features"],
        "not_in_v1": ["..."],
        "data_sources": [{"name": "...", "url": "a link from the evidence or signals", "what": "what it gives"}],
        "rivals": [{"name": "...", "fails_at": "what it fails at, from the evidence", "cites": ["s14"]}],
        "money": {"model": "subscription | one-off | lead fee | ads", "price_range": "e.g. GBP 3-5 a month",
                  "why": "..."},
        "channel": {"first": "the first channel", "keywords": ["5 to 10 seed keywords"]},
        "domain_ideas": ["2 or 3 domain names"],
        "effort": {"build_days": 3, "token_cost_usd": 20, "why": "..."},
        "risks": ["..."],
        "kill_rule": "when to stop",
        "validation": {"headline": "...", "subhead": "...", "bullets": ["three", "bullets", "..."],
                       "cta": "Join the waiting list", "question": "the one waiting-list question",
                       "trial": {"keywords": ["..."], "ads": [{"headline": "...", "text": "..."},
                                                             {"headline": "...", "text": "..."}]}},
        "claims": [{"text": "a fact from the evidence", "cites": ["s12"]}],
    },
}
RULES = [
    "Cite with the `cite` of an item in `evidence`: s<signal id> or e<n> (or its link). Nothing else counts.",
    "Every claim cites: who_pays, each rival and each item in claims carry `cites`; a data source's url is a link "
    "from the evidence or signals.",
    "No invented numbers: a figure anywhere in the brief's text (the change and its pages, a claim, a risk, the "
    "product, who pays, the MVP, what is not in v1, the channel, the kill rule, the reasons and the page copy) must "
    "be in the sources it cites (or behind the opportunity) or in `measured`, as it is or fairly rounded (within "
    "10%). Small whole numbers up to 10 are fine; a date counts only by its year. Not checked: the price range, the "
    "keywords, the paths, the domain ideas and the waiting-list question.",
    "No outside links: a link in the brief's text is one of the `evidence` links (or, for a change, a page of the "
    "target site). Better still, cite it as s<id> or e<n>.",
    "Leave out what the tracker measures (target, queries, expected gain, measure, who does it; the bar and the "
    "trial budget): it fills them, and replaces anything sent for them.",
    f"Prices are suggestions: {config.OWNER_REF} sets prices. Domain ideas are unchecked: nobody has looked them up.",
]
# A change brief's own rules.
PAGE_RULES = [
    "Never propose a page that exists. `measured.existing_pages` is the target site's live pages, from its own "
    "sitemap, grouped by path pattern with how many pages each has ({slug} stands for the many pages of one kind). Say "
    "which existing pages to improve and how.",
    "Each item in `pages` has `kind`: \"improve\" (a page the site has: its path matches one in existing_pages) or "
    "\"add\" (a page it does not have). The tracker refuses an add whose path matches pages that exist, an improve "
    "whose path matches none, and any add when every Search Console query behind the change already reaches the site "
    "(`no_page` false in `measured.queries`) unless its path is genuinely absent from the sitemap.",
    "When the pages exist, the change is about making them rank and convert: the title and description for the "
    "queries, the answer on the page, internal links, structured data, speed, and the sign-up prompt.",
    "The expected gain is the tracker's: the clicks a month if the existing pages move from their position now to 3.",
]


def check(lane: str, body: dict, sources: list[dict], figures: dict, own_hosts: set[str] | None = None,
          site: radar_pages.Site | None = None) -> tuple[dict, list[str]]:
    """(the clean body with the tracker's figures in it, the reasons it is refused). `site`: the target's pages (a
    change), which its `pages` are held to."""
    checker = Checker(sources, figures, own_hosts)
    if body.get("lane") not in (None, "", lane):
        checker.reasons.append(f"lane: this opportunity is {lane}, not {str(body.get('lane'))[:20]}")
    clean = check_modify(body, checker, figures, site) if lane == "modify" else check_new(body, checker, figures)
    if lane == "modify":
        clean.update(queries=figures["queries"], expected_gain=figures["expected_gain"], measure=figures["measure"],
                     project_28d=figures["project_28d"], existing_pages=figures.get("existing_pages"))
    clean["tracker_filled"] = list(TRACKER_FIELDS[lane])
    return clean, checker.reasons


# ---------------------------------------------------------------------------------------------- the markdown

def cell(value) -> str:
    return "–" if value is None else str(value).replace("|", "/").replace("\n", " ")


def count(value) -> str:
    return "not measured" if value is None else f"{value:,.0f}"


def pounds(value) -> str:
    return "not measured" if value is None else f"£{value:,.2f}" if value >= 0.1 else f"£{value:,.4f}"


def page_for(query: dict) -> str:
    """Search Console's word on whether the site has a page for a theme: `no_page` false is a page that ranks."""
    return {False: "yes", True: "no (beyond page 2)"}.get(query.get("no_page"), "–")


def cited(cites: list[str]) -> str:
    return f" [{', '.join(cites)}]" if cites else ""


def sources_md(sources: list[dict], used: set) -> list[str]:
    shown = [s for s in sources if s["cite"] in used] or sources[:8]
    if not shown:
        return []
    return ["**Sources**", "\n".join(f"- {s['cite']} · {s['source']}: " + (f"[{cell(s['title'])}]({s['url']})" if
                                                                            s["url"] else cell(s["title"]))
                                     for s in shown)]


def used_cites(body: dict) -> set:
    found = set()

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "cites" and isinstance(item, list):
                    found.update(item)
                elif key == "cite" and isinstance(item, str):
                    found.add(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(body)
    return found


def page_line(page: dict) -> str:
    kind = {"improve": "Improve", "add": "Add"}.get(page.get("kind") or "", "")
    pages = page.get("existing_pages")
    now = f" ({pages:,} page{'s' if pages != 1 else ''} live now)" if pages else ""
    return f"- {kind + ' ' if kind else ''}`{page['path']}`{now}: {page['what']}"


def existing_md(name: str, pages: dict | None) -> str:
    """What the site already has, as the brief was checked against it."""
    if not pages:
        return ""
    if pages.get("status") != "read":
        return f"**What {name} already has:** not known ({pages.get('note') or 'its sitemap was not read'})."
    shown = "; ".join(f"`{p['pattern']}`: {p['pages']:,} page{'s' if p['pages'] != 1 else ''}"
                      for p in (pages.get("patterns") or [])[:8])
    return (f"**What {name} already has** (its sitemap: {pages.get('pages', 0):,} pages"
            + (f"; those this need touches: {shown}" if shown else "") + ").")


def render_modify(opportunity: dict, body: dict, sources: list[dict]) -> str:
    gain, measure, effort = body["expected_gain"], body["measure"], body["effort"]
    target = body["target"]
    lines = [f"### Change {target['name']}: {opportunity['name']}",
             f"**The change:** {body['change']}",
             "**Pages and features**",
             "\n".join(page_line(p) for p in body["pages"]),
             existing_md(target["name"], body.get("existing_pages"))]
    if body["queries"]:
        window = " to ".join(x for x in (measure["before"]["from"], measure["before"]["to"]) if x)
        lines += [f"**Search Console queries it answers** (measured by the tracker{f', {window}' if window else ''})",
                  "| Theme | Impressions | Clicks | Avg position | Page for it | Queries, e.g. | Cite |\n"
                  "|---|---:|---:|---:|---|---|---|\n"
                  + "\n".join(f"| {cell(q['theme'])} | {count(q['impressions'])} | {count(q['clicks'])} | "
                              f"{cell(q['position'])} | {page_for(q)} | {cell('; '.join(q['queries']))} | "
                              f"{q['cite']} |" for q in body["queries"])]
        if gain["clicks_month"] is not None:
            worth = (f", worth about {pounds(gain['revenue_gbp_month'])} a month at {target['name']}'s own "
                     f"{pounds(gain['revenue_per_visit_gbp'])} a visit" if gain["revenue_gbp_month"] is not None else
                     f" (what it is worth is {gain['revenue_why']})")
            lines += [f"**Expected gain** (worked out by the tracker): about **{count(gain['clicks_month'])} clicks "
                      f"a month** if the existing pages move from position {cell(gain['from_position'])} to "
                      f"{gain['to_position']}{worth}. {gain['how']}",
                      "Click-through by position: " + ", ".join(f"{r['position']}: {r['ctr_pct']:g}%"
                                                                for r in gain["ctr_table"])
                      + f"; {gain['ctr_source']}."]
        else:
            lines.append(f"**Expected gain:** not worked out: {gain.get('why_none', 'no Search Console figures')}.")
        lines.append(f"**How we will know:** {measure['metric']}: {count(measure['before']['clicks'])} before"
                     f"{f' ({window})' if window else ''}; then {measure['after']}.")
    else:
        lines.append(f"**Expected gain:** not worked out: {gain.get('why_none', 'no Search Console figures')}.")
    money = body.get("project_28d") or {}
    if money:
        lines.append(f"**{target['name']} in the last 28 days** ({money['from']} to {money['to']}): "
                     f"{count(money['visits'])} visits, {pounds(money['revenue_gbp'])} revenue"
                     + (f", {pounds(money['revenue_per_visit_gbp'])} a visit" if money["revenue_per_visit_gbp"]
                        is not None else "") + (f" ({money['missing']})" if money["missing"] else "") + ".")
    who = (f"{effort['who']}, who {effort['how']}" if effort["owner"] == "agent" else
           f"{effort['who']} ({effort['how']})")
    lines.append(f"**Effort:** {effort['size']} ({effort['means']})" + (f": {effort['why']}" if effort["why"] else "")
                 + f". **Who:** {who}.")
    if body["claims"]:
        lines += ["**From the evidence**", "\n".join(f"- {c['text']}{cited(c['cites'])}" for c in body["claims"])]
    lines += ["**Risks**", "\n".join(f"- {r}" for r in body["risks"])]
    lines += sources_md(sources, used_cites(body))
    return "\n\n".join(line for line in lines if line)


def render_new(opportunity: dict, body: dict, sources: list[dict]) -> str:
    v, money, effort = body["validation"], body["money"], body["effort"]
    lines = [f"### Build: {opportunity['name']}", f"**The product:** {body['product']}",
             f"**Who pays:** {body['who_pays']['who']}: {body['who_pays']['why']}{cited(body['who_pays']['cites'])}",
             "**MVP**", "\n".join(f"- {m['feature']}" + (f": {m['why']}" if m["why"] else "") for m in body["mvp"]),
             "**Not in v1:** " + "; ".join(body["not_in_v1"])]
    if body["data_sources"]:
        lines += ["**Data sources**", "\n".join(f"- [{cell(d['name'])}]({d['url']})" + (f": {d['what']}" if d["what"]
                                                                                       else "")
                                                for d in body["data_sources"])]
    if body["rivals"]:
        lines += ["**Rivals and what they fail at**",
                  "\n".join(f"- {r['name']}: {r['fails_at']}{cited(r['cites'])}" for r in body["rivals"])]
    lines += [f"**Money:** {money['model']}, {money['price_range']} ({money['note']})"
              + (f": {money['why']}" if money["why"] else "") + ".",
              f"**First channel:** {body['channel']['first']}. "
              f"Seed keywords: {', '.join(body['channel']['keywords'])}.",
              "**Domain ideas** (unchecked): " + ", ".join(d["name"] for d in body["domain_ideas"]),
              f"**Effort:** {effort['build_days']:g} days of agent time, about ${effort['token_cost_usd']:,.2f} of "
              "tokens" + (f": {effort['why']}" if effort["why"] else "") + ".",
              "**Risks**", "\n".join(f"- {r}" for r in body["risks"]),
              f"**Kill rule:** {body['kill_rule']}",
              "**The validation test**",
              f"- Headline: {v['headline']}\n- Subhead: {v['subhead']}\n"
              + "\n".join(f"- Bullet: {b}" for b in v["bullets"])
              + f"\n- Call to action: {v['cta']}\n- The waiting-list question: {v['question']}\n- The bar: {v['bar']}",
              f"**The £{v['trial']['budget_gbp']} search trial:** keywords {', '.join(v['trial']['keywords'])}.",
              "\n".join(f"- Ad {n}: {a['headline'] + ': ' if a['headline'] else ''}{a['text']}"
                        for n, a in enumerate(v["trial"]["ads"], start=1))]
    if body["claims"]:
        lines += ["**From the evidence**", "\n".join(f"- {c['text']}{cited(c['cites'])}" for c in body["claims"])]
    lines += sources_md(sources, used_cites(body))
    return "\n\n".join(line for line in lines if line)


# ---------------------------------------------------------------------------------------------- pack and write

def lane_and_target(conn: sqlite3.Connection, row: dict, behind: list[dict]) -> tuple[str, str]:
    return radar.lane_of(row, behind, radar.hosts_to_projects(conn))


def own_hosts_of(conn: sqlite3.Connection, slug: str) -> set[str]:
    """The target project's own hosts: its project hosts and the host of its URL."""
    hosts = {host for host, project in radar.hosts_to_projects(conn).items() if project["slug"] == slug}
    project = db.row(conn, "SELECT url FROM projects WHERE slug = ?", (slug,))
    hosts.add(clean_host((project or {}).get("url") or "") or "")
    hosts.discard("")
    return hosts


def terms_of(row: dict, behind: list[dict]) -> list[str]:
    """What the site's pages are matched against for relevance: the opportunity's name and keywords, and the Search
    Console themes behind it."""
    return ([row["name"]] + [str(k) for k in loaded(row["keywords"], [])]
            + [s["title"] for s in behind if s["source"] == "gsc"])


def figures_for(conn: sqlite3.Connection, row: dict, lane: str, target: str, behind: list[dict],
                today: str | None = None, site: radar_pages.Site | None = None) -> dict:
    """The tracker's figures for the brief: the lane's own (for a change, with what the site already has: `site`),
    and the score parts the tracker measured itself (Keyword Planner's volume and bids, a dated deadline, the Wikipedia
    trend), which a brief may restate."""
    today = today or db.today()
    shown = radar.one(conn, row["id"])
    figures = modify_figures(conn, row, target, behind, today) if lane == "modify" else new_figures(conn, shown)
    if lane == "modify" and site is not None:
        figures["existing_pages"] = radar_pages.existing_pages(site, terms_of(row, behind))
    figures["measured_parts"] = {name: {k: part.get(k) for k in ("value", "evidence", "measured", "sources")}
                                 for name, part in shown["parts"].items() if part.get("measured")}
    return figures


def pack(conn: sqlite3.Connection, row: dict, today: str | None = None) -> dict:
    """GET .../brief-pack: what the runner gives the model for this opportunity's brief."""
    behind = radar.behind_of(conn, row)
    lane, target = lane_and_target(conn, row, behind)
    shown = radar.one(conn, row["id"])
    sources = sources_of(row, behind)
    site = radar_pages.site(sorted(own_hosts_of(conn, target))) if lane == "modify" else None
    return {
        "opportunity": {k: shown[k] for k in ("id", "key", "name", "who", "summary", "why_now", "keywords", "lane",
                                               "target_project", "score", "ceiling", "expected", "measured",
                                               "confidence", "state", "week")}
        | {"parts": {name: {k: part.get(k) for k in ("value", "evidence", "measured")}
                     for name, part in shown["parts"].items()},
           "panel": shown["panel"]},
        "lane": lane, "measured": figures_for(conn, row, lane, target, behind, today, site),
        "evidence": [{k: s[k] for k in ("cite", "kind", "source", "title", "url", "excerpt", "count", "figures")}
                     for s in sources],
        "required": list(REQUIRED[lane]), "tracker_fills": list(TRACKER_FIELDS[lane]), "shape": SHAPES[lane],
        "rules": RULES + (PAGE_RULES if lane == "modify" else []),
        "brief": shown["brief"] and {k: shown["brief"][k] for k in ("id", "version", "created_at")},
        "brief_due": shown["brief_due"], "brief_due_why": shown["brief_due_why"], "basis": basis(row, lane, target),
    }


def write(conn: sqlite3.Connection, row: dict, payload: dict, today: str | None = None) -> dict:
    """POST .../brief: check the body, put the tracker's figures in it, render it and store it as the next version."""
    if row["state"] not in radar.OPEN_STATES:
        raise Refused(409, f"it is {row['state']}: a brief is written for an open or watched opportunity")
    body = payload.get("body")
    if not isinstance(body, dict) or not body:
        raise BriefRefused(["body: the brief's fields, as an object"])
    behind = radar.behind_of(conn, row)
    lane, target = lane_and_target(conn, row, behind)
    own_hosts = own_hosts_of(conn, target) if lane == "modify" else set()
    site = radar_pages.site(sorted(own_hosts)) if lane == "modify" else None
    figures = figures_for(conn, row, lane, target, behind, today, site)
    sources = sources_of(row, behind)
    clean, reasons = check(lane, body, sources, figures, own_hosts, site)
    if reasons:
        raise BriefRefused(reasons)
    opportunity = {"id": row["id"], "name": row["name"]}
    markdown = render_modify(opportunity, clean, sources) if lane == "modify" else render_new(opportunity, clean,
                                                                                              sources)
    project = db.row(conn, "SELECT id FROM projects WHERE slug = ?", (target,)) if lane == "modify" else None
    found = db.row(conn, "SELECT MAX(version) AS v FROM opportunity_briefs WHERE opportunity_id = ?", (row["id"],))
    cost = payload.get("cost_usd")
    insert(conn, "opportunity_briefs", {
        "opportunity_id": row["id"], "version": (found["v"] or 0) + 1, "lane": lane,
        "target_project_id": project["id"] if project else None, "body": json.dumps(clean, sort_keys=True),
        "markdown": markdown, "engine": scrub(payload.get("engine") or "", 60),
        "cost_usd": round(float(cost), 4) if isinstance(cost, (int, float)) and math.isfinite(cost) else None,
        "run_id": payload.get("run_id"), "basis": basis(row, lane, target), "created_at": db.now()})
    return newest(conn, row["id"])


# ---------------------------------------------------------------------------------------------- Hand to <Site>

def theme_clicks(conn: sqlite3.Connection, host: str, themes: list[str]) -> dict | None:
    """Search Console clicks now for the queries of these themes on a host: every stored query row (top, nearly there
    and weak lists) whose words hold all of a theme's words. None when Search Console has nothing for the host."""
    doc = analytics_store.read(conn, "gsc").get(host)
    if not isinstance(doc, dict):
        return None
    rows = {}
    for name in ("queries", "query_opportunities", "query_weak"):
        for r in doc.get(name) or []:
            if isinstance(r, dict) and r.get("query"):
                rows[r["query"]] = r
    wanted = [set(radar.tokens(t)) for t in themes if radar.tokens(t)]
    matched = [r for q, r in rows.items() if any(w <= set(radar.tokens(q)) for w in wanted)]
    return {"clicks": sum(int(r.get("clicks") or 0) for r in matched),
            "impressions": sum(int(r.get("impressions") or 0) for r in matched), "queries": len(matched),
            "from": doc.get("first_day"), "to": doc.get("last_day")}


def clicks_now(conn: sqlite3.Connection, queries: list[dict]) -> dict | None:
    """The brief's themes' clicks in Search Console now, summed over their hosts (None when not measured)."""
    by_host: dict[str, list[str]] = {}
    for q in queries:
        if q.get("host"):
            by_host.setdefault(q["host"], []).append(q["theme"])
    found = [theme_clicks(conn, host, themes) for host, themes in by_host.items()]
    found = [f for f in found if f]
    if not found:
        return None
    return {"clicks": sum(f["clicks"] for f in found), "impressions": sum(f["impressions"] for f in found),
            "queries": sum(f["queries"] for f in found), "from": min((f["from"] for f in found if f["from"]),
                                                                       default=None),
            "to": max((f["to"] for f in found if f["to"]), default=None)}


def hand(conn: sqlite3.Connection, row: dict, who: str) -> dict:
    """Hand to <Site> (the owner's, from the console): the modify brief becomes a task in Now on the target project, owned
    by its owner agent when it is on (it works its assigned tasks first: ships within its level, else proposes), else
    by the owner (with the Open in Claude Code button). The opportunity is then 'handed' and never put back by a later pass;
    the clicks for the brief's queries now are kept as the outcome's before. Only the brief written for its target and
    evidence as they are now is handed (409 otherwise: Gaffer writes a new one), and a row stored before lanes keeps
    the lane and target it was handed under, so its outcome reaches that project's owner brief."""
    if who != "owner":
        raise Refused(403, f"Hand to is {config.OWNER_REF}'s: press it on the Demand page")
    if row["state"] not in radar.OPEN_STATES:
        raise Refused(409, f"it is {row['state']}: only an open or watched opportunity is handed")
    behind = radar.behind_of(conn, row)
    lane, target = lane_and_target(conn, row, behind)
    if lane != "modify":
        raise Refused(409, "it is a new product, not a change to a project we have: press Test this instead")
    brief = newest(conn, row["id"])
    if not brief or brief["lane"] != "modify":
        raise Refused(409, "it has no brief yet: Gaffer writes one for each of the top eight in Monday's pass")
    if brief["target_project"] != target:
        raise Refused(409, f"its brief is for '{brief['target_project']}' but it now changes '{target}': the brief is "
                           "out of date, and Gaffer rewrites it on its next hourly tick")
    why = due_why(brief, basis(row, lane, target))
    if why:
        raise Refused(409, f"the brief is out of date ({why}): Gaffer rewrites it on its next hourly tick")
    context = radar.Context(conn)
    shown = radar.target_of(context, target)
    if not shown or shown["status"] != "live":
        raise Refused(409, f"the target project '{target}' is not live")
    project = context.projects[target]
    owner = "agent" if shown["owner_on"] else "owner"
    detail = (f"From the demand radar (opportunity #{row['id']}, brief v{brief['version']}). "
              + ("Gaffer: this is assigned to you; work it first (ship it within your level, else propose it). "
                 if owner == "agent" else "")
              + "When it ships, mark this task done: four weeks later the radar pass reads the clicks for these "
                "queries and writes the outcome.\n\n" + brief["markdown"])
    task = planning.create(conn, "tasks", {
        "title": f"From the demand radar: {row['name']}"[:300], "lane": "now", "kind": "growth", "owner": owner,
        "priority": 2, "detail": detail}, project["id"])
    queries = brief["body"].get("queries") or []
    before = clicks_now(conn, queries)
    handoff = {"task_id": task["id"], "project": target, "project_name": project["name"], "owner": owner,
               "to": shown["hand_to"], "at": db.now(), "brief_version": brief["version"],
               "themes": [q["theme"] for q in queries],
               "before": before or (brief["body"].get("measure") or {}).get("before")}
    update(conn, "opportunities", row["id"], {"handoff": json.dumps(handoff), "lane": lane, "target_project": target,
                                              "updated_at": db.now()})
    radar.decide(conn, row["id"], "handed", f"Handed to {shown['hand_to']} (task #{task['id']})", who)
    return radar.one(conn, row["id"])


def record_outcome(conn: sqlite3.Connection, row: dict, body: dict, today: str | None = None) -> dict:
    """Four weeks after a handed task was done, the radar pass writes the outcome: clicks for the brief's queries
    before (kept at Hand to) and now (`clicks_after`, measured by the tracker when left out). Written once (409 after),
    into the opportunity and, as a review note, into the target project, whose owner brief carries it. `body.author`
    is who the API believed (radar_api.who): the note is the owner's only when they wrote it from the console."""
    today = today or db.today()
    if row["state"] != "handed":
        raise Refused(409, f"it is {row['state']}: only a handed opportunity has an outcome to write")
    written = loaded(row.get("outcome"), {})
    if written.get("kind") == "handed":
        raise Refused(409, f"its outcome is already written (on {written.get('on')}): {written.get('line', '')}")
    handoff = loaded(row.get("handoff"), {})
    task = db.row(conn, "SELECT id, done_at, project_id FROM tasks WHERE id = ?", (handoff.get("task_id"),))
    if not task:
        raise Refused(409, f"its task #{handoff.get('task_id')} was deleted: there is no change to measure")
    check_write_id(conn, task["project_id"])
    due = outcome_due_on(task)
    if not due:
        raise Refused(409, "its task is not done yet: the outcome is read four weeks after the change ships")
    if today < due:
        raise Refused(409, f"the outcome is read from {due} (four weeks after the task was done)")
    brief = newest(conn, row["id"])
    queries = (brief or {}).get("body", {}).get("queries") or []
    after = body.get("clicks_after")
    measured_now = clicks_now(conn, queries) if after is None else None
    if after is None and measured_now is None:
        raise Refused(422, "clicks_after: Search Console has nothing for the project's hosts now; send the figure")
    after = int(after) if after is not None else measured_now["clicks"]
    before = (handoff.get("before") or {}).get("clicks")
    change = after - before if before is not None else None
    note = scrub(body.get("note") or "", 1000)
    line = (f"{row['name']}: Search Console clicks for its queries "
            + (f"{before:,} before, {after:,} four weeks after the change shipped ({change:+,})" if before is not None
               else f"{after:,} four weeks after the change shipped (none measured before)")
            + ("" if measured_now is not None else "; the figure after was sent, not the tracker's own measure")
            + (f". {note}" if note else "."))
    outcome = {"kind": "handed", "on": today, "before": handoff.get("before"), "after": {
        "clicks": after, "measured": measured_now is not None, **({k: measured_now[k] for k in ("from", "to")}
                                                                  if measured_now else {})},
               "change": change, "note": note, "line": line, "task_id": handoff.get("task_id"),
               "run_id": body.get("run_id")}
    update(conn, "opportunities", row["id"], {"outcome": json.dumps(outcome), "updated_at": db.now()})
    insert(conn, "notes", {"project_id": task["project_id"], "kind": "review",
                           "title": f"Demand radar outcome: {row['name']}"[:300], "body": line,
                           "author": "owner" if body.get("author") == "owner" else "agent", "created_at": db.now()})
    return radar.one(conn, row["id"])


def project_outcomes(conn: sqlite3.Connection, project_slug: str, limit: int = 5) -> list[dict]:
    """The owner brief's `radar_outcomes`: what the changes handed to this project did, newest first."""
    found = db.rows(conn, """SELECT id, name, outcome FROM opportunities WHERE state = 'handed' AND target_project = ?
                             AND outcome != '' ORDER BY updated_at DESC LIMIT ?""", (project_slug, limit))
    return [{"opportunity_id": r["id"], "name": r["name"], "line": loaded(r["outcome"], {}).get("line", "")}
            for r in found]
