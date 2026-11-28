"""The demand radar, part 2 (24 Nov 2026): two lanes ranked on their own, fair ranking (expected, measured), growth
from a dated GOV.UK deadline, the seed keywords, the brief (the tracker's figures, checked citations, no invented
numbers), Hand to <Site>, the owner brief's assigned work, the outcome, Test this with the brief's validation spec and
Plan the build. Fixtures only: no network."""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_support import client, connect, put_traffic, sql  # noqa: E402,F401

from app import analytics_store, db  # noqa: E402
from app.logic import radar  # noqa: E402

CONSOLE = {"Sec-Fetch-Site": "same-origin"}
TODAY = "2026-11-24"
WINDOW = {"from": "2026-10-24", "to": "2026-11-22"}            # 30 days: a month, as Search Console gave it


def signal(test_client, source, key, title, **extra) -> int:
    conn = connect(test_client)
    made, _ = radar.put_signal(conn, source, key, extra.pop("kind", "ask"), title, **extra)
    conn.commit()
    conn.close()
    return made


def garden_theme(test_client, host="pailpal.example", impressions=5400, position=8.2, clicks=12) -> int:
    return signal(test_client, "gsc", f"{host}:garden waste collection", "garden waste collection",
                  kind="query_theme", url=f"https://{host}/", count=impressions, theme=host,
                  excerpt="3 queries, e.g. leeds garden waste collection",
                  detail={"host": host, "queries": 3, "clicks": clicks, "position": position, "window": WINDOW,
                          "examples": ["leeds garden waste collection", "garden waste collection dates"]})


def ask(test_client, key="ev1", title="Ask HN: is there a tool to find EV charger grants for flats?") -> int:
    return signal(test_client, "hn", key, title, url=f"https://news.ycombinator.com/item?id={key}", count=48,
                  excerpt="I'd pay for something that tells me which grant my block of 40 flats can claim")


def item(key, name, **extra) -> dict:
    return {"key": key, "name": name, "who": "people with the need", "summary": f"{name}, wanted",
            "parts": {"test_cost": {"value": 5, "evidence": "a landing page and a search ad"}}, **extra}


def garden(theme_id, **extra) -> dict:
    return {**item("garden-waste-collection-dates", "Garden waste collection dates", signal_ids=[theme_id],
                   keywords=["garden waste collection"],
                   evidence=[{"title": "Leeds garden waste collections", "url": "https://www.leeds.gov.uk/bins"}],
                   parts={"demand": {"value": 4, "evidence": "5,400 impressions"},
                          "weakness": {"value": 3, "evidence": "ranks 8.2"},
                          "test_cost": {"value": 5, "evidence": "a page"}}), **extra}


def ev(ask_id, **extra) -> dict:
    return {**item("ev-charger-grants-flats", "EV charger grants for flats", signal_ids=[ask_id],
                   keywords=["EV charger grant", "ev charger grant", "flat ev charger"],
                   evidence=[{"title": "OZEV grant guidance for flats", "url": "https://www.gov.uk/guidance/ev-flats"}],
                   parts={"money": {"value": 3, "evidence": "I'd pay"},
                          "test_cost": {"value": 5, "evidence": "a page"}}), **extra}


def put(test_client, *opportunities):
    return test_client.put("/api/demand/opportunities", json={"opportunities": list(opportunities)})


def modify_body(theme_id, **extra) -> dict:
    return {"change": "Add a page for each council with its garden-waste dates, linked from the bin-day pages.",
            "pages": [{"kind": "add", "path": "/garden-waste/{council}",
                       "what": "next garden-waste date, sign-up link, the council's price and renewal date where its "
                               "data has them"}],
            "effort": {"size": "S", "why": "built from the council data PailPal already has"},
            "risks": ["Councils publish their garden-waste dates late"],
            "claims": [{"text": "Garden waste collection is shown 5,400 times a month at position 8.2",
                        "cites": [f"s{theme_id}"]}], **extra}


def new_body(ask_id, **extra) -> dict:
    return {"product": "A grant finder for EV chargers in blocks of flats",
            "who_pays": {"who": "Flat owners and managing agents", "why": "they would pay to know which grant a block "
                         "of 40 flats can claim", "cites": [f"s{ask_id}"]},
            "mvp": ["Grant checker by postcode", {"feature": "Installer list", "why": "approved installers only"},
                    "Deadline alerts"],
            "not_in_v1": ["Payments", "Installer booking"],
            "data_sources": [{"name": "OZEV guidance", "url": "https://www.gov.uk/guidance/ev-flats",
                              "what": "the grant rules"}],
            "rivals": [{"name": "Council pages", "fails_at": "the rules sit in scattered PDFs", "cites": ["e1"]}],
            "money": {"model": "lead fee", "price_range": "£20-40 a qualified lead"},
            "channel": {"first": "search", "keywords": ["ev charger grant flats", "flat ev charger grant",
                                                        "ozev grant flats", "landlord ev grant", "ev chargepoint grant"]},
            "domain_ideas": ["evgrantfinder.co.uk", "flatcharge.uk"],
            "effort": {"build_days": 3, "token_cost_usd": 25},
            "risks": ["The grant scheme ends"], "kill_rule": "Kill it if under 3% join in 7 days",
            "validation": {"headline": "Find the EV charger grant for your block", "subhead": "See what your flats can "
                           "claim, and by when", "bullets": ["Every grant in one place", "Approved installers",
                                                             "Deadline alerts"],
                           "cta": "Join the waiting list", "question": "Do you own, rent or manage the block?",
                           "trial": {"keywords": ["ev charger grant flats", "flat ev charger grant"],
                                     "ads": [{"headline": "EV grants for flats", "text": "See what your block can claim"},
                                             {"headline": "Flat EV chargers", "text": "Grants, installers, deadlines"}]}},
            **extra}


