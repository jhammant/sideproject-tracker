"""The one place collectors touch the network.

Tests call `set_transport(httpx.MockTransport(handler))`; every client made by `client()` then uses it.
`fetch()` never raises: a timeout, a DNS failure, a bad certificate or a broken body all come back as
a `Fetched` with `error` set. Redirects are followed by hand so each hop can be checked against the
hosts we never talk to (SP_PRIVATE_DOMAINS, tailnet, localhost, raw IPs), and each hop's name is resolved first: a
public-looking name that points at a private, loopback, link-local or carrier-NAT address is not requested.
Each connection is pinned to the address that check accepted, while the original hostname remains in the URL, Host
header and TLS SNI.
"""
import ipaddress
import re
import socket
import time
import zlib
from contextvars import ContextVar
from dataclasses import dataclass, field

import httpx

from .. import config

MAX_BYTES = 2 * 1024 * 1024       # the most of any one response body we keep
MAX_REDIRECTS = 5
TIMEOUT = 10.0                    # seconds, per connect / read
DEADLINE = 25.0                   # seconds, for one fetch including its redirects and body

# Set SP_ALLOW_PRIVATE_HOSTS=1 only on a machine whose own DNS answers with LAN addresses for public sites.
ALLOW_PRIVATE = config.env("SP_ALLOW_PRIVATE_HOSTS", "0") == "1"

_transport: httpx.BaseTransport | None = None
_resolver = None                  # tests: a function host -> [address, ...]

_HOST_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """Route every collector request through `transport` (tests). None restores the real network."""
    global _transport
    _transport = transport


def set_resolver(resolver) -> None:
    """Resolve names with `resolver(host) -> [address, ...]` (tests). None restores the system resolver."""
    global _resolver
    _resolver = resolver


def addresses(host: str) -> list[str]:
    """Every address `host` resolves to. Raises OSError when it does not resolve. With a fake transport and no
    fake resolver nothing is looked up (no connection will be made either): an empty list."""
    if _resolver is not None:
        return list(_resolver(host))
    if _transport is not None:
        return []
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def resolves_privately(host: str) -> bool:
    """True when any address of `host` is not a public one. A name that does not resolve is left to the request,
    which will fail and say so."""
    if ALLOW_PRIVATE:
        return False
    try:
        return any(not is_public(a) for a in addresses(host))
    except OSError:
        return False


def public_address(host: str) -> str | None:
    """Where to connect for `host`: one of its addresses once all of them are known to be public, so the
    connection goes to what was checked. None when any is private. The name itself when it does not resolve or
    nothing is looked up (fake transport); fetch turns a real lookup failure into a connection error without sending."""
    try:
        found = addresses(host)
    except OSError:
        return host
    if not found:
        return host
    if not ALLOW_PRIVATE and any(not is_public(a) for a in found):
        return None
    return next((a for a in found if ":" not in a), found[0])


_pinned: ContextVar[tuple[str, str] | None] = ContextVar("collector_pinned_address", default=None)


class _PinnedBackend:
    def __init__(self, backend):
        self._backend = backend

    def connect_tcp(self, host, port, **kwargs):
        pinned = _pinned.get()
        if pinned and pinned[0] == host:
            host = pinned[1]
        return self._backend.connect_tcp(host, port, **kwargs)

    def __getattr__(self, name):
        return getattr(self._backend, name)


class _PinnedTransport(httpx.HTTPTransport):
    def __init__(self, limits):
        super().__init__(limits=limits)
        self._pool._network_backend = _PinnedBackend(self._pool._network_backend)

    def handle_request(self, request):
        address = request.extensions.get("pinned_address")
        token = _pinned.set((request.url.host, address) if address else None)
        try:
            return super().handle_request(request)
        finally:
            _pinned.reset(token)


def client(timeout: float = TIMEOUT) -> httpx.Client:
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=10)
    return httpx.Client(
        transport=_transport or _PinnedTransport(limits),
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,           # fetch() follows them itself
        headers={"User-Agent": config.USER_AGENT, "Accept": "*/*"},
        limits=limits,
    )


def norm_host(value) -> str:
    """'https://WWW.Example.com:443/x' -> 'example.com'. Lowercase, no scheme, port, path or leading www."""
    h = str(value or "").strip().lower()
    if "://" in h:
        h = h.split("://", 1)[1]
    for sep in "/?#":
        h = h.split(sep, 1)[0]
    h = h.rsplit("@", 1)[-1]
    if h.startswith("[") or h.count(":") > 1:      # an IPv6 literal: leave it recognisable
        return h
    return h.split(":", 1)[0].rstrip(".").removeprefix("www.")


# Names that only mean something inside a network (RFC 6762, RFC 8375, and the usual home and office habits).
PRIVATE_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa", ".localdomain", ".intranet", ".corp", ".home")


