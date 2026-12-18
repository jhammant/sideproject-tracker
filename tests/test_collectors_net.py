"""The network helper every collector goes through."""
import gzip
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from collectors_support import REAL_CERT_EXPIRES_AT, html, no_network, redirect, serve  # noqa: E402,F401

from app import config  # noqa: E402
from app.collectors import net  # noqa: E402


@pytest.mark.parametrize("host", [
    "labs.example", "www.pailpal.example", "https://quillmate.example/pricing", "api.chatledger.example",
    "sub.domain.example.io:8443", "xn--bcher-kva.example",
])
def test_trackable_accepts_public_host_names(host):
    assert net.trackable(host) is True


@pytest.mark.parametrize("host", [
    "test-swatch-wall.loom.home.example", "loom.home.example", "https://test-mould-desk.loom.home.example/x",
    "ghost.your-tailnet.ts.net", "localhost", "localhost:8765", "app.localhost",
    "10.20.30.221", "127.0.0.1", "192.168.1.10:3000", "[::1]", "::1", "2001:db8::1", "8.8.8.8",
    "2130706433", "127.1", "", None, "intranet", "bad host.com", "-x.com", "a.b/../../etc",
])
def test_trackable_refuses_loom_tailnet_localhost_and_raw_ips(host):
    assert net.trackable(host) is False


@pytest.mark.parametrize("raw, expected", [
    ("https://WWW.Example.com:443/x?y#z", "example.com"),
    ("Example.COM.", "example.com"),
    ("user:pw@www.example.com", "example.com"),
    ("www.brieflet.example", "brieflet.example"),
    (None, ""),
])
def test_norm_host(raw, expected):
    assert net.norm_host(raw) == expected


def test_fetch_follows_redirects_and_reports_where_it_ended():
    site = serve({
        ("example.com", "/"): redirect("https://www.example.com/"),
        ("www.example.com", "/"): redirect("/home", 302),
        ("www.example.com", "/home"): html("<html>hi</html>"),
    })

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert (r.ok, r.status, r.redirects) == (True, 200, 2)
    assert r.final_url == "https://www.example.com/home"
    assert r.body == b"<html>hi</html>"
    assert r.ms is not None and r.error == ""
    assert site.requests[0].headers["user-agent"] == config.USER_AGENT


def test_fetch_pins_every_hop_to_the_address_it_validated():
    answers = {"example.com": iter([["93.184.216.34"], ["127.0.0.1"]]),
               "www.example.com": iter([["93.184.216.35"], ["127.0.0.1"]])}
    lookups, connected = [], []

    def resolve(host):
        lookups.append(host)
        return next(answers[host])

    def handler(request):
        pinned = request.extensions.get("pinned_address")
        connected.append(pinned or net.addresses(request.url.host)[0])
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "https://www.example.com/home"})
        return httpx.Response(200, text="ok")

    net.set_resolver(resolve)
    net.set_transport(httpx.MockTransport(handler))
    try:
        with net.client() as http:
            got = net.fetch(http, "https://example.com/")
    finally:
        net.set_resolver(None)

    assert got.ok and got.redirects == 1
    assert connected == ["93.184.216.34", "93.184.216.35"]
    assert lookups == ["example.com", "www.example.com"]


def test_collector_transport_dependencies_are_pinned_to_the_tested_pair():
    requirements = pathlib.Path(__file__).resolve().parents[1] / "requirements.txt"

    pins = requirements.read_text().splitlines()

    assert "httpx==0.28.1" in pins
    assert "httpcore==1.0.9" in pins


def test_real_transport_connects_to_the_pin_without_changing_the_request_host(monkeypatch):
    connected = []

    def connect(address, *args, **kwargs):
        connected.append(address)
        raise OSError("stop before any network traffic")

    monkeypatch.setattr(net.socket, "create_connection", connect)
    request = httpx.Request("GET", "https://example.com/", extensions={"pinned_address": "93.184.216.34"})

    with net._PinnedTransport(httpx.Limits()) as transport:
        with pytest.raises(httpx.ConnectError):
            transport.handle_request(request)

    assert connected == [("93.184.216.34", 443)]
    assert request.url.host == "example.com" and request.headers["Host"] == "example.com"


def test_a_failed_validation_lookup_never_falls_through_to_another_resolver(monkeypatch):
    attempted = []
    net.set_transport(None)
    net.set_resolver(lambda host: (_ for _ in ()).throw(OSError("not resolved")))
    monkeypatch.setattr(net._PinnedTransport, "handle_request", lambda self, request: attempted.append(request))
    try:
        with net.client() as http:
            got = net.fetch(http, "https://gone.example.com/")
    finally:
        net.set_resolver(None)

    assert got.error == "connect: name resolution failed"
    assert attempted == []


