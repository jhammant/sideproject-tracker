"""audit: read each project's home page, robots.txt, sitemap and ads.txt and fill the automatic pattern keys.

Only `auto_state` (yes / no / unknown), `evidence` and the timestamps are written. `manual_state` and
`note` are never touched, and where a manual state is set the evidence beside it is left alone too.
A check that could not be made (the site did not answer) leaves the last known answer in place.

The HTML is read with the standard library's html.parser: tags and attributes, never regular expressions
over markup. At most 2 MB of any page is read; sitemaps are counted up to 50,000 URLs.
"""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import urljoin, urlsplit

from .. import config, db
from . import common, net

AUTO_KEYS = ("https", "analytics", "adsense", "ads_txt", "stripe", "sitemap", "robots", "indexable",
             "meta_description", "og_image", "canonical", "structured_data", "email_capture", "favicon",
             "cross_links")
# the keys that are read off the home page's HTML
PAGE_KEYS = ("analytics", "adsense", "stripe", "meta_description", "og_image", "canonical", "structured_data",
             "email_capture", "cross_links")

WORKERS = 4
SITEMAP_BYTES = 8 * 1024 * 1024      # of one sitemap file, after decompression
SITEMAP_URL_CAP = 50_000
SITEMAP_CHILDREN = 50                # sitemaps followed from one index
SITEMAP_LOC_CAP = 5_000              # child sitemaps read out of one index
POSTHOG_DAYS = 30                    # PostHog rows this recent mean the site has analytics, tag or no tag
SMALL_FILE = 512 * 1024              # robots.txt, ads.txt, favicon
INLINE_CAP = 400_000                 # characters of inline script kept for looking at
STRIPE_HOSTS = ("buy.stripe.com", "checkout.stripe.com")

Result = tuple[str | None, str]      # (yes | no | None = could not tell, evidence)


