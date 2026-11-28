"""gsc: Search Console clicks, impressions, queries and pages per tracked host, read with a service-account key."""
import base64
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import pytest  # noqa: E402
from collectors_support import add_project, conn, no_network, serve  # noqa: E402,F401

from app import analytics_store  # noqa: E402
from app.collectors import breakdown, common, gsc  # noqa: E402
from app.logic.util import span  # noqa: E402

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402

UK = "https://www.pailpal.example/"
SPAN = breakdown.window()


@pytest.fixture(scope="module")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def key_json(private_key):
    pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
    return json.dumps({"type": "service_account", "client_email": "reader@example.iam.gserviceaccount.com",
                       "private_key_id": "kid-1", "private_key": pem, "token_uri": "https://oauth2.googleapis.com/token"})


@pytest.fixture
def connected(monkeypatch, key_json):
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", key_json)
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_FILE", "")


@pytest.fixture(autouse=True)
def no_key_from_the_shell(monkeypatch, tmp_path):
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", "")
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_FILE", str(tmp_path / "no-such-key.json"))


def _last_days(count):
    return span(SPAN["to"], count)


def days(clicks_per_day):
    """Search Console's daily rows for the last days of the window: 100 impressions for every click, position 8."""
    return [{"keys": [day], "clicks": clicks, "impressions": clicks * 100, "ctr": 0.01, "position": 8.0}
            for day, clicks in zip(_last_days(len(clicks_per_day)), clicks_per_day)]


QUERIES = [{"keys": ["leeds bin collection"], "clicks": 30, "impressions": 900, "ctr": 0.033, "position": 2.1},
           {"keys": ["bin day"], "clicks": 4, "impressions": 3200, "ctr": 0.001, "position": 8.5},
           {"keys": ["bin collection"], "clicks": 8, "impressions": 4600, "ctr": 0.002, "position": 9.1},
           {"keys": ["far away"], "clicks": 0, "impressions": 9000, "ctr": 0, "position": 44.0}]
PAGES = [{"keys": ["https://www.pailpal.example/bin-collection/leeds?x=1"], "clicks": 30, "impressions": 2000, "position": 7.0},
         {"keys": ["https://other.example.com/a"], "clicks": 1, "impressions": 10, "position": 3.0}]


def fake_google(sites, answers=None, token=(200, {"access_token": "ya29.secret-token", "expires_in": 3599})):
    """`sites`: the siteEntry list. `answers`: (site url, dimension) -> rows, or a status code to fail with."""
    answers = answers or {}

    def api(request):
        raw = request.url.raw_path.decode()
        if raw == "/webmasters/v3/sites":
            return 200, {"content-type": "application/json"}, json.dumps({"siteEntry": sites})
        body = json.loads(request.content)
        site_url = next(s["siteUrl"] for s in sites if gsc.quote(s["siteUrl"], safe="") in raw)
        found = answers.get((site_url, body["dimensions"][0]), [])
        if isinstance(found, int):
            return found, {}, "{}"
        return 200, {"content-type": "application/json"}, json.dumps({"rows": found})

    return serve({("oauth2.googleapis.com", "/token"): lambda request: (token[0], {"content-type": "application/json"}, json.dumps(token[1])),
                  "www.googleapis.com": api})


def entry(site_url, level="siteFullUser"):
    return {"siteUrl": site_url, "permissionLevel": level}


# ---- the key ----

def test_without_a_key_it_is_not_connected_and_asks_nothing(conn):
    add_project(conn, "bins", ["pailpal.example"])
    site = serve({})

    summary = gsc.collect(conn)

    assert summary == "not connected" and site.requests == []
    assert analytics_store.state(conn, "gsc") is None


def test_the_key_is_read_from_json_base64_or_a_file(monkeypatch, tmp_path, key_json):
    path = tmp_path / "key.json"
    path.write_text(key_json)
    found = []

    for as_json, as_file in ((key_json, ""), (base64.b64encode(key_json.encode()).decode(), ""), ("", str(path))):
        monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", as_json)
        monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_FILE", as_file)
        found.append(gsc.credentials()["client_email"])

    assert found == ["reader@example.iam.gserviceaccount.com"] * 3


