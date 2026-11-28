"""The till monitor's catalogue and what it last found: can each earning product still take a payment?

A till is the path a buyer walks to pay: the pricing or checkout page, its buy control, the Stripe payment links on
it, and the form or API that starts checkout. The `till` collector (app/collectors/till.py) walks each one every day
WITHOUT paying, and this module says what it may request and how to read what it found.

The catalogue is a JSON file (SP_TILLS_FILE, default config/tills.json; format in config/README.md). Rules for
every check in it (read before adding one):

- Nothing that pays, creates a Stripe object, signs anyone up, stores a lead or sends an email. A POST is only here
  when the product's own code shows it passes the product's origin or CSRF check and then stops before Stripe (an
  unknown household, a made-up API key, no sign-in, an empty form field, an unsigned webhook event).
- An address that would really start a payment or send an email goes on the catalogue's `never_post` list: the
  collector refuses to POST there, and a test fails if any check would.
- A Stripe payment link (buy.stripe.com) answers 200 for any link, live or not, so that check only proves the link
  host answers. Whether a link is still active needs Stripe's API (a restricted read-only key), which this app does
  not hold.

What was found is kept in the `till_state` setting (one entry per product) and the products already reported broken
to Discord in `till_alerted`, so no table is needed.
"""
import json
import logging
import sqlite3
from pathlib import Path

from .. import config as settings
from .util import get_setting

log = logging.getLogger("sideprojects.tills")

STATE_KEY = "till_state"
ALERTED_KEY = "till_alerted"
EVERY_HOURS = 24

# A request body that matches nobody: PailPal looks the household up by this token and answers 404.
NO_HOUSEHOLD = "00000000-0000-0000-0000-000000000000"
MADE_UP_KEY = "till-monitor-not-a-key"

# Never POST to these, whatever a check says (the till collector refuses, and a test checks the catalogue). From the
# catalogue file's "never_post": addresses that would really start a payment or send an email.
NEVER_POST: tuple[str, ...] = ()

STATES = ("ok", "closed", "broken")
STATE_WORDS = {"ok": "Working", "closed": "Not on sale yet", "broken": "Broken", None: "Not checked yet"}


def page(name: str, url: str, contains=(), scripts=(), hint: str = "") -> dict:
    """GET a page: it must answer 200 and contain every string in `contains`. `scripts`: strings that must appear in
    one of the page's own scripts (the buy button of a single-page app lives there). Every Stripe payment link on
    the page is requested too and must answer 200."""
    return {"kind": "page", "name": name, "method": "GET", "url": url, "contains": list(contains),
            "scripts": list(scripts), "hint": hint}


def config(name: str, url: str, keys=(), on_sale: str = "", hint: str = "") -> dict:
    """GET a JSON document: 200, and every key in `keys` present and not empty. When `on_sale` names a key and it is
    false, the product says it is not selling yet: the till is "closed", not broken."""
    return {"kind": "json", "name": name, "method": "GET", "url": url, "keys": list(keys), "on_sale": on_sale,
            "hint": hint}


def refusal(name: str, url: str, expect: int, *, method: str = "POST", json=None, form=None, headers=None,
            says: str = "", csrf: str = "", hint: str = "") -> dict:
    """A request the product must refuse in one particular way, before Stripe. Passes when it answers `expect`
    (and its body contains `says`, when given). `csrf`: the name of the hidden form field to copy from the page
    fetched just before (with its cookie). Redirects are not followed for a POST. `hint`: what a failure usually
    means, shown with it."""
    return {"kind": "request", "name": name, "method": method, "url": url, "expect": expect, "json": json,
            "form": form, "headers": dict(headers or {}), "says": says, "csrf": csrf, "hint": hint}


def webhook(url: str) -> dict:
    """Stripe's webhook must refuse an unsigned event with 400. A 503 means its signing secret is not set, so a
    payment would never unlock what was bought."""
    return refusal("Stripe webhook refuses an unsigned event", url, 400, json={},
                   hint="503 means the webhook's signing secret is not set, so a payment would not unlock anything")


def check_from(raw: dict) -> dict:
    """One check from the catalogue file, with every field filled in. `kind` is page, json, request or webhook;
    the other fields are the arguments of the function of that name above."""
    kind = raw.get("kind")
    args = {k: v for k, v in raw.items() if k != "kind"}
    if kind == "page":
        return page(args.pop("name"), args.pop("url"), **{k: v for k, v in args.items() if k in ("contains", "scripts", "hint")})
    if kind == "json":
        return config(args.pop("name"), args.pop("url"), **{k: v for k, v in args.items() if k in ("keys", "on_sale", "hint")})
    if kind == "request":
        fields = ("method", "json", "form", "headers", "says", "csrf", "hint")
        return refusal(args.pop("name"), args.pop("url"), int(args.pop("expect")),
                       **{k: v for k, v in args.items() if k in fields})
    if kind == "webhook":
        return webhook(args["url"])
    raise ValueError(f"unknown check kind: {kind!r}")


def read_catalogue(path) -> tuple[list[dict], tuple[str, ...]]:
    """(products, never_post) from a JSON file {"never_post": [url, ...], "products": [{slug, name, price, page,
    checks: [...]}, ...]}. A missing file is an empty catalogue; a broken one is logged and treated as empty."""
    path = Path(path)
    if not path.is_file():
        return [], ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        products = [{"slug": str(p["slug"]), "name": str(p["name"]), "price": str(p.get("price") or ""),
                     "page": str(p.get("page") or ""), "checks": [check_from(c) for c in p.get("checks") or []]}
                    for p in data.get("products") or []]
        return products, tuple(str(u) for u in data.get("never_post") or [])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        log.warning("till catalogue %s cannot be read: %s", path, error)
        return [], ()


