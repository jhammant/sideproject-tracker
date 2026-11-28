"""till: every earning product's payment path is walked without paying; Discord hears once when one breaks and once
when it works again."""
import json
import pathlib
import sys
from urllib.parse import parse_qs

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

from collectors_support import add_project, conn, html, no_network, serve, setting  # noqa: E402,F401

import pytest  # noqa: E402

from app.collectors import till  # noqa: E402
from app.logic import tills  # noqa: E402


def as_json(data, status=200):
    return status, {"content-type": "application/json"}, json.dumps(data)


def form_of(request) -> dict:
    return {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}


def termtally_billing(request):
    """401 for the made-up key only when posted the way a browser posts from the page; 403 otherwise."""
    browser = request.headers.get("origin") == "null" and request.headers.get("sec-fetch-site") == "same-origin"
    return as_json({"error": {"message": "A valid active API key is required."}}, 401) if browser else 403


def namenursery_home(request):
    return 200, {"content-type": "text/html", "set-cookie": "session=s1; Path=/; HttpOnly; Secure"}, (
        '<form action="/buy" method="post"><input type="hidden" name="csrf" value="tok-123">'
        '<input name="idea"></form><p>£29 a year</p>')


def namenursery_buy(request):
    form = form_of(request)
    ok = ("session=s1" in request.headers.get("cookie", "") and form.get("csrf") == "tok-123"
          and request.headers.get("origin") == "https://namenursery.example")
    return html("<p>Please fill in all required fields.</p>", 400) if ok else html("The form expired.", 403)


def healthy() -> dict:
    """The answers each product gives today when its till works."""
    return {
        ("www.pailpal.example", "/pricing"): html('<button id="upgrade-btn">Upgrade</button>'),
        ("www.pailpal.example", "/api/stripe/config"): as_json(
            {"publishable_key": "pk_live_x", "monthly_price_id": "price_m", "annual_price_id": "price_a"}),
        ("www.pailpal.example", "/api/stripe/checkout"): as_json({"detail": "Subscription not found"}, 404),
        ("pailpal.example", "/t/till-monitor"): as_json({"detail": "This trial link is invalid or expired"}, 400),
        ("www.pailpal.example", "/api/stripe/webhook"): as_json({"detail": "Invalid signature"}, 400),
        ("www.termtally.example", "/developers/"): html('<form action="/developers/checkout" method="post"></form>'),
        ("www.termtally.example", "/developers/billing/"): termtally_billing,
        ("www.termtally.example", "/webhooks/stripe/"): as_json({"error": "Invalid Stripe signature"}, 400),
        ("www.catchmentcompass.example", "/agents/"): html('<a href="https://buy.stripe.com/abc123">Start trial</a>'),
        ("buy.stripe.com", "/abc123"): html("<title>Stripe Checkout</title>"),
        ("quillmate.example", "/upgrade"): html('<script type="module" src="/assets/index-1.js"></script>Pro plans'),
        ("quillmate.example", "/assets/index-1.js"): (200, {"content-type": "text/javascript"},
                                                  'fetch("/api/billing/checkout",{method:"POST"})'),
        ("quillmate.example", "/api/billing/checkout"): as_json({"detail": "Not authenticated"}, 401),
        ("quillmate.example", "/api/billing/webhook"): as_json({"detail": "Invalid signature"}, 400),
        ("shedwise.example", "/pricing"): html("<button>Upgrade to Premium</button>"),
        ("shedwise.example", "/api/billing/checkout"): as_json({"error": "Unauthorized"}, 401),
        ("shedwise.example", "/api/webhooks/stripe"): as_json({"error": "Invalid signature"}, 400),
        ("namenursery.example", "/"): namenursery_home,
        ("namenursery.example", "/buy"): namenursery_buy,
        ("namenursery.example", "/stripe/webhook"): as_json({"detail": "Invalid Stripe signature"}, 400),
        ("answeraudit.example", "/"): html('<form id="orderForm"></form><p>£249</p>'),
        ("answeraudit.example", "/api/orders"): as_json({"error": "name must be 1–100 characters"}, 400),
        ("answeraudit.example", "/webhooks/stripe"): as_json({"error": "Invalid or stale signature"}, 400),
        ("lustre-fm.example", "/account"): html('<script src="/_expo/static/js/web/index-9.js"></script>'),
        ("lustre-fm.example", "/_expo/static/js/web/index-9.js"): (200, {"content-type": "text/javascript"},
                                                             'request("/billing/checkout",{token:t})'),
        ("api.lustre-fm.example", "/billing/config"): as_json({"web_checkout": True, "mode": "live", "trial_days": 7}),
        ("api.lustre-fm.example", "/billing/checkout"): as_json({"detail": "Missing bearer token"}, 401),
    }


@pytest.fixture
def said(monkeypatch):
    out = []
    monkeypatch.setattr(till.notify, "post", lambda text: out.append(text) or True)
    monkeypatch.setattr(till, "RETRY_PAUSE", 0.0)
    return out


