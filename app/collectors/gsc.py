"""gsc: Google Search Console for every tracked host the service account can read: clicks, impressions, click
rate and average position over the last 30 days, day by day, with the top queries and pages.

Read-only (the `webmasters.readonly` scope; the collector only ever lists properties and runs search-analytics
queries). Does nothing ("not connected") until a service-account key is given, in one of two ways:

    GSC_SERVICE_ACCOUNT_JSON   the key file's content, as it is or base64-encoded (easier to paste as one secret)
    GSC_SERVICE_ACCOUNT_FILE   a path to the key file (default /sources/gsc/service-account.json, for a mount)

A property is filed under the tracked host it names: `sc-domain:example.com` and `https://www.example.com/` both
belong to `example.com`. When several properties name one host the domain property wins (it covers every
protocol and subdomain). A property that names no tracked host is listed in the summary and otherwise ignored.

A run costs 2 requests (a token, the list of properties) plus 3 per filed property (days, queries, pages).
Per host it keeps (in analytics_hosts, source 'gsc') the daily series, the top queries and pages by clicks, and
the "opportunities": queries and pages that are shown a lot from position 4 to 20, where a better title or a
little more ranking is worth the most clicks. For the demand radar (collectors/radar.py) it also keeps
`query_weak`: the queries shown most where the site ranks 5th or worse, at any depth. Search Console hides rare queries, so the queries never add up to
the totals. The key and the access token are never logged and never put in an error message.
"""
import base64
import binascii
import json
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from .. import analytics_store, config
from . import breakdown, common, net

SERVICE_ACCOUNT_JSON = config.env("GSC_SERVICE_ACCOUNT_JSON")
SERVICE_ACCOUNT_FILE = config.env("GSC_SERVICE_ACCOUNT_FILE", "/sources/gsc/service-account.json")

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/webmasters/v3"
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
ROWS = 1000                  # queries and pages asked for per property (Search Console returns them by clicks)
TOP = 20                     # kept by clicks
TOP_OPPORTUNITIES = 15       # kept by impressions, from position 4 to 20
NEAR = (3.0, 20.0)           # "nearly there": below the top three, still on the first two pages
WEAK = 5.0                   # the demand radar's "ranks 5th or worse (or has no page)": kept by impressions
TOP_WEAK = 60
MAX_BYTES = 4 * 1024 * 1024
READABLE = ("siteOwner", "siteFullUser", "siteRestrictedUser")


def credentials() -> dict | None:
    """The service-account key as a dict; None when none is configured. Raises CollectorError when one is
    configured and cannot be read (the message never contains any of it)."""
    raw = SERVICE_ACCOUNT_JSON.strip()
    if not raw:
        path = Path(SERVICE_ACCOUNT_FILE).expanduser() if SERVICE_ACCOUNT_FILE else None
        if path is None or not path.is_file():
            return None
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError as e:
            raise common.CollectorError(f"Search Console: the key file could not be read ({type(e).__name__})") from None
    if not raw.startswith("{"):
        try:
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise common.CollectorError("Search Console: the key is neither JSON nor base64 of JSON") from None
    try:
        key = json.loads(raw)
    except ValueError:
        raise common.CollectorError("Search Console: the key is not valid JSON") from None
    if not isinstance(key, dict) or not key.get("client_email") or not key.get("private_key"):
        raise common.CollectorError("Search Console: the key has no client_email or private_key (not a service-account file)")
    return key