@pytest.mark.parametrize("value, message", [
    ("not json and not base64 !!", "Search Console: the key is neither JSON nor base64 of JSON"),
    ("{broken", "Search Console: the key is not valid JSON"),
    ('{"type": "authorized_user"}', "Search Console: the key has no client_email or private_key (not a service-account file)"),
])
def test_a_key_that_cannot_be_used_says_why_without_showing_it(monkeypatch, value, message):
    monkeypatch.setattr(gsc, "SERVICE_ACCOUNT_JSON", value)

    with pytest.raises(common.CollectorError) as caught:
        gsc.credentials()

    assert str(caught.value) == message


def test_the_token_request_carries_a_read_only_assertion_signed_with_the_key(conn, connected, private_key):
    add_project(conn, "bins", ["pailpal.example"])
    site = fake_google([])

    gsc.collect(conn)

    body = json.loads(site.requests[0].content)
    header, claims, signature = body["assertion"].split(".")
    unpad = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))    # noqa: E731
    private_key.public_key().verify(unpad(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    assert body["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert json.loads(unpad(header)) == {"alg": "RS256", "typ": "JWT", "kid": "kid-1"}
    told = json.loads(unpad(claims))
    assert told["scope"] == "https://www.googleapis.com/auth/webmasters.readonly"          # never the write scope
    assert told["iss"] == "reader@example.iam.gserviceaccount.com" and told["aud"] == "https://oauth2.googleapis.com/token"
    assert told["exp"] - told["iat"] == 600
    assert site.requests[1].headers["authorization"] == "Bearer ya29.secret-token"


# ---- what is read ----

def test_a_property_is_filed_under_the_tracked_host_it_names(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "world", ["pailpal-world.example"])
    site = fake_google([entry(UK), entry("sc-domain:pailpal-world.example"), entry("https://unfiled.example.com/"),
                        entry("https://www.quillmate.example/", "siteUnverifiedUser")],
                       {(UK, "date"): days([10, 20, 30]), (UK, "query"): QUERIES, (UK, "page"): PAGES})

    summary = gsc.collect(conn)

    docs = analytics_store.read(conn, "gsc")
    assert set(docs) == {"pailpal.example", "pailpal-world.example"}
    uk = docs["pailpal.example"]
    assert (uk["property"], uk["clicks"], uk["impressions"], uk["ctr_pct"], uk["position"]) == (UK, 60, 6000, 1.0, 8.0)
    assert uk["days"] == [[day, clicks, clicks * 100, 8.0] for day, clicks in zip(_last_days(3), (10, 20, 30))]
    assert (uk["first_day"], uk["last_day"]) == (_last_days(3)[0], SPAN["to"])
    assert docs["pailpal-world.example"]["clicks"] == 0 and docs["pailpal-world.example"]["ctr_pct"] is None   # no impressions: no rate
    assert summary.startswith(f"2 of 4 properties filed under a tracked host, {SPAN['from']} to {SPAN['to']}: "
                              "60 clicks from 6000 impressions (8 requests)")
    assert "no tracked host for https://unfiled.example.com/" in summary
    assert "not verified for https://www.quillmate.example/" in summary
    state = analytics_store.state(conn, "gsc")
    assert state["not_filed"] == ["https://unfiled.example.com/"] and len(state["properties"]) == 4
    request = next(r for r in site.requests if "https%3A%2F%2Fwww.pailpal.example%2F/searchAnalytics/query" in r.url.raw_path.decode())
    asked = json.loads(request.content)
    assert (asked["startDate"], asked["endDate"], asked["dataState"]) == (SPAN["from"], SPAN["to"], "all")
    assert all(r.method == "GET" or r.url.path.endswith("/searchAnalytics/query") or r.url.host == "oauth2.googleapis.com"
               for r in site.requests)                                                       # it only ever reads


def test_queries_and_pages_keep_the_top_by_clicks_and_the_nearly_ranking(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    fake_google([entry(UK)], {(UK, "date"): days([5] * 14), (UK, "query"): QUERIES, (UK, "page"): PAGES})

    gsc.collect(conn)

    doc = analytics_store.read(conn, "gsc")["pailpal.example"]
    assert [q["query"] for q in doc["queries"]] == ["leeds bin collection", "bin collection", "bin day", "far away"]
    assert doc["queries"][0] == {"query": "leeds bin collection", "clicks": 30, "impressions": 900, "ctr_pct": 3.33, "position": 2.1}
    assert [q["query"] for q in doc["query_opportunities"]] == ["bin collection", "bin day"]   # 4th to 20th, most shown first
    assert doc["queries_seen"] == 4 and doc["queries_capped"] is False
    assert [p["page"] for p in doc["pages"]] == ["/bin-collection/leeds?x=1", "https://other.example.com/a"]
    assert [p["page"] for p in doc["page_opportunities"]] == ["/bin-collection/leeds?x=1"]


def test_the_domain_property_wins_when_two_properties_name_one_host(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    domain = "sc-domain:pailpal.example"
    site = fake_google([entry("http://pailpal.example/"), entry(UK), entry(domain)], {(domain, "date"): days([7])})

    gsc.collect(conn)

    assert analytics_store.read(conn, "gsc")["pailpal.example"]["property"] == domain
    assert len(site.requests) == 2 + 3                                           # the other two were never queried


@pytest.mark.parametrize("site_url, expected", [
    ("sc-domain:example.com", ("example.com", 0)),
    ("https://www.example.com/", ("example.com", 1)),
    ("http://example.com/", ("example.com", 2)),
    ("https://example.com/blog/", ("example.com", 3)),
])
def test_property_host(site_url, expected):
    assert gsc.property_host(site_url) == expected


# ---- failures ----

def test_queries_that_cannot_be_read_are_null_and_named_while_the_totals_are_kept(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    fake_google([entry(UK)], {(UK, "date"): days([10]), (UK, "query"): 500, (UK, "page"): PAGES})

    summary = gsc.collect(conn)

    doc = analytics_store.read(conn, "gsc")["pailpal.example"]
    assert doc["clicks"] == 10 and doc["queries"] is None and doc["query_opportunities"] is None
    assert doc["pages"] is not None
    assert "failed: queries of pailpal.example" in summary and "HTTP 500" in summary


@pytest.mark.parametrize("token, message", [
    ((400, {"error": "invalid_grant"}), "Search Console: sign in: HTTP 400 (Google refused the key)"),
    ((200, {"nothing": "here"}), "Search Console: Google gave no access token"),
])
def test_a_refused_key_fails_the_run_without_leaking_it(conn, connected, key_json, token, message):
    add_project(conn, "bins", ["pailpal.example"])
    fake_google([entry(UK)], token=token)

    with pytest.raises(common.CollectorError) as caught:
        gsc.collect(conn)

    assert str(caught.value) == message
    assert "PRIVATE KEY" not in str(caught.value) and "reader@" not in str(caught.value)
    assert analytics_store.state(conn, "gsc") is None


def test_when_no_property_can_be_read_the_run_fails_and_keeps_what_was_there(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    fake_google([entry(UK)], {(UK, "date"): days([10])})
    gsc.collect(conn)
    fake_google([entry(UK)], {(UK, "date"): 403})

    with pytest.raises(common.CollectorError) as caught:
        gsc.collect(conn)
    conn.rollback()

    assert "no property could be read" in str(caught.value) and "HTTP 403 (no access" in str(caught.value)
    assert "ya29.secret-token" not in str(caught.value)
    assert analytics_store.read(conn, "gsc")["pailpal.example"]["clicks"] == 10


def test_a_second_run_replaces_the_first(conn, connected):
    add_project(conn, "bins", ["pailpal.example"])
    add_project(conn, "world", ["pailpal-world.example"])
    fake_google([entry(UK), entry("sc-domain:pailpal-world.example")], {(UK, "date"): days([10])})
    gsc.collect(conn)
    fake_google([entry(UK)], {(UK, "date"): days([12])})

    gsc.collect(conn)
    gsc.collect(conn)

    docs = analytics_store.read(conn, "gsc")
    assert list(docs) == ["pailpal.example"] and docs["pailpal.example"]["clicks"] == 12
    assert conn.execute("SELECT COUNT(*) AS n FROM analytics_hosts WHERE source = 'gsc'").fetchone()["n"] == 1
