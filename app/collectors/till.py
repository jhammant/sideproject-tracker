"""till: can each earning product still take a payment? Walked daily, without paying.

For every product in app/logic/tills.py's CATALOGUE that is not archived, the checks run in order on one HTTP
client of their own (so a page's cookie reaches the form posted after it). A product whose checks fail is checked
once more after a short pause, so one slow answer is not reported as a broken till.

States: "ok" (every check passed), "closed" (the product itself says it is not on sale yet) and "broken" (a check
failed). Discord hears once when a till breaks and once when it works again, the same way the probe reports hosts.
"""
import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

from .. import db
from ..logic import notify, tills
from . import common, net

WORKERS = 4
RETRY_PAUSE = 20.0               # seconds before a failing product is checked again
MAX_SCRIPTS = 12                 # a page's own scripts read when looking for its buy button
SCRIPT_BYTES = 6 * 1024 * 1024
MAX_LINKS = 5                    # Stripe payment links followed per page
PAYMENT_LINK = re.compile(r"https://buy\.stripe\.com/[A-Za-z0-9_-]+")
SCRIPT_SRC = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.I)
INPUT_TAG = re.compile(r"<input\b[^>]*>", re.I)


def attr(tag: str, name: str) -> str | None:
    m = re.search(rf"\b{name}\s*=\s*(\"([^\"]*)\"|'([^']*)')", tag, re.I)
    return html.unescape(m.group(2) if m.group(2) is not None else m.group(3)) if m else None


def hidden_field(body: str, field: str) -> str | None:
    """The value of the form field called `field` on a page (a CSRF token), or None."""
    for tag in INPUT_TAG.findall(body or ""):
        if attr(tag, "name") == field:
            return attr(tag, "value")
    return None


def answered(r: net.Fetched) -> str:
    if r.error:
        return f"no answer ({r.error})"
    return f"answered {r.status}"


def _result(check: dict, r: net.Fetched | None, ok: bool, detail: str, closed: bool = False) -> dict:
    return {"name": check["name"], "method": check["method"], "url": check["url"], "ok": ok, "closed": closed,
            "status": r.status if r else None, "ms": r.ms if r else None, "detail": common.clip(detail, 300)}


def own_scripts(r: net.Fetched, body: str) -> list[str]:
    """The page's scripts on its own host, in page order."""
    host = urlsplit(r.final_url).hostname
    out = []
    for src in SCRIPT_SRC.findall(body):
        url = urljoin(r.final_url, html.unescape(src))
        if urlsplit(url).hostname == host and url not in out:
            out.append(url)
    return out[:MAX_SCRIPTS]


def check_page(http, check: dict, memory: dict) -> dict:
    r = net.fetch(http, check["url"])
    body = r.text() if r.body else ""
    memory["page"] = body
    if r.status != 200 or r.error:
        return _result(check, r, False, f"{answered(r)}, expected 200")
    missing = [c for c in check["contains"] if c not in body]
    if missing:
        return _result(check, r, False, "the page does not show " + ", ".join(f"“{c}”" for c in missing))
    if check["scripts"]:
        scripts = own_scripts(r, body)
        texts = [net.fetch(http, src, max_bytes=SCRIPT_BYTES).text() for src in scripts]
        for marker in check["scripts"]:
            if not any(marker in text for text in texts):
                return _result(check, r, False, f"none of the page's {len(scripts)} scripts calls {marker}")
    links = list(dict.fromkeys(PAYMENT_LINK.findall(body)))[:MAX_LINKS]
    for link in links:
        answer = net.fetch(http, link, max_bytes=0)
        if answer.status != 200 or answer.error:
            return _result(check, r, False, f"Stripe payment link {link} {answered(answer)}, expected 200")
    extra = f"; {len(links)} Stripe payment link{'s' if len(links) != 1 else ''} answered 200" if links else ""
    return _result(check, r, True, f"answered 200{extra}")


def check_json(http, check: dict) -> dict:
    r = net.fetch(http, check["url"], headers={"Accept": "application/json"})
    if r.status != 200 or r.error:
        return _result(check, r, False, f"{answered(r)}, expected 200")
    try:
        data = json.loads(r.body)
    except ValueError:
        return _result(check, r, False, "answered 200 with something that is not JSON")
    if not isinstance(data, dict):
        return _result(check, r, False, "answered 200 with JSON that is not an object")
    empty = [k for k in check["keys"] if data.get(k) is None or data.get(k) == ""]
    if empty:
        return _result(check, r, False, "answered 200 without " + ", ".join(empty))
    if check["on_sale"] and data.get(check["on_sale"]) is False:
        mode = f" (Stripe mode: {data['mode']})" if isinstance(data.get("mode"), str) else ""
        return _result(check, r, False, f"the product says it is not on sale yet: {check['on_sale']} is false{mode}",
                       closed=True)
    return _result(check, r, True, "answered 200")


