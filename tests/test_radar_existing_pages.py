"""The radar fix of 25 Nov 2026: a change brief knows what the site already has.

The owner, on the three PailPal change briefs (council calendar pages, which bin this week, garden waste pages): "aren't a
load of these already done?" The brief pack now carries the target's live pages from its own sitemap
(`existing_pages`, grouped by path pattern), each page item says whether it improves a page the site has or adds one,
and the tracker refuses a brief that proposes a page that exists. Fixtures only: the sitemaps come from a fake
transport or a fake reader, never the network."""
import gzip
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_api_radar_briefs import CONSOLE, WINDOW, garden, money_for_pailpal, put, signal, write_brief  # noqa: E402
from test_api_support import client, sql  # noqa: E402,F401

from app import config  # noqa: E402
from app.collectors import net  # noqa: E402
from app.logic import radar_pages  # noqa: E402

COUNCILS = ["leeds-city-council", "york-council", "bradford-council", "tameside-council", "wigan-council",
            "bolton-council", "bury-council", "oldham-council", "salford-council", "stockport-council"]
PLACES = [f"place-{n}" for n in range(12)]
PAILPAL_PAGES = (["/", "/check", "/what-bin-is-it-this-week", "/pricing", "/about"]
                   + [f"/bin-collection/{c}" for c in COUNCILS] + [f"/bin-collection/place/{p}" for p in PLACES]
                   + [f"/garden-waste/{c}" for c in COUNCILS] + ["/blog/garden-waste-collection-guide"])


def urlset(*urls: str) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>").encode()


def index(*urls: str) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in urls) + "</sitemapindex>").encode()


@pytest.fixture
def web(monkeypatch):
    """A fake web: `pages[url] = (status, body)`, every request kept in `asked` (url, user agent). The real reader
    runs against it; names resolve to a public address without a DNS look-up."""
    pages: dict[str, tuple[int, bytes]] = {}
    asked: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((str(request.url), request.headers.get("user-agent", "")))
        status, body = pages.get(str(request.url), (404, b"not found"))
        if status == 0:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(status, content=body)

    net.set_transport(httpx.MockTransport(handler))
    net.set_resolver(lambda host: ["93.184.216.34"])
    monkeypatch.setattr(radar_pages, "reader", radar_pages.read_host)
    radar_pages.clear_cache()
    yield pages, asked
    net.set_transport(None)
    net.set_resolver(None)


def site_with(paths: list[str], host: str = "pailpal.example", status: str = "read") -> radar_pages.HostRead:
    return radar_pages.HostRead(host=host, status=status, paths=list(paths), base=f"https://www.{host}",
                                note="" if status == "read" else "HTTP 503")


def fake_sitemaps(monkeypatch, paths=PAILPAL_PAGES, status="read"):
    """PailPal's sitemap (pailpal.example) as `paths`; its second host has none."""
    def reader(host, allowed=None):
        if host == "pailpal.example":
            return site_with(paths, status=status)
        return radar_pages.HostRead(host=host, status="no_sitemap", note="no /sitemap.xml (HTTP 404)")
    monkeypatch.setattr(radar_pages, "reader", reader)
    radar_pages.clear_cache()


def ranked_theme(test_client, impressions=5400, position=8.2, no_page=False) -> int:
    """A Search Console theme on PailPal that its pages already rank for (no_page false), as the gsc collector
    stores it."""
    return signal(test_client, "gsc", "pailpal.example:garden waste collection", "garden waste collection",
                  kind="query_theme", url="https://pailpal.example/", count=impressions, theme="pailpal.example",
                  excerpt="3 queries, e.g. leeds garden waste collection",
                  detail={"host": "pailpal.example", "queries": 3, "clicks": 12, "position": position,
                          "no_page": no_page, "window": WINDOW,
                          "examples": ["leeds garden waste collection", "garden waste collection dates"]})


def change(theme_id: int, *pages: dict) -> dict:
    return {"change": "Make the council garden waste pages answer the date question first and rank for it.",
            "pages": list(pages), "effort": {"size": "S", "why": "the pages and their data are already there"},
            "risks": ["Councils publish their garden-waste dates late"],
            "claims": [{"text": "Garden waste collection is shown 5,400 times a month at position 8.2",
                        "cites": [f"s{theme_id}"]}]}