class Page(HTMLParser):
    """What the audit needs from one HTML document."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}          # name / property / http-equiv (lowercase) -> first content
        self.links: list[tuple[set, str]] = []  # (rel tokens, href)
        self.script_srcs: list[str] = []
        self.inline: list[str] = []
        self.anchors: list[str] = []
        self.ld_json: list[str] = []
        self.email_in_form = False
        self.email_outside_form = False
        self.ad_slots = 0
        self._forms = 0
        self._script: str | None = None         # None | 'ld' | 'js'
        self._buf: list[str] = []
        self._inline_size = 0

    def handle_starttag(self, tag, attrs):
        a = {str(k).lower(): (v or "").strip() for k, v in attrs}
        if tag == "meta":
            name = (a.get("property") or a.get("name") or a.get("http-equiv") or "").lower()
            if name and a.get("content") and name not in self.meta:
                self.meta[name] = a["content"]
        elif tag == "link":
            if a.get("href"):
                self.links.append((set(a.get("rel", "").lower().split()), a["href"]))
        elif tag == "script":
            if a.get("src"):
                self.script_srcs.append(a["src"])
            self._script = "ld" if "ld+json" in a.get("type", "").lower() else "js"
            self._buf = []
        elif tag == "a":
            if a.get("href"):
                self.anchors.append(a["href"])
        elif tag == "form":
            self._forms += 1
            if a.get("action"):
                self.anchors.append(a["action"])
        elif tag == "input":
            kind = a.get("type", "").lower()
            hint = " ".join(a.get(k, "") for k in ("name", "id", "placeholder", "autocomplete")).lower()
            if kind == "email" or (kind in ("", "text") and "email" in hint):
                if self._forms > 0:
                    self.email_in_form = True
                else:
                    self.email_outside_form = True
        elif tag == "ins":
            if "adsbygoogle" in a.get("class", "").lower().split():
                self.ad_slots += 1

    def handle_endtag(self, tag):
        if tag == "script" and self._script:
            text = "".join(self._buf)
            if self._script == "ld":
                self.ld_json.append(text)
            elif text.strip() and self._inline_size < INLINE_CAP:
                self.inline.append(text[: INLINE_CAP - self._inline_size])
                self._inline_size += len(text)
            self._script, self._buf = None, []
        elif tag == "form" and self._forms > 0:
            self._forms -= 1

    def handle_data(self, data):
        if self._script:
            self._buf.append(data)


def parse_page(text: str) -> Page:
    page = Page()
    try:
        page.feed(text)
        page.close()
    except Exception:      # a page html.parser chokes on still gives us whatever it saw first
        pass
    return page


# ---------------------------------------------------------------- the checks that read the home page

def _has(needles, haystack: str) -> bool:
    return any(n in haystack for n in needles)


def _absolute(base_url: str, ref: str) -> str:
    try:
        return urljoin(base_url, ref)
    except ValueError:
        return ref


def page_checks(page: Page, base_url: str, other_hosts: set[str]) -> dict[str, Result]:
    srcs = " ".join(_absolute(base_url, s) for s in page.script_srcs).lower()   # "/a.js" on the loader's own site
    inline = " ".join(page.inline).lower()
    out: dict[str, Result] = {}

    found = []
    if config.SHARED_LOADER and config.SHARED_LOADER in srcs:
        found.append(f"shared loader ({config.SHARED_LOADER})")
    if "posthog" in srcs or _has(("posthog.init", "i.posthog.com"), inline):
        found.append("PostHog")
    if (_has(("googletagmanager.com/gtag/js", "google-analytics.com"), srcs)
            or _has(("googletagmanager.com/gtag/js", "google-analytics.com", "gtag("), inline)):
        found.append("Google Analytics")
    elif "googletagmanager.com/gtm.js" in srcs or "googletagmanager.com/gtm.js" in inline:
        found.append("Google Tag Manager")
    if "plausible" in srcs or "plausible.io" in inline:
        found.append("Plausible")
    out["analytics"] = ("yes", ", ".join(found)) if found else ("no", "no analytics tag in the home page HTML")

    ads = []
    if "pagead2.googlesyndication.com" in srcs or "adsbygoogle" in srcs:
        ads.append("AdSense script")
    elif _has(("adsbygoogle", "pagead2.googlesyndication.com"), inline):
        ads.append("adsbygoogle in an inline script")
    if page.ad_slots:
        ads.append(f"{page.ad_slots} ad slot{'s' if page.ad_slots != 1 else ''}")
    if ads:
        out["adsense"] = ("yes", ", ".join(ads))
    elif page.meta.get("google-adsense-account"):
        out["adsense"] = ("no", "AdSense account meta tag but no ad script on the home page")
    else:
        out["adsense"] = ("no", "no adsbygoogle / pagead2 on the home page")

    pay = []
    if "js.stripe.com" in srcs:
        pay.append("js.stripe.com script")
    link_hosts = []
    for href in page.anchors:
        try:
            link_hosts.append((urlsplit(urljoin(base_url, href)).hostname or "").lower())
        except ValueError:
            continue
    for h in STRIPE_HOSTS:
        if h in link_hosts:
            pay.append(f"link to {h}")
        elif h in inline:
            pay.append(f"{h} in a script")
    out["stripe"] = ("yes", ", ".join(pay)) if pay else ("no", "no Stripe script or checkout link on the home page")

    desc = " ".join(page.meta.get("description", "").split())
    out["meta_description"] = (("yes", f"{len(desc)} chars: {common.clip(desc, 120)}") if desc
                               else ("no", "no meta description"))

    image = next((page.meta[k] for k in ("og:image", "og:image:secure_url", "og:image:url") if page.meta.get(k)), "")
    out["og_image"] = ("yes", common.clip(urljoin(base_url, image), 200)) if image else ("no", "no og:image")

    canonical = next((href for rel, href in page.links if "canonical" in rel), "")
    out["canonical"] = (("yes", common.clip(urljoin(base_url, canonical), 200)) if canonical
                        else ("no", "no canonical link"))

    if page.ld_json:
        types, valid = [], 0
        for block in page.ld_json:
            try:
                data = json.loads(block)
            except ValueError:
                continue
            valid += 1
            _ld_types(data, types)
        n = len(page.ld_json)
        if valid:
            names = ", ".join(dict.fromkeys(types))
            out["structured_data"] = ("yes", common.clip(f"{valid} ld+json block{'s' if valid != 1 else ''}"
                                                         + (f": {names}" if names else ""), 200))
        else:
            out["structured_data"] = ("no", f"{n} ld+json block{'s' if n != 1 else ''}, none valid JSON")
    else:
        out["structured_data"] = ("no", "no ld+json")

    if page.email_in_form:
        out["email_capture"] = ("yes", "email input in a form")
    elif page.email_outside_form:
        out["email_capture"] = ("yes", "email input (not inside a form tag)")
    else:
        out["email_capture"] = ("no", "no email input on the home page")

    linked = sorted({h for h in (net.norm_host(x) for x in link_hosts) if h in other_hosts})
    out["cross_links"] = (("yes", common.clip("links to " + ", ".join(linked), 200)) if linked
                          else ("no", "no links to other tracked sites"))
    return out


def _ld_types(node, out: list, depth: int = 0) -> None:
    if depth > 6 or len(out) > 20:
        return
    if isinstance(node, list):
        for item in node[:50]:
            _ld_types(item, out, depth + 1)
    elif isinstance(node, dict):
        t = node.get("@type")
        for name in (t if isinstance(t, list) else [t]):
            if isinstance(name, str):
                out.append(name)
        if "@graph" in node:
            _ld_types(node["@graph"], out, depth + 1)


def _noindex(value: str) -> bool:
    tokens = {t.strip() for t in re.split(r"[,\s]+", str(value or "").lower())}
    return "noindex" in tokens or "none" in tokens


# ---------------------------------------------------------------- robots, sitemap, ads.txt

def parse_robots(text: str) -> dict:
    """{"blocks_all": bool, "rules": int, "sitemaps": [url]} for the `User-agent: *` group."""
    agents: list[str] = []
    in_rules = False
    star = {"allow": [], "disallow": []}
    sitemaps, rules = [], 0
    for raw in text.splitlines()[:5000]:
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        name, value = (part.strip() for part in line.split(":", 1))
        name = name.lower()
        if name == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value.lower())
        elif name in ("allow", "disallow"):
            in_rules = True
            rules += 1
            if "*" in agents:
                star[name].append(value)
        elif name == "sitemap" and value:
            sitemaps.append(value)
    blocked = any(p in ("/", "/*") for p in star["disallow"]) and not any(p for p in star["allow"])
    return {"blocks_all": blocked, "rules": rules, "sitemaps": sitemaps}


# The value is matched up to the next '<', '>' or space (a URL holds none of them), never lazily up to a closing
# tag: `.*?</loc>` rescans the rest of the body for every unclosed <loc>, which is quadratic, and a regex holds
# the GIL, so one bad sitemap froze the whole app.
_LOC = re.compile(rb"<(?:[A-Za-z0-9]{1,32}:)?loc\s{0,64}>\s{0,256}(?:<!\[CDATA\[\s{0,256})?([^<>\s]{1,2048})", re.I)
_URL_TAG = re.compile(rb"<(?:[A-Za-z0-9]+:)?url[\s>]", re.I)


def parse_sitemap(body: bytes) -> tuple[str, int, list[str]]:
    """('index', n, [child sitemap urls]) | ('urlset', url count, []) | ('text', url count, []) | ('none', 0, [])."""
    head = body[:4096].lower()
    if b"<sitemapindex" in head:
        locs = []
        for m in islice(_LOC.finditer(body), SITEMAP_LOC_CAP):
            cdata = b"CDATA[" in m.group(0)
            loc = m.group(1).decode("utf-8", "replace")
            locs.append(loc.split("]]", 1)[0] if cdata else html.unescape(loc))
        return "index", len(locs), locs
    if b"<urlset" in head:
        return "urlset", len(_URL_TAG.findall(body)), []
    if b"<" not in head[:200]:
        lines = [ln.strip() for ln in body.split(b"\n") if ln.strip()]
        if lines and all(ln.startswith((b"http://", b"https://")) for ln in lines[:50]):
            return "text", len(lines), []
    return "none", 0, []


def _fetch_sitemap(http, url: str) -> tuple[net.Fetched, bytes, bool]:
    r = net.fetch(http, url, max_bytes=SITEMAP_BYTES)
    body, cut = net.gunzip(r.body, SITEMAP_BYTES)
    return r, body, r.truncated or cut


def sitemap_check(http, base: str, allowed: set[str], robots_sitemaps: list[str]) -> Result:
    candidates = [f"{base}/sitemap.xml"]
    for url in robots_sitemaps:
        if url not in candidates and net.norm_host(url) in allowed and url.lower().startswith(("http://", "https://")):
            candidates.append(url)
    verdict: Result = (None, "")
    for i, url in enumerate(candidates[:4]):
        r, body, cut = _fetch_sitemap(http, url)
        where = "" if i == 0 else " (listed in robots.txt)"
        if r.error or r.status is None or r.status >= 500:
            verdict = verdict if verdict[0] else (None, f"sitemap not checked: {r.error or f'HTTP {r.status}'}")
            continue
        if not r.ok:
            verdict = ("no", f"no sitemap.xml (HTTP {r.status})")
            continue
        kind, count, children = parse_sitemap(body)
        if kind == "none":
            verdict = ("no", "sitemap.xml is an HTML page, not a sitemap" if r.looks_html
                       else "sitemap.xml is not a sitemap")
            continue
        if kind != "index":
            more = "+" if cut else ""
            return ("yes" if count else "no"), f"{min(count, SITEMAP_URL_CAP)}{more} URLs{where}"
        total, read, more = 0, 0, cut
        ours = [c for c in children if net.norm_host(c) in allowed]
        for child in ours[:SITEMAP_CHILDREN]:
            cr, cbody, ccut = _fetch_sitemap(http, child)
            if not cr.ok:
                more = True
                continue
            ckind, ccount, _ = parse_sitemap(cbody)
            if ckind in ("urlset", "text"):
                total += ccount
                read += 1
                more = more or ccut
            if total >= SITEMAP_URL_CAP:
                total, more = SITEMAP_URL_CAP, True
                break
        if len(ours) > SITEMAP_CHILDREN or read < len(ours[:SITEMAP_CHILDREN]):
            more = True
        if ours and not read:
            return None, f"sitemap index{where} lists {len(children)} sitemaps but none could be read"
        evidence = f"{total}{'+' if more and total else ''} URLs in {read} of {len(children)} sitemaps{where}"
        return ("yes" if total else "no"), evidence
    return verdict


def ads_txt_check(http, base: str) -> Result:
    r = net.fetch(http, f"{base}/ads.txt", max_bytes=SMALL_FILE)
    if r.error or r.status is None or r.status >= 500:
        return None, f"ads.txt not checked: {r.error or f'HTTP {r.status}'}"
    if not r.ok:
        return "no", f"no ads.txt (HTTP {r.status})"
    if r.looks_html:
        return "no", "ads.txt is an HTML page, not an ads.txt file"
    sellers = [ln for ln in r.text().splitlines()
               if re.match(r"^\s*[^#,\s][^,]*,\s*[^,\s][^,]*,\s*(DIRECT|RESELLER)\b", ln, re.I)]
    if not sellers:
        return "no", "ads.txt has no seller lines"
    first = sellers[0].split(",")[0].strip()
    return "yes", f"{len(sellers)} seller line{'s' if len(sellers) != 1 else ''} ({first})"


# ---------------------------------------------------------------- one site

def audit_site(http, host: str, own_hosts: set[str], other_hosts: set[str]) -> dict[str, Result]:
    """Every automatic key for one host. Network only, no database. A state of None means "could not tell"."""
    base = f"https://{host}"
    out: dict[str, Result] = {}
    home = net.fetch(http, base + "/")
    final_host = net.norm_host(home.final_url)
    allowed = set(own_hosts) | {host}
    if home.ok and net.trackable(final_host):
        allowed.add(final_host)          # the site sent us there itself (apex -> www, or a new domain)

    # https
    if home.error:
        tls = _has(("certificate", "ssl", "tls"), home.error.lower())
        out["https"] = ("no", common.clip(f"HTTPS fails: {home.error}", 200)) if tls else (None, f"not checked: {home.error}")
    elif not home.final_url.startswith("https://"):
        out["https"] = ("no", f"redirects to plain HTTP: {common.clip(home.final_url, 120)}")
    else:
        notes = ["served over HTTPS"]
        if final_host != host:
            notes.append(f"redirects to {final_host}")
        plain = net.fetch(http, f"http://{host}/", max_bytes=0, follow=False)
        if not plain.error and plain.status is not None:
            location = str(plain.headers.get("location", ""))
            if 300 <= plain.status < 400 and location.startswith("https://"):
                notes.append("http redirects to https")
            else:
                notes.append("http does not redirect to https")
        if home.headers.get("strict-transport-security"):
            notes.append("HSTS")
        out["https"] = ("yes", ", ".join(notes))

    # the home page
    if not home.ok:
        why = f"home page not read: {home.error or f'HTTP {home.status}'}"
        for key in (*PAGE_KEYS, "indexable", "favicon"):
            out[key] = (None, why)
        page = None
    elif not home.looks_html:
        why = f"home page is not HTML ({home.content_type or 'no content type'})"
        for key in PAGE_KEYS:
            out[key] = ("no", why)
        page = Page()
    else:
        page = parse_page(home.text())
        out.update(page_checks(page, home.final_url, other_hosts - allowed))
        if home.truncated:
            out = {k: (s, e + " (first 2 MB of the page)") if k in PAGE_KEYS and s == "no" else (s, e)
                   for k, (s, e) in out.items()}

    if page is not None:
        header = str(home.headers.get("x-robots-tag", ""))
        tag = next((f"meta {n}: {page.meta[n]}" for n in ("robots", "googlebot") if _noindex(page.meta.get(n, ""))), "")
        if _noindex(header):
            out["indexable"] = ("no", common.clip(f"X-Robots-Tag: {header}", 200))
        elif tag:
            out["indexable"] = ("no", common.clip(tag, 200))
        else:
            out["indexable"] = ("yes", "no noindex on the home page")

        icon = next((href for rel, href in page.links if "icon" in rel or "apple-touch-icon" in rel
                     or "mask-icon" in rel), "")
        if icon:
            out["favicon"] = ("yes", common.clip(urljoin(home.final_url, icon), 200))
        else:
            fav = net.fetch(http, f"{base}/favicon.ico", max_bytes=SMALL_FILE)
            if fav.error or fav.status is None or fav.status >= 500:
                out["favicon"] = (None, f"favicon not checked: {fav.error or f'HTTP {fav.status}'}")
            elif fav.ok and fav.body and not fav.looks_html:
                out["favicon"] = ("yes", "/favicon.ico")
            else:
                out["favicon"] = ("no", "no icon link and no /favicon.ico")

    # robots.txt
    robots_sitemaps: list[str] = []
    rb = net.fetch(http, f"{base}/robots.txt", max_bytes=SMALL_FILE)
    if rb.error or rb.status is None or rb.status >= 500:
        out["robots"] = (None, f"robots.txt not checked: {rb.error or f'HTTP {rb.status}'}")
    elif not rb.ok:
        out["robots"] = ("no", f"no robots.txt (HTTP {rb.status})")
    elif rb.looks_html:
        out["robots"] = ("no", "robots.txt is an HTML page, not a robots file")
    else:
        robots = parse_robots(rb.text())
        robots_sitemaps = robots["sitemaps"]
        if robots["blocks_all"]:
            out["robots"] = ("no", "robots.txt disallows everything for all crawlers")
        else:
            bits = [f"{robots['rules']} rule{'s' if robots['rules'] != 1 else ''}"]
            if robots_sitemaps:
                bits.append("lists a sitemap")
            out["robots"] = ("yes", ", ".join(bits))

    out["sitemap"] = sitemap_check(http, base, allowed, robots_sitemaps)
    out["ads_txt"] = ads_txt_check(http, base)
    return out


# ---------------------------------------------------------------- writing

def write(conn, project_id: int, results: dict[str, Result]) -> dict[str, int]:
    now = db.now()
    existing = {r["key"]: r for r in db.rows(conn, "SELECT * FROM patterns WHERE project_id = ?", (project_id,))}
    tally = {"yes": 0, "no": 0, "unknown": 0}
    for key in AUTO_KEYS:
        state, evidence = results.get(key, (None, "not checked"))
        evidence = common.clip(evidence, 240)
        row = existing.get(key)
        if row is None:
            conn.execute(
                "INSERT INTO patterns(project_id, key, auto_state, evidence, checked_at, updated_at) VALUES(?,?,?,?,?,?)",
                (project_id, key, state or "unknown", evidence, now, now))
            tally[state or "unknown"] += 1
            continue
        manual = bool(row["manual_state"])
        if state is None:
            # could not tell this time: keep the last answer, only explain an answer we never had
            if row["auto_state"] == "unknown" and not manual:
                conn.execute("UPDATE patterns SET evidence = ?, checked_at = ? WHERE project_id = ? AND key = ?",
                             (evidence, now, project_id, key))
            tally[row["auto_state"] if row["auto_state"] in tally else "unknown"] += 1
            continue
        new_evidence = row["evidence"] if manual else evidence
        changed = row["auto_state"] != state or new_evidence != row["evidence"]
        conn.execute(
            "UPDATE patterns SET auto_state = ?, evidence = ?, checked_at = ?, updated_at = ? "
            "WHERE project_id = ? AND key = ?",
            (state, new_evidence, now, now if changed else row["updated_at"], project_id, key))
        tally[state] += 1
    return tally


def collect(conn) -> str:
    targets = db.rows(conn, """
        SELECT p.id AS project_id, p.slug, h.host FROM projects p
        JOIN project_hosts h ON h.project_id = p.id
        WHERE h.is_primary = 1 AND h.probe = 1 AND p.status != 'retired' ORDER BY p.slug, h.id""")
    seen, sites = set(), []
    for t in targets:                      # one primary host per project
        if t["project_id"] not in seen and net.trackable(t["host"]):
            seen.add(t["project_id"])
            sites.append(t)
    if not sites:
        return "no projects with a primary host to audit"

    tracked = common.host_projects(conn)
    every = {h for h in tracked if net.trackable(h)}
    # The audit reads only the home page's HTML, and some sites load their analytics from a script file. Numbers
    # arriving from PostHog settle it.
    since = (date.fromisoformat(db.today()) - timedelta(days=POSTHOG_DAYS)).isoformat()
    counted = {r["project_id"] for r in conn.execute(
        "SELECT DISTINCT ph.project_id FROM host_metrics hm JOIN project_hosts ph ON ph.host = hm.host "
        "WHERE hm.source = 'posthog' AND hm.metric IN ('visitors', 'views') AND hm.day >= ?", (since,))}

    def job(http, site):
        own = {h for h, pid in tracked.items() if pid == site["project_id"]}
        try:
            return audit_site(http, site["host"], own, every - own)
        except Exception as e:   # one odd site must not stop the rest
            return {key: (None, common.clip(f"audit failed: {type(e).__name__}: {e}", 200)) for key in AUTO_KEYS}

    with net.client() as http, ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="audit") as pool:
        results = list(pool.map(lambda s: job(http, s), sites))

    totals = {"yes": 0, "no": 0, "unknown": 0}
    unread = skipped = 0
    for site, result in zip(sites, results):
        # The fetching took minutes. A project deleted meanwhile has no rows to write to (and would fail the
        # foreign key, ending the run); a host filed elsewhere meanwhile is the new project's to audit next time.
        if db.project_for_host(conn, site["host"]) != site["project_id"]:
            skipped += 1
            continue
        if result.get("meta_description", (None, ""))[0] is None:
            unread += 1
        if site["project_id"] in counted and result.get("analytics", (None, ""))[0] != "yes":
            result["analytics"] = ("yes", "PostHog page views are arriving (no tag in the home page HTML)")
        for state, n in write(conn, site["project_id"], result).items():
            totals[state] += n
        conn.commit()
    done = len(sites) - skipped
    summary = f"{done} projects audited: {totals['yes']} yes, {totals['no']} no, {totals['unknown']} unknown"
    summary += f"; {unread} home pages could not be read" if unread else ""
    return summary + (f"; {skipped} skipped (deleted or moved during the audit)" if skipped else "")