def write_brief(test_client, opportunity_id, body, **extra):
    return test_client.post(f"/api/demand/opportunities/{opportunity_id}/brief",
                            json={"body": body, "markdown": "ignored", "engine": "claude", "cost_usd": 0.21, **extra})


def money_for_pailpal(test_client, visitors=100, revenue=0.5):
    """28 days of PailPal visits and revenue: 2,800 visits and £14.00, so £0.005 a visit."""
    put_traffic(test_client, "pailpal.example", {n: visitors for n in range(1, 29)})
    for n in range(1, 29):
        day = (date.fromisoformat(db.today()) - timedelta(days=n)).isoformat()
        sql(test_client, "INSERT INTO project_metrics(project_id, day, metric, value, source) "
                         "SELECT id, ?, 'revenue_gbp', ?, 'manual' FROM projects WHERE slug = 'pailpal'", (day, revenue))


def give_owner(test_client, slug="pailpal"):
    asked = test_client.patch(f"/api/projects/{slug}/owner", json={"owner_enabled": True, "author": "owner"}).json()
    approved = test_client.post(f"/api/actions/{asked['owner_enabled_request']['id']}/approve", json={},
                                headers=CONSOLE)
    assert approved.status_code == 200, approved.text


def search_console(test_client, host="pailpal.example", clicks=12):
    conn = connect(test_client)
    analytics_store.replace(conn, "gsc", WINDOW["from"], WINDOW["to"], {host: {
        "first_day": WINDOW["from"], "last_day": WINDOW["to"],
        "queries": [{"query": "leeds garden waste collection", "clicks": clicks, "impressions": 900, "position": 7.0}],
        "query_weak": [{"query": "garden waste collection dates", "clicks": 3, "impressions": 4500, "position": 8.4},
                       {"query": "bin day leeds", "clicks": 40, "impressions": 800, "position": 6.0}]}})
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------------------------- lanes

def test_a_theme_from_one_live_projects_search_console_defaults_to_a_change_to_that_project(client):
    # Arrange
    theme = garden_theme(client)
    hn = ask(client)

    # Act
    ids = put(client, garden(theme), ev(hn)).json()["ids"]
    changed, new = (client.get(f"/api/demand/opportunities/{i}").json() for i in ids)

    # Assert
    assert (changed["lane"], changed["target_project"]) == ("modify", "pailpal")
    assert changed["target"]["name"] == "PailPal" and changed["target"]["hand_to"] == "You (no owner on)"
    assert (new["lane"], new["target_project"], new["target"]) == ("new", "", None)
    assert sql(client, "SELECT lane, target_project FROM opportunities ORDER BY id") == [
        {"lane": "modify", "target_project": "pailpal"}, {"lane": "new", "target_project": ""}]


def test_themes_from_two_projects_or_from_a_project_that_is_not_live_default_to_new(client):
    # Arrange
    pailpal, minigame = garden_theme(client), garden_theme(client, host="minigame.example.com")
    sql(client, "UPDATE projects SET status = 'paused' WHERE slug = 'minigame'")
    paused_only = garden_theme(client, host="minigame.example.com", impressions=900)

    # Act
    ids = put(client, garden(pailpal, signal_ids=[pailpal, minigame]),
              item("paused-site-gap", "Paused site gap", signal_ids=[paused_only])).json()["ids"]

    # Assert
    lanes = [client.get(f"/api/demand/opportunities/{i}").json()["lane"] for i in ids]
    assert lanes == ["new", "new"]


def test_a_change_needs_a_live_project_and_the_refusal_names_where(client):
    # Act
    left_null = put(client, item("n", "N", lane=None, target_project=None))
    idea = put(client, item("a", "A", lane="modify", target_project="someday"))
    unknown = put(client, item("b", "B", lane="modify", target_project="no-such-site"))
    no_target = put(client, item("c", "C", lane="modify"))
    named = put(client, item("d", "D", lane="modify", target_project="minigame"))
    new_with_target = put(client, item("e", "E", lane="new", target_project="minigame"))

    # Assert
    assert idea.status_code == 422 and "opportunities[0].target_project: 'someday' is idea" in idea.json()["detail"]
    assert unknown.status_code == 422 and "no project with the slug 'no-such-site'" in unknown.json()["detail"]
    assert no_target.status_code == 422 and "names the live project it changes" in no_target.json()["detail"]
    assert named.status_code == 200 and new_with_target.status_code == 200 and left_null.status_code == 200
    assert sql(client, "SELECT key, lane, target_project FROM opportunities ORDER BY key") == [
        {"key": "d", "lane": "modify", "target_project": "minigame"},
        {"key": "e", "lane": "new", "target_project": ""},
        {"key": "n", "lane": "new", "target_project": ""}]


