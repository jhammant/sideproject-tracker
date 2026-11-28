"""What a site already has: its live pages, read from its own public sitemap (the radar fix of 25 Nov 2026).

The brief pack includes existing pages so a change addresses what the site still needs.

- `site(hosts)`: every page on a project's hosts, from each host's public /sitemap.xml (or the sitemaps its robots.txt
  lists when there is none), following sitemap indexes, at most MAX_URLS pages. Read through collectors/net.py (public
  hosts only, the app's generic User-Agent) and kept per host for a day. A host that cannot be read gives no pages and
  a note, never an error: `status` is `read`, `no_sitemap` (the site publishes none) or `failed` (it did not answer).
- `patterns(paths)`: each page's path pattern. A path segment that takes many values under one parent is `{slug}`
  (/garden-waste/leeds-city-council -> /garden-waste/{slug}); a section under it with many pages of its own keeps its
  name (/bin-collection/place/{slug}).
- `existing_pages(site, terms)`: what the brief pack carries. The patterns relevant to the opportunity (a word of the
  path is a word of its name or keywords; rarer words on the site count for more; a pattern counts by the share of its
  pages that match, and a little more for many), each with how many pages it has, and at most MAX_EXAMPLES example paths between them; and every
  pattern on the site with its count.
- `Site.matching(path)`: the pages a brief's path pattern (`/garden-waste/{council}`) names. The brief check refuses an
  `add` for a page that exists, and an `improve` for one that does not.
"""
import math
import re
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from .. import db
from . import radar
from .util import clean_host

MAX_URLS = 50_000                  # pages kept for one project, at most
MAX_FILES = 50                     # sitemap files read for one host, its index included
FILE_BYTES = 8 * 1024 * 1024       # of one sitemap file, after decompression
DEADLINE_SECONDS = 30.0            # one host's read, all its files (the runner waits 60 s for an answer)
CACHE_SECONDS = 24 * 3600          # a host's pages are read again after a day
FAILED_SECONDS = 3600              # one that could not be read is tried again after an hour
MANY = 8                           # this many different values under one parent: the segment is a {slug}
MANY_AT_ROOT = 40                  # at the top level (a site's own pages: /about, /pricing, /what-bin-is-it-this-week)
MAX_EXAMPLES = 30
MAX_PATTERNS = 12                  # relevant patterns in the pack, best first
MAX_SITE_PATTERNS = 40             # every pattern on the site, the largest first
SLUG = "{slug}"
STATUSES = ("read", "no_sitemap", "failed")

# The value is matched up to the next '<', '>' or space, never lazily up to a closing tag (collectors/audit.py: a lazy
# match over an unclosed <loc> is quadratic and holds the GIL).
LOC = re.compile(rb"<(?:[A-Za-z0-9]{1,32}:)?loc\s{0,64}>\s{0,256}(?:<!\[CDATA\[\s{0,256})?([^<>\s]{1,2048})", re.I)
# A placeholder in a brief's path: {council}, :council, [council], <council> or *.
WILD = re.compile(r"\{[^{}/]*\}|:[a-z_][\w-]*|\[[^\[\]/]*\]|<[^<>/]*>|\*", re.I)


@dataclass
class HostRead:
    """One host's pages, as its sitemap gives them."""
    host: str
    status: str                                    # read | no_sitemap | failed
    note: str = ""
    paths: list[str] = field(default_factory=list)
    base: str = ""                                 # where the pages are, as the sitemap names them (https://www.x)
    capped: bool = False
    files: int = 0
    read_at: str = ""


# ---------------------------------------------------------------------------------------------- paths and patterns

def segments(path: str) -> list[str]:
    return [s for s in str(path or "").split("/") if s]