IMPROVE = {"kind": "improve", "path": "/garden-waste/{slug}",
           "what": "Put the next garden waste date in the title and first line, link each from its council's bin "
                   "page, and add the sign-up prompt beside the date"}


# ---------------------------------------------------------------------------------------------- reading a sitemap

def test_a_sitemap_index_is_followed_to_its_sitemaps_gzipped_too_keeping_only_the_sites_own_pages(web):
    # Arrange
    pages, asked = web
    pages["https://pailpal.example/sitemap.xml"] = (200, index("https://www.pailpal.example/sitemap-pages.xml",
                                                               "https://www.pailpal.example/sitemap-councils.xml.gz",
                                                               "https://cdn.elsewhere.example/sitemap.xml"))
    pages["https://www.pailpal.example/sitemap-pages.xml"] = (200, urlset("https://www.pailpal.example/",
                                                                          "https://www.pailpal.example/check/"))
    pages["https://www.pailpal.example/sitemap-councils.xml.gz"] = (200, gzip.compress(urlset(
        "https://www.pailpal.example/garden-waste/leeds-city-council",
        "https://www.pailpal.example/garden-waste/York-Council?utm=x",
        "https://someone-else.example/garden-waste/leeds")))

    # Act
    found = radar_pages.read_host("pailpal.example", {"pailpal.example"})

    # Assert
    assert found.status == "read" and found.files == 3
    assert found.paths == ["/", "/check", "/garden-waste/leeds-city-council", "/garden-waste/york-council"]
    assert found.base == "https://www.pailpal.example"
    assert not any("elsewhere" in url for url, _ in asked)                 # another host's sitemap is never read
    assert {agent for _, agent in asked} == {config.USER_AGENT}           # the app's generic User-Agent, nothing else


def test_without_a_sitemap_xml_the_sitemaps_robots_txt_lists_are_read(web):
    # Arrange
    pages, _ = web
    pages["https://pailpal.example/robots.txt"] = (200, b"User-agent: *\nAllow: /\n"
                                                        b"Sitemap: https://www.pailpal.example/sitemap-index.xml\n")
    pages["https://www.pailpal.example/sitemap-index.xml"] = (200, urlset("https://www.pailpal.example/pricing"))

    # Act
    found = radar_pages.read_host("pailpal.example", {"pailpal.example"})

    # Assert
    assert (found.status, found.paths) == ("read", ["/pricing"])


def test_a_huge_sitemap_is_capped_and_says_so(web, monkeypatch):
    # Arrange
    pages, _ = web
    monkeypatch.setattr(radar_pages, "MAX_URLS", 5)
    pages["https://pailpal.example/sitemap.xml"] = (200, urlset(*(f"https://pailpal.example/bin-collection/c{n}"
                                                                   for n in range(40))))

    # Act
    found = radar_pages.read_host("pailpal.example", {"pailpal.example"})

    # Assert
    assert found.status == "read" and found.capped and len(found.paths) == 5


@pytest.mark.parametrize("status, expected", [(503, "failed"), (0, "failed"), (404, "no_sitemap")])
def test_a_sitemap_that_cannot_be_read_fails_soft_to_no_pages_and_a_note(web, status, expected):
    # Arrange
    pages, _ = web
    pages["https://pailpal.example/sitemap.xml"] = (status, b"")

    # Act
    found = radar_pages.read_host("pailpal.example", {"pailpal.example"})
    summary = radar_pages.existing_pages(radar_pages.Site([found]), ["garden waste"])

    # Assert
    assert (found.status, found.paths) == (expected, [])
    assert found.note                                                      # says why
    assert (summary["status"], summary["pages"], summary["patterns"]) == (expected, 0, [])