def test_the_eight_are_the_top_three_changes_and_the_top_five_new_ideas_each_ranked_on_its_own(client):
    # Arrange: 4 changes and 6 new ideas, sent worst first
    changes = [item(f"change-{n}", f"Change {n}", lane="modify", target_project="pailpal",
                    parts={"demand": {"value": n, "evidence": "impressions"}}) for n in range(1, 5)]
    ideas = [item(f"idea-{n}", f"Idea {n}", lane="new", parts={"money": {"value": n, "evidence": "I'd pay"}})
             for n in range(0, 6)]

    # Act
    answer = put(client, *changes, *ideas).json()
    page = client.get("/api/demand/radar").json()

    # Assert
    assert [o["key"] for o in page["top_by_lane"]["modify"]] == ["change-4", "change-3", "change-2"]
    assert [o["key"] for o in page["top_by_lane"]["new"]] == ["idea-5", "idea-4", "idea-3", "idea-2", "idea-1"]
    assert [o["key"] for o in page["top"]] == [o["key"] for o in page["top_by_lane"]["modify"]
                                               + page["top_by_lane"]["new"]]
    assert {o["lane"] for o in page["top"][:3]} == {"modify"} and {o["lane"] for o in page["top"][3:]} == {"new"}
    assert [o["key"] for o in answer["top"]] == [o["key"] for o in page["top"]]
    assert set(answer["top_by_lane"]) == {"modify", "new"}


# ---------------------------------------------------------------------------------------------- fair ranking

def test_ranking_is_by_expected_and_a_tie_goes_to_more_measured_parts_while_unknowns_stay_unknown(client):
    # Arrange: both prove 23 and could reach 100; only one has a measured part
    unmeasured = item("unmeasured", "Unmeasured", lane="new", parts={"test_cost": {"value": 5, "evidence": "a page"},
                                                                       "fit": {"value": 5, "evidence": "our data"}})
    measured = item("measured", "Measured", lane="new", parts={"demand": {"value": 5, "evidence": "50k searches"}})

    # Act
    put(client, unmeasured, measured)
    found = client.get("/api/demand/opportunities").json()["opportunities"]

    # Assert
    assert [(o["key"], o["score"], o["ceiling"], o["expected"], o["measured"]) for o in found] == [
        ("measured", 23, 100, 62, 1), ("unmeasured", 23, 100, 62, 0)]
    assert found[0]["confidence"] == "low"
    assert found[0]["parts"]["money"]["value"] is None and found[0]["parts"]["money"]["evidence"] == ""


def test_a_dated_govuk_deadline_sets_growth_and_a_weaker_wikipedia_trend_never_lowers_it(client, monkeypatch):
    # Arrange
    monkeypatch.setattr(db, "today", lambda: TODAY)
    rule = signal(client, "govuk", "/guidance/payrolling-benefits", "Payrolling benefits in kind: new rules",
                  kind="deadline", url="https://www.gov.uk/guidance/payrolling-benefits",
                  detail={"date_mentioned": "April 2027", "cue": "new rules"})
    signal(client, "wikipedia", "Fringe benefits tax", "Fringe benefits tax", kind="trend",
           detail={"article": "Fringe benefits tax", "recent": 9000, "yoy_pct": -40.0})
    payroll = item("payrolling-benefits", "Payrolling benefits in kind", lane="new", signal_ids=[rule],
                   wiki_article="Fringe benefits tax")

    # Act
    [opportunity_id] = put(client, payroll).json()["ids"]
    growth = client.get(f"/api/demand/opportunities/{opportunity_id}").json()["parts"]["growth"]

    # Assert
    assert (growth["value"], growth["measured"]) == (5, "govuk")
    assert "1 April 2027, 4 months ahead" in growth["evidence"]
    assert [(g["source"], g["value"]) for g in growth["sources"]] == [("govuk", 5), ("wikipedia", 0)]


# ---------------------------------------------------------------------------------------------- seed keywords

def test_seed_keywords_are_every_open_opportunitys_keywords_once_for_keyword_planner(client):
    # Arrange
    many = item("many", "Many", lane="new", keywords=[f"keyword {n}" for n in range(30)])
    ids = put(client, ev(ask(client)), garden(garden_theme(client)), many,
              item("gone", "Gone", lane="new", keywords=["dismissed keyword"])).json()["ids"]
    client.post(f"/api/demand/opportunities/{ids[3]}/dismiss", json={"reason": "not ours"}, headers=CONSOLE)

    # Act
    answer = client.get("/api/demand/keywords.csv")
    lines = answer.text.splitlines()

    # Assert
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/csv")
    assert lines.count("EV charger grant") == 1 and "ev charger grant" not in lines     # once, whatever the case
    assert {"flat ev charger", "garden waste collection", "keyword 0", "keyword 29"} <= set(lines)
    assert "dismissed keyword" not in lines and len(lines) == len(set(line.lower() for line in lines)) == 33
    assert client.get("/api/demand/radar").json()["seed_keywords"] == lines


def test_seed_keywords_stop_at_two_hundred(client):
    # Arrange
    put(client, *[item(f"k{n}", f"K {n}", lane="new", keywords=[f"word {n} {m}" for m in range(30)])
                  for n in range(8)])

    # Act
    lines = client.get("/api/demand/keywords.csv").text.splitlines()

    # Assert
    assert len(lines) == radar.MAX_SEED_KEYWORDS == 200


# ---------------------------------------------------------------------------------------------- the brief