def check_request(http, check: dict, memory: dict) -> dict:
    method = check["method"].upper()
    if method != "GET" and check["url"].rstrip("/") in {u.rstrip("/") for u in tills.NEVER_POST}:
        return _result(check, None, False, "refused by the till monitor: this address must never be posted to")
    form = dict(check["form"]) if check["form"] is not None else None
    if check["csrf"]:
        token = hidden_field(memory.get("page", ""), check["csrf"])
        if not token:
            return _result(check, None, False, f"the page before it has no “{check['csrf']}” field to send")
        form = {**(form or {}), check["csrf"]: token}
    r = net.fetch(http, check["url"], method=method, headers=check["headers"] or None, json=check["json"],
                  data=form, follow=method == "GET", max_bytes=64 * 1024)
    if r.error or r.status != check["expect"]:
        return _result(check, r, False, f"{answered(r)}, expected {check['expect']}")
    if check["says"] and check["says"].lower() not in r.text().lower():
        return _result(check, r, False, f"answered {r.status} without “{check['says']}”")
    return _result(check, r, True, f"answered {r.status}" + (f" “{check['says']}”" if check["says"] else ""))


def run_checks(entry: dict) -> list[dict]:
    """Every check of one product, in order, on one client. Network only, no database."""
    memory: dict = {}
    out = []
    with net.client() as http:
        for check in entry["checks"]:
            try:
                if check["kind"] == "page":
                    out.append(check_page(http, check, memory))
                elif check["kind"] == "json":
                    out.append(check_json(http, check))
                else:
                    out.append(check_request(http, check, memory))
            except Exception as error:      # noqa: BLE001  one odd answer must not stop the other checks
                out.append(_result(check, None, False, f"could not be checked ({type(error).__name__})"))
    return out


def state_of(results: list[dict]) -> str:
    if any(not r["ok"] and not r["closed"] for r in results):
        return "broken"
    return "closed" if any(r["closed"] for r in results) else "ok"


def walk(entry: dict, pause: float | None = None) -> tuple[str, list[dict], int]:
    """(state, results, attempts) for one product: a till that looks broken is walked once more after `pause`."""
    results = run_checks(entry)
    if state_of(results) != "broken":
        return state_of(results), results, 1
    time.sleep(RETRY_PAUSE if pause is None else pause)
    results = run_checks(entry)
    return state_of(results), results, 2


def alerts(conn, found: dict) -> str | None:
    """The Discord message for this run, or None when no till broke or came back. `till_alerted` remembers which
    products were reported broken, so a till that stays broken is said once, not every day."""
    alerted = common.get_setting(conn, tills.ALERTED_KEY, {}) or {}
    alerted = dict(alerted) if isinstance(alerted, dict) else {}
    names = {p["slug"]: p["name"] for p in tills.CATALOGUE}
    broke, back = [], []
    for slug, now in found.items():
        if now["state"] == "broken":
            if slug not in alerted:
                alerted[slug] = now["since"]
                entry = tills.catalogue_entry(slug) or {"checks": []}
                problems = [tills.problem(entry, r) for r in now["checks"] if not r["ok"] and not r["closed"]]
                broke.append(f"{names.get(slug, slug)}: " + "; ".join(problems[:3]))
        elif slug in alerted:
            since = alerted.pop(slug)
            word = "works again" if now["state"] == "ok" else "is no longer broken (now: not on sale yet)"
            back.append(f"{names.get(slug, slug)} {word}, broken since {since}")
    common.set_setting(conn, tills.ALERTED_KEY, {s: v for s, v in alerted.items() if s in names})
    if not broke and not back:
        return None
    lines = []
    if broke:
        lines.append(f"**Till broken: {len(broke)} product{'s' if len(broke) != 1 else ''}**")
        lines += [f"• {common.clip(line, 400)}" for line in broke]
    if back:
        lines.append(f"**Till working again: {len(back)}**")
        lines += [f"• {line}" for line in back]
    lines.append(f"{notify.SITE_URL}/#/tills")
    return "\n".join(lines)


def collect(conn) -> str:
    archived = {r["slug"] for r in db.rows(conn, "SELECT slug FROM projects WHERE status = 'retired'")}
    entries = [e for e in tills.CATALOGUE if e["slug"] not in archived]
    if not entries:
        return "no tills to check"
    with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="till") as pool:
        walked = dict(zip((e["slug"] for e in entries), pool.map(walk, entries)))

    before = common.get_setting(conn, tills.STATE_KEY, {}) or {}
    before = before if isinstance(before, dict) else {}
    now = db.now()
    found = {}
    for slug, (state, results, attempts) in walked.items():
        old = before.get(slug) if isinstance(before.get(slug), dict) else {}
        found[slug] = {
            "state": state, "checked_at": now, "attempts": attempts, "checks": results,
            "since": old.get("since") if old.get("state") == state and old.get("since") else now,
            "last_ok_at": now if state == "ok" else old.get("last_ok_at"),
        }
    keep = {slug: value for slug, value in before.items() if slug in {e["slug"] for e in tills.CATALOGUE}}
    common.set_setting(conn, tills.STATE_KEY, {**keep, **found})
    message = alerts(conn, found)
    conn.commit()
    if message:
        notify.post(message)             # after the commit: a slow or failing Discord never holds the database

    counts = {s: sum(1 for v in found.values() if v["state"] == s) for s in tills.STATES}
    summary = f"{len(found)} tills: {counts['ok']} working"
    if counts["closed"]:
        summary += f", {counts['closed']} not on sale yet"
    broken = [tills.catalogue_entry(s)["name"] for s, v in found.items() if v["state"] == "broken"]
    return summary + (f", {len(broken)} broken ({', '.join(broken)})" if broken else "")
