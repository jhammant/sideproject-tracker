"""Regression tests for the review findings in the collectors."""
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from collectors_support import (  # noqa: E402,F401
    REAL_CERT_EXPIRES_AT, add_project, conn, html, no_network, patterns, redirect, serve, setting, text)

from app import config, db  # noqa: E402
from app.collectors import audit, common, net, probe, pulse  # noqa: E402

BARE = "<html><head><title>Bare</title></head><body>Hello</body></html>"


# ---- sitemap index parsing is linear ----

def test_a_sitemap_index_of_unclosed_loc_tags_is_read_in_linear_time():
    body = b"<sitemapindex>" + b"<loc>" * 200_000            # 1 MB; 80 KB took 20 s before

    started = time.monotonic()
    kind, count, locs = audit.parse_sitemap(body)

    assert time.monotonic() - started < 2.0
    assert (kind, count, locs) == ("index", 0, [])


def test_sitemap_index_locs_are_still_read_including_cdata_and_prefixes():
    body = (b"<?xml version='1.0'?><sitemapindex xmlns:s='x'>"
            b"<sitemap><loc> https://a.example/one.xml </loc></sitemap>"
            b"<s:sitemap><s:loc><![CDATA[https://a.example/two.xml?a=1&b=2]]></s:loc></s:sitemap>"
            b"<sitemap><LOC>https://a.example/three.xml?a=1&amp;b=2</LOC></sitemap></sitemapindex>")

    kind, count, locs = audit.parse_sitemap(body)

    assert (kind, count) == ("index", 3)
    assert locs == ["https://a.example/one.xml", "https://a.example/two.xml?a=1&b=2",
                    "https://a.example/three.xml?a=1&b=2"]


def test_a_sitemap_index_is_read_up_to_a_cap():
    body = b"<sitemapindex>" + b"<sitemap><loc>https://a.example/s.xml</loc></sitemap>" * (audit.SITEMAP_LOC_CAP + 50)

    assert audit.parse_sitemap(body)[1] == audit.SITEMAP_LOC_CAP


# ---- revenue and stars follow a host or a repo when it moves ----

def day_file(tmp_path, monkeypatch, day, **content):
    days = tmp_path / "pulse" / "days"
    days.mkdir(parents=True, exist_ok=True)
    (days / f"{day}.json").write_text(json.dumps({"day": day, "sites": {}, "stars": None, "revenue": {},
                                                  "missing": [], "failed": [], **content}))
    monkeypatch.setattr(config, "PULSE_DIR", tmp_path / "pulse")


def revenue_rows(conn) -> dict:
    return {(r["slug"], r["day"]): r["value"] for r in conn.execute(
        "SELECT p.slug, m.day, m.value FROM project_metrics m JOIN projects p ON p.id = m.project_id "
        "WHERE m.metric = 'revenue_gbp'")}


def test_moving_a_host_moves_its_revenue_history(conn, tmp_path, monkeypatch):
    a = add_project(conn, "a", ["money.example.com"])
    b = add_project(conn, "b")
    day_file(tmp_path, monkeypatch, "2026-11-18", revenue={"adsense": {"gbp": 5, "by_site": {"money.example.com": 5}}})
    day_file(tmp_path, monkeypatch, "2026-11-19", revenue={"adsense": {"gbp": 8.64, "by_site": {"money.example.com": 8.64}}})
    pulse.collect(conn)
    before = revenue_rows(conn)

    conn.execute("UPDATE project_hosts SET project_id = ? WHERE project_id = ?", (b, a))
    conn.commit()
    pulse.collect(conn)

    assert before == {("a", "2026-11-18"): 5.0, ("a", "2026-11-19"): 8.64}
    assert revenue_rows(conn) == {("b", "2026-11-18"): 5.0, ("b", "2026-11-19"): 8.64}