def test_each_host_is_read_once_a_day_and_one_that_failed_again_after_an_hour(web, monkeypatch):
    # Arrange
    pages, asked = web
    pages["https://pailpal.example/sitemap.xml"] = (200, urlset("https://pailpal.example/check"))
    pages["https://minigame.example.com/sitemap.xml"] = (503, b"")
    clock = [1_000_000.0]
    monkeypatch.setattr(radar_pages.time, "time", lambda: clock[0])

    def requests() -> tuple[int, int]:
        return (sum(1 for url, _ in asked if "pailpal" in url), sum(1 for url, _ in asked if "minigame" in url))

    # Act
    radar_pages.site(["pailpal.example", "minigame.example.com"])
    first = requests()                                                     # minigame: sitemap.xml, then robots.txt
    clock[0] += 2 * 3600                                                   # two hours on: only the failed host again
    radar_pages.site(["pailpal.example", "minigame.example.com"])
    second = requests()
    clock[0] += 23 * 3600                                                  # a day on: both again
    radar_pages.site(["pailpal.example", "minigame.example.com"])
    third = requests()

    # Assert
    assert (first, second, third) == ((1, 2), (1, 4), (2, 6))


# ---------------------------------------------------------------------------------------------- patterns

def test_pages_of_one_kind_group_under_a_slug_while_sections_and_the_sites_own_pages_keep_their_names():
    # Act
    found = radar_pages.Site([site_with(PAILPAL_PAGES)])

    # Assert
    assert found.counts["/garden-waste/{slug}"] == 10
    assert found.counts["/bin-collection/{slug}"] == 10
    assert found.counts["/bin-collection/place/{slug}"] == 12               # a section keeps its name
    assert found.counts["/what-bin-is-it-this-week"] == 1                   # so do the site's own pages
    assert found.pattern_of["/blog/garden-waste-collection-guide"] == "/blog/garden-waste-collection-guide"


def test_the_pack_shows_the_relevant_patterns_first_with_counts_and_at_most_thirty_examples():
    # Arrange
    many = PAILPAL_PAGES + [f"/garden-waste/council-{n}" for n in range(60)]
    found = radar_pages.Site([site_with(many)])

    # Act
    shown = radar_pages.existing_pages(found, ["Garden waste collection dates", "garden waste collection"])

    # Assert
    first = shown["patterns"][0]
    assert (first["pattern"], first["pages"]) == ("/garden-waste/{slug}", 70)
    assert sum(len(p["examples"]) for p in shown["patterns"]) == radar_pages.MAX_EXAMPLES
    assert "/blog/garden-waste-collection-guide" in [p["pattern"] for p in shown["patterns"]]
    assert {"pattern": "/garden-waste/{slug}", "pages": 70} in shown["site_patterns"]
    assert shown["status"] == "read" and shown["pages"] == len(many)


def test_a_briefs_path_names_the_pages_it_would_be():
    # Arrange
    found = radar_pages.Site([site_with(PAILPAL_PAGES)])

    # Act
    def named(path):
        return len(found.matching(radar_pages.brief_path(path, {"pailpal.example"})))

    # Assert
    assert named("/garden-waste/{council}") == 10
    assert named("/garden-waste/:council/") == 10
    assert named("https://www.pailpal.example/garden-waste/leeds-city-council") == 1
    assert named("/what-bin-is-it-this-week") == 1
    assert named("/garden-waste/{council}/2026") == 0                      # a calendar page under each: not there
    assert named("/this-week") == 0
    assert radar_pages.brief_path("https://someone-else.example/x", {"pailpal.example"}) is None
    assert radar_pages.brief_path("a sign-up prompt", {"pailpal.example"}) is None


# ---------------------------------------------------------------------------------------------- the pack

def test_a_change_briefs_pack_carries_the_sites_existing_pages_and_each_querys_position_and_no_page(client,
                                                                                                   monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]

    # Act
    pack = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()

    # Assert
    pages = pack["measured"]["existing_pages"]
    assert pages["status"] == "read" and pages["patterns"][0]["pattern"] == "/garden-waste/{slug}"
    assert [(q["position"], q["no_page"]) for q in pack["measured"]["queries"]] == [(8.2, False)]
    assert any("Never propose a page that exists" in rule for rule in pack["rules"])
    assert pack["shape"]["pages"][0]["kind"] == "improve | add"
    assert "existing_pages" in pack["tracker_fills"]


