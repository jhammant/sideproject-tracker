"""Exercise radar collectors offline using synthetic provider responses."""
import json
import pathlib
import sys
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

from collectors_support import conn, no_network, serve  # noqa: E402,F401

import pytest  # noqa: E402

from app import analytics_store, db  # noqa: E402
from app.collectors import common, gsc, radar as collectors  # noqa: E402
from app.logic import radar  # noqa: E402

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "radar"
NOW = datetime(2026, 4, 21, 12, 0, tzinfo=timezone.utc)
JSON = {"content-type": "application/json"}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(collectors, "PAUSE", 0)


def fixture_data(name):
    path = FIXTURES / name
    return json.loads(path.read_text()) if name.endswith(".json") else path.read_text()


def robots(name):
    return 200, {"content-type": "text/plain"}, fixture_data(f"robots_{name}.txt")


def signals(c, source):
    return [dict(r) for r in c.execute("SELECT * FROM signals WHERE source = ? ORDER BY id", (source,))]


def state(c, name):
    return radar.source_states(c).get(name)


def opportunity(c, key="orchard-pails", article="Orchard pail exchange", state_="open"):
    now = db.now()
    c.execute("INSERT INTO opportunities(key, name, wiki_article, week, state, first_seen, updated_at) "
              "VALUES(?, ?, ?, ?, ?, ?, ?)", (key, key.replace("-", " ").title(), article, radar.week_of(), state_,
                                             now, now))
    c.commit()


# ---------------------------------------------------------------------------------------------- robots.txt

def test_robots_rules_follow_rfc_9309_wildcards_anchors_and_the_longest_match():
    # Arrange
    rules = collectors.robots_rules("User-agent: other\nDisallow: /\n\nUser-agent: *\nDisallow: /private\n"
                                    "Allow: /private/ok\nDisallow: /*.pdf$\nDisallow: /*/print$\n")

    # Act and Assert
    assert collectors.robots_allows(rules, "/api/search.json")
    assert not collectors.robots_allows(rules, "/private/x")
    assert collectors.robots_allows(rules, "/private/ok/page")
    assert not collectors.robots_allows(rules, "/files/a.pdf")
    assert collectors.robots_allows(rules, "/files/a.pdf?x=1")
    assert not collectors.robots_allows(rules, "/guide/print")


def test_a_group_naming_our_user_agent_wins_over_the_star_group():
    # Arrange
    rules = collectors.robots_rules("User-agent: *\nDisallow: /\n\nUser-agent: sideprojects-monitor\nAllow: /\n")

    # Act and Assert
    assert collectors.robots_allows(rules, "/anything")


def test_the_fixture_robots_files_refuse_reddit_and_the_itunes_api_and_allow_govuk_and_data_gov_uk():
    # Arrange
    reddit = collectors.robots_rules(fixture_data("robots_reddit.txt"))
    itunes = collectors.robots_rules(fixture_data("robots_itunes.txt"))
    govuk = collectors.robots_rules(fixture_data("robots_govuk.txt"))
    dgu = collectors.robots_rules(fixture_data("robots_datagovuk.txt"))

    # Act and Assert
    assert not collectors.robots_allows(reddit, "/r/AskUK/search.json?q=x")
    assert not collectors.robots_allows(itunes, "/search?term=bin&country=gb")
    assert not collectors.robots_allows(itunes, "/gb/rss/customerreviews/id=1/sortby=mostrecent/json")
    assert collectors.robots_allows(govuk, "/api/search.json?q=x")
    assert not collectors.robots_allows(govuk, "/search/all?q=x")
    assert collectors.robots_allows(dgu, "/search?q=&sort=recent&page=1")


# ---------------------------------------------------------------------------------------------- Hacker News

def algolia(extra=None):
    """Synthetic Algolia answers, by query and tags, plus any extra hits a test adds."""
    by_query = fixture_data("hn_search.json")["by_query"]

    def answer(request):
        q = parse_qs(urlsplit(str(request.url)).query)
        key = f"{q['query'][0]} | {q['tags'][0]}"
        hits = by_query.get(key, []) + (extra or {}).get(key, [])
        return 200, JSON, json.dumps({"hits": hits})
    return answer