def test_a_hand_typed_revenue_figure_survives_the_reread(conn, tmp_path, monkeypatch):
    a = add_project(conn, "a", ["money.example.com"])
    b = add_project(conn, "b")
    db.put_project_metric(conn, a, "2026-11-19", "revenue_gbp", 99, "manual")
    db.put_project_metric(conn, b, "2026-11-10", "revenue_gbp", 3, "pulse")      # a day with no file any more
    day_file(tmp_path, monkeypatch, "2026-11-19", revenue={"adsense": {"gbp": 8.64, "by_site": {"money.example.com": 8.64}}})

    pulse.collect(conn)

    assert revenue_rows(conn) == {("a", "2026-11-19"): 99.0, ("b", "2026-11-10"): 3.0}


def test_stars_from_the_day_files_follow_the_repo(conn, tmp_path, monkeypatch):
    a = add_project(conn, "a", repo="example-user/widget")
    b = add_project(conn, "b")
    day_file(tmp_path, monkeypatch, "2026-11-19", stars={"total": 7, "repos": {"widget": 7}})
    pulse.collect(conn)

    conn.execute("UPDATE projects SET repo = '' WHERE id = ?", (a,))
    conn.execute("UPDATE projects SET repo = 'example-user/widget' WHERE id = ?", (b,))
    conn.commit()
    pulse.collect(conn)
    stars = {r["project_id"]: r["value"] for r in conn.execute("SELECT * FROM project_metrics WHERE metric = 'stars'")}

    assert stars == {b: 7.0}


def test_a_host_with_no_project_can_be_mapped_to_one(conn, tmp_path, monkeypatch):
    shop = add_project(conn, "shop")
    common.set_setting(conn, "pulse_revenue_map", {"pay.example.com": "shop"})
    day_file(tmp_path, monkeypatch, "2026-11-19", revenue={"adsense": {"gbp": 4, "by_site": {"pay.example.com": 4}}})

    pulse.collect(conn)

    assert revenue_rows(conn) == {("shop", "2026-11-19"): 4.0}
    assert setting(conn, "pulse_revenue")["2026-11-19"]["unattributed"] == {}


# ---- a public-looking name that resolves to a private address is not requested ----

@pytest.fixture
def dns():
    """A fake resolver: names listed here resolve to these addresses, everything else to a public one."""
    table = {}
    net.set_resolver(lambda host: table.get(host, ["93.184.216.34"]))
    yield table
    net.set_resolver(None)


@pytest.mark.parametrize("addresses", [
    ["192.168.1.1"], ["127.0.0.1"], ["10.20.30.150"], ["169.254.169.254"], ["100.64.0.7"], ["::1"], ["fd00::1"],
    ["::ffff:192.168.1.1"], ["93.184.216.34", "192.168.1.1"],           # one private address among public ones
])
def test_fetch_refuses_a_name_that_resolves_to_a_private_address(dns, addresses):
    dns["router.example.com"] = addresses
    site = serve({("router.example.com", "/"): html("the router's admin page")})

    with net.client() as http:
        got = net.fetch(http, "https://router.example.com/")

    assert got.error == "blocked host: router.example.com resolves to a private address"
    assert got.status is None and got.body == b"" and site.requests == []


def test_fetch_does_not_follow_a_redirect_to_a_name_with_a_private_address(dns):
    dns["192.168.1.1.nip.io"] = ["192.168.1.1"]
    site = serve({("public.example.com", "/"): redirect("https://192.168.1.1.nip.io/admin"),
                  ("192.168.1.1.nip.io", "/admin"): html("secret")})

    with net.client() as http:
        got = net.fetch(http, "https://public.example.com/")

    assert got.error == "blocked host: 192.168.1.1.nip.io resolves to a private address"
    assert site.hosts == {"public.example.com"}


def test_public_names_and_names_that_do_not_resolve_are_left_to_the_request(dns):
    def nowhere(host):
        raise OSError("Name or service not known")

    serve({("public.example.com", "/"): html("ok"), ("gone.example.com", "/"): httpx.ConnectError("no such host")})

    with net.client() as http:
        fine = net.fetch(http, "https://public.example.com/")
        net.set_resolver(nowhere)
        gone = net.fetch(http, "https://gone.example.com/")

    assert fine.ok and gone.error.startswith("connect")