def sign(message: bytes, private_key_pem: str) -> bytes:
    """RS256: an RSA PKCS#1 v1.5 signature over SHA-256, which is what Google's token endpoint asks for."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        raise common.CollectorError("Search Console: the 'cryptography' package is not installed "
                                    "(it is in requirements.txt)") from None
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        return key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    except Exception as e:                                   # a damaged key: say so, show none of it
        raise common.CollectorError(f"Search Console: the private key could not be used ({type(e).__name__})") from None


def _b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def assertion(key: dict, now: float | None = None) -> str:
    """The signed JWT that is exchanged for an access token (valid for ten minutes)."""
    issued = int(now if now is not None else time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    if key.get("private_key_id"):
        header["kid"] = key["private_key_id"]
    claims = {"iss": key["client_email"], "scope": SCOPE, "aud": TOKEN_URL, "iat": issued, "exp": issued + 600}
    body = _b64(json.dumps(header, separators=(",", ":")).encode()) + b"." + _b64(json.dumps(claims, separators=(",", ":")).encode())
    return (body + b"." + _b64(sign(body, key["private_key"]))).decode("ascii")


class Api:
    def __init__(self, http, key: dict):
        self.http = http
        self.calls = 0
        answer = self._send(TOKEN_URL, {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                        "assertion": assertion(key)}, headers={}, what="sign in")
        token = answer.get("access_token")
        if not isinstance(token, str) or not token:
            raise common.CollectorError("Search Console: Google gave no access token")
        self.headers = {"Authorization": f"Bearer {token}"}

    def _send(self, url: str, body: dict | None, headers: dict, what: str) -> dict:
        self.calls += 1
        r = net.fetch(self.http, url, method="POST" if body is not None else "GET", max_bytes=MAX_BYTES,
                      headers={**headers, "Content-Type": "application/json"} if body is not None else headers,
                      json=body)
        if r.error:
            raise common.CollectorError(f"Search Console: {what}: {r.error}")
        if not r.ok:
            hint = {401: " (key rejected)", 403: " (no access: add the service account to the property, and enable "
                    "the Search Console API in its Google Cloud project)", 429: " (rate limited)"}.get(r.status, "")
            if what == "sign in" and r.status in (400, 401):
                hint = " (Google refused the key)"
            raise common.CollectorError(f"Search Console: {what}: HTTP {r.status}{hint}")
        try:
            data = json.loads(r.body.decode("utf-8", "replace"))
        except ValueError:
            raise common.CollectorError(f"Search Console: {what}: unreadable response") from None
        return data if isinstance(data, dict) else {}

    def sites(self) -> list[dict]:
        found = self._send(f"{API}/sites", None, self.headers, "list properties").get("siteEntry")
        return [s for s in found if isinstance(s, dict) and s.get("siteUrl")] if isinstance(found, list) else []

    def query(self, site_url: str, span: dict, dimension: str, limit: int) -> list[dict]:
        found = self._send(f"{API}/sites/{quote(site_url, safe='')}/searchAnalytics/query",
                           {"startDate": span["from"], "endDate": span["to"], "dimensions": [dimension],
                            "rowLimit": limit, "dataState": "all"}, self.headers, f"{site_url} by {dimension}").get("rows")
        return [r for r in found if isinstance(r, dict) and isinstance(r.get("keys"), list) and r["keys"]] \
            if isinstance(found, list) else []


def property_host(site_url: str) -> tuple[str, int]:
    """('example.com', rank): the host a property is filed under, and how good a fit it is (lower wins)."""
    if site_url.startswith("sc-domain:"):
        return net.norm_host(site_url[len("sc-domain:"):]), 0
    parts = urlsplit(site_url)
    whole_site = parts.path in ("", "/")
    return net.norm_host(site_url), (1 if parts.scheme == "https" else 2) if whole_site else 3


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _row(key_name: str, key: str, row: dict) -> dict:
    clicks, shown = int(_number(row.get("clicks"))), int(_number(row.get("impressions")))
    return {key_name: key, "clicks": clicks, "impressions": shown,
            "ctr_pct": round(clicks / shown * 100, 2) if shown else None, "position": round(_number(row.get("position")), 1)}


def _lists(key_name: str, rows: list[dict]) -> tuple[list, list]:
    """(the top by clicks, the opportunities): rows shown a lot from position 4 to 20, most-shown first."""
    best = sorted(rows, key=lambda r: (-r["clicks"], -r["impressions"], r[key_name]))[:TOP]
    near = [r for r in rows if NEAR[0] < r["position"] <= NEAR[1] and r["impressions"] > 0]
    return best, sorted(near, key=lambda r: (-r["impressions"], r[key_name]))[:TOP_OPPORTUNITIES]


def _path(page_url: str, host: str) -> str:
    """'https://www.example.com/a?b' -> '/a?b' for a page on `host`; another host's page keeps its full URL."""
    parts = urlsplit(page_url)
    if net.norm_host(parts.netloc) != host:
        return common.clip(page_url, 300)
    return common.clip((parts.path or "/") + (f"?{parts.query}" if parts.query else ""), 300)


