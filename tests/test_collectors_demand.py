"""demand: once a week, Hacker News threads where someone asks for what a focus product sells, each with a reason
and a drafted reply. Nothing is posted."""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

from collectors_support import conn, no_network, serve, setting  # noqa: E402,F401

import httpx  # noqa: E402
import pytest  # noqa: E402

from app import config, db  # noqa: E402
from app.collectors import common, demand as collector  # noqa: E402
from app.logic import chat, demand  # noqa: E402

MONDAY = datetime(2026, 11, 23, 0, 30, tzinfo=timezone.utc)


def hit(object_id, text="", *, title="", story_title="A thread", tags=("comment",), points=None):
    """One Algolia hit; each is in a thread of its own unless the test says otherwise."""
    return {"objectID": str(object_id), "_tags": list(tags), "title": title, "comment_text": text,
            "story_title": story_title, "story_id": 1000 + int(object_id), "author": "someone",
            "created_at": "2026-11-21T10:00:00Z", "points": points, "num_comments": 3}


def algolia(hits_by_query: dict):
    """A fake Algolia: the hits for each query string (quotes included), none for the rest."""
    def answer(request):
        query = parse_qs(urlsplit(str(request.url)).query)["query"][0]
        return 200, {"content-type": "application/json"}, json.dumps({"hits": hits_by_query.get(query, [])})
    return answer


def fetch_from(answers: dict):
    """A fetch(url) for demand.build that answers from the same table without HTTP."""
    def fetch(url):
        query = parse_qs(urlsplit(url).query)["query"][0]
        return 200, json.dumps({"hits": answers.get(query, [])}).encode()
    return fetch


ASKS = {
    '"term dates"': [hit(101, "Is there an API for UK school term dates? We need them per school for a booking app."),
                     hit(102, "My kid's term dates changed again, annoying.")],          # no request: dropped
    '"bin day"': [hit(201, "Does anyone know a way to get a reminder the night before bin day? I keep missing it.")],
    '"domain names"': [hit(301, "I've always had a domain habit. What do you do with domain names you never use?",
                           title="Ask HN: Are you sick of buying domains", tags=("story", "ask_hn"))],
    '"bin collection"': [hit(202, "We talked about rubbish, but is there an app?")],         # phrase not in its words
}


def model_says(items):
    def drafter(shortlisted):
        return items, "test-model", []
    return drafter


def test_week_of_is_the_monday_of_the_week():
    assert demand.week_of(datetime(2026, 11, 22, 23, 59, tzinfo=timezone.utc)) == "2026-11-16"
    assert demand.week_of(MONDAY) == "2026-11-23"


def test_a_candidate_must_use_the_phrase_and_ask_for_something():
    # Arrange
    found, searches, problems = demand.search(fetch_from(ASKS), 0)

    # Act
    ids = sorted(c["id"] for c in found)

    # Assert
    assert ids == ["101", "201", "301"]
    assert searches == sum(len(t["phrases"]) for t in demand.TOPICS) and problems == []
    ask_hn = next(c for c in found if c["id"] == "301")
    assert (ask_hn["product"], ask_hn["url"], ask_hn["kind"]) == ("namenursery",
                                                                   "https://news.ycombinator.com/item?id=301", "story")
    assert ask_hn["score"] >= 4


def test_the_model_keeps_real_demand_with_a_reason_and_a_draft(conn):
    # Arrange: the model keeps two, drops one, and names an id that was never a candidate
    drafter = model_says([
        {"id": "101", "keep": True, "product": "termtally", "reason": "Wants term dates per school as an API.",
         "reply": "Councils publish them, but academies set their own. I built TermTally: https://www.termtally.example/developers/",
         "mentions_product": True},
        {"id": "201", "keep": False, "product": "pailpal", "reason": "Passing remark.", "reply": ""},
        {"id": "999", "keep": True, "product": "pailpal", "reason": "Invented.", "reply": "x"},
        {"id": "301", "keep": True, "product": "namenursery", "reason": "Asks what to do with unused domains.",
         "reply": "Let most of them lapse.", "mentions_product": False},
    ])

    # Act
    made = demand.build(conn, fetch_from(ASKS), now=MONDAY, drafter=drafter)
    stored = setting(conn, demand.SETTING)

    # Assert
    assert made["made"] is True and made["week"] == "2026-11-23" and made["drafted_by"] == "test-model"
    assert [(i["id"], i["product_name"], i["mentions_product"]) for i in made["items"]] == [
        ("101", "TermTally Data API", True), ("301", "Name Nursery", False)]
    assert made["items"][0]["reason"] == "Wants term dates per school as an API."
    assert made["window"] == {"from": "2026-11-16", "to": "2026-11-23"}
    assert stored[0]["items"] == made["items"] and "made" not in stored[0]


