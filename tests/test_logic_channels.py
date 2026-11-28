"""channels.classify: which channel a page view arrived through. The cases are referrers seen in the real data."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.logic import channels  # noqa: E402

OWN = frozenset({"pailpal.example", "catchmentcompass.example", "money.catchmentcompass.example"})


@pytest.mark.parametrize("referrer, utm, expected", [
    ("www.google.com", None, "search"),
    ("www.google.co.uk", None, "search"),
    ("www.google.com.hk", None, "search"),
    ("www.bing.com", None, "search"),
    ("uk.search.yahoo.com", None, "search"),
    ("search.yahoo.co.jp", None, "search"),
    ("noai.duckduckgo.com", None, "search"),
    ("www.ecosia.org", None, "search"),
    ("search.brave.com", None, "search"),
    ("com.google.android.googlequicksearchbox", None, "search"),
    ("www.linkedin.com", None, "social"),
    ("com.linkedin.android", None, "social"),
    ("lnkd.in", None, "social"),
    ("t.co", None, "social"),
    ("news.ycombinator.com", None, "social"),
    ("old.reddit.com", None, "social"),
    ("chatgpt.com", None, "ai"),
    ("www.perplexity.ai", None, "ai"),
    ("claude.ai", None, "ai"),
    ("gemini.google.com", None, "ai"),              # a Google subdomain that is not a results page
    ("github.com", None, "referral"),
    ("mail.google.com", None, "referral"),          # Gmail is a link somebody was sent, not a search
    ("www.aocr.org", None, "referral"),
    ("$direct", None, "direct"),
    ("", None, "direct"),
    (None, None, "direct"),
])
def test_a_referring_domain_is_placed_in_its_channel(referrer, utm, expected):
    found = channels.classify(referrer, utm, OWN)

    assert found == expected


@pytest.mark.parametrize("referrer, expected", [
    ("www.pailpal.example", "internal"),            # the page's own site
    ("pailpal.example", "internal"),
    ("WWW.catchmentcompass.example:443", "internal"),     # another of the owner's tracked sites
    ("m.pailpal.example", "referral"),              # not a tracked host
])
def test_a_page_view_from_one_of_the_tracked_sites_is_internal(referrer, expected):
    found = channels.classify(referrer, None, OWN)

    assert found == expected


@pytest.mark.parametrize("referrer, utm, expected", [
    ("$direct", "chatgpt.com", "ai"),               # ChatGPT tags its links and sends no referrer
    ("www.google.com", "chatgpt.com", "ai"),        # the tag wins when it names an assistant
    ("$direct", "linkedin", "social"),
    ("$direct", "google_ads", "search"),
    ("$direct", "newsletter", "referral"),          # a tagged link was followed from somewhere: not direct
    ("$direct", "deploy-check", "referral"),
    ("www.linkedin.com", "newsletter", "social"),   # a real referrer beats a tag that names no channel
    ("$direct", "hnewsletter", "referral"),         # "hn" is only Hacker News as a whole word
    ("$direct", "", "direct"),
])
def test_a_utm_source_places_a_page_view_that_has_no_referrer(referrer, utm, expected):
    found = channels.classify(referrer, utm, OWN)

    assert found == expected


def test_every_channel_has_a_label_and_the_order_is_fixed():
    assert channels.CHANNELS == ("search", "social", "ai", "referral", "direct", "internal")
    assert set(channels.LABELS) == set(channels.CHANNELS)


def test_clean_reduces_a_domain_to_its_comparable_form():
    assert channels.clean("WWW.Google.com:443") == "google.com"
    assert channels.clean(None) == ""
