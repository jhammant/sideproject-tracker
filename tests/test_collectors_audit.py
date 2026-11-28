"""audit: reading a site's home page, robots.txt, sitemap and ads.txt into the pattern grid."""
import gzip
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from collectors_support import (  # noqa: E402,F401
    FIXTURES, add_project, conn, html, no_network, patterns, redirect, serve, text, xml)

from app import db  # noqa: E402
from app.collectors import audit, net  # noqa: E402

RICH = (FIXTURES / "html" / "rich.html").read_text()
BARE = (FIXTURES / "html" / "bare.html").read_text()
BROKEN = (FIXTURES / "html" / "broken.html").read_text()
HOST = "example-bins.co.uk"


def urlset(n, host=HOST):
    return ("<?xml version='1.0' encoding='UTF-8'?>\n<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>\n"
            + "".join(f"<url><loc>https://{host}/p/{i}</loc><lastmod>2026-11-01</lastmod></url>\n" for i in range(n))
            + "</urlset>")


def index(*locs):
    return ("<?xml version='1.0'?><sitemapindex xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
            + "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locs) + "</sitemapindex>")


def states(conn, pid):
    return {k: v["auto_state"] for k, v in patterns(conn, pid).items()}


def home(body, **headers):
    """The home page over https, and a redirect to it over plain http."""
    return lambda request: (redirect(f"https://{request.url.host}/") if request.url.scheme == "http"
                            else html(body, **headers))


# ---------------------------------------------------------------- whole-site runs

def test_a_site_with_everything_gets_yes_on_every_automatic_key(conn):
    pid = add_project(conn, "bins", [HOST])
    add_project(conn, "other", ["other-tracked.com"])
    serve({
        (HOST, "/"): home(RICH, **{"strict-transport-security": "max-age=63072000"}),
        (HOST, "/robots.txt"): text(f"User-agent: *\nDisallow: /admin\n\nSitemap: https://{HOST}/sitemap.xml\n"),
        (HOST, "/sitemap.xml"): xml(urlset(3)),
        (HOST, "/ads.txt"): text("# ads\ngoogle.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0\n"),
        "other-tracked.com": 200,
    })

    summary = audit.collect(conn)

    got = patterns(conn, pid)
    assert set(got) == set(audit.AUTO_KEYS)
    assert {k: v["auto_state"] for k, v in got.items()} == {k: "yes" for k in audit.AUTO_KEYS}
    assert got["https"]["evidence"] == "served over HTTPS, http redirects to https, HSTS"
    assert got["analytics"]["evidence"] == "shared loader (labs.example/a.js), Google Analytics"
    assert got["adsense"]["evidence"] == "AdSense script, 1 ad slot"
    assert got["ads_txt"]["evidence"] == "1 seller line (google.com)"
    assert got["stripe"]["evidence"] == "js.stripe.com script, link to buy.stripe.com"
    assert got["sitemap"]["evidence"] == "3 URLs"
    assert got["robots"]["evidence"] == "1 rule, lists a sitemap"
    assert got["meta_description"]["evidence"].startswith("69 chars: Free bin collection reminders")
    assert got["og_image"]["evidence"] == f"https://{HOST}/img/share.png"
    assert got["canonical"]["evidence"] == f"https://{HOST}/"
    assert got["structured_data"]["evidence"] == "1 ld+json block: WebSite, Organization"
    assert got["email_capture"]["evidence"] == "email input in a form"
    assert got["favicon"]["evidence"] == f"https://{HOST}/favicon.svg"
    assert got["cross_links"]["evidence"] == "links to other-tracked.com"
    assert all(v["checked_at"] and v["manual_state"] == "" for v in got.values())
    assert summary.startswith("2 projects audited")


def test_a_bare_site_gets_no_where_things_are_missing(conn):
    pid = add_project(conn, "bare", [HOST])
    serve({(HOST, "/"): lambda r: 404 if r.url.scheme == "http" else html(BARE)})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert {k for k, v in got.items() if v["auto_state"] == "yes"} == {"https", "indexable"}
    assert {k for k, v in got.items() if v["auto_state"] == "no"} == set(audit.AUTO_KEYS) - {"https", "indexable"}
    assert got["https"]["evidence"] == "served over HTTPS, http does not redirect to https"
    assert got["robots"]["evidence"] == "no robots.txt (HTTP 404)"
    assert got["sitemap"]["evidence"] == "no sitemap.xml (HTTP 404)"
    assert got["favicon"]["evidence"] == "no icon link and no /favicon.ico"
    assert got["email_capture"]["evidence"] == "no email input on the home page"


def test_only_the_primary_probe_host_of_live_projects_is_requested(conn):
    add_project(conn, "bins", [HOST, "second.example.com"])
    add_project(conn, "other", ["other-tracked.com"], probe=0)
    add_project(conn, "old", ["retired.example.com"], status="retired")
    add_project(conn, "loomy", ["thing.loom.home.example"])
    add_project(conn, "raw", ["10.20.30.221"])
    add_project(conn, "no-host")
    site = serve({(HOST, "/"): home(RICH), (HOST, "/sitemap.xml"): xml(urlset(1))})

    summary = audit.collect(conn)

    assert site.hosts == {HOST}        # not even the hosts the page links to (stripe, other-tracked, unrelated)
    assert sorted(set(site.paths(HOST))) == ["/", "/ads.txt", "/robots.txt", "/sitemap.xml"]
    assert summary.startswith("1 projects audited")
    assert db.row(conn, "SELECT count(DISTINCT project_id) n FROM patterns")["n"] == 1


def test_manual_state_and_its_evidence_are_never_touched(conn):
    pid = add_project(conn, "bins", [HOST])
    conn.execute("INSERT INTO patterns(project_id, key, auto_state, manual_state, evidence, note) "
                 "VALUES(?, 'sitemap', 'unknown', 'na', 'the owner: single page, no sitemap wanted', 'my note')", (pid,))
    conn.execute("INSERT INTO patterns(project_id, key, auto_state, manual_state, note) "
                 "VALUES(?, 'google_search_console', 'unknown', 'yes', 'verified')", (pid,))
    conn.commit()
    serve({(HOST, "/"): home(RICH), (HOST, "/sitemap.xml"): xml(urlset(2))})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["sitemap"]["auto_state"] == "yes"                      # the audit still records what it saw
    assert got["sitemap"]["manual_state"] == "na"
    assert got["sitemap"]["evidence"] == "the owner: single page, no sitemap wanted"
    assert got["sitemap"]["note"] == "my note"
    assert got["google_search_console"]["manual_state"] == "yes"      # a manual key is not the audit's business
    assert got["google_search_console"]["checked_at"] is None


def test_a_site_that_does_not_answer_keeps_its_last_known_answers(conn):
    pid = add_project(conn, "bins", [HOST])
    serve({(HOST, "/"): home(RICH), (HOST, "/sitemap.xml"): xml(urlset(2)),
           (HOST, "/robots.txt"): text("User-agent: *\nAllow: /\n")})
    audit.collect(conn)
    before = patterns(conn, pid)
    serve({HOST: httpx.ConnectTimeout("no answer")})

    summary = audit.collect(conn)

    after = patterns(conn, pid)
    assert {k: v["auto_state"] for k, v in after.items()} == {k: v["auto_state"] for k, v in before.items()}
    assert after["meta_description"]["evidence"] == before["meta_description"]["evidence"]
    assert "1 home pages could not be read" in summary


def test_a_site_never_reached_is_unknown_with_the_reason(conn):
    pid = add_project(conn, "bins", [HOST])
    serve({HOST: httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert {v["auto_state"] for v in got.values()} == {"unknown"}
    assert got["meta_description"]["evidence"].startswith("home page not read: connect:")
    assert got["robots"]["evidence"].startswith("robots.txt not checked: connect:")


def test_a_bad_certificate_is_a_no_for_https(conn):
    pid = add_project(conn, "bins", [HOST])
    serve({HOST: httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired")})

    audit.collect(conn)

    https = patterns(conn, pid)["https"]
    assert https["auto_state"] == "no" and "certificate has expired" in https["evidence"]


def test_a_home_page_that_errors_is_not_judged(conn):
    pid = add_project(conn, "bins", [HOST])
    serve({(HOST, "/"): html("<html><body>Bad gateway</body></html>", status=502)})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["meta_description"]["auto_state"] == "unknown"
    assert got["meta_description"]["evidence"] == "home page not read: HTTP 502"
    assert got["robots"]["auto_state"] == "no"            # robots.txt was a plain 404


def test_a_non_html_home_page_is_read_without_complaint(conn):
    pid = add_project(conn, "api", ["api.example.com"])
    serve({("api.example.com", "/"): (200, {"content-type": "application/json"}, '{"service": "ok", "docs": "<html>"}'),
           ("api.example.com", "/favicon.ico"): (200, {"content-type": "image/x-icon"}, b"\x00\x00\x01\x00")})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["meta_description"] == {**got["meta_description"], "auto_state": "no",
                                       "evidence": "home page is not HTML (application/json)"}
    assert got["analytics"]["auto_state"] == "no"
    assert got["https"]["auto_state"] == "yes"
    assert (got["favicon"]["auto_state"], got["favicon"]["evidence"]) == ("yes", "/favicon.ico")


def test_a_spa_that_answers_every_path_with_its_shell_gets_no_for_the_text_files(conn):
    pid = add_project(conn, "spa", [HOST])
    serve({HOST: html(BARE)})          # robots.txt, sitemap.xml, ads.txt and favicon.ico all return the HTML shell

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["robots"]["evidence"] == "robots.txt is an HTML page, not a robots file"
    assert got["sitemap"]["evidence"] == "sitemap.xml is an HTML page, not a sitemap"
    assert got["ads_txt"]["evidence"] == "ads.txt is an HTML page, not an ads.txt file"
    assert {got[k]["auto_state"] for k in ("robots", "sitemap", "ads_txt", "favicon")} == {"no"}


def test_a_huge_page_is_read_only_up_to_the_cap(conn):
    pid = add_project(conn, "huge", [HOST])
    page = ("<html><head><script defer src='https://labs.example/a.js'></script></head><body>"
            + "<p>" + "x" * (3 * 1024 * 1024) + "</p>"
            + "<form><input type='email' name='email'></form></body></html>")
    serve({(HOST, "/"): html(page)})

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["analytics"]["auto_state"] == "yes"                    # in the first 2 MB
    assert got["email_capture"]["auto_state"] == "no"                 # beyond it
    assert got["email_capture"]["evidence"].endswith("(first 2 MB of the page)")


def test_malformed_html_still_gives_answers(conn):
    pid = add_project(conn, "broken", [HOST])
    add_project(conn, "other", ["other-tracked.com"], probe=0)
    serve({(HOST, "/"): html(BROKEN)})

    audit.collect(conn)

    got = states(conn, pid)
    assert (got["meta_description"], got["canonical"], got["analytics"], got["cross_links"]) == ("yes",) * 4
    assert patterns(conn, pid)["analytics"]["evidence"] == "PostHog"


def test_apex_to_www_redirect_is_followed_and_www_sitemaps_are_ours(conn):
    pid = add_project(conn, "brieflet", ["brieflet.example"])
    www = "www.brieflet.example"
    site = serve({
        "brieflet.example": lambda r: redirect(f"https://{www}{r.url.path}"),
        (www, "/"): html(RICH),
        (www, "/robots.txt"): text("User-agent: *\nDisallow:\n"),
        (www, "/sitemap.xml"): xml(index(f"https://{www}/sitemap-pages.xml", "https://cdn.elsewhere.net/sitemap-x.xml")),
        (www, "/sitemap-pages.xml"): xml(urlset(7, www)),
    })

    audit.collect(conn)

    got = patterns(conn, pid)
    assert got["https"]["evidence"].startswith("served over HTTPS")
    assert (got["sitemap"]["auto_state"], got["sitemap"]["evidence"]) == ("yes", "7 URLs in 1 of 2 sitemaps")
    assert site.hosts == {"brieflet.example", www}                     # the sitemap on another host was not fetched


def test_a_home_page_redirecting_to_an_internal_address_is_not_followed(conn):
    pid = add_project(conn, "odd", [HOST])
    site = serve({HOST: lambda r: redirect("http://192.168.1.1/admin")})

    audit.collect(conn)

    assert site.hosts == {HOST}
    assert patterns(conn, pid)["meta_description"]["evidence"].startswith("home page not read: blocked host")


# ---------------------------------------------------------------- indexable and robots

@pytest.mark.parametrize("page, headers, state, evidence", [
    ("<html><head><meta name='robots' content='NOINDEX, nofollow'></head></html>", {}, "no",
     "meta robots: NOINDEX, nofollow"),
    ("<html><head><meta name='googlebot' content='noindex'></head></html>", {}, "no", "meta googlebot: noindex"),
    ("<html><head><meta name='robots' content='none'></head></html>", {}, "no", "meta robots: none"),
    ("<html><head></head></html>", {"x-robots-tag": "noindex"}, "no", "X-Robots-Tag: noindex"),
    ("<html><head><meta name='robots' content='index, follow, max-image-preview:large'></head></html>", {}, "yes",
     "no noindex on the home page"),
    ("<html><head><!-- <meta name='robots' content='noindex'> --></head><body>noindex is just a word here</body></html>",
     {}, "yes", "no noindex on the home page"),
])
def test_indexable(conn, page, headers, state, evidence):
    pid = add_project(conn, "bins", [HOST])
    serve({(HOST, "/"): html(page, **headers)})

    audit.collect(conn)

    got = patterns(conn, pid)["indexable"]
    assert (got["auto_state"], got["evidence"]) == (state, evidence)


@pytest.mark.parametrize("robots, blocks_all, rules, sitemaps", [
    ("User-agent: *\nDisallow: /\n", True, 1, []),
    ("user-agent: *\ndisallow: /*\n", True, 1, []),
    ("User-agent: *\nDisallow: /\nAllow: /public/\n", False, 2, []),
    ("User-agent: *\nDisallow:\n", False, 1, []),
    ("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nDisallow: /private\nSitemap: https://a.com/s.xml\n",
     False, 2, ["https://a.com/s.xml"]),
    ("User-agent: GPTBot\nUser-agent: *\nDisallow: /   # everyone\n", True, 1, []),
    ("# nothing here\n\n", False, 0, []),
    ("", False, 0, []),
])
def test_parse_robots(robots, blocks_all, rules, sitemaps):
    parsed = audit.parse_robots(robots)

    assert parsed == {"blocks_all": blocks_all, "rules": rules, "sitemaps": sitemaps}


def test_robots_that_disallows_everything_is_a_no(conn):
    pid = add_project(conn, "bins", [HOST])
    serve({(HOST, "/"): html(BARE), (HOST, "/robots.txt"): text("User-agent: *\nDisallow: /\n")})

    audit.collect(conn)

    got = patterns(conn, pid)["robots"]
    assert (got["auto_state"], got["evidence"]) == ("no", "robots.txt disallows everything for all crawlers")


# ---------------------------------------------------------------- sitemaps

def sitemap_result(routes, robots_sitemaps=(), allowed=(HOST,)):
    site = serve(routes)
    with net.client() as http:
        result = audit.sitemap_check(http, f"https://{HOST}", set(allowed), list(robots_sitemaps))
    return result, site


def test_a_sitemap_index_is_followed_one_level_and_its_urls_added_up():
    routes = {
        (HOST, "/sitemap.xml"): xml(index(f"https://{HOST}/s1.xml", f"https://{HOST}/s2.xml.gz", f"https://{HOST}/nested.xml")),
        (HOST, "/s1.xml"): xml(urlset(120)),
        (HOST, "/s2.xml.gz"): (200, {"content-type": "application/gzip"}, gzip.compress(urlset(80).encode())),
        (HOST, "/nested.xml"): xml(index(f"https://{HOST}/deeper.xml")),
        (HOST, "/deeper.xml"): xml(urlset(999)),
    }

    result, site = sitemap_result(routes)

    assert result == ("yes", "200+ URLs in 2 of 3 sitemaps")      # the nested index is not followed
    assert "/deeper.xml" not in site.paths(HOST)


def test_sitemap_counting_stops_at_fifty_thousand():
    routes = {(HOST, "/sitemap.xml"): xml(index(*[f"https://{HOST}/s{i}.xml" for i in range(4)]))}
    routes.update({(HOST, f"/s{i}.xml"): xml(urlset(20_000)) for i in range(4)})

    result, site = sitemap_result(routes)

    assert result == ("yes", "50000+ URLs in 3 of 4 sitemaps")
    assert "/s3.xml" not in site.paths(HOST)


def test_a_gzipped_sitemap_file_is_read():
    result, _ = sitemap_result({(HOST, "/sitemap.xml"): (200, {"content-type": "application/x-gzip"},
                                                         gzip.compress(urlset(12).encode()))})

    assert result == ("yes", "12 URLs")


def test_a_sitemap_named_only_in_robots_txt_is_found():
    routes = {(HOST, "/sitemap_index.xml"): xml(urlset(5))}

    result, site = sitemap_result(routes, robots_sitemaps=[f"https://www.{HOST}/sitemap_index.xml".replace("www.", ""),
                                                           "https://evil.example.net/sitemap.xml",
                                                           "http://169.254.169.254/latest/meta-data"])

    assert result == ("yes", "5 URLs (listed in robots.txt)")
    assert site.hosts == {HOST}


def test_an_empty_sitemap_and_a_plain_text_one():
    empty, _ = sitemap_result({(HOST, "/sitemap.xml"): xml(urlset(0))})
    plain, _ = sitemap_result({(HOST, "/sitemap.xml"): text(f"https://{HOST}/a\nhttps://{HOST}/b\n\n")})

    assert empty == ("no", "0 URLs")
    assert plain == ("yes", "2 URLs")


def test_a_sitemap_that_cannot_be_fetched_is_unknown_not_no():
    failed, _ = sitemap_result({(HOST, "/sitemap.xml"): httpx.ReadTimeout("slow")})
    server_error, _ = sitemap_result({(HOST, "/sitemap.xml"): 503})
    children_down, _ = sitemap_result({(HOST, "/sitemap.xml"): xml(index(f"https://{HOST}/s1.xml")),
                                       (HOST, "/s1.xml"): 500})

    assert failed == (None, "sitemap not checked: timeout")
    assert server_error == (None, "sitemap not checked: HTTP 503")
    assert children_down[0] is None


@pytest.mark.parametrize("body, expected", [
    (b"<?xml version='1.0'?><urlset><url><loc>a</loc></url><url ><loc>b</loc></url></urlset>", ("urlset", 2, [])),
    (b"<urlset xmlns:image='x'><url><loc>a</loc><image:image><image:loc>i</image:loc></image:image></url></urlset>",
     ("urlset", 1, [])),
    (b"<sitemapindex><sitemap><loc> https://a.com/1.xml?x=1&amp;y=2 </loc></sitemap>"
     b"<sitemap><loc><![CDATA[https://a.com/2.xml]]></loc></sitemap></sitemapindex>",
     ("index", 2, ["https://a.com/1.xml?x=1&y=2", "https://a.com/2.xml"])),
    (b"<!doctype html><html><body>Not found</body></html>", ("none", 0, [])),
    (b"", ("none", 0, [])),
    (b"just some words", ("none", 0, [])),
])
def test_parse_sitemap(body, expected):
    assert audit.parse_sitemap(body) == expected


# ---------------------------------------------------------------- the page reader

def check(body, others=()):
    return audit.page_checks(audit.parse_page(body), f"https://{HOST}/", set(others))


@pytest.mark.parametrize("snippet, expected", [
    ("<script src='https://eu-assets.i.posthog.com/static/array.js'></script>", "PostHog"),
    ("<script>!function(t,e){posthog.init('phc_x',{api_host:'https://eu.i.posthog.com'})}()</script>", "PostHog"),
    ("<script defer data-domain='a.com' src='https://plausible.io/js/script.js'></script>", "Plausible"),
    ("<script async src='https://www.googletagmanager.com/gtag/js?id=G-1'></script>", "Google Analytics"),
    ("<script>(function(w,d,s,l,i){j.src='https://www.googletagmanager.com/gtm.js?id='+i})()</script>",
     "Google Tag Manager"),
    ("<script defer src='//labs.example/a.js'></script>", "shared loader (labs.example/a.js)"),
])
def test_each_kind_of_analytics_tag_is_recognised(snippet, expected):
    result = check(f"<html><head>{snippet}</head><body></body></html>")

    assert result["analytics"] == ("yes", expected)


def test_the_shared_loader_is_recognised_by_its_relative_address_on_examplelabs_itself():
    page = audit.parse_page("<html><head><script defer src='/a.js'></script></head></html>")

    on_labs = audit.page_checks(page, "https://labs.example/", set())
    on_sub = audit.page_checks(page, "https://talltale.labs.example/play", set())
    elsewhere = audit.page_checks(page, "https://example.com/", set())

    assert on_labs["analytics"] == ("yes", "shared loader (labs.example/a.js)")
    assert on_sub["analytics"][0] == "yes"
    assert elsewhere["analytics"][0] == "no"          # some other site's own /a.js is not our loader


def test_text_that_only_mentions_a_tool_is_not_a_tag():
    page = ("<html><body><p>We use posthog.init and adsbygoogle and js.stripe.com in our docs.</p>"
            "<pre>&lt;script src='https://plausible.io/js/script.js'&gt;&lt;/script&gt;</pre>"
            "<a href='https://stripe.com/docs'>Stripe docs</a></body></html>")

    result = check(page)

    assert (result["analytics"][0], result["adsense"][0], result["stripe"][0]) == ("no", "no", "no")


def test_stripe_checkout_links_and_adsense_variants():
    links = check("<html><body><a href='https://checkout.stripe.com/c/pay/cs_test'>Buy</a></body></html>")
    inline_ads = check("<html><body><script>(adsbygoogle = window.adsbygoogle || []).push({});</script></body></html>")
    meta_only = check("<html><head><meta name='google-adsense-account' content='ca-pub-1'></head></html>")

    assert links["stripe"] == ("yes", "link to checkout.stripe.com")
    assert inline_ads["adsense"] == ("yes", "adsbygoogle in an inline script")
    assert meta_only["adsense"] == ("no", "AdSense account meta tag but no ad script on the home page")


def test_email_inputs_structured_data_and_cross_links():
    outside = check("<html><body><input type='email' placeholder='you@example.com'></body></html>")
    by_name = check("<html><body><form><input type='text' name='user_email'></form></body></html>")
    search_only = check("<html><body><form><input type='search' name='q'></form></body></html>")
    bad_ld = check("<html><head><script type='application/ld+json'>{not json</script></head></html>")
    typed = check("<html><head><script type='application/ld+json'>[{\"@type\": [\"Product\", \"Thing\"]}]</script></head></html>")
    linked = check("<html><body><a href='//www.shedwise.example/x'>a</a><a href='https://quillmate.example'>b</a>"
                   "<a href='/local'>c</a><a href='http://[bad'>d</a></body></html>", others={"shedwise.example", "quillmate.example"})

    assert outside["email_capture"] == ("yes", "email input (not inside a form tag)")
    assert by_name["email_capture"] == ("yes", "email input in a form")
    assert search_only["email_capture"][0] == "no"
    assert bad_ld["structured_data"] == ("no", "1 ld+json block, none valid JSON")
    assert typed["structured_data"] == ("yes", "1 ld+json block: Product, Thing")
    assert linked["cross_links"] == ("yes", "links to quillmate.example, shedwise.example")


def test_relative_canonical_and_og_image_are_made_absolute():
    result = check("<html><head><link rel='Canonical' href='/home'><meta property='og:image' content='share.png'>"
                   "<meta name='description' content='   '></head></html>")

    assert result["canonical"] == ("yes", f"https://{HOST}/home")
    assert result["og_image"] == ("yes", f"https://{HOST}/share.png")
    assert result["meta_description"] == ("no", "no meta description")


def test_ads_txt_needs_real_seller_lines():
    def run(answer):
        serve({(HOST, "/ads.txt"): answer})
        with net.client() as http:
            return audit.ads_txt_check(http, f"https://{HOST}")

    good = run(text("google.com, pub-1, DIRECT, f08c47fec0942fa0\nexample.com, 22, reseller\n#x.com, 1, DIRECT\n"))
    empty = run(text("# placeholder\n"))
    missing = run(404)
    down = run(httpx.ReadTimeout("slow"))

    assert good == ("yes", "2 seller lines (google.com)")
    assert empty == ("no", "ads.txt has no seller lines")
    assert missing == ("no", "no ads.txt (HTTP 404)")
    assert down == (None, "ads.txt not checked: timeout")