def test_a_new_products_pack_has_no_existing_pages(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    hn = signal(client, "hn", "ev1", "Ask HN: EV charger grants for flats?", url="https://news.ycombinator.com/1",
                count=48)
    [opportunity_id] = put(client, {"key": "ev", "name": "EV grants", "signal_ids": [hn], "lane": "new"}).json()["ids"]

    # Act
    pack = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()

    # Assert
    assert "existing_pages" not in pack["measured"]
    assert not any("Never propose a page that exists" in rule for rule in pack["rules"])


# ---------------------------------------------------------------------------------------------- the check

def test_an_add_for_pages_that_exist_is_refused_and_improving_them_is_stored(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    money_for_pailpal(client)
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    adds = change(theme, {"kind": "add", "path": "/garden-waste/{council}", "what": "next garden waste date"})

    # Act
    refused = write_brief(client, opportunity_id, adds)
    stored = write_brief(client, opportunity_id, change(theme, IMPROVE))

    # Assert
    assert refused.status_code == 422
    reason = refused.json()["detail"][0]
    assert reason.startswith("pages[0]: /garden-waste/{council} already exists on PailPal (/garden-waste/{slug}: "
                             "10 pages, e.g. /garden-waste/")
    assert "never propose a page that exists" in reason
    assert stored.status_code == 201, stored.text
    brief = stored.json()["brief"]
    assert brief["body"]["pages"][0] == {**IMPROVE, "existing_pages": 10, "pattern": "/garden-waste/{slug}"}
    assert brief["body"]["existing_pages"]["status"] == "read"
    assert "- Improve `/garden-waste/{slug}` (10 pages live now):" in brief["markdown"]
    assert "if the existing pages move from position 8.2 to 3" in brief["markdown"]
    assert "**What PailPal already has** (its sitemap: " in brief["markdown"]


def test_the_sites_own_paths_and_page_counts_are_figures_a_brief_may_restate(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch, paths=PAILPAL_PAGES + [f"/christmas-bin-collections-2031/{c}" for c in COUNCILS])
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    christmas = {"kind": "improve", "path": "/christmas-bin-collections-2031/{slug}",
                 "what": "Link all 10 garden waste pages from /christmas-bin-collections-2031/{slug}"}

    # Act
    stored = write_brief(client, opportunity_id, change(theme, IMPROVE, christmas))

    # Assert
    assert stored.status_code == 201, stored.text


def test_an_improve_for_a_page_the_site_does_not_have_is_refused(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]

    # Act
    refused = write_brief(client, opportunity_id, change(theme, {**IMPROVE, "path": "/this-week"}))

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"] == ["pages[0]: kind \"improve\", but no page in PailPal's sitemap matches "
                                        "/this-week: improve a page it has (measured.existing_pages), or make it kind "
                                        "\"add\" if it is genuinely new"]


def test_a_genuinely_new_page_may_be_added_beside_improving_the_pages_that_rank(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    calendar = {"kind": "add", "path": "/garden-waste/{council}/calendar",
                "what": "a printable calendar of the council's garden waste dates"}

    # Act
    only_adds = write_brief(client, opportunity_id, change(theme, calendar))
    with_improve = write_brief(client, opportunity_id, change(theme, IMPROVE, calendar))

    # Assert
    assert only_adds.status_code == 422
    assert only_adds.json()["detail"] == [
        "pages: every Search Console query behind this already reaches PailPal (no_page false, position 8.2), so "
        "the change is to make the pages that rank rank and convert better: at least one item of kind \"improve\""]
    assert with_improve.status_code == 201, with_improve.text


def test_with_the_sitemap_unread_an_add_is_refused_when_every_query_already_reaches_the_site(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch, paths=[], status="failed")
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    calendar = {"kind": "add", "path": "/garden-waste/{council}/calendar", "what": "a printable calendar"}

    # Act
    refused = write_brief(client, opportunity_id, change(theme, IMPROVE, calendar))

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"] == [
        "pages[1]: kind \"add\", but every Search Console query behind this already reaches PailPal (no_page false, "
        "position 8.2) and its sitemap could not be read to show /garden-waste/{council}/calendar is genuinely new: "
        "improve the pages that rank instead"]


def test_a_page_item_needs_a_kind_and_a_path_on_the_site(client, monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client, no_page=True)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]

    # Act
    refused = write_brief(client, opportunity_id, change(
        theme, {"path": "/garden-waste/{slug}", "what": "x"}, {"kind": "add", "path": "a sign-up box", "what": "y"}))

    # Assert
    assert refused.status_code == 422
    assert refused.json()["detail"] == [
        "pages[0].kind: \"improve\" (a page PailPal already has) or \"add\" (a page it does not have)",
        "pages[1].path: a path on PailPal's site starting with / (like /garden-waste/{slug})"]