def test_hacker_news_keeps_asks_from_the_sample_week_without_authors(conn):
    # Arrange
    extra = {'"is there a tool" | (story,comment)': [{
        "objectID": "777", "_tags": ["comment", "author_someone"], "author": "someone", "story_id": 700,
        "story_title": "Ask HN: What do you use for invoices?", "points": None, "num_comments": None,
        "comment_text": "Is there a tool that chases late invoices? I'd pay for one. Mail me at jo@example.com",
        "created_at": "2026-04-19T10:00:00Z"}]}
    site = serve({("hn.algolia.com", "/robots.txt"): 404, "hn.algolia.com": algolia(extra)})

    # Act
    summary = collectors.collect_hn(conn, now=NOW)

    # Assert
    found = {s["key"]: s for s in signals(conn, "hn")}
    assert set(found) == {"990000000001", "990000000002", "777"}
    assert found["990000000001"]["url"] == "https://news.ycombinator.com/item?id=990000000001"
    assert found["990000000002"]["title"] == "Comment on: Ask HN: Alternative to a paper kiln rota?"
    ask = found["777"]
    assert ask["title"] == "Comment on: Ask HN: What do you use for invoices?"
    assert "jo@example.com" not in ask["excerpt"] and "[email]" in ask["excerpt"]
    assert all("someone" not in json.dumps(s) for s in found.values())
    assert "author" not in json.loads(ask["detail"])
    assert site.paths("hn.algolia.com")[0] == "/robots.txt"
    assert summary.startswith(f"{len(found)} asks kept") and state(conn, "hn")["status"] == "connected"


def test_hacker_news_collects_once_a_week_unless_forced(conn):
    # Arrange
    site = serve({("hn.algolia.com", "/robots.txt"): 404, "hn.algolia.com": algolia()})
    collectors.collect_hn(conn, now=NOW)
    asked = len(site.requests)

    # Act
    again = collectors.collect_hn(conn, now=NOW)
    forced = collectors.collect_hn(conn, force=True, now=NOW)

    # Assert
    assert again.startswith("already collected this week")
    assert len(site.requests) > asked and forced.endswith("searches")


@pytest.mark.parametrize("robots_status", [404, 503])
def test_hacker_news_not_answering_fails_the_run_and_marks_the_source_failing(conn, robots_status):
    # Arrange: the search is down (robots.txt answers 404), or the whole host is (robots.txt answers 503)
    serve({("hn.algolia.com", "/robots.txt"): robots_status, "hn.algolia.com": 503})

    # Act
    with pytest.raises(common.CollectorError):
        collectors.collect_hn(conn, now=NOW)

    # Assert
    assert state(conn, "hn")["status"] == "failing"


# ---------------------------------------------------------------------------------------------- Reddit and the App Store

def test_reddit_is_not_connected_while_its_robots_txt_disallows_everything(conn):
    # Arrange
    site = serve({("www.reddit.com", "/robots.txt"): robots("reddit")})

    # Act
    summary = collectors.collect_reddit(conn, now=NOW)

    # Assert
    assert summary.startswith("not connected: www.reddit.com's robots.txt disallows")
    assert site.paths("www.reddit.com") == ["/robots.txt"]            # nothing else was asked
    assert state(conn, "reddit")["status"] == "not_connected" and signals(conn, "reddit") == []


def test_reddit_search_is_read_without_authors_if_robots_txt_ever_allows_it(conn):
    # Arrange
    post = {"id": "abc", "title": "Is there an app for bin days?", "permalink": "/r/AskUK/comments/abc/x/",
            "selftext": "u/someone told me to ask", "score": 12, "num_comments": 4, "author": "someone"}
    serve({("www.reddit.com", "/robots.txt"): 404,
           "www.reddit.com": (200, JSON, json.dumps({"data": {"children": [{"data": post}]}}))})
    conn.execute("INSERT INTO settings(key, value) VALUES('radar_reddit_subreddits', '[\"AskUK\"]')")

    # Act
    collectors.collect_reddit(conn, now=NOW)

    # Assert
    stored = signals(conn, "reddit")
    assert [(s["key"], s["url"]) for s in stored] == [("abc", "https://www.reddit.com/r/AskUK/comments/abc/x/")]
    assert "someone" not in json.dumps(stored)


def test_the_app_store_is_not_connected_while_apple_disallows_the_search_api(conn):
    # Arrange
    site = serve({("itunes.apple.com", "/robots.txt"): robots("itunes")})

    # Act
    summary = collectors.collect_appstore(conn, now=NOW)

    # Assert
    assert "itunes.apple.com's robots.txt disallows /search" in summary
    assert site.paths("itunes.apple.com") == ["/robots.txt"]
    assert state(conn, "appstore")["status"] == "not_connected"