def test_the_brief_pack_carries_the_trackers_figures_and_the_evidence_to_cite(client):
    # Arrange
    money_for_pailpal(client)
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]

    # Act
    pack = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()

    # Assert
    measured = pack["measured"]
    [query] = measured["queries"]
    assert (pack["lane"], measured["target"]["slug"]) == ("modify", "pailpal")
    assert (query["cite"], query["impressions"], query["clicks"], query["position"]) == (f"s{theme}", 5400, 12, 8.2)
    assert query["gain_clicks_month"] == round(5400 * (11.0 - 3.3) / 100)        # position 8 -> 3 by the table
    assert measured["expected_gain"]["clicks_month"] == 416
    assert {"position": "3", "ctr_pct": 11.0} in measured["expected_gain"]["ctr_table"]
    assert measured["project_28d"]["visits"] == 2800 and measured["project_28d"]["revenue_gbp"] == 14.0
    assert measured["expected_gain"]["revenue_per_visit_gbp"] == 0.005
    assert measured["expected_gain"]["revenue_gbp_month"] == 2.08
    assert measured["who"]["who"] == "a session with the owner" and measured["measure"]["before"]["clicks"] == 12
    assert [e["cite"] for e in pack["evidence"]] == [f"s{theme}", "e1"]
    assert "change" in pack["required"] and pack["shape"]["pages"] and pack["rules"]
    assert pack["brief"] is None and pack["brief_due"] is True


def test_a_change_brief_is_stored_with_the_trackers_figures_in_place_of_the_models(client):
    # Arrange
    money_for_pailpal(client)
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    invented = modify_body(theme, queries=[{"theme": "made up", "impressions": 99999}],
                           expected_gain={"clicks_month": 50000}, target="pailpal")

    # Act
    first = write_brief(client, opportunity_id, invented)
    second = write_brief(client, opportunity_id, modify_body(theme))
    newest = client.get(f"/api/demand/opportunities/{opportunity_id}/brief").json()
    shown = client.get(f"/api/demand/opportunities/{opportunity_id}").json()

    # Assert
    assert first.status_code == 201, first.text
    body = first.json()["brief"]["body"]
    assert [q["theme"] for q in body["queries"]] == ["garden waste collection"]
    assert body["expected_gain"]["clicks_month"] == 416 and body["effort"]["who"] == "a session with the owner"
    assert "expected_gain" in body["tracker_filled"]
    markdown = first.json()["brief"]["markdown"]
    assert "about **416 clicks a month**" in markdown and "£0.0050 a visit" in markdown and "ignored" not in markdown
    assert (second.status_code, second.json()["version"], newest["version"]) == (201, 2, 2)
    assert shown["brief"]["version"] == 2 and shown["brief_due"] is False
    assert shown["brief"]["line"].startswith("Add a page for each council")
    assert sql(client, "SELECT engine, cost_usd FROM opportunity_briefs WHERE version = 2") == [
        {"engine": "claude", "cost_usd": 0.21}]