def test_every_till_that_works_is_recorded_as_working_and_nothing_is_said(conn, said):
    # Arrange
    site = serve(healthy())

    # Act
    summary = till.collect(conn)
    state = setting(conn, tills.STATE_KEY)

    # Assert
    assert summary == "8 tills: 8 working"
    assert {slug: s["state"] for slug, s in state.items()} == {e["slug"]: "ok" for e in tills.CATALOGUE}
    assert all(c["ok"] for s in state.values() for c in s["checks"])
    assert state["catchment-compass"]["checks"][0]["detail"] == "answered 200; 1 Stripe payment link answered 200"
    assert said == []
    assert "/abc123" in site.paths("buy.stripe.com")


def test_no_check_pays_or_posts_to_termtallys_checkout(conn, said):
    # Arrange
    site = serve(healthy())

    # Act
    till.collect(conn)
    posts = [(r.url.host, r.url.path) for r in site.requests if r.method != "GET"]

    # Assert: only the refusals the catalogue lists, and never TermTally's checkout (it creates a Stripe session)
    assert ("www.termtally.example", "/developers/checkout") not in posts
    assert not any(c["method"] != "GET" and c["url"].rstrip("/") in {u.rstrip("/") for u in tills.NEVER_POST}
                   for e in tills.CATALOGUE for c in e["checks"])
    assert len(posts) == sum(1 for e in tills.CATALOGUE for c in e["checks"] if c["method"] == "POST")


def test_a_check_that_names_a_forbidden_address_is_refused_without_a_request(said):
    # Arrange
    site = serve(healthy())
    check = tills.refusal("Checkout", "https://www.termtally.example/developers/checkout", 400, form={"plan": "x"})

    # Act
    result = till.run_checks({"checks": [check]})[0]

    # Assert
    assert result["ok"] is False and "never be posted to" in result["detail"]
    assert site.requests == []


def test_the_idea_form_is_posted_with_the_pages_csrf_token_and_cookie(conn, said):
    # Arrange
    site = serve(healthy())
    entry = tills.catalogue_entry("namenursery")

    # Act
    results = till.run_checks(entry)
    post = next(r for r in site.requests if r.method == "POST" and r.url.path == "/buy")

    # Assert
    assert [r["ok"] for r in results] == [True, True, True]
    assert form_of(post) == {"idea": "", "csrf": "tok-123"}
    assert "session=s1" in post.headers["cookie"]


def test_termtallys_billing_form_is_posted_the_way_chrome_and_safari_post_it(conn, said):
    # Arrange
    site = serve(healthy())

    # Act
    results = till.run_checks(tills.catalogue_entry("termtally"))
    post = next(r for r in site.requests if r.url.path == "/developers/billing/")

    # Assert
    assert results[1]["ok"] is True and results[1]["status"] == 401
    assert (post.headers["origin"], post.headers["sec-fetch-site"]) == ("null", "same-origin")
    assert form_of(post) == {"api_key": tills.MADE_UP_KEY}


def test_a_broken_webhook_is_said_once_and_its_recovery_once(conn, said):
    # Arrange: Shedwise's webhook has no signing secret
    routes = healthy()
    routes[("shedwise.example", "/api/webhooks/stripe")] = as_json({"error": "Webhook not configured"}, 503)
    serve(routes)

    # Act: broken on two days running, then fixed
    first = till.collect(conn)
    till.collect(conn)
    after_two = list(said)
    serve(healthy())
    till.collect(conn)
    till.collect(conn)

    # Assert
    assert first == "8 tills: 7 working, 1 broken (Shedwise)"
    assert len(after_two) == 1
    assert "Till broken: 1 product" in after_two[0] and "Shedwise" in after_two[0]
    assert "answered 503, expected 400" in after_two[0] and "signing secret is not set" in after_two[0]
    assert after_two[0].endswith("/#/tills")
    assert len(said) == 2 and "Till working again: 1" in said[1] and "Shedwise works again" in said[1]
    assert setting(conn, tills.ALERTED_KEY) == {}


def test_a_till_that_fails_once_is_walked_again_before_it_is_called_broken(conn, said):
    # Arrange: Quillmate's upgrade page fails on the first request only
    answers = iter([503])
    routes = healthy()
    page = routes[("quillmate.example", "/upgrade")]
    routes[("quillmate.example", "/upgrade")] = lambda request: next(answers, page)
    serve(routes)

    # Act
    till.collect(conn)
    quillmate = setting(conn, tills.STATE_KEY)["quillmate"]

    # Assert
    assert (quillmate["state"], quillmate["attempts"]) == ("ok", 2)
    assert said == []