def test_app_store_reviews_keep_only_one_and_two_stars_and_no_reviewer_if_ever_allowed(conn):
    # Arrange
    feed = {"feed": {"entry": [
        {"id": {"label": "1"}, "im:rating": {"label": "1"}, "title": {"label": "Wrong day again"},
         "content": {"label": "Missed my bins twice"}, "author": {"name": {"label": "Jo Bloggs"}}},
        {"id": {"label": "2"}, "im:rating": {"label": "5"}, "title": {"label": "Great"}, "content": {"label": "ok"}}]}}

    def itunes(request):
        if request.url.path == "/search":
            return 200, JSON, json.dumps({"results": [{"trackId": 42, "trackName": "BinApp", "averageUserRating": 2.5,
                                                       "userRatingCount": 80, "trackViewUrl": "https://apps.apple.com/gb/app/id42"}]})
        return 200, JSON, json.dumps(feed)
    serve({("itunes.apple.com", "/robots.txt"): 404, "itunes.apple.com": itunes})
    conn.execute("INSERT INTO settings(key, value) VALUES('radar_appstore_terms', '[\"bin collection\"]')")

    # Act
    collectors.collect_appstore(conn, now=NOW)

    # Assert
    stored = signals(conn, "appstore")
    assert [(s["title"], s["count"]) for s in stored] == [("BinApp: Wrong day again", 1.0)]
    assert "Bloggs" not in json.dumps(stored)


# ---------------------------------------------------------------------------------------------- GOV.UK

def govuk():
    by_query = fixture_data("govuk_search.json")["by_query"]

    def answer(request):
        q = parse_qs(urlsplit(str(request.url)).query)
        assert q["filter_public_timestamp"] == ["from:2026-04-14"]
        return 200, JSON, json.dumps({"results": by_query.get(q.get("q", ["open_consultation"])[0], [])})
    return answer


def test_govuk_keeps_consultations_and_titles_that_create_a_deadline_or_duty(conn):
    # Arrange
    serve({("www.gov.uk", "/robots.txt"): robots("govuk"), "www.gov.uk": govuk()})

    # Act
    summary = collectors.collect_govuk(conn, now=NOW)

    # Assert
    stored = {s["title"]: s for s in signals(conn, "govuk")}
    assert set(stored) == {"Sharing kiln space in Clayfen", "Tile depots must register their racks"}
    consultation = stored["Sharing kiln space in Clayfen"]
    assert consultation["url"].startswith("https://www.gov.uk/government/consultations/")
    assert json.loads(consultation["detail"])["document_type"] == "open_consultation"
    duty = json.loads(stored["Tile depots must register their racks"]["detail"])
    assert (duty["cue"], duty["date_mentioned"]) == ("must", "12 May 2026")
    assert all(s["url"].startswith("https://www.gov.uk/") for s in stored.values())
    assert "announcements, consultations and guidance" in summary


# ---------------------------------------------------------------------------------------------- data.gov.uk

def test_data_gov_uk_reads_the_recent_list_a_few_per_publisher_daily(conn):
    # Arrange
    page = fixture_data("datagovuk_recent_page1.html")
    site = serve({("www.data.gov.uk", "/robots.txt"): robots("datagovuk"),
                  "www.data.gov.uk": (200, {"content-type": "text/html"}, page)})

    # Act
    collectors.collect_datagovuk(conn, now=NOW)
    again = collectors.collect_datagovuk(conn, now=NOW)

    # Assert
    stored = signals(conn, "datagovuk")
    publishers = [json.loads(s["detail"])["publisher"] for s in stored]
    assert publishers.count("Clayfen Sample Office") == collectors.DGU_PER_PUBLISHER
    assert publishers.count("Slipmere Tile Desk") == 1
    assert "Clayfen wash days" not in {s["title"] for s in stored}
    first = stored[0]
    assert first["title"] == "Clayfen pail stops"
    assert first["url"] == ("https://www.data.gov.uk/dataset/00000000-0000-4000-8000-000000000001/"
                            "clayfen-pail-stops")
    assert json.loads(first["detail"]) == {"publisher": "Clayfen Sample Office", "updated": "20 April 2026"}
    assert again.startswith("already collected today")
    assert len(site.paths("www.data.gov.uk")) == 1 + collectors.DGU_PAGES


# ---------------------------------------------------------------------------------------------- Wikipedia