def test_a_missing_field_or_an_uncited_claim_is_refused_with_every_reason(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    body = new_body(hn, mvp=["Only one feature"],
                    rivals=[{"name": "Council pages", "fails_at": "scattered PDFs"}],
                    claims=[{"text": "People ask for it", "cites": ["s999"]}])
    del body["kill_rule"]

    # Act
    answer = write_brief(client, opportunity_id, body)

    # Assert
    assert answer.status_code == 422
    reasons = answer.json()["detail"]
    assert "mvp: 3 to 6 features (got 1)" in reasons
    assert "kill_rule: required" in reasons
    assert any(r.startswith("rivals[0].cites: a claim cites a signal") for r in reasons)
    assert "claims[0].cites: 's999' is not a signal or an evidence link behind this opportunity" in reasons
    assert sql(client, "SELECT COUNT(*) AS n FROM opportunity_briefs")[0]["n"] == 0


def test_an_invented_number_is_refused_but_a_cited_rounded_or_small_one_is_not(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    invented = new_body(hn, who_pays={"who": "Flat owners", "why": "2,000 blocks asked for it", "cites": [f"s{hn}"]})
    social_proof = new_body(hn, validation={**new_body(hn)["validation"], "subhead": "Join 500 managing agents"})
    honest = new_body(hn, who_pays={"who": "Flat owners", "why": "a block of about 40 flats would pay, 48 points on "
                                    "Hacker News", "cites": ["https://news.ycombinator.com/item?id=ev1"]})

    # Act
    refused = write_brief(client, opportunity_id, invented)
    copy_refused = write_brief(client, opportunity_id, social_proof)
    accepted = write_brief(client, opportunity_id, honest)

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"][0].startswith("who_pays.why: 2,000 is in none of the sources it cites")
    assert copy_refused.status_code == 422 and copy_refused.json()["detail"][0].startswith("validation.subhead: 500")
    assert accepted.status_code == 201, accepted.text
    body = accepted.json()["brief"]["body"]
    assert body["who_pays"]["cites"] == [f"s{hn}"]                       # the link resolved to its signal
    assert body["domain_ideas"] == [{"name": "evgrantfinder.co.uk", "status": "unchecked"},
                                    {"name": "flatcharge.uk", "status": "unchecked"}]
    assert body["money"]["note"] == "suggestion: prices are the owner's"
    assert body["validation"]["bar"].startswith("at least 3% of visitors join the waiting list")
    assert body["data_sources"][0]["url"] == "https://www.gov.uk/guidance/ev-flats"


def test_a_round_number_is_not_known_from_a_date_or_the_click_through_table(client):
    # Arrange: 28 days of money (its window's dates are 2026 and 1-31) and the click-through table (27.6, 15.8 ...)
    money_for_pailpal(client)
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    invented = modify_body(theme, change="Add garden-waste pages: this brings 2,000 more visitors and 20 sign-ups a "
                                         "day.")
    the_ctr = modify_body(theme, change="Add garden-waste pages: 30 more clicks a day.")
    honest = modify_body(theme, change="Add garden-waste pages for the 2026 season: about 5,000 impressions a month "
                                       "sit at position 8 now, and about 400 more clicks a month are there to win.")

    # Act
    refused = write_brief(client, opportunity_id, invented)
    ctr_refused = write_brief(client, opportunity_id, the_ctr)
    accepted = write_brief(client, opportunity_id, honest)

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"][0].startswith("change: 2,000, 20 is in none of the sources behind this opportunity")
    assert ctr_refused.status_code == 422 and ctr_refused.json()["detail"][0].startswith("change: 30 is in none")
    assert accepted.status_code == 201, accepted.text         # 5,400 -> 5,000; 416 -> 400; the year of its window


def test_every_free_text_field_is_checked_for_invented_numbers(client):
    # Arrange
    theme, hn = garden_theme(client), ask(client)
    changed, new = put(client, garden(theme), ev(hn)).json()["ids"]
    a_price = modify_body(theme, pages=[{"kind": "add", "path": "/garden-waste/{council}",
                                         "what": "price £57.85 a year, 93,412 households"}],
                          effort={"size": "S", "why": "35 councils a day"})
    invented = new_body(hn, mvp=["Grant checker", {"feature": "Installer list", "why": "used by 4,500 agents"},
                                 "Alerts"],
                        not_in_v1=["Payments for 250 managing agents"], kill_rule="Kill it if under 120 join",
                        money={"model": "lead fee", "price_range": "£20-40 a lead", "why": "installers pay £75 now"},
                        effort={"build_days": 3, "token_cost_usd": 25, "why": "14 days of work"},
                        channel={"first": "a newsletter of 80,000", "keywords": new_body(hn)["channel"]["keywords"]},
                        who_pays={"who": "the 600 biggest managing agents", "why": "a block of 40 flats would pay",
                                  "cites": [f"s{hn}"]})
    restated = new_body(hn, money={"model": "lead fee", "price_range": "£20-40 a lead",
                                   "why": "£20-40 is what a lead is worth to an installer"},
                        effort={"build_days": 3, "token_cost_usd": 25, "why": "3 days, about $25 of tokens"},
                        kill_rule="Kill it if under 3% join in 7 days or the £25 trial brings no sign-up")

    # Act
    page_refused = write_brief(client, changed, a_price)
    new_refused = write_brief(client, new, invented)
    accepted = write_brief(client, new, restated)

    # Assert
    assert page_refused.status_code == 422
    assert [r.split(":")[0] for r in page_refused.json()["detail"]] == ["pages[0].what", "effort.why"]
    assert "57.85, 93,412 is in none" in page_refused.json()["detail"][0]
    assert new_refused.status_code == 422
    assert sorted(r.split(":")[0] for r in new_refused.json()["detail"]) == [
        "channel.first", "effort.why", "kill_rule", "money.why", "mvp[1].why", "not_in_v1[0]", "who_pays.who"]
    assert accepted.status_code == 201, accepted.text
    assert sql(client, "SELECT COUNT(*) AS n FROM opportunity_briefs")[0]["n"] == 1


def test_a_link_in_a_brief_is_one_of_the_opportunitys_sources_or_the_target_sites_own(client):
    # Arrange
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    outside = modify_body(theme, change="Add the pages and [apply here](https://evil.example.com/x).",
                          risks=["See https://evil.example.com/y for more"])
    own = modify_body(theme, change="Add a page like https://pailpal.example/garden-waste/leeds for each council, as "
                                    "[Leeds does](https://www.leeds.gov.uk/bins).")

    # Act
    refused = write_brief(client, opportunity_id, outside)
    accepted = write_brief(client, opportunity_id, own)

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"] == [
        "change: https://evil.example.com/x is not a signal or an evidence link behind this opportunity (cite a "
        "source as s<id> or e<n>, or leave the link out)",
        "risks[0]: https://evil.example.com/y is not a signal or an evidence link behind this opportunity (cite a "
        "source as s<id> or e<n>, or leave the link out)"]
    assert accepted.status_code == 201, accepted.text
    assert "evil.example.com" not in "".join(r["markdown"] for r in sql(client, "SELECT markdown FROM "
                                                                                "opportunity_briefs"))


def test_a_theme_without_a_position_has_no_gain_worked_out_rather_than_none_gained(client):
    # Arrange
    theme = garden_theme(client, position=None)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]

    # Act
    pack = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()
    written = write_brief(client, opportunity_id, modify_body(theme, claims=None))

    # Assert
    [query] = pack["measured"]["queries"]
    assert (query["impressions"], query["position"], query["gain_clicks_month"]) == (5400, None, None)
    gain = pack["measured"]["expected_gain"]
    assert gain["clicks_month"] is None and gain["revenue_gbp_month"] is None and "no average position" in \
        gain["why_none"]
    assert written.status_code == 201, written.text
    markdown = written.json()["brief"]["markdown"]
    assert "**Expected gain:** not worked out: Search Console gave no impressions or no average position" in markdown
    assert "about **0 clicks" not in markdown and "position – to 3" not in markdown