def path_of(url: str) -> str | None:
    """A page's path as it is compared: lower case, decoded, no query, no trailing slash ('/' for the home page)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    path = re.sub(r"/{2,}", "/", unquote(parts.path or "/").lower())
    return path.rstrip("/") or "/"


def patterns(paths: list[str]) -> dict[str, str]:
    """path -> its pattern. Level by level: the segments under one (patterned) parent that take at least MANY values
    (MANY_AT_ROOT at the top) become {slug}, except a section that has MANY pages under it itself, which keeps its name."""
    split = {p: segments(p) for p in paths}
    below: dict[tuple, set] = defaultdict(set)
    for parts in split.values():
        for at in range(len(parts)):
            below[tuple(parts[:at])].add(parts[at])
    shown: dict[str, list[str]] = {p: [] for p in paths}
    for at in range(max((len(parts) for parts in split.values()), default=0)):
        values: dict[tuple, set] = defaultdict(set)
        for p, parts in split.items():
            if len(parts) > at:
                values[tuple(shown[p])].add(parts[at])
        many = MANY_AT_ROOT if at == 0 else MANY
        for p, parts in split.items():
            if len(parts) > at:
                varied = len(values[tuple(shown[p])]) >= many
                section = len(below.get(tuple(parts[:at + 1]), ())) >= MANY
                shown[p].append(SLUG if varied and not section else parts[at])
    return {p: "/" + "/".join(parts) for p, parts in shown.items()}


def brief_path(value, own_hosts: set[str] | None = None) -> str | None:
    """A brief's page path as it is compared with the site's pages: '/garden-waste/{council}' (a full link on the
    site's own hosts is taken by its path). None when it is not a path on the site."""
    text = str(value or "").strip().strip("`")
    if re.match(r"^https?://", text, re.I):
        try:
            parts = urlsplit(text)
        except ValueError:
            return None
        if clean_host(parts.hostname or "") not in (own_hosts or set()):
            return None
        text = parts.path or "/"
    text = re.split(r"[?#\s]", text, maxsplit=1)[0]
    if not text.startswith("/"):
        return None
    return re.sub(r"/{2,}", "/", text.lower()).rstrip("/") or "/"


def segment_check(segment: str) -> re.Pattern | None:
    """None for a segment that is only a placeholder (any value), else what it must be ('{council}-2026' -> any
    value ending in -2026)."""
    if WILD.fullmatch(segment):
        return None
    pieces = WILD.split(segment)
    return re.compile("[^/]+".join(re.escape(piece) for piece in pieces))


# ---------------------------------------------------------------------------------------------- the site

class Site:
    """Every page on a project's hosts, with its pattern, from what each host's sitemap gave."""

    def __init__(self, reads: list[HostRead]):
        self.reads = reads
        seen: dict[str, None] = {}
        for found in reads:
            for path in found.paths:
                seen.setdefault(path, None)
        self.paths = list(seen)[:MAX_URLS]
        self.capped = len(seen) > MAX_URLS or any(found.capped for found in reads)
        self.status = ("read" if any(found.status == "read" for found in reads) else
                       "failed" if any(found.status == "failed" for found in reads) else "no_sitemap")
        self.pattern_of = patterns(self.paths)
        self.counts = Counter(self.pattern_of.values())
        self.by_length: dict[int, list[tuple[list[str], str]]] = defaultdict(list)
        for path in self.paths:
            parts = segments(path)
            self.by_length[len(parts)].append((parts, path))
        self.base = next((found.base for found in reads if found.base), "")

    @property
    def read(self) -> bool:
        return self.status == "read"

    @property
    def note(self) -> str:
        if not self.reads:
            return "the project has no host to read a sitemap from"
        notes = [f"{found.host}: {found.note}" for found in self.reads if found.note]
        if self.read:
            head = (f"{len(self.paths):,}{'+' if self.capped else ''} pages read from the sitemap of "
                    + ", ".join(found.host for found in self.reads if found.status == "read"))
            return head + (f" ({'; '.join(notes)})" if notes else "")
        return "; ".join(notes) or "no sitemap was read"

    def matching(self, path: str) -> list[str]:
        """The site's pages that `path` (a brief's path pattern, brief_path()) names."""
        wanted = segments(path)
        checks = [segment_check(part) for part in wanted]
        return [found for parts, found in self.by_length.get(len(wanted), [])
                if all(check is None or check.fullmatch(part) for check, part in zip(checks, parts))]

    def summary_of(self, found: list[str]) -> str:
        """'/garden-waste/{slug}: 99 pages, e.g. /garden-waste/leeds-city-council' for the pages a path names."""
        by_pattern = Counter(self.pattern_of[path] for path in found)
        shown = []
        for pattern, _ in sorted(by_pattern.items(), key=lambda item: (-item[1], item[0]))[:2]:
            example = next(path for path in found if self.pattern_of[path] == pattern)
            pages = self.counts[pattern]
            shown.append(f"{pattern}: {pages:,} page{'s' if pages != 1 else ''}"
                         + (f", e.g. {example}" if example != pattern else ""))
        return "; ".join(shown)


# ---------------------------------------------------------------------------------------------- reading a sitemap

def parse(body: bytes) -> tuple[str, list[str]]:
    """('index', child sitemaps) | ('urlset', page links) | ('text', page links) | ('none', [])."""
    head = body[:4096].lower()
    if b"<sitemapindex" in head or b"<urlset" in head:
        locs = []
        for found in LOC.finditer(body):
            loc = found.group(1).decode("utf-8", "replace")
            locs.append(loc.split("]]", 1)[0] if b"CDATA[" in found.group(0) else
                        loc.replace("&amp;", "&"))
            if len(locs) >= MAX_URLS:
                break
        return ("index" if b"<sitemapindex" in head else "urlset"), locs
    if b"<" not in head[:200]:
        lines = [line.strip().decode("utf-8", "replace") for line in body.split(b"\n") if line.strip()]
        if lines and all(line.startswith(("http://", "https://")) for line in lines[:50]):
            return "text", lines[:MAX_URLS]
    return "none", []


def read_host(host: str, allowed: set[str] | None = None) -> HostRead:
    """`host`'s pages from its public sitemap: /sitemap.xml, else the sitemaps its robots.txt lists, each index
    followed to its sitemaps (on `allowed` hosts only, at most MAX_FILES files), each page kept when it is on one of
    `allowed` (the project's hosts). Never raises."""
    from ..collectors import audit, net             # here, not at the top: the collectors import the logic modules
    allowed = (allowed or set()) | {host}
    out = HostRead(host=host, status="no_sitemap", read_at=db.now())
    if not net.trackable(host):
        out.status, out.note = "failed", "not a public host the tracker reads"
        return out
    started, seen, problems, missing = time.monotonic(), {}, [], []
    queue, visited, robots_read, parsed = deque([(f"https://{host}/sitemap.xml", 0)]), set(), False, False
    with net.client() as http:
        while True:
            if not queue and not parsed and not robots_read:
                robots_read = True                   # no /sitemap.xml: the sitemaps robots.txt lists
                got = net.fetch(http, f"https://{host}/robots.txt", max_bytes=500_000)
                if got.ok:
                    queue.extend((url, 0) for url in audit.parse_robots(got.text())["sitemaps"]
                                 if url.lower().startswith(("http://", "https://")) and clean_host(url) in allowed)
            if not queue:
                break
            url, depth = queue.popleft()
            if url in visited:
                continue
            if out.files >= MAX_FILES or time.monotonic() - started > DEADLINE_SECONDS:
                out.capped = True
                problems.append(f"stopped after {out.files} sitemap files")
                break
            visited.add(url)
            out.files += 1
            got = net.fetch(http, url, max_bytes=FILE_BYTES)
            name = urlsplit(url).path or "/"
            if got.error or got.status is None or got.status >= 500:
                problems.append(f"{name}: {got.error or f'HTTP {got.status}'}")
                continue
            if not got.ok:
                missing.append(f"no {name} (HTTP {got.status})")
                continue
            body, cut = net.gunzip(got.body, FILE_BYTES)
            kind, locs = parse(body)
            if kind == "none":
                missing.append(f"{name} is not a sitemap")
                continue
            parsed = True
            out.capped = out.capped or cut or got.truncated
            if kind == "index":
                children = [loc for loc in locs if loc.lower().startswith(("http://", "https://"))
                            and clean_host(loc) in allowed]
                if depth >= 2:
                    out.capped = True
                    continue
                queue.extend((child, depth + 1) for child in children)
                continue
            for loc in locs:
                try:
                    parts = urlsplit(loc)
                except ValueError:
                    continue
                if clean_host(parts.hostname or "") not in allowed:
                    continue
                path = path_of(loc)
                if path and path not in seen:
                    seen[path] = None
                    out.base = out.base or f"{parts.scheme}://{parts.netloc}".lower()
                    if len(seen) >= MAX_URLS:
                        out.capped = True
                        break
            if len(seen) >= MAX_URLS:
                break
    out.paths = list(seen)
    if parsed:
        out.status = "read"
        out.note = "; ".join(problems[:3])
    elif problems:
        out.status, out.note = "failed", "; ".join(problems[:3])
    else:
        out.status, out.note = "no_sitemap", "; ".join(missing[:3]) or "no sitemap"
    return out


# The reader the cache asks (tests swap in their own; tests/conftest.py makes every test offline by default).
reader = read_host
_cache: dict[str, tuple[float, HostRead]] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def cached(host: str, allowed: set[str]) -> HostRead:
    """A host's pages, read at most once a day (a host that could not be read: at most once an hour)."""
    now = time.time()
    with _lock:
        found = _cache.get(host)
    if found:
        keep = FAILED_SECONDS if found[1].status == "failed" else CACHE_SECONDS
        if now - found[0] < keep:
            return found[1]
    got = reader(host, allowed)
    with _lock:
        _cache[host] = (now, got)
    return got


def site(hosts: list[str]) -> Site:
    """Every page on these hosts (a project's), each host's sitemap read once a day."""
    cleaned = sorted({found for found in (clean_host(h) for h in hosts) if found})
    return Site([cached(host, set(cleaned)) for host in cleaned])


# ---------------------------------------------------------------------------------------------- what the brief is shown

def stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def words_of(text: str) -> set[str]:
    """A path's or a phrase's words, as they are compared: no stop words, months or numbers; 'bins' is 'bin'."""
    return {stem(word) for word in radar.tokens(str(text or "").replace("/", " ").replace("_", " "))}


def existing_pages(found: Site, terms: list[str]) -> dict:
    """The brief pack's `existing_pages`: the site's patterns relevant to these terms (the opportunity's name, keywords
    and Search Console themes), best first, each with its page count and examples (MAX_EXAMPLES between them), and
    every pattern on the site with its count."""
    wanted = set().union(*(words_of(term) for term in terms)) if terms else set()
    words = {path: words_of(path) & wanted for path in found.paths}
    seen = Counter(word for matched in words.values() for word in matched)
    total = len(found.paths)

    def weight(word: str) -> float:                   # a word on fewer of the site's pages says more
        return math.log((total + 1) / (seen[word] + 0.5))

    scored = {path: sum(weight(word) for word in matched) for path, matched in words.items() if matched}
    groups: dict[str, list[str]] = defaultdict(list)
    for path in scored:
        groups[found.pattern_of[path]].append(path)
    def rank(pattern: str) -> float:
        """A typical matching page of it, by the share of its pages that match (one tip page in 722 that happens to
        hold the word "day" is not a page about bin days), and a little for how many match."""
        found_here = groups[pattern]
        typical = sum(scored[p] for p in found_here) / len(found_here)
        return typical * math.sqrt(len(found_here) / found.counts[pattern]) + 0.5 * math.log1p(len(found_here))

    ranked = sorted(groups, key=lambda pattern: (-rank(pattern), pattern))[:MAX_PATTERNS]
    queues = {pattern: deque(sorted(groups[pattern], key=lambda p: (-scored[p], p))) for pattern in ranked}
    examples: dict[str, list[str]] = {pattern: [] for pattern in ranked}
    left = MAX_EXAMPLES
    while left and any(queues.values()):
        for pattern in ranked:
            if queues[pattern] and left:
                examples[pattern].append(queues[pattern].popleft())
                left -= 1
    relevant = [{"pattern": pattern, "pages": found.counts[pattern], "relevant_pages": len(groups[pattern]),
                 "words": sorted(set().union(*(words[p] for p in groups[pattern])))[:8],
                 "examples": examples[pattern]} for pattern in ranked]
    return {
        "status": found.status, "note": found.note, "base": found.base, "pages": total, "capped": found.capped,
        "hosts": [{"host": h.host, "status": h.status, "pages": len(h.paths), "note": h.note, "read_at": h.read_at}
                  for h in found.reads],
        "relevant_pages": len(scored), "patterns": relevant,
        "site_patterns": [{"pattern": pattern, "pages": pages} for pattern, pages in
                          sorted(found.counts.items(), key=lambda item: (-item[1], item[0]))[:MAX_SITE_PATTERNS]],
        "how": "The site's own sitemap, read by the tracker. Each pattern's {slug} stands for the many pages of one "
               "kind (/garden-waste/{slug}: one page per council). `patterns` are the ones whose path words are words "
               "of this opportunity's name, keywords or queries; `site_patterns` is everything the site has.",
    }