def trackable(host) -> bool:
    """False for hosts we never discover or request: SP_PRIVATE_DOMAINS and everything under them, *.ts.net, localhost, raw IPs, names
    that only exist inside a network (.local, .lan, .internal ...), and anything that is not a plain
    public-looking host name. A public-looking name can still point at a private address: `fetch` checks that."""
    h = norm_host(host)
    if not h or h == "localhost" or h.endswith(".localhost"):
        return False
    if any(h == d or h.endswith("." + d) for d in config.PRIVATE_DOMAINS):
        return False
    if h == "ts.net" or h.endswith(".ts.net"):
        return False
    if h.endswith(PRIVATE_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(h.strip("[]"))
        return False
    except ValueError:
        pass
    return bool(_HOST_RE.match(h))


@dataclass
class Fetched:
    url: str                                   # what was asked for
    final_url: str = ""                        # where it ended after redirects
    status: int | None = None
    headers: dict = field(default_factory=dict)   # lowercase names
    body: bytes = b""
    truncated: bool = False                    # the body was longer than the cap
    ms: int | None = None                      # time to the final response's headers
    error: str = ""
    redirects: int = 0

    @property
    def ok(self) -> bool:
        """A complete 2xx answer."""
        return not self.error and self.status is not None and 200 <= self.status < 300

    @property
    def content_type(self) -> str:
        return str(self.headers.get("content-type", "")).split(";", 1)[0].strip().lower()

    def text(self) -> str:
        m = re.search(r"charset=([\w.:-]+)", str(self.headers.get("content-type", "")), re.I)
        for enc in ([m.group(1)] if m else []) + ["utf-8"]:
            try:
                return self.body.decode(enc, errors="replace")
            except LookupError:
                continue
        return self.body.decode("utf-8", errors="replace")

    @property
    def looks_html(self) -> bool:
        if "html" in self.content_type:
            return True
        head = self.body[:2048].lstrip().lower()
        return head.startswith((b"<!doctype html", b"<html")) or b"<head" in head or b"<body" in head


def _describe(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    text = " ".join(str(exc).split())[:160]
    if isinstance(exc, httpx.ConnectError):
        return f"connect: {text}" if text else "connect failed"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def fetch(http: httpx.Client, url: str, *, max_bytes: int = MAX_BYTES, method: str = "GET",
          headers: dict | None = None, json=None, data: dict | None = None, follow: bool = True,
          deadline: float = DEADLINE) -> Fetched:
    """One request, redirects followed (at most MAX_REDIRECTS, never to an untrackable host), body read up
    to `max_bytes`. `max_bytes=0` reads no body at all. `data` sends a form (application/x-www-form-urlencoded).
    Cookies a response sets are kept by `http` and sent with its later requests. Never raises."""
    out = Fetched(url=url, final_url=url)
    started = time.monotonic()
    response = None
    try:
        request = http.build_request(method, url, headers=headers, json=json, data=data)
        while True:
            if not trackable(request.url.host):
                out.error = f"blocked host: {request.url.host}"
                return out
            address = public_address(request.url.host)
            if address is None:
                out.error = f"blocked host: {request.url.host} resolves to a private address"
                return out
            if address == request.url.host and _transport is None:
                out.error = "connect: name resolution failed"
                return out
            if address != request.url.host:
                request.extensions["pinned_address"] = address
            else:
                request.extensions.pop("pinned_address", None)
            response = http.send(request, stream=True)
            out.final_url = str(response.url)
            nxt = response.next_request if response.is_redirect else None
            if nxt is None or not follow:
                break
            response.close()
            response = None
            out.redirects += 1
            if out.redirects > MAX_REDIRECTS:
                out.error = "too many redirects"
                return out
            if time.monotonic() - started > deadline:
                out.error = "timeout"
                return out
            request = nxt
        out.status = response.status_code
        out.headers = {k.lower(): v for k, v in response.headers.items()}
        out.ms = int((time.monotonic() - started) * 1000)
        if max_bytes > 0:
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size >= max_bytes:
                    out.truncated = size > max_bytes or not response.is_stream_consumed
                    break
                if time.monotonic() - started > deadline:
                    out.truncated = True
                    break
            out.body = b"".join(chunks)[:max_bytes]
    except Exception as exc:  # every network failure is data
        out.error = _describe(exc)
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
    return out


def gunzip(data: bytes, max_bytes: int = MAX_BYTES) -> tuple[bytes, bool]:
    """Decompress a gzip file (a .xml.gz sitemap) to at most `max_bytes`. Returns (bytes, was_truncated).
    Data that is not gzip comes back untouched."""
    if data[:2] != b"\x1f\x8b":
        return data, False
    try:
        d = zlib.decompressobj(wbits=31)
        out = d.decompress(data, max_bytes)
        return out, bool(d.unconsumed_tail)
    except zlib.error:
        return b"", False