@pytest.mark.parametrize("change, detail", [
    ((("www.catchmentcompass.example", "/agents/"), html("<p>Call us</p>")), "the page does not show “buy.stripe.com/”"),
    ((("buy.stripe.com", "/abc123"), 404), "Stripe payment link https://buy.stripe.com/abc123 answered 404"),
])
def test_a_page_without_its_buy_control_or_with_a_dead_payment_link_is_broken(conn, said, change, detail):
    # Arrange
    routes = healthy()
    routes[change[0]] = change[1]
    serve(routes)

    # Act
    till.collect(conn)
    sir = setting(conn, tills.STATE_KEY)["catchment-compass"]

    # Assert
    assert sir["state"] == "broken"
    assert sir["checks"][0]["detail"].startswith(detail)


def test_a_single_page_app_whose_scripts_lost_the_checkout_call_is_broken(conn, said):
    # Arrange
    routes = healthy()
    routes[("quillmate.example", "/assets/index-1.js")] = (200, {"content-type": "text/javascript"}, "console.log(1)")
    serve(routes)

    # Act
    till.collect(conn)
    quillmate = setting(conn, tills.STATE_KEY)["quillmate"]

    # Assert
    assert quillmate["state"] == "broken"
    assert quillmate["checks"][0]["detail"] == "none of the page's 1 scripts calls /api/billing/checkout"


def test_a_refusal_with_the_wrong_words_is_broken(conn, said):
    # Arrange: PailPal answers 404 because billing is switched off, not because the household is unknown
    routes = healthy()
    routes[("www.pailpal.example", "/api/stripe/checkout")] = as_json(
        {"detail": "Payments not configured for this market"}, 404)
    serve(routes)

    # Act
    till.collect(conn)
    pailpal = setting(conn, tills.STATE_KEY)["pailpal"]

    # Assert
    assert pailpal["state"] == "broken"
    assert pailpal["checks"][2]["detail"] == "answered 404 without “Subscription not found”"


def test_a_product_that_says_it_is_not_on_sale_yet_is_closed_and_not_alerted(conn, said):
    # Arrange: Lustre on Stripe test keys hides its web checkout
    routes = healthy()
    routes[("api.lustre-fm.example", "/billing/config")] = as_json({"web_checkout": False, "mode": "test", "trial_days": 7})
    serve(routes)

    # Act
    summary = till.collect(conn)
    lustre = setting(conn, tills.STATE_KEY)["lustre"]
    view = tills.overview(conn)

    # Assert
    assert summary == "8 tills: 7 working, 1 not on sale yet"
    assert lustre["state"] == "closed" and "Stripe mode: test" in lustre["checks"][1]["detail"]
    assert said == []
    assert tills.summary_line(view) == "Tills: 7 of 8 working; not on sale yet: Lustre (web Plus)."


def test_since_is_kept_while_the_state_stays_the_same(conn, said, monkeypatch):
    # Arrange
    routes = healthy()
    routes[("shedwise.example", "/api/webhooks/stripe")] = 503
    serve(routes)
    stamps = iter(["2026-11-20T06:00:00Z", "2026-11-21T06:00:00Z"])
    monkeypatch.setattr(till.db, "now", lambda: next(stamps))

    # Act
    till.collect(conn)
    till.collect(conn)
    shedwise = setting(conn, tills.STATE_KEY)["shedwise"]
    view = tills.for_project(conn, "shedwise")

    # Assert
    assert (shedwise["since"], shedwise["checked_at"]) == ("2026-11-20T06:00:00Z", "2026-11-21T06:00:00Z")
    assert view["state_word"] == "Broken"
    assert view["problems"] == ["Stripe webhook refuses an unsigned event: answered 503, expected 400 (503 means the "
                                "webhook's signing secret is not set, so a payment would not unlock anything)"]


def test_an_archived_product_is_not_walked(conn, said):
    # Arrange
    add_project(conn, "lustre", ["lustre-fm.example"], status="retired")
    site = serve(healthy())

    # Act
    summary = till.collect(conn)

    # Assert
    assert summary == "7 tills: 7 working"
    assert "lustre-fm.example" not in site.hosts and "api.lustre-fm.example" not in site.hosts
    assert "lustre" not in setting(conn, tills.STATE_KEY)


def test_a_network_failure_is_a_broken_check_not_a_crash(conn, said):
    # Arrange
    import httpx
    routes = healthy()
    routes[("answeraudit.example", "/api/orders")] = httpx.ConnectError("refused")
    serve(routes)

    # Act
    till.collect(conn)
    aivis = setting(conn, tills.STATE_KEY)["answer-audit"]

    # Assert
    assert aivis["state"] == "broken"
    assert aivis["checks"][1]["detail"].startswith("no answer (connect")


def test_hidden_field_reads_a_token_whatever_the_attribute_order():
    # Arrange
    page = "<input value='a&amp;b' type=hidden name='csrf'><input name=\"other\" value=\"x\">"

    # Act / Assert
    assert till.hidden_field(page, "csrf") == "a&b"
    assert till.hidden_field(page, "missing") is None