CATALOGUE: list[dict] = []


def use_catalogue(path) -> None:
    """Load the catalogue (and its never-POST list) from `path`: at import from SP_TILLS_FILE, and in tests."""
    global CATALOGUE, NEVER_POST
    CATALOGUE, NEVER_POST = read_catalogue(path)


def catalogue_entry(slug: str) -> dict | None:
    return next((p for p in CATALOGUE if p["slug"] == slug), None)


def problem(entry: dict, result: dict) -> str:
    """"Check name: what happened (what that usually means)" for one failed check."""
    hint = next((c.get("hint") for c in entry["checks"] if c["name"] == result.get("name")), "")
    return f"{result.get('name')}: {result.get('detail')}" + (f" ({hint})" if hint else "")


def describe(check: dict) -> str:
    """What a check expects, in words, for the page."""
    if check["kind"] == "page":
        bits = ["it answers 200"]
        if check["contains"]:
            bits.append("shows " + ", ".join(f"“{c}”" for c in check["contains"]))
        if check["scripts"]:
            bits.append("its scripts call " + ", ".join(check["scripts"]))
        return "; ".join(bits) + "; any Stripe payment link on it answers 200"
    if check["kind"] == "json":
        text = "it answers 200 with " + ", ".join(check["keys"]) if check["keys"] else "it answers 200"
        return text + (f"; {check['on_sale']} false means not on sale yet" if check["on_sale"] else "")
    said = f" saying “{check['says']}”" if check["says"] else ""
    return f"the {check['method']} is refused with {check['expect']}{said}"


def _stored(conn: sqlite3.Connection) -> dict:
    found = get_setting(conn, STATE_KEY, {}) or {}
    return found if isinstance(found, dict) else {}


def product_view(entry: dict, found: dict | None, project: dict | None = None) -> dict:
    """One product's till for the API: the catalogue entry, what the last run found, and the checks in words."""
    found = found or {}
    results = {c.get("name"): c for c in found.get("checks") or [] if isinstance(c, dict)}
    failed = [c for c in found.get("checks") or [] if isinstance(c, dict) and not c.get("ok") and not c.get("closed")]
    state = found.get("state") if found.get("state") in STATES else None
    return {
        "slug": entry["slug"], "name": entry["name"], "price": entry["price"], "page": entry["page"],
        "project_name": (project or {}).get("name"), "archived": (project or {}).get("status") == "retired",
        "state": state, "state_word": STATE_WORDS[state],
        "checked_at": found.get("checked_at"), "since": found.get("since"), "last_ok_at": found.get("last_ok_at"),
        "problems": [problem(entry, c) for c in failed],
        "problems_short": [f"{c.get('name')}: {c.get('detail')}" for c in failed],
        "checks": [{"name": c["name"], "method": c["method"], "url": c["url"], "expects": describe(c),
                    "hint": c.get("hint") or "",
                    **{k: results.get(c["name"], {}).get(k) for k in ("ok", "closed", "status", "detail", "ms")}}
                   for c in entry["checks"]],
    }


def overview(conn: sqlite3.Connection) -> dict:
    """Every till in the catalogue with what was last found, and the counts by state."""
    stored = _stored(conn)
    projects = {r["slug"]: dict(r) for r in conn.execute(
        f"SELECT slug, name, status FROM projects WHERE slug IN ({','.join('?' * len(CATALOGUE))})",
        tuple(p["slug"] for p in CATALOGUE))}
    products = [product_view(entry, stored.get(entry["slug"]), projects.get(entry["slug"])) for entry in CATALOGUE]
    counts = {state: sum(1 for p in products if p["state"] == state) for state in STATES}
    counts["unchecked"] = sum(1 for p in products if p["state"] is None)
    checked = [p["checked_at"] for p in products if p["checked_at"]]
    return {"products": products, "counts": counts, "checked_at": max(checked) if checked else None,
            "every_hours": EVERY_HOURS}


def for_project(conn: sqlite3.Connection, slug: str) -> dict | None:
    """The till of one project, or None when it has no payment path in the catalogue."""
    entry = catalogue_entry(slug)
    return product_view(entry, _stored(conn).get(slug)) if entry else None


def summary_line(view: dict) -> str | None:
    """"Tills: 6 of 8 working. Broken: Shedwise (Stripe webhook ...)" for the weekly message, or None before the first
    check."""
    products = [p for p in view["products"] if not p["archived"]]
    checked = [p for p in products if p["state"]]
    if not checked:
        return None
    working = sum(1 for p in checked if p["state"] == "ok")
    line = f"Tills: {working} of {len(products)} working"
    closed = [p["name"] for p in checked if p["state"] == "closed"]
    broken = [p for p in checked if p["state"] == "broken"]
    if closed:
        line += f"; not on sale yet: {', '.join(closed)}"
    if broken:
        line += "; broken: " + "; ".join(f"{p['name']} ({(p['problems_short'] or ['see the page'])[0]})"
                                        for p in broken)
    return line + "."


use_catalogue(settings.TILLS_FILE)