def test_wikipedia_measures_each_opportunity_article_trend_and_peak(conn):
    # Arrange
    opportunity(conn)
    views = fixture_data("wikipedia_waste_collection.json")["items"]
    site = serve({("wikimedia.org", "/robots.txt"): 404,
                  "wikimedia.org": (200, JSON, json.dumps({"items": views}))})

    # Act
    collectors.collect_wikipedia(conn, now=NOW)

    # Assert
    [stored] = signals(conn, "wikipedia")
    detail = json.loads(stored["detail"])
    last3 = sum(v["views"] for v in views[-3:])
    year_ago = sum(v["views"] for v in views[-15:-12])
    assert stored["count"] == last3 == detail["recent"]
    assert detail["yoy_pct"] == round((last3 / year_ago - 1) * 100, 1)
    assert detail["peak_month"] == "June" and len(detail["months"]) == len(views)
    assert stored["url"] == "https://en.wikipedia.org/wiki/Orchard_pail_exchange"
    assert "/Orchard_pail_exchange/monthly/2024040100/2026033100" in str(site.requests[-1].url)
    shown = radar.one(conn, 1)
    assert shown["parts"]["growth"]["measured"] == "wikipedia"


def test_an_article_with_no_views_is_named_and_nothing_is_guessed(conn):
    # Arrange
    opportunity(conn, article="No such article here")
    serve({("wikimedia.org", "/robots.txt"): 404, "wikimedia.org": 404})

    # Act
    summary = collectors.collect_wikipedia(conn, now=NOW)

    # Assert
    assert "no views for No such article here" in summary and signals(conn, "wikipedia") == []
    assert radar.one(conn, 1)["parts"]["growth"]["value"] is None


# ---------------------------------------------------------------------------------------------- own Search Console

def store_gsc(c, doc):
    analytics_store.replace(c, "gsc", "2026-03-21", "2026-04-19", {"pailpal.example": doc})
    c.commit()


def test_search_console_themes_come_from_the_stored_queries_ranking_fifth_or_worse(conn):
    # Arrange
    rows = fixture_data("gsc_pailpal.json")["rows"]
    store_gsc(conn, {"queries": rows[:5], "query_opportunities": rows[5:], "first_day": "2026-03-21",
                     "last_day": "2026-04-19"})

    # Act
    summary = collectors.collect_gsc(conn, now=NOW)

    # Assert
    stored = {s["title"]: s for s in signals(conn, "gsc")}
    assert set(stored) == {"peel pail rota", "lid exchange", "return cracked pail slipmere"}
    theme = stored["peel pail rota"]
    detail = json.loads(theme["detail"])
    assert theme["key"] == "pailpal.example:peel pail rota" and theme["url"] == "https://pailpal.example/"
    rota = {r["query"]: r for r in rows if "peel pail rota" in r["query"]}
    assert detail["position"] >= radar.WEAK_POSITION and detail["queries"] == len(rota)
    assert theme["count"] == sum(r["impressions"] for r in rota.values())
    assert summary.startswith(f"{len(stored)} query themes")


def test_search_console_prefers_the_weak_query_list_the_gsc_collector_now_keeps(conn):
    # Arrange
    store_gsc(conn, {"queries": [{"query": "ignored strong query", "impressions": 9000, "position": 2.0}],
                     "query_weak": [{"query": "council tax rebate checker", "impressions": 400, "clicks": 0,
                                     "position": 34.0}]})

    # Act
    collectors.collect_gsc(conn, now=NOW)

    # Assert
    [theme] = signals(conn, "gsc")
    assert theme["title"] == "council tax rebate checker" and json.loads(theme["detail"])["no_page"] is True


def test_search_console_is_not_connected_until_the_gsc_collector_has_run(conn):
    # Act
    summary = collectors.collect_gsc(conn, now=NOW)

    # Assert
    assert summary.startswith("not connected") and state(conn, "gsc")["status"] == "not_connected"


def test_the_gsc_collector_keeps_the_most_shown_queries_ranking_fifth_or_worse():
    # Arrange
    class Api:
        def query(self, site_url, span, dimension, limit):
            if dimension == "date":
                return []
            return [{"keys": ["top query"], "clicks": 50, "impressions": 900, "position": 1.5},
                    {"keys": ["deep query"], "clicks": 0, "impressions": 700, "position": 41.0},
                    {"keys": ["near query"], "clicks": 2, "impressions": 300, "position": 6.0}]

    # Act
    doc, failed = gsc.read_property(Api(), "sc-domain:example.com", "example.com", {"from": "a", "to": "b"})

    # Assert
    assert failed == []
    assert [q["query"] for q in doc["query_weak"]] == ["deep query", "near query"]