# ---------------------------------------------------------------------------------------------- due again

def test_a_change_brief_written_without_the_sites_pages_is_due_and_cannot_be_handed(client, monkeypatch):
    # Arrange: a brief stored as they were before this fix (no existing_pages in its body)
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    assert write_brief(client, opportunity_id, change(theme, IMPROVE)).status_code == 201
    [row] = sql(client, "SELECT id, body FROM opportunity_briefs")
    old = {k: v for k, v in json.loads(row["body"]).items() if k != "existing_pages"}
    sql(client, "UPDATE opportunity_briefs SET body = ? WHERE id = ?", (json.dumps(old), row["id"]))

    # Act
    shown = client.get(f"/api/demand/opportunities/{opportunity_id}").json()
    page = client.get("/api/demand/radar").json()
    handed = client.post(f"/api/demand/opportunities/{opportunity_id}/hand", headers=CONSOLE)

    # Assert
    assert shown["brief_due"] is True
    assert shown["brief_due_why"] == ("its brief was written without the site's existing pages, so it may propose "
                                      "pages the site already has")
    assert page["top_by_lane"]["modify"][0]["brief_due"] is True
    assert handed.status_code == 409 and "written without the site's existing pages" in handed.json()["detail"]


def test_a_change_brief_checked_against_the_sitemap_is_not_due_but_one_written_while_it_failed_is(client,
                                                                                                  monkeypatch):
    # Arrange
    fake_sitemaps(monkeypatch)
    theme = ranked_theme(client, no_page=True)
    [opportunity_id] = put(client, garden(theme)).json()["ids"]
    write_brief(client, opportunity_id, change(theme, IMPROVE))
    checked = client.get(f"/api/demand/opportunities/{opportunity_id}").json()
    fake_sitemaps(monkeypatch, paths=[], status="failed")

    # Act
    write_brief(client, opportunity_id, change(theme, {**IMPROVE, "kind": "add"}))
    unchecked = client.get(f"/api/demand/opportunities/{opportunity_id}").json()

    # Assert
    assert (checked["brief_due"], checked["brief_due_why"]) == (False, "")
    assert unchecked["brief"]["version"] == 2 and unchecked["brief_due"] is True
    assert "sitemap could not be read" in unchecked["brief_due_why"]


def test_a_new_products_brief_is_never_due_for_the_sites_pages(client):
    # Arrange
    hn = signal(client, "hn", "ev1", "Ask HN: EV charger grants for flats?", url="https://news.ycombinator.com/1",
                count=48)
    [opportunity_id] = put(client, {"key": "ev", "name": "EV grants", "signal_ids": [hn], "lane": "new"}).json()["ids"]
    sql(client, "INSERT INTO opportunity_briefs(opportunity_id, version, lane, body, markdown, basis, created_at) "
                "VALUES (?, 1, 'new', '{}', 'x', '', '2026-11-24T07:00:00Z')", (opportunity_id,))
    basis = client.get(f"/api/demand/opportunities/{opportunity_id}/brief-pack").json()["basis"]
    sql(client, "UPDATE opportunity_briefs SET basis = ?", (basis,))

    # Act
    shown = client.get(f"/api/demand/opportunities/{opportunity_id}").json()

    # Assert
    assert (shown["brief_due"], shown["brief_due_why"]) == (False, "")