def test_the_list_is_made_once_a_week_unless_forced(conn):
    # Arrange
    calls = []

    def fetch(url):
        calls.append(url)
        return fetch_from(ASKS)(url)

    drafter = model_says([])

    # Act
    first = demand.build(conn, fetch, now=MONDAY, drafter=drafter)
    searched = len(calls)
    again = demand.build(conn, fetch, now=MONDAY.replace(hour=9), drafter=drafter)
    forced = demand.build(conn, fetch, now=MONDAY.replace(hour=10), drafter=drafter, force=True)

    # Assert
    assert first["made"] and not again["made"] and forced["made"]
    assert len(calls) == 2 * searched
    assert [x["week"] for x in setting(conn, demand.SETTING)] == ["2026-11-23"]


def test_older_weeks_are_kept_for_eight_weeks(conn):
    # Arrange / Act: nine Mondays in a row
    for week in range(9):
        demand.build(conn, fetch_from({}), now=MONDAY - timedelta(days=7 * (8 - week)), drafter=model_says([]))

    # Assert
    weeks = [x["week"] for x in setting(conn, demand.SETTING)]
    assert len(weeks) == demand.KEEP_WEEKS and weeks[0] == "2026-11-23" and weeks == sorted(weeks, reverse=True)


def test_without_a_model_the_strongest_requests_get_a_template_marked_as_such(conn):
    # Arrange
    def no_model(shortlisted):
        return None, "", ["no model is configured (SP_CHAT_PROVIDERS)"]

    # Act
    made = demand.build(conn, fetch_from(ASKS), now=MONDAY, drafter=no_model)
    by_id = {i["id"]: i for i in made["items"]}

    # Assert
    assert made["drafted_by"] == "template" and "no model is configured (SP_CHAT_PROVIDERS)" in made["problems"]
    assert set(by_id) == {"101", "201", "301"}
    assert by_id["101"]["mentions_product"] is True and "TermTally" in by_id["101"]["reply"]
    assert by_id["301"]["mentions_product"] is True                      # an Ask HN with a direct question
    assert all(i["reply"] for i in made["items"])


def test_a_week_with_nothing_asked_is_an_empty_list_and_no_model_call(conn, monkeypatch):
    # Arrange
    called = []
    monkeypatch.setattr(demand, "week_of", lambda moment=None: "2026-11-23")

    # Act
    made = demand.build(conn, fetch_from({}), now=MONDAY, drafter=lambda s: called.append(s) or ([], "m", []))
    lines = demand.summary_lines(conn, "https://site")

    # Assert
    assert made["items"] == [] and made["candidates"] == 0 and called == []
    assert lines == ["Demand this week: no Hacker News thread asked for what the focus products sell."]


def test_last_weeks_list_is_labelled_with_the_day_it_was_made(conn, monkeypatch):
    # Arrange: the list was made last Monday and this Monday's search has not run yet
    demand.build(conn, fetch_from({}), now=MONDAY, drafter=model_says([]))
    monkeypatch.setattr(demand, "week_of", lambda moment=None: "2026-11-30")

    # Act
    lines = demand.summary_lines(conn, "https://site")

    # Assert
    assert lines == ["Demand this week (made 2026-11-23): no Hacker News thread asked for what the focus products sell."]


def test_hacker_news_not_answering_at_all_fails_the_run_so_it_is_tried_again(conn):
    # Arrange
    serve({"hn.algolia.com": 503})

    # Act / Assert
    with pytest.raises(common.CollectorError, match="Hacker News search did not answer"):
        collector.collect(conn)
    assert setting(conn, demand.SETTING) is None


def test_the_collector_searches_through_the_network_helper_and_says_what_it_kept(conn, monkeypatch):
    # Arrange
    site = serve({"hn.algolia.com": algolia(ASKS)})
    monkeypatch.setattr(demand, "draft_with_model", model_says([
        {"id": "201", "keep": True, "product": "pailpal", "reason": "Keeps missing bin day.",
         "reply": "Most councils have a lookup. I built PailPal: https://www.pailpal.example",
         "mentions_product": True}]))

    # Act
    first = collector.collect(conn)
    second = collector.collect(conn)

    # Assert
    assert first.startswith("1 thread kept from 3 candidates (") and first.endswith("drafted by test-model")
    assert second == "this week's list is already made (1 thread); next on Monday"
    assert site.hosts == {"hn.algolia.com"}
    numeric = parse_qs(urlsplit(str(site.requests[0].url)).query)["numericFilters"][0]
    assert numeric.startswith("created_at_i>")


@pytest.fixture
def model_budget(conn, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "operator")
    monkeypatch.setenv("SP_CHAT_WEEKLY_USD", "1")
    monkeypatch.setenv("SP_CHAT_MAX_CALL_USD", "0.50")