@pytest.mark.parametrize("target", [
    "http://localhost:8080/admin", "http://127.0.0.1/", "http://10.20.30.221:8400/", "https://portal.your-tailnet.ts.net/",
    "https://test-cone-bell.loom.home.example/", "http://[::1]/",
])
def test_fetch_never_follows_a_redirect_to_a_host_we_do_not_talk_to(target):
    site = serve({("example.com", "/"): redirect(target)})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert r.ok is False
    assert r.error.startswith("blocked host")
    assert site.hosts == {"example.com"}


def test_fetch_refuses_an_untrackable_url_outright():
    site = serve({})

    with net.client() as http:
        r = net.fetch(http, "https://test-mould-desk.loom.home.example/")

    assert r.error.startswith("blocked host") and site.requests == []


def test_fetch_gives_up_on_a_redirect_loop():
    site = serve({("example.com", "/"): redirect("https://example.com/")})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert r.error == "too many redirects"
    assert len(site.requests) == net.MAX_REDIRECTS + 1


def test_fetch_reads_at_most_the_cap():
    big = b"<html>" + b"x" * (3 * 1024 * 1024)
    serve({("example.com", "/"): html(big)})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert len(r.body) == net.MAX_BYTES
    assert r.truncated is True and r.ok is True


def test_fetch_with_no_body_wanted_reads_none():
    serve({("example.com", "/"): html("x" * 1000)})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/", max_bytes=0)

    assert (r.status, r.body) == (200, b"")


@pytest.mark.parametrize("failure, expected", [
    (httpx.ReadTimeout("slow"), "timeout"),
    (httpx.ConnectTimeout("slow"), "timeout"),
    (httpx.ConnectError("[Errno 8] nodename nor servname provided"), "connect: [Errno 8] nodename nor servname provided"),
    (httpx.RemoteProtocolError("peer closed connection"), "RemoteProtocolError: peer closed connection"),
    (RuntimeError("boom"), "RuntimeError: boom"),
])
def test_fetch_turns_every_failure_into_data(failure, expected):
    serve({"example.com": failure})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert r.ok is False and r.status is None
    assert r.error == expected


def test_fetch_decodes_gzip_content_encoding():
    page = b"<html><head><title>zipped</title></head></html>"
    serve({("example.com", "/"): (200, {"content-type": "text/html", "content-encoding": "gzip"}, gzip.compress(page))})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert r.body == page and r.looks_html


def test_fetch_reports_a_broken_gzip_body_as_an_error():
    serve({("example.com", "/"): (200, {"content-type": "text/html", "content-encoding": "gzip"}, b"not gzip at all")})

    with net.client() as http:
        r = net.fetch(http, "https://example.com/")

    assert r.ok is False and r.error.startswith("DecodingError")


def test_gunzip_stops_at_the_cap_and_leaves_plain_data_alone():
    bomb = gzip.compress(b"a" * 5_000_000)

    out, cut = net.gunzip(bomb, 1_000_000)
    plain, plain_cut = net.gunzip(b"<urlset></urlset>", 1_000_000)
    junk, _ = net.gunzip(b"\x1f\x8b not really gzip", 1_000_000)

    assert (len(out), cut) == (1_000_000, True)
    assert (plain, plain_cut) == (b"<urlset></urlset>", False)
    assert junk == b""


def test_text_uses_the_declared_charset_and_survives_a_bogus_one():
    latin = net.Fetched(url="u", headers={"content-type": "text/html; charset=iso-8859-1"}, body="café".encode("latin-1"))
    bogus = net.Fetched(url="u", headers={"content-type": "text/html; charset=not-a-charset"}, body="café".encode())

    assert latin.text() == "café"
    assert bogus.text() == "café"


@pytest.mark.parametrize("empty", [False, True])
def test_certificate_lookup_failure_never_connects_by_hostname(monkeypatch, empty):
    attempts = []

    def resolve(host):
        if empty:
            return []
        raise OSError("lookup failed")

    monkeypatch.setattr(net, "_resolver", resolve)
    monkeypatch.setattr(net.socket, "create_connection", lambda *args, **kwargs: attempts.append(args))

    expires = REAL_CERT_EXPIRES_AT("gone.example.com")

    assert expires is None
    assert attempts == []
