"""The demand radar's pure parts: clustering Search Console queries into themes, the score with unknowns, the parts
the tracker measures itself, taking people out of what is stored, and reading Keyword Planner exports."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import radar, radar_import  # noqa: E402
from app.logic.agent import Refused  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "radar"


def kp_row(keyword, low, high=None, bid=None, yoy=None, currency="GBP"):
    """A Keyword Planner signal as radar.keyword_rows returns it."""
    return {"title": keyword, "count": low, "detail": {"searches_low": low, "searches_high": high if high else low,
                                                       "bid_high": bid, "yoy_pct": yoy, "currency": currency}}


# ---- clustering ----

def test_clustering_groups_queries_on_the_words_they_share_and_drops_places_and_years():
    # Arrange
    rows = [{"query": "clayfen glazed pail swap dates 2026", "impressions": 900, "clicks": 9, "position": 6.0},
            {"query": "sprigquay glazed pail swap dates", "impressions": 100, "clicks": 1, "position": 12.0},
            {"query": "stonecup lid exchange timetable 2026", "impressions": 500, "clicks": 5, "position": 7.0},
            {"query": "slipmere lid exchange timetable november", "impressions": 300, "clicks": 2, "position": 5.0},
            {"query": "which pail is on my porch", "impressions": 50, "clicks": 0, "position": 30.0}]

    # Act
    themes = radar.cluster_queries(rows)

    # Assert
    assert [t["theme"] for t in themes] == ["pail swap dates", "lid exchange timetable", "pail porch"]
    swap = themes[0]
    assert set(swap) == {"theme", "queries", "impressions", "clicks", "position", "examples"}
    assert (swap["queries"], swap["impressions"], swap["clicks"]) == (2, 1000, 10)
    assert swap["position"] == 6.6                                  # weighted by impressions: (6*900 + 12*100)/1000
    assert swap["examples"] == ["clayfen glazed pail swap dates 2026", "sprigquay glazed pail swap dates"]
    assert themes[2]["queries"] == 1                                  # shares nothing: a theme of its own


def test_clustering_the_synthetic_search_console_rows_finds_the_pail_themes():
    # Arrange
    rows = json.loads((FIXTURES / "gsc_pailpal.json").read_text())["rows"]

    # Act
    themes = radar.cluster_queries([r for r in rows if r["position"] >= radar.WEAK_POSITION])

    # Assert
    names = [t["theme"] for t in themes]
    assert "peel pail rota" in names and "lid exchange" in names
    assert all(t["impressions"] > 0 and len(t["examples"]) <= 3 for t in themes)
    assert sum(t["queries"] for t in themes) == len([r for r in rows if r["position"] >= radar.WEAK_POSITION])


# ---- the score ----

def test_every_part_unknown_scores_nothing_and_could_score_everything():
    # Act
    found = radar.score({})

    # Assert
    assert found == {"score": 0, "ceiling": 100, "known": [], "unknown": list(radar.PARTS)}


def test_an_unknown_part_adds_nothing_to_the_score_and_is_never_filled_in():
    # Arrange
    parts, problems = radar.clean_parts({"demand": {"value": 4, "evidence": "9,800 impressions a month"},
                                         "money": {"value": None, "evidence": ""},
                                         "fit": {"value": 5, "evidence": "PailPal's search data"}})

    # Act
    found = radar.score(parts)

    # Assert
    assert problems == []
    assert parts["money"] == {"value": None, "evidence": ""}
    assert found["known"] == ["demand", "fit"] and "money" in found["unknown"]
    assert found["score"] == round((3 * 4 + 1 * 5) / 65 * 100)       # 26
    assert found["ceiling"] == round((3 * 4 + 1 * 5 + (2 + 3 + 2 + 2) * 5) / 65 * 100)


def test_a_part_needs_a_value_from_0_to_5_with_its_evidence():
    # Act
    _, problems = radar.clean_parts({"demand": {"value": 7, "evidence": "lots"}, "money": {"value": 3},
                                     "vibes": {"value": 1, "evidence": "x"}})

    # Assert
    assert any(p.startswith("parts.demand.value") for p in problems)
    assert any(p.startswith("parts.money.evidence") for p in problems)
    assert any(p.startswith("parts.vibes") for p in problems)


def test_keyword_planner_figures_measure_demand_and_money_and_replace_the_pass_judgement():
    # Arrange
    opportunity = {"name": "Garden waste collection dates", "keywords": ["garden bin collection"]}
    rows = [kp_row("garden waste collection dates leeds", 1000, 10000, bid=1.20),
            kp_row("garden bin collection day", 2400, bid=0.40),
            kp_row("bin day reminder", 9000, bid=3.0)]                 # matches neither phrase

    # Act
    measured = radar.measured_parts(opportunity, rows, None)
    shown = radar.merged_parts({"demand": {"value": 1, "evidence": "a guess"}}, measured)

    # Assert
    assert measured["demand"]["value"] == 3                           # 1,000 + 2,400 low ends: the 2,000 step
    assert "at least" in measured["demand"]["evidence"] and "2 matching keywords" in measured["demand"]["evidence"]
    assert measured["money"]["value"] == 3                            # £1.20 top-of-page high
    assert shown["demand"]["measured"] == "keyword_planner"
    assert shown["demand"]["said"] == {"value": 1, "evidence": "a guess"}
    assert shown["weakness"]["value"] is None and shown["weakness"]["measured"] is None


def test_growth_is_the_strongest_measured_source_and_a_weaker_wikipedia_trend_never_lowers_it():
    # Arrange
    opportunity = {"name": "Bin day reminders", "keywords": []}
    rows = [kp_row("bin day reminders app", 500, yoy=25.0)]
    wiki = {"article": "Waste collection", "recent": 8000, "yoy_pct": -12.0, "peak_month": "January",
            "peak_ratio": 1.5, "peak_soon": True}

    # Act
    from_kp = radar.measured_parts(opportunity, rows, None)["growth"]
    both = radar.measured_parts(opportunity, rows, wiki)["growth"]
    wiki_alone = radar.measured_parts(opportunity, [], wiki)["growth"]

    # Assert
    assert (from_kp["value"], from_kp["source"]) == (4, "keyword_planner")
    assert (both["value"], both["source"]) == (4, "keyword_planner")    # Wikipedia's 2 does not lower it
    assert [(g["source"], g["value"]) for g in both["sources"]] == [("keyword_planner", 4), ("wikipedia", 2)]
    assert (wiki_alone["value"], wiki_alone["source"]) == (1 + 1, "wikipedia")   # -12% is 1; +1, it peaks soon
    assert "peaks in January" in wiki_alone["evidence"]


def govuk(date_mentioned, signal_id=1) -> dict:
    return {"id": signal_id, "source": "govuk", "title": "New rules for employers",
            "detail": {"date_mentioned": date_mentioned}}


@pytest.mark.parametrize("mentioned, expected", [
    ("1 April 2027", 5),            # 128 days ahead: within 6 months
    ("April 2027", 5),              # month and year: the first of the month
    ("6th April 2027", 5),
    ("1 September 2027", 4),        # 6 to 12 months
    ("March 2028", 3),              # 12 to 24 months
    ("January 2029", None),         # over 24 months: no window
    ("1 November 2026", None),      # past: no window
    ("Spring 2027", None),          # unparseable
    ("31 February 2027", None),     # not a day
    (None, None),
])
def test_a_dated_govuk_deadline_scores_growth_by_how_far_ahead_it_is(mentioned, expected):
    # Act
    found = radar.deadline_growth([govuk(mentioned)], today="2026-11-24")

    # Assert
    assert (found["value"] if found else None) == expected


def test_the_nearest_strongest_deadline_wins_and_other_sources_never_lower_it():
    # Arrange
    behind = [govuk("March 2028", 1), govuk("1 April 2027", 2), {"id": 3, "source": "hn", "detail": {}}]
    rows = [kp_row("payrolling benefits", 900, yoy=-35.0)]                # Keyword Planner: falling, growth 0
    wiki = {"article": "Fringe benefit", "recent": 500, "yoy_pct": 60.0}  # Wikipedia: rising, growth 5
    opportunity = {"name": "Payrolling benefits", "keywords": []}

    # Act
    deadline = radar.deadline_growth(behind, today="2026-11-24")
    growth = radar.measured_parts(opportunity, rows, wiki, deadline)["growth"]
    without_wiki = radar.measured_parts(opportunity, rows, None, deadline)["growth"]

    # Assert
    assert (deadline["value"], deadline["signal_id"]) == (5, 2)
    assert (growth["value"], growth["source"]) == (5, "govuk")            # a tie: the dated rule is named
    assert [(g["source"], g["value"]) for g in growth["sources"]] == [("govuk", 5), ("keyword_planner", 0),
                                                                      ("wikipedia", 5)]
    assert (without_wiki["value"], without_wiki["source"]) == (5, "govuk")  # Keyword Planner's 0 does not lower it


def test_a_weaker_measured_growth_never_lowers_the_pass_own_reasoned_growth():
    # Arrange: the pass read a window in the signals (a shutdown that forces a switch); the article's views are falling
    said = {"growth": {"value": 3, "evidence": "The announced shutdown forces users to switch."}}
    wiki = {"article": "Email client", "recent": 11592, "yoy_pct": -44.0}
    opportunity = {"name": "Replacement for Notion Mail", "keywords": []}
    stronger = {"article": "Email client", "recent": 11592, "yoy_pct": 60.0}

    # Act
    shown = radar.merged_parts(said, radar.measured_parts(opportunity, [], wiki))["growth"]
    measured_wins = radar.merged_parts(said, radar.measured_parts(opportunity, [], stronger))["growth"]

    # Assert
    assert (shown["value"], shown["measured"]) == (3, None)                  # Wikipedia's 0 does not lower it
    assert shown["evidence"] == "The announced shutdown forces users to switch."
    assert [(g["source"], g["value"]) for g in shown["sources"]] == [("radar", 3), ("wikipedia", 0)]
    assert (measured_wins["value"], measured_wins["measured"]) == (5, "wikipedia")
    assert measured_wins["said"] == said["growth"]


def test_keyword_planner_growth_counts_when_the_wikipedia_trend_has_no_yearly_figure():
    # Arrange: the article has under a year of views, so its trend has no change on a year ago
    opportunity = {"name": "Bin day reminders", "keywords": []}
    rows = [kp_row("bin day reminders app", 500, yoy=25.0)]
    young_article = {"article": "Waste collection", "recent": 800, "yoy_pct": None}

    # Act
    growth = radar.measured_parts(opportunity, rows, young_article)["growth"]

    # Assert
    assert (growth["value"], growth["source"]) == (4, "keyword_planner")


# ---- no personal data ----

def test_scrub_takes_out_emails_handles_reddit_users_and_phone_numbers():
    # Act
    text = radar.scrub("Mail jane.doe@example.com or ping @janedoe, u/jane_doe said call 07700 900123 today")

    # Assert
    assert text == "Mail [email] or ping [handle], [user] said call [number] today"


def test_details_lose_every_key_that_names_a_person():
    # Act
    found = radar.clean_detail({"author": "pg", "points": 3, "nested": {"reviewerName": "x", "rating": 1},
                                "list": [{"username": "y", "ok": True}]})

    # Assert
    assert found == {"points": 3, "nested": {"rating": 1}, "list": [{"ok": True}]}


# ---- Keyword Planner exports ----

KP_EXPORT = ("Keyword Stats 2026-11-24 at 10_00_00\n"
             "1 November 2025 - 31 October 2026\n"
             "Keyword\tCurrency\tAvg. monthly searches\tThree month change\tYoY change\tCompetition\t"
             "Competition (indexed value)\tTop of page bid (low range)\tTop of page bid (high range)\t"
             "Searches: Sep 2026\tSearches: Oct 2026\n"
             "garden waste collection\tGBP\t1K – 10K\t0%\t+20%\tLow\t12\t0.35\t1.20\t1000\t2000\n"
             "Bin Day App\tGBP\t2,400\t-10%\t+5%\tMedium\t40\t0.50\t2.10\t2400\t2400\n"
             "nothing measured\tGBP\t\t\t\t\t\t\t\t\t\n")


def test_a_keyword_planner_export_in_utf16_with_its_title_lines_and_ranges_is_read():
    # Arrange
    text = ("﻿" + KP_EXPORT).encode("utf-16-le").decode("utf-16-le")

    # Act
    rows, problems = radar_import.parse(text)

    # Assert
    assert [r["keyword"] for r in rows] == ["garden waste collection", "bin day app"]
    first = rows[0]
    assert (first["searches_low"], first["searches_high"], first["bid_high"], first["yoy_pct"]) == \
        (1000, 10000, 1.2, 20.0)
    assert first["competition"] == "low" and first["monthly"] == [["sep 2026", 1000], ["oct 2026", 2000]]
    assert rows[1]["searches_low"] == rows[1]["searches_high"] == 2400
    assert problems == ["1 row without a search volume skipped"]


def test_a_plain_comma_csv_with_just_the_needed_columns_is_read():
    # Arrange
    text = "keyword,avg. monthly searches,competition,top of page bid (low range),top of page bid (high range)\n" \
           "council tax band checker,\"1,300\",High,£0.80,£2.40\n"

    # Act
    rows, _ = radar_import.parse(text)

    # Assert
    assert rows == [{"keyword": "council tax band checker", "searches_low": 1300, "searches_high": 1300,
                     "competition": "high", "bid_low": 0.8, "bid_high": 2.4, "currency": "GBP",
                     "three_month_pct": None, "yoy_pct": None, "monthly": []}]


def test_a_file_without_a_keyword_and_volume_header_is_refused_with_how_to_export_it():
    # Act
    with pytest.raises(Refused) as refused:
        radar_import.parse("name,count\nfoo,1\n")

    # Assert
    assert refused.value.status == 422 and "Keyword Planner" in refused.value.message
