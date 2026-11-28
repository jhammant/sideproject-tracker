"""pulse: one Stripe account that sells for several projects, already split by product in the day file.

In the synthetic day file for 2026-11-20, the account SHARED took
£107.99 in five payments and refunded £29.00:

    pailpal              £4.99   a Premium renewal (£1.99) and a guest guide placed by its checkout metadata (£3.00)
    answer-audit  £49.00   a one-off checkout
    namenursery        £29.00   a bundle placed by metadata.product
    quillmate               -£19.00   a refund of a payment made on 5 Nov
    termtally           -£10.00   a part refund of a payment made in October
    unattributed          £25.00   a payment taken by hand, with no product

AdSense paid £4.46 for pailpal.example the same day.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import FIXTURES, add_project, conn, no_network, setting  # noqa: E402,F401

from app import config  # noqa: E402
from app.collectors import common, pulse  # noqa: E402
from app.logic import revenue  # noqa: E402

DAY = "2026-11-20"
SELLERS = ("quillmate", "termtally", "answer-audit", "namenursery")


@pytest.fixture
def split_day(monkeypatch):
    monkeypatch.setattr(config, "PULSE_DIR", FIXTURES / "pulse_stripe_split")
    return json.loads((FIXTURES / "pulse_stripe_split" / "days" / f"{DAY}.json").read_text())


def revenue_of(conn, slug):
    r = conn.execute("SELECT m.value FROM project_metrics m JOIN projects p ON p.id = m.project_id "
                     "WHERE p.slug = ? AND m.day = ? AND m.metric = 'revenue_gbp'", (slug, DAY)).fetchone()
    return r["value"] if r else None


def add_sellers(conn):
    add_project(conn, "pailpal", ["pailpal.example"])
    for slug in SELLERS:
        add_project(conn, slug)


def test_each_products_money_is_filed_under_its_own_project(conn, split_day):
    add_sellers(conn)

    pulse.collect(conn)

    assert revenue_of(conn, "pailpal") == 9.45                 # £4.46 of AdSense and £4.99 from Stripe
    assert revenue_of(conn, "answer-audit") == 49.0
    assert revenue_of(conn, "namenursery") == 29.0
    assert revenue_of(conn, "quillmate") == -19.0                   # refunded on this day, paid on another
    assert revenue_of(conn, "termtally") == -10.0


def test_the_unattributed_money_is_kept_on_a_line_of_its_own_and_the_day_still_adds_up(conn, split_day):
    add_sellers(conn)

    pulse.collect(conn)

    kept = setting(conn, "pulse_revenue")[DAY]
    assert kept["unattributed"] == {"stripe:SHARED:unattributed": 25.0}
    assert (kept["total_gbp"], kept["attributed_gbp"], kept["unattributed_gbp"]) == (83.45, 58.45, 25.0)
    assert kept["sources"] == {"adsense": 4.46, "stripe:SHARED": 78.99}       # the account is still one source


def test_a_project_the_tracker_does_not_have_keeps_its_money_in_sight(conn, split_day):
    add_project(conn, "pailpal", ["pailpal.example"])

    pulse.collect(conn)

    kept = setting(conn, "pulse_revenue")[DAY]
    assert kept["unattributed"] == {
        "stripe:SHARED:answer-audit": 49.0, "stripe:SHARED:namenursery": 29.0,
        "stripe:SHARED:quillmate": -19.0, "stripe:SHARED:termtally": -10.0, "stripe:SHARED:unattributed": 25.0}
    assert (kept["total_gbp"], kept["attributed_gbp"]) == (83.45, 9.45)


def test_unattributed_money_is_never_guessed_onto_a_project_but_can_be_put_on_one_by_hand(conn, split_day):
    add_sellers(conn)
    add_project(conn, "unattributed", name="Unattributed")

    pulse.collect(conn)
    guessed = revenue_of(conn, "unattributed")
    common.set_setting(conn, "pulse_revenue_map", {"stripe:SHARED:unattributed": "quillmate"})
    pulse.collect(conn)

    assert guessed is None
    assert revenue_of(conn, "quillmate") == 6.0                     # -£19.00 and the £25.00 the owner put there
    assert setting(conn, "pulse_revenue")[DAY]["unattributed"] == {}


def test_recurring_revenue_is_kept_per_project_and_per_product(conn, split_day):
    add_sellers(conn)

    pulse.collect(conn)

    mrr = setting(conn, "pulse_mrr")
    assert (mrr["day"], mrr["gbp"], mrr["subscriptions"], mrr["accounts"]) == (DAY, 354.23, 6, {"SHARED": 354.23})
    assert mrr["projects"] == {"pailpal": 5.23, "quillmate": 45.0, "termtally": 299.0}
    assert mrr["products"] == [
        {"product": "Test Bulk Access", "project": "termtally", "gbp": 299.0, "subscriptions": 1},
        {"product": "Test Group Seat", "project": "quillmate", "gbp": 45.0, "subscriptions": 1},
        {"product": "Test Renewal Plan", "project": "pailpal", "gbp": 5.23, "subscriptions": 3}]
    assert mrr["unattributed_gbp"] == 5.0


def test_the_revenue_page_shows_each_project_and_the_unattributed_line(conn, split_day):
    add_sellers(conn)
    pulse.collect(conn)

    page = revenue.summary(conn, today="2026-11-21")

    took = {p["slug"]: p["last_30d"] for p in page["projects"]}
    assert took == {"answer-audit": 49.0, "namenursery": 29.0, "pailpal": 9.45, "termtally": -10.0,
                    "quillmate": -19.0}
    assert page["unattributed"] == [{"label": "stripe:SHARED:unattributed", "gbp": 25.0}]
    assert page["sources"] == [{"source": "stripe:SHARED", "gbp": 78.99}, {"source": "adsense", "gbp": 4.46}]
    assert page["last_30d"] == 83.45                             # every pound once: projects plus the loose £25
    assert page["recurring"]["projects"] == {"pailpal": 5.23, "quillmate": 45.0, "termtally": 299.0}
    assert page["recurring"]["unattributed_gbp"] == 5.0


def test_payments_on_no_project_are_not_taken_off_the_ad_money(conn, split_day):
    add_sellers(conn)
    pulse.collect(conn)

    paid = revenue.summary(conn, today="2026-11-21")["paid"]

    assert (paid["last_30d"], paid["ads_last_30d"]) == (78.99, 4.46)        # all of Stripe, and AdSense untouched


def test_an_account_that_is_not_split_reads_as_it_always_did(split_day):
    whole = {k: v for k, v in split_day["revenue"]["stripe"]["SHARED"].items() if k not in ("projects", "unattributed")}

    parsed = pulse.parse_revenue({"stripe": {"SHARED": whole}})
    mrr = pulse.recurring({"stripe": {"SHARED": whole}}, DAY)

    assert (parsed.labels, parsed.split) == ({"stripe:SHARED": 78.99}, {})
    assert mrr == {"day": DAY, "gbp": 354.23, "subscriptions": 6, "accounts": {"SHARED": 354.23}}


@pytest.mark.parametrize("account, labels, other", [
    # the parts fall short of the account's day: the difference is unattributed, never lost
    ({"day": {"gbp": 1000}, "projects": {"quillmate": {"day": {"gbp": 600}}}},
     {"stripe:SHARED:quillmate": 6.0, "stripe:SHARED:unattributed": 4.0}, {}),
    # nothing placed at all
    ({"day": {"gbp": 1000}, "projects": {}, "unattributed": {"day": {"gbp": 1000}}},
     {"stripe:SHARED:unattributed": 10.0}, {}),
    # a day of refunds only
    ({"day": {"gbp": -500}, "projects": {"quillmate": {"day": {"gbp": -500}}}}, {"stripe:SHARED:quillmate": -5.0}, {}),
    # other currencies are listed, not converted, as for every account
    ({"day": {"gbp": 300, "usd": 900}, "projects": {"quillmate": {"day": {"gbp": 300, "usd": 900}}}},
     {"stripe:SHARED:quillmate": 3.0}, {"usd": 9.0}),
    # a quiet day, and a part that is not a figure
    ({"day": {}, "projects": {"quillmate": {"day": {}}, "odd": "text"}}, {}, {}),
])
def test_the_parts_of_a_split_account_always_add_up_to_its_day(account, labels, other):
    parsed = pulse.parse_revenue({"stripe": {"SHARED": account}})

    assert (parsed.labels, parsed.other) == (labels, other)
    assert all(parsed.split[label][0] == "stripe:SHARED" for label in labels)