def test_a_brief_may_restate_the_trackers_own_measured_parts(client):
    # Arrange: Keyword Planner measured 13,000 searches a month for it
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    client.post("/api/demand/import", json={"csv": "Keyword\tAvg. monthly searches\tCompetition\n"
                                                   "ev charger grant\t13,000\tLow\n", "filename": "kp.csv"})
    body = new_body(hn, claims=[{"text": "About 13,000 searches a month for EV charger grants", "cites": [f"s{hn}"]}])

    # Act
    pack = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()
    answer = write_brief(client, opportunity_id, body)

    # Assert
    assert pack["measured"]["measured_parts"]["demand"]["measured"] == "keyword_planner"
    assert answer.status_code == 201, answer.text


def test_a_data_source_must_be_a_link_from_the_evidence(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    body = new_body(hn, data_sources=[{"name": "Somewhere", "url": "https://example.com/made-up"}])

    # Act
    answer = write_brief(client, opportunity_id, body)

    # Assert
    assert answer.status_code == 422
    assert answer.json()["detail"] == ["data_sources[0].url: a link from this opportunity's signals or evidence (a "
                                       "data.gov.uk dataset, GOV.UK guidance)"]


def test_a_brief_is_due_again_when_the_evidence_or_the_lane_changes(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    write_brief(client, opportunity_id, new_body(hn))
    before = client.get(f"/api/demand/opportunities/{opportunity_id}").json()["brief_due"]

    # Act
    put(client, ev(hn, evidence=[{"title": "OZEV grant guidance for flats", "url": "https://www.gov.uk/guidance/ev-flats"},
                                 {"title": "A new thread", "url": "https://news.ycombinator.com/item?id=2"}]))
    after = client.get(f"/api/demand/opportunities/{opportunity_id}").json()["brief_due"]

    # Assert
    assert (before, after) == (False, True)


def test_a_brief_for_a_dismissed_opportunity_is_refused(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    client.post(f"/api/demand/opportunities/{opportunity_id}/dismiss", json={"reason": "not ours"}, headers=CONSOLE)

    # Act
    answer = write_brief(client, opportunity_id, new_body(hn))
    missing = client.get(f"/api/demand/opportunities/{opportunity_id}/brief")

    # Assert
    assert answer.status_code == 409 and missing.status_code == 404


# ---------------------------------------------------------------------------------------------- Hand to <Site>

def test_hand_to_site_gives_the_owner_the_task_and_its_brief_lists_it_first(client):
    # Arrange
    give_owner(client)
    search_console(client)
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    brief = write_brief(client, opportunity_id, modify_body(theme)).json()["brief"]

    # Act
    handed = client.post(f"/api/demand/opportunities/{opportunity_id}/hand", headers=CONSOLE)
    again = put(client, garden(theme)).json()
    owner_brief = client.get("/api/projects/pailpal/owner").json()

    # Assert
    assert handed.status_code == 200, handed.text
    shown = handed.json()
    assert shown["state"] == "handed" and shown["decided_by"] == "owner"
    assert shown["handoff"]["owner"] == "agent" and shown["handoff"]["to"] == "Gaffer · PailPal"
    assert shown["handoff"]["before"]["clicks"] == 12 + 3                # the two queries holding "garden waste collection"
    [task] = sql(client, "SELECT * FROM tasks WHERE id = ?", (shown["handoff"]["task"]["id"],))
    assert (task["owner"], task["lane"], task["kind"]) == ("agent", "now", "growth")
    assert brief["markdown"] in task["detail"] and "assigned to you" in task["detail"]
    assert again["skipped"][0]["state"] == "handed" and again["created"] == 0
    assert list(owner_brief)[:5] == ["generated_at", "today", "agent_name", "project", "assigned"]
    assert [t["id"] for t in owner_brief["assigned"]] == [task["id"]]
    assert owner_brief["assigned_total"] == 1 and "ship" in owner_brief["assigned_rule"]


def test_hand_to_a_site_with_no_owner_gives_owner_the_task_with_the_claude_button(client):
    # Arrange
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    write_brief(client, opportunity_id, modify_body(theme))

    # Act
    shown = client.post(f"/api/demand/opportunities/{opportunity_id}/hand", headers=CONSOLE).json()

    # Assert
    assert shown["handoff"]["owner"] == "owner" and shown["handoff"]["to"] == "You (no owner on)"
    assert shown["handoff"]["task"]["owner"] == "owner" and shown["handoff"]["task"]["open_in_claude"]
    assert client.get("/api/projects/pailpal/owner").json()["assigned"] == []


def test_hand_to_is_owners_needs_a_brief_and_is_only_for_a_change(client):
    # Arrange
    theme, hn = garden_theme(client), ask(client)
    changed, new = put(client, garden(theme), ev(hn)).json()["ids"]
    write_brief(client, new, new_body(hn))

    # Act
    by_runner = client.post(f"/api/demand/opportunities/{changed}/hand")
    no_brief = client.post(f"/api/demand/opportunities/{changed}/hand", headers=CONSOLE)
    a_new_idea = client.post(f"/api/demand/opportunities/{new}/hand", headers=CONSOLE)

    # Assert
    assert by_runner.status_code == 403
    assert no_brief.status_code == 409 and "no brief yet" in no_brief.json()["detail"]
    assert a_new_idea.status_code == 409 and "press Test this" in a_new_idea.json()["detail"]
    assert sql(client, "SELECT state FROM opportunities ORDER BY id") == [{"state": "open"}, {"state": "open"}]


def test_hand_to_refuses_a_brief_written_for_another_site_or_older_evidence(client):
    # Arrange: a brief for PailPal; then the pass moves the change to Minigame, and another one's evidence grows
    theme = garden_theme(client)
    other = signal(client, "gsc", "pailpal.example:garden waste prices", "garden waste prices", kind="query_theme",
                   url="https://pailpal.example/", count=900, theme="pailpal.example",
                   detail={"host": "pailpal.example", "clicks": 2, "position": 9.0, "window": WINDOW})
    moved, grown = put(client, garden(theme), garden(other, key="garden-waste-prices",
                                                    name="Garden waste prices")).json()["ids"]
    assert write_brief(client, moved, modify_body(theme)).status_code == 201
    assert write_brief(client, grown, modify_body(other, claims=None)).status_code == 201
    put(client, garden(theme, lane="modify", target_project="minigame"),
        garden(other, key="garden-waste-prices", name="Garden waste prices",
               evidence=[{"title": "A new council page", "url": "https://www.york.gov.uk/garden-waste"}]))
    page = {o["id"]: o for o in client.get("/api/demand/radar").json()["opportunities"]}

    # Act
    to_wrong_site = client.post(f"/api/demand/opportunities/{moved}/hand", headers=CONSOLE)
    out_of_date = client.post(f"/api/demand/opportunities/{grown}/hand", headers=CONSOLE)

    # Assert
    assert to_wrong_site.status_code == 409
    assert to_wrong_site.json()["detail"].startswith("its brief is for 'pailpal' but it now changes 'minigame'")
    assert out_of_date.status_code == 409 and "the brief is out of date" in out_of_date.json()["detail"]
    assert page[moved]["brief_due"] is True and page[grown]["brief_due"] is True       # the page disables Hand too
    assert sql(client, "SELECT COUNT(*) AS n FROM tasks WHERE title LIKE 'From the demand radar%'") == [{"n": 0}]
    assert sql(client, "SELECT state FROM opportunities ORDER BY id") == [{"state": "open"}, {"state": "open"}]


def test_a_row_stored_before_lanes_keeps_its_lane_when_handed_so_its_outcome_reaches_the_owner_brief(client,
                                                                                                   monkeypatch):
    # Arrange: stored by part 1 (no lane), briefed under the tracker's default (a change to PailPal)
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    sql(client, "UPDATE opportunities SET lane = '', target_project = '' WHERE id = ?", (opportunity_id,))
    write_brief(client, opportunity_id, modify_body(theme))
    task_id = client.post(f"/api/demand/opportunities/{opportunity_id}/hand",
                          headers=CONSOLE).json()["handoff"]["task"]["id"]
    client.patch(f"/api/tasks/{task_id}", json={"lane": "done"})
    due = (date.fromisoformat(db.today()) + timedelta(days=28)).isoformat()
    monkeypatch.setattr(db, "today", lambda: due)

    # Act
    client.post(f"/api/demand/opportunities/{opportunity_id}/outcome", json={"clicks_after": 90})
    outcomes = client.get("/api/projects/pailpal/owner").json()["radar_outcomes"]

    # Assert
    assert sql(client, "SELECT lane, target_project FROM opportunities") == [
        {"lane": "modify", "target_project": "pailpal"}]
    assert [o["opportunity_id"] for o in outcomes] == [opportunity_id]


def test_the_outcome_is_written_once_and_a_script_cannot_sign_its_note_as_owner(client, monkeypatch):
    # Arrange
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    write_brief(client, opportunity_id, modify_body(theme))
    task_id = client.post(f"/api/demand/opportunities/{opportunity_id}/hand",
                          headers=CONSOLE).json()["handoff"]["task"]["id"]
    client.patch(f"/api/tasks/{task_id}", json={"lane": "done"})
    due = (date.fromisoformat(db.today()) + timedelta(days=28)).isoformat()
    monkeypatch.setattr(db, "today", lambda: due)

    # Act
    first = client.post(f"/api/demand/opportunities/{opportunity_id}/outcome",
                        json={"clicks_after": 90, "author": "owner"})
    again = client.post(f"/api/demand/opportunities/{opportunity_id}/outcome", json={"clicks_after": 120})

    # Assert
    assert first.status_code == 201, first.text
    assert again.status_code == 409 and f"already written (on {due})" in again.json()["detail"]
    assert first.json()["outcome"]["after"]["clicks"] == 90
    assert sql(client, "SELECT author FROM notes WHERE title LIKE 'Demand radar outcome%'") == [{"author": "agent"}]


def test_the_outcome_is_written_four_weeks_after_the_handed_task_is_done(client, monkeypatch):
    # Arrange
    theme = garden_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    write_brief(client, opportunity_id, modify_body(theme))
    task_id = client.post(f"/api/demand/opportunities/{opportunity_id}/hand",
                          headers=CONSOLE).json()["handoff"]["task"]["id"]
    early = client.post(f"/api/demand/opportunities/{opportunity_id}/outcome", json={"clicks_after": 90})
    client.patch(f"/api/tasks/{task_id}", json={"lane": "done"})
    due = (date.fromisoformat(db.today()) + timedelta(days=28)).isoformat()
    too_soon = client.post(f"/api/demand/opportunities/{opportunity_id}/outcome", json={"clicks_after": 90})

    # Act
    monkeypatch.setattr(db, "today", lambda: due)
    written = client.post(f"/api/demand/opportunities/{opportunity_id}/outcome", json={"clicks_after": 90})

    # Assert
    assert early.status_code == 409 and "not done yet" in early.json()["detail"]
    assert too_soon.status_code == 409 and due in too_soon.json()["detail"]
    assert written.status_code == 201, written.text
    outcome = written.json()["outcome"]
    assert (outcome["before"]["clicks"], outcome["after"]["clicks"], outcome["change"]) == (12, 90, 78)
    assert "12 before, 90 four weeks after the change shipped (+78)" in outcome["line"]
    assert outcome["after"]["measured"] is False and "sent, not the tracker's own measure" in outcome["line"]
    assert sql(client, "SELECT kind, title FROM notes WHERE title LIKE 'Demand radar outcome%'") == [
        {"kind": "review", "title": "Demand radar outcome: Garden waste collection dates"}]
    assert client.get("/api/projects/pailpal/owner").json()["radar_outcomes"][0]["line"] == outcome["line"]


# ---------------------------------------------------------------------------------------------- Test this, Plan the build

def test_test_this_puts_the_briefs_validation_spec_into_the_page_task(client):
    # Arrange
    hn = ask(client)
    [opportunity_id] = put(client, ev(hn)).json()["ids"]
    write_brief(client, opportunity_id, new_body(hn))

    # Act
    test = client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()

    # Assert
    [task] = sql(client, "SELECT detail FROM tasks WHERE id = ?", (test["task"]["id"],))
    for text in ("Headline: Find the EV charger grant for your block", "Bullet: Approved installers",
                 "Call to action: Join the waiting list", "question: Do you own, rent or manage the block?",
                 "The bar: at least 3% of visitors join the waiting list",
                 "search trial's keywords: ev charger grant flats, flat ev charger grant",
                 "EV grants for flats: See what your block can claim"):
        assert text in task["detail"]


def passed_test(test_client) -> dict:
    hn = ask(test_client)
    [opportunity_id] = put(test_client, ev(hn)).json()["ids"]
    write_brief(test_client, opportunity_id, new_body(hn))
    test = test_client.post(f"/api/demand/opportunities/{opportunity_id}/test", json={}, headers=CONSOLE).json()
    return test


def test_plan_the_build_makes_one_task_per_mvp_feature_and_sets_the_idea_project_building(client):
    # Arrange
    test = passed_test(client)
    before_pass = client.post(f"/api/demand/tests/{test['id']}/plan", headers=CONSOLE)
    sql(client, "UPDATE demand_tests SET status = 'build' WHERE id = ?", (test["id"],))   # the day-7 review passed it

    # Act
    by_runner = client.post(f"/api/demand/tests/{test['id']}/plan")
    planned = client.post(f"/api/demand/tests/{test['id']}/plan", headers=CONSOLE)
    twice = client.post(f"/api/demand/tests/{test['id']}/plan", headers=CONSOLE)

    # Assert
    assert before_pass.status_code == 409 and by_runner.status_code == 403 and twice.status_code == 409
    assert planned.status_code == 201, planned.text
    shown = planned.json()
    assert [t["title"] for t in shown["build_tasks"]] == ["Build: Grant checker by postcode", "Build: Installer list",
                                                          "Build: Deadline alerts"]
    assert [t["lane"] for t in shown["build_tasks"]] == ["now", "next", "next"]
    assert shown["build_tasks"][0]["open_in_claude"] and shown["can_plan"] is False
    assert sql(client, "SELECT status FROM projects WHERE slug = ?", (shown["project"]["slug"],)) == [
        {"status": "building"}]
    [task] = sql(client, "SELECT owner, detail FROM tasks WHERE title = 'Build: Installer list'")
    assert task["owner"] == "owner" and "approved installers only" in task["detail"] and "Not in v1" in task["detail"]


# ---------------------------------------------------------------------------------------------- an older database

def test_an_older_database_gains_the_new_columns_and_the_briefs_table(tmp_path):
    # Arrange: the part-1 tables, as they are live now
    conn = db.connect(tmp_path / "old.db")
    conn.executescript("""
        CREATE TABLE opportunities (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          week TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open', first_seen TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE demand_tests (id INTEGER PRIMARY KEY, opportunity_id INTEGER NOT NULL, hypothesis TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO opportunities(key, name, week, first_seen, updated_at) VALUES('old', 'Old', '2026-11-23', 'x', 'x');
    """)

    # Act
    db.init(conn)

    # Assert
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(opportunities)")}
    assert {"lane", "target_project", "handoff"} <= columns
    assert "planned_at" in {r["name"] for r in conn.execute("PRAGMA table_info(demand_tests)")}
    assert db.rows(conn, "SELECT key, lane FROM opportunities") == [{"key": "old", "lane": ""}]
    assert db.rows(conn, "SELECT COUNT(*) AS n FROM opportunity_briefs") == [{"n": 0}]
    conn.close()