def test_the_probe_and_the_certificate_reader_leave_private_addresses_alone(conn, dns, monkeypatch):
    dns["homeassistant.example.com"] = ["192.168.1.20"]
    add_project(conn, "ha", ["homeassistant.example.com"])
    site = serve({("homeassistant.example.com", "/"): html("lights")})
    connected = []
    monkeypatch.setattr(probe.socket, "create_connection", lambda *a, **k: connected.append(a) or (_ for _ in ()).throw(OSError()))

    probe.collect(conn)
    expires = REAL_CERT_EXPIRES_AT("homeassistant.example.com", timeout=0.1)
    row = db.row(conn, "SELECT * FROM host_status WHERE host = 'homeassistant.example.com'")

    assert site.requests == [] and connected == [] and expires is None
    assert row["ok"] == 0 and "private address" in row["error"]


def test_the_certificate_reader_connects_to_the_address_it_checked(dns, monkeypatch):
    dns["labs.example.com"] = ["93.184.216.34"]
    connected = []
    monkeypatch.setattr(probe.socket, "create_connection", lambda *a, **k: connected.append(a[0]) or (_ for _ in ()).throw(OSError()))

    REAL_CERT_EXPIRES_AT("labs.example.com", timeout=0.1)

    assert connected == [("93.184.216.34", 443)]


# ---- the audit ----

def site_routes(host, body=BARE):
    return {(host, "/"): lambda request: (redirect(f"https://{host}/") if request.url.scheme == "http" else html(body)),
            (host, "/robots.txt"): text("User-agent: *\nAllow: /\n")}


def test_a_project_deleted_during_the_audit_does_not_stop_the_rest(conn):
    add_project(conn, "alpha", ["alpha.example.com"])
    gone = add_project(conn, "gone", ["gone.example.com"])
    zeta = add_project(conn, "zeta", ["zeta.example.com"])

    def delete_gone(request):
        other = db.connect()
        other.execute("DELETE FROM projects WHERE id = ?", (gone,))
        other.commit()
        other.close()
        return html(BARE)

    routes = {**site_routes("alpha.example.com"), **site_routes("zeta.example.com"), ("gone.example.com", "/"): delete_gone}
    serve(routes)

    summary = audit.collect(conn)

    assert "1 skipped" in summary
    assert patterns(conn, zeta)["https"]["auto_state"] == "yes"
    assert patterns(conn, gone) == {}


def test_a_host_moved_during_the_audit_is_not_written_to_its_old_project(conn):
    old = add_project(conn, "old", ["moved.example.com"])
    new = add_project(conn, "new")

    def move(request):
        other = db.connect()
        other.execute("UPDATE project_hosts SET project_id = ? WHERE host = 'moved.example.com'", (new,))
        other.commit()
        other.close()
        return html(BARE)

    serve({("moved.example.com", "/"): move})

    summary = audit.collect(conn)

    assert "1 skipped" in summary and patterns(conn, old) == {} and patterns(conn, new) == {}


def test_a_site_whose_numbers_arrive_from_posthog_has_analytics(conn):
    measured = add_project(conn, "schools", ["schools.example.com"])
    unmeasured = add_project(conn, "quiet", ["quiet.example.com"])
    db.put_host_metric(conn, "schools.example.com", db.today(), "views", 31, "posthog")
    db.put_host_metric(conn, "quiet.example.com", db.today(), "views", 31, "edge")
    conn.commit()
    serve({**site_routes("schools.example.com"), **site_routes("quiet.example.com")})

    audit.collect(conn)

    assert patterns(conn, measured)["analytics"]["auto_state"] == "yes"
    assert "PostHog page views are arriving" in patterns(conn, measured)["analytics"]["evidence"]
    assert patterns(conn, unmeasured)["analytics"]["auto_state"] == "no"


@pytest.mark.parametrize("host", ["router.lan", "homeassistant.local", "metadata.google.internal", "nas.home.arpa",
                                  "printer.localdomain", "https://wiki.corp/x", "box.home", "db.intranet"])
def test_names_that_only_exist_inside_a_network_are_never_tracked(host):
    assert net.trackable(host) is False