def read_property(api: Api, site_url: str, host: str, span: dict) -> tuple[dict, list[str]]:
    """One property's document and the parts that could not be read. The daily series has to work."""
    days = []
    for r in api.query(site_url, span, "date", 60):
        day = str(r["keys"][0])[:10]
        if len(day) == 10:
            days.append([day, int(_number(r.get("clicks"))), int(_number(r.get("impressions"))),
                         round(_number(r.get("position")), 1)])
    days.sort()
    clicks, shown = sum(d[1] for d in days), sum(d[2] for d in days)
    doc = {"property": site_url, "clicks": clicks, "impressions": shown,
           "ctr_pct": round(clicks / shown * 100, 2) if shown else None,
           # a day's position is already weighted by its impressions, so the month's is too
           "position": round(sum(d[3] * d[2] for d in days) / shown, 1) if shown else None,
           "first_day": days[0][0] if days else None, "last_day": days[-1][0] if days else None, "days": days}
    failed = []
    for dimension, name, clean in (("query", "queries", lambda key: common.clip(key, 160)),
                                   ("page", "pages", lambda key: _path(str(key), host))):
        try:
            rows = [_row(dimension, clean(r["keys"][0]), r) for r in api.query(site_url, span, dimension, ROWS)]
        except common.CollectorError as e:
            doc[name] = doc[f"{dimension}_opportunities"] = doc[f"{name}_seen"] = None
            if dimension == "query":
                doc["query_weak"] = None
            failed.append(f"{name} of {host} ({str(e).removeprefix('Search Console: ')})")
            continue
        doc[name], doc[f"{dimension}_opportunities"] = _lists(dimension, rows)
        if dimension == "query":
            weak = [r for r in rows if r["position"] >= WEAK and r["impressions"] > 0]
            doc["query_weak"] = sorted(weak, key=lambda r: (-r["impressions"], r["query"]))[:TOP_WEAK]
        doc[f"{name}_seen"] = len(rows)
        doc[f"{name}_capped"] = len(rows) >= ROWS
    return doc, failed


def collect(conn) -> str:
    key = credentials()
    if key is None:
        return "not connected"
    tracked = {h for h in common.host_projects(conn) if net.trackable(h)}
    span = breakdown.window()

    with net.client(timeout=40.0) as http:
        api = Api(http, key)
        chosen: dict = {}                                      # host -> (rank, property)
        seen, not_filed, unreadable = [], [], []
        for site in api.sites():
            site_url, level = str(site["siteUrl"]), str(site.get("permissionLevel") or "")
            host, rank = property_host(site_url)
            seen.append({"property": site_url, "host": host if host in tracked else None, "permission": level})
            if level not in READABLE:
                unreadable.append(site_url)
            elif host not in tracked:
                not_filed.append(site_url)
            elif host not in chosen or rank < chosen[host][0]:
                chosen[host] = (rank, site_url)

        documents, failed = {}, []
        for host, (_, site_url) in sorted(chosen.items()):
            try:
                documents[host], partly = read_property(api, site_url, host, span)
                failed += partly
            except common.CollectorError as e:
                failed.append(f"{host} ({str(e).removeprefix('Search Console: ')})")
        if chosen and not documents:
            raise common.CollectorError(f"Search Console: no property could be read: {common.clip('; '.join(failed), 300)}")

    analytics_store.replace(conn, "gsc", span["from"], span["to"], documents,
                            {"properties": seen, "not_filed": not_filed, "failed": failed})
    conn.commit()

    clicks = sum(d["clicks"] for d in documents.values())
    shown = sum(d["impressions"] for d in documents.values())
    summary = (f"{len(documents)} of {len(seen)} properties filed under a tracked host, {span['from']} to {span['to']}: "
               f"{clicks} clicks from {shown} impressions ({api.calls} requests)")
    if not_filed:
        summary += f"; no tracked host for {common.clip(', '.join(not_filed), 160)}"
    if unreadable:
        summary += f"; not verified for {common.clip(', '.join(unreadable), 120)}"
    return summary + (f"; failed: {common.clip('; '.join(failed), 240)}" if failed else "")