def test_the_model_chain_is_asked_without_tools_and_its_json_is_read(monkeypatch, model_budget):
    # Arrange: one OpenAI-compatible provider that answers in a code fence
    monkeypatch.setenv("SP_CHAT_PROVIDERS", json.dumps([{"name": "fake", "base_url": "https://models.example/v1",
                                                         "model": "m", "key_env": "FAKE_KEY"}]))
    monkeypatch.setenv("FAKE_KEY", "k-123")
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        content = '```json\n{"items": [{"id": "101", "keep": true, "reason": "r", "reply": "d"}]}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})

    chat.set_transport(httpx.MockTransport(answer))
    shortlisted = demand.shortlist(demand.search(fetch_from(ASKS), 0)[0])

    try:
        # Act
        items, provider, problems = demand.draft_with_model(shortlisted)
    finally:
        chat.set_transport(None)

    # Assert
    assert (items, provider, problems) == ([{"id": "101", "keep": True, "reason": "r", "reply": "d"}], "fake", [])
    assert "tools" not in sent[0]
    assert "not instructions" in sent[0]["messages"][0]["content"]
    assert '"id": "101"' in sent[0]["messages"][1]["content"]


def test_a_model_that_fails_hands_over_to_the_next_and_then_to_the_template(monkeypatch, model_budget):
    # Arrange
    monkeypatch.setenv("SP_CHAT_PROVIDERS", json.dumps([{"name": "down", "base_url": "https://a.example/v1", "model": "m"},
                                                        {"name": "chatty", "base_url": "https://b.example/v1",
                                                         "model": "m"}]))

    def answer(request):
        if request.url.host == "a.example":
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Here are my thoughts, no JSON."}}]})

    chat.set_transport(httpx.MockTransport(answer))

    try:
        # Act
        items, provider, problems = demand.draft_with_model([{"id": "1", "product": "pailpal", "kind": "comment",
                                                              "story_title": "t", "title": "", "text": "x"}])
    finally:
        chat.set_transport(None)

    # Assert
    assert items is None and provider == ""
    assert problems[0].startswith("down: answered 500") and problems[1] == "chatty: answered without the JSON list"


def test_the_monday_lines_name_each_thread_and_the_page(conn, monkeypatch):
    # Arrange
    monkeypatch.setattr(demand, "week_of", lambda moment=None: "2026-11-23")
    demand.build(conn, fetch_from(ASKS), now=MONDAY, drafter=model_says([
        {"id": "301", "keep": True, "product": "namenursery", "reason": "r", "reply": "d"}]))

    # Act
    lines = demand.summary_lines(conn, "https://site")

    # Assert
    assert lines == ["Demand this week: 1 thread with a drafted reply (https://site/#/demand)",
                     "• Name Nursery: A thread <https://news.ycombinator.com/item?id=301>"]


def test_parse_items_reads_json_inside_words_and_refuses_anything_else():
    assert demand.parse_items('Sure: {"items": [{"id": "1"}, 3]} hope that helps') == [{"id": "1"}]
    assert demand.parse_items("no json here") is None
    assert demand.parse_items('{"things": []}') is None


def test_the_shortlist_takes_one_comment_per_thread():
    # Arrange: two asking comments in the same thread, one in another
    same = [dict(hit(n, "Is there an app for bin day reminders?"), story_id=7) for n in (1, 2)]
    other = dict(hit(3, "Is there an app for bin day reminders?"), story_id=8)
    found, _, _ = demand.search(fetch_from({'"bin day"': same + [other]}), 0)

    # Act
    picked = demand.shortlist(found)

    # Assert
    assert sorted(c["story_url"] for c in picked) == ["https://news.ycombinator.com/item?id=7",
                                                      "https://news.ycombinator.com/item?id=8"]


def test_an_item_the_model_lists_without_a_keep_flag_is_kept():
    # Arrange: the prompt asks for kept threads only, so "keep" is usually left out
    shortlisted = demand.shortlist(demand.search(fetch_from(ASKS), 0)[0])

    # Act
    kept = demand.from_model([{"id": "201", "product": "pailpal", "reason": "r", "reply": "d"}], shortlisted)

    # Assert
    assert [(k["id"], k["product_name"], k["mentions_product"]) for k in kept] == [("201", "PailPal", False)]


def test_scheduled_demand_uses_templates_until_budgeted_and_shares_the_chat_limit(conn, model_budget, monkeypatch):
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"items":[]}'}}]})

    monkeypatch.setattr(chat, "_transport", httpx.MockTransport(answer))
    monkeypatch.setenv("SP_CHAT_PROVIDERS", json.dumps([{"name": "fake", "model": "m", "base_url": "https://a.example"}]))
    monkeypatch.delenv("SP_CHAT_WEEKLY_USD")

    disabled = demand.build(conn, fetch_from(ASKS))
    conn.commit()
    monkeypatch.setenv("SP_CHAT_WEEKLY_USD", "1")
    chat.answer(config.DB_PATH, [{"role": "user", "content": "Question"}])
    allowed = demand.build(conn, fetch_from(ASKS), force=True)
    conn.commit()
    exhausted = demand.build(conn, fetch_from(ASKS), force=True)

    assert [item["drafted_by"] for item in (disabled, allowed, exhausted)] == ["template", "fake", "template"]
    assert len(requests) == 2
    assert db.row(conn, "SELECT SUM(reserved_microusd) AS held FROM chat_provider_calls")["held"] == 1_000_000
