#!/usr/bin/env python3
"""sp: put a project on Side Project Tracker and manage it from any folder. Standard library only.

  sp here                      which tracked project is this folder? its numbers, gaps and next tasks
  sp add --name NAME ...       track this folder as a new project (see `sp add -h`)
  sp set SLUG key=value ...    change details: status, category, tagline, url, repo, hosting, revenue_model,
                               priority, kind, north_star, north_star_target, launched_on, agent_mode, tags=a,b
  sp host SLUG add|rm HOST     attach or remove a host name
  sp launch SLUG [--url URL]   it is public now: status live, launch date today, first checks started, and a site
                               owner with a drafted charter (GROWTH.md in the project's folder, never committed)
  sp charter SLUG              print the charter the tracker would draft today (writes nothing)
  sp owner SLUG [--enable|--disable] [--stage N|--unpin] [--level 1|2] [--cadence daily|weekly]
               [--kill-on YYYY-MM-DD|none] [--charter FILE] [--channel TEXT] [--goal-metric TEXT]
                               show the site owner, or change it
  sp budget SLUG --launch GBP --drawdown GBP            ask for a launch budget and maximum drawdown (the owner only:
  sp budget --portfolio-drawdown GBP --monthly GBP      nothing changes until the owner approves it on the Agent page)
  sp spend [SLUG]              real money: envelopes, spending, drawdown and headroom
  sp task SLUG "title" ...     add a task (see `sp task -h`);  sp done TASK_ID
  sp note SLUG "title" [--body TEXT] [--decision]
  sp metric SLUG NAME VALUE [--day YYYY-MM-DD]     a number typed by hand (subscribers, revenue_gbp, mrr_gbp)
  sp archive SLUG | sp restore SLUG
  sp list [--earning] [--category NAME] [--status live]
  sp revenue                   the monthly target and where the money comes from
  sp progress-export --config FILE    publish a static revenue progress page
  sp flush                     send anything that was queued while the site could not be reached
  sp work start task|action ID           one item live with the owner (the console's "Open in Claude Code"): print its
                                         brief and log that the session started
  sp work end task|action ID --needed hands|secret|judgement|access|agent --outcome done|partial|parked
              --note TEXT [--fix TEXT] [--fix-owner owner|agent] [--minutes N]
                                         record what the session needed from the owner (access and agent need --fix,
                                         which files a "Session learning" task so an agent does it next time)
                                         (then item_open.py finish task|action ID closes the item's session)

The site answers only at home or on the VPN. A write made anywhere else is kept in ~/.sideprojects/queue.jsonl
and sent by the next command that reaches the site.
"""
from __future__ import annotations   # item_open.py imports this under the Mac's own Python 3.9

import argparse
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

OWNER_NAME = os.environ.get("SP_OWNER_NAME", "").strip() or "You"
OWNER_REF = "the owner" if OWNER_NAME == "You" else OWNER_NAME

BASE = os.environ.get("SP_URL", "http://127.0.0.1:8765").rstrip("/")
QUEUE = Path.home() / ".sideprojects" / "queue.jsonl"
EARNING = ("ads", "subscriptions", "one-off", "affiliate")
NUMERIC = ("priority", "north_star_target")
# The charter template lives in the tracker's repository; the installed skill is a link into it.
TEMPLATE = Path(os.environ.get("SP_CHARTER_TEMPLATE") or Path(__file__).resolve().parents[3] / "templates" / "GROWTH.md")
CHARTER_FILE = "GROWTH.md"
LAUNCH_KIT_DAYS = 14         # stage 0 lasts the first two weeks after launch
CHANNEL_DAYS = 60            # the kill rule: 60 days of the channel with no paying customer parks the site
TO_FILL = "Owner to fill"
CHARTER_HEADINGS = ("Buyer", "Goal", "Channel", "Till", "Stage", "Autonomy level", "Budget", "Kill date", "Never")


class Unreachable(Exception):
    pass


class Refused(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


def call(method: str, path: str, body: dict | None = None, timeout: int = 20):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": "sideproject-skill"}
    if os.environ.get("SP_AGENT_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["SP_AGENT_TOKEN"]
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode()
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        if e.code == 403 and "detail" not in text:        # the edge refusing an address that is not home or VPN
            raise Unreachable("the site refused this network (403): it answers only at home or on the VPN") from None
        try:
            detail = json.loads(text).get("detail", text)
        except ValueError:
            detail = text[:300]
        raise Refused(e.code, str(detail)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Unreachable(f"could not reach {BASE} ({getattr(e, 'reason', e)})") from None


@contextmanager
def queue_lock():
    """Lock a stable file because a successful flush replaces or removes the queue itself."""
    QUEUE.parent.mkdir(parents=True, exist_ok=True)
    with QUEUE.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def flush(quiet: bool = True) -> int:
    """Only one sender at a time. Writers can still append while it waits for the tracker."""
    if not QUEUE.exists():
        return 0
    with QUEUE.with_suffix(".flush.lock").open("a") as sender:
        try:
            fcntl.flock(sender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        return _flush(quiet)


def _flush(quiet: bool) -> int:
    with queue_lock():
        if not QUEUE.exists():
            return 0
        snapshot = QUEUE.read_bytes()
    lines = [ln for ln in snapshot.splitlines() if ln.strip()]
    sent, left = 0, []
    for n, line in enumerate(lines):
        item = json.loads(line)
        try:
            call(item["method"], item["path"], item.get("body"))
            sent += 1
        except Unreachable:
            left = lines[n:]
            break
        except Refused as e:
            if e.status in (408, 429) or 500 <= e.status <= 599:
                left = lines[n:]
                print(f"queued change temporarily failed and is still queued: {item['method']} {item['path']} -> {e}",
                      file=sys.stderr)
                break
            print(f"queued change refused and dropped: {item['method']} {item['path']} -> {e}", file=sys.stderr)
    with queue_lock():
        with QUEUE.open("rb") as queue:
            queue.seek(len(snapshot))
            appended = queue.read()
        if left or appended:
            pending = QUEUE.with_suffix(".tmp")
            pending.write_bytes(b"".join(line + b"\n" for line in left) + appended)
            pending.replace(QUEUE)
        else:
            QUEUE.unlink()
    if sent and not quiet:
        print(f"sent {sent} queued change{'s' if sent != 1 else ''}")
    return sent


def write(method: str, path: str, body: dict | None, what: str):
    """A write that survives being away from home: queued when the site cannot be reached."""
    with queue_lock():
        try:
            if QUEUE.exists():
                raise Unreachable("an earlier change is still queued")
            return call(method, path, body)
        except Unreachable as e:
            with QUEUE.open("a") as f:
                f.write(json.dumps({"method": method, "path": path, "body": body, "what": what}) + "\n")
            print(f"{e}\nqueued: {what}. It is sent by the next `sp` command that reaches the site.")
            return None


# ---- working out what this folder is ----

def git(path: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def repo_key(remote: str) -> str:
    text = re.sub(r"^[a-z][a-z0-9+.-]*://[^/]+/", "", remote.strip(), flags=re.I)
    text = re.sub(r"^[^/@\s]+@[^:/\s]+:", "", text)
    text = re.sub(r"\.git$", "", text.rstrip("/"), flags=re.I)
    return "/".join([p for p in text.split("/") if p][:2]).lower()


def facts(path: Path) -> dict:
    """What the folder says about itself: its git root and remote, and any host names its deploy files name."""
    root = Path(git(path, "rev-parse", "--show-toplevel") or path)
    found = {"path": str(root), "name": root.name, "repo": repo_key(git(root, "remote", "get-url", "origin")), "hosts": []}
    for name in ("fleet.app.yaml", "hl.json", "CNAME"):
        f = root / name
        if not f.is_file():
            continue
        text = f.read_text(errors="replace")[:20000]
        if name == "CNAME":
            found["hosts"] += [text.strip().lower()]
        elif name == "hl.json":
            try:
                data = json.loads(text)
            except ValueError:
                data = {}
            if isinstance(data.get("domain"), str):
                found["hosts"].append(data["domain"].lower())
            if isinstance(data.get("slug"), str):
                found["hlsite_slug"] = data["slug"]
        else:
            found["hosts"] += [h.lower() for h in re.findall(r"^\s*(?:hostname:\s*|-\s+)([a-z0-9.-]+\.[a-z]{2,})\s*$", text, flags=re.M | re.I)]
            m = re.search(r"^name:\s*([a-z0-9-]+)", text, flags=re.M)
            if m:
                found["loom_app"] = m.group(1)
    found["hosts"] = sorted({h[4:] if h.startswith("www.") else h for h in found["hosts"]})
    return found


def same_place(project_path: str, here: str) -> bool:
    home = str(Path.home())
    a = project_path.replace("~", home, 1).rstrip("/") if project_path else ""
    return bool(a) and (here == a or here.startswith(a + "/"))


def find_project(path: Path) -> tuple[dict | None, dict]:
    found = facts(path)
    projects = call("GET", "/api/projects")["projects"]
    here = str(path.resolve())
    by_path = sorted((p for p in projects if same_place(p.get("local_path") or "", here)),
                     key=lambda p: -len(p["local_path"]))
    if by_path:
        return by_path[0], found
    if found["repo"]:
        for p in projects:
            if repo_key(p.get("repo") or "") == found["repo"]:
                return p, found
    for p in projects:
        if set(p.get("hosts") or []) & set(found["hosts"]):
            return p, found
    return None, found


# ---- showing a project ----

def money(v) -> str:
    return "not recorded" if v is None else f"£{v:,.2f}"


def show(slug: str) -> None:
    page = call("GET", f"/api/projects/{slug}")
    p, s, health = page["project"], page["summary"], page["health"]
    status = "archived" if p["status"] == "retired" else p["status"]
    print(f"{p['name']}  ({p['slug']})  {status} · {p['kind']} · {p.get('category') or 'no family'} · "
          f"earns by: {p['revenue_model'] or 'not chosen'}")
    if p["tagline"]:
        print(f"  {p['tagline']}")
    hosts = ", ".join(h["host"] + ("" if not h["status"] or h["status"]["ok"] else " (DOWN)") for h in page["hosts"])
    print(f"  hosts: {hosts or 'none'}   repo: {p['repo'] or 'none'}   hosting: {p['hosting'] or 'not set'}")
    visitors = "not measured" if s["measured"] is False and s["visitors_7d"] is None else f"{s['visitors_7d'] or 0:,.0f}"
    print(f"  visitors 7d: {visitors}   revenue 30d: {money(s['revenue_30d'])}   "
          f"health: {health['score'] if health['score'] is not None else 'not judged'}"
          f"{' (' + health['grade'] + ')' if health.get('grade') else ''}   uptime 7d: "
          f"{'–' if s['uptime_7d'] is None else str(s['uptime_7d']) + '%'}")
    for reason in (health.get("reasons") or [])[:4]:
        print(f"    - {reason if isinstance(reason, str) else reason.get('text') or reason}")
    if page.get("details_missing"):
        print(f"  details still empty: {', '.join(page['details_missing'])}")
    missing = [x["label"] for x in page["patterns"] if x["state"] == "no"]
    unchecked = [x["label"] for x in page["patterns"] if x["state"] == "unknown"]
    if missing:
        print(f"  missing ({len(missing)}): {', '.join(missing)}")
    if unchecked:
        print(f"  not checked yet ({len(unchecked)}): {', '.join(unchecked[:12])}{' ...' if len(unchecked) > 12 else ''}")
    tasks = [t for t in page["tasks"] if t["lane"] != "done"]
    if tasks:
        print(f"  open tasks ({len(tasks)}):")
        for t in tasks[:6]:
            print(f"    #{t['id']} [{t['lane']}] {t['title']}" + (f"  (due {t['due']})" if t.get("due") else "") + (f"  ·{t['owner']}" if t["owner"] != "owner" else ""))
    waiting = [a for a in page["actions"] if a["status"] == "proposed" and a["risk"] == "approval"]
    if waiting:
        print(f"  waiting for {OWNER_REF}'s approval: {len(waiting)}")
    print(f"  {BASE}/#/p/{p['slug']}")


# ---- commands ----

def cmd_here(a) -> int:
    project, found = find_project(Path(a.path).expanduser())
    if project:
        show(project["slug"])
        return 0
    print("NOT TRACKED. What this folder says about itself:")
    print(json.dumps(found, indent=1))
    try:
        families = call("GET", "/api/overview")["categories"]
        print("families in use: " + ", ".join(families))
    except (Unreachable, Refused, KeyError):
        pass
    print('track it with: sp add --name "..." --kind product|site|game|api|oss|tool|idea --category "..." '
          '--status idea|building|live --tagline "..." [--url ...] [--host ...] [--revenue-model ...]')
    return 3


def cmd_add(a) -> int:
    found = facts(Path(a.path).expanduser())
    body = {"name": a.name, "kind": a.kind, "status": a.status, "local_path": found["path"]}
    for key in ("slug", "category", "tagline", "description", "url", "hosting", "revenue_model", "north_star"):
        if getattr(a, key):
            body[key] = getattr(a, key)
    body["repo"] = a.repo or found["repo"]
    body["hosts"] = a.host or found["hosts"]
    if a.priority:
        body["priority"] = a.priority
    if a.status == "live":
        body["launched_on"] = a.launched_on or date.today().isoformat()
    made = write("POST", "/api/projects", {k: v for k, v in body.items() if v not in ("", None, [])}, f"add project {a.name}")
    if made:
        print(f"added {made['name']} as {made['slug']}")
        if made.get("hosts"):
            kick()
        show(made["slug"])
    return 0


def kick() -> None:
    """Start the uptime check and the page audit now, so health shows in a minute rather than tomorrow."""
    for name in ("probe", "audit"):
        try:
            call("POST", f"/api/collect/{name}", timeout=120)
        except (Unreachable, Refused):
            pass


def parse_pairs(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        if "=" not in pair:
            sys.exit(f"'{pair}' is not key=value")
        key, value = pair.split("=", 1)
        key = key.strip().replace("-", "_")
        if key == "tags":
            out[key] = [t.strip() for t in value.split(",") if t.strip()]
        elif key in NUMERIC:
            out[key] = float(value) if key != "priority" else int(value)
        elif key == "status" and value == "archived":
            out[key] = "retired"
        else:
            out[key] = value
    return out


def cmd_set(a) -> int:
    changes = parse_pairs(a.pairs)
    done = write("PATCH", f"/api/projects/{a.slug}", changes, f"set {', '.join(changes)} on {a.slug}")
    if done:
        print(f"{a.slug}: " + ", ".join(f"{k} = {done.get(k)}" for k in changes))
    return 0


def cmd_host(a) -> int:
    if a.action == "add":
        done = write("POST", f"/api/projects/{a.slug}/hosts", {"host": a.host}, f"add host {a.host} to {a.slug}")
        if done:
            print(f"{a.slug}: added {done['host']}")
            kick()
        return 0
    page = call("GET", f"/api/projects/{a.slug}")
    match = next((h for h in page["hosts"] if h["host"] == a.host.lower().removeprefix("www.")), None)
    if not match:
        sys.exit(f"{a.slug} has no host {a.host}")
    done = write("DELETE", f"/api/hosts/{match['id']}", None, f"remove host {a.host} from {a.slug}")
    if done is not None:
        print(f"{a.slug}: removed {a.host}")
    return 0


def cmd_launch(a) -> int:
    day = a.day or date.today().isoformat()
    changes = {"status": "live", "launched_on": day}
    if a.url:
        changes["url"] = a.url
    done = write("PATCH", f"/api/projects/{a.slug}", changes, f"launch {a.slug}")
    if not done:
        if not a.no_owner:
            print(f"the site owner and its charter need the tracker: run `sp launch {a.slug} --day {day}` again "
                  "where it answers")
        return 0
    if a.url:
        host = re.sub(r"^https?://(www\.)?", "", a.url).split("/")[0].lower()
        if host and host not in (done.get("hosts") or []):
            try:
                call("POST", f"/api/projects/{a.slug}/hosts", {"host": host})
            except Refused as e:
                print(f"host not added: {e.detail}")
    print(f"{a.slug} is live from {day}. Running the first uptime check and page audit ...")
    kick()
    if a.no_owner:
        print("no site owner started (--no-owner)")
    else:
        start_owner(a.slug, day)
    show(a.slug)
    return 0


# ---- the site owner and its charter (docs/GROWTH.md, "Site owners") ----

NOT_YET = "the tracker has no {what} yet ({path} answered 404): it arrives with the growth-agent build"


def missing_endpoint(e: Refused) -> bool:
    """A 404 for a path the tracker does not have ("no such endpoint", or FastAPI's own "Not Found"), as against a
    404 about a project or an item."""
    return e.status == 404 and (e.detail.startswith("no such endpoint") or e.detail.strip() == "Not Found")


def owner_write(method: str, path: str, body: dict, what: str):
    """Record the operator as the author of this write. Changes that need approval still wait for the operator
    to approve them on the Agent page. A tracker that does not take `author` on this path gets the same write without it."""
    try:
        return write(method, path, {**body, "author": "owner"}, what)
    except Refused as e:
        if e.status == 422 and "author" in e.detail:
            return write(method, path, body, what)
        raise


def iso_day(text: str) -> str:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a day (YYYY-MM-DD)") from None


def day_or_none(text: str) -> str:
    """A day, or "" for none/off (clears it)."""
    return "" if text.strip().lower() in ("none", "off", "") else iso_day(text)


def gbp_amount(text: str) -> float:
    try:
        value = float(text.replace("£", "").replace(",", "").strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not an amount in pounds") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"'{text}': an amount in pounds is 0 or more")
    if value > 1_000_000:
        raise argparse.ArgumentTypeError(f"'{text}' is over £1,000,000: check the figure")
    return round(value, 2)


def pounds(v) -> str:
    """Whole pounds when the figure is whole, pence otherwise."""
    if v is None:
        return "not set"
    return f"£{v:,.0f}" if float(v).is_integer() else f"£{v:,.2f}"


def usd(v) -> str:
    return "?" if v is None else f"${v:,.2f}"


def cadence_for(priority) -> str:
    """Focus products (priority 1 or 2) are worked daily; everything else weekly."""
    return "daily" if (priority or 3) <= 2 else "weekly"


def kill_date(launched_on: str) -> str:
    """The launch day plus two weeks of launch kit and 60 days of the channel."""
    return (date.fromisoformat(launched_on) + timedelta(days=LAUNCH_KIT_DAYS + CHANNEL_DAYS)).isoformat()


def find_tills(slug: str) -> tuple[list[dict], float | None]:
    """What the till monitor walks for this project (it may sell more than one thing), and how often."""
    try:
        found = call("GET", "/api/tills")
    except Refused:
        return [], None
    return ([t for t in found.get("products") or [] if t.get("slug") == slug and not t.get("archived")],
            found.get("every_hours"))


MONEY_WORDS = ("revenue", "paying", "customer", "mrr", "subscriber", "sales")


def money_goals(goals) -> list[str]:
    """The project's open goals that count money or paying customers, as one line each."""
    out = []
    for g in goals or []:
        metric = (g.get("metric") or "").strip()
        if g.get("status", "open") != "open" or not any(w in metric.lower() for w in MONEY_WORDS):
            continue
        target, is_money = g.get("target"), "revenue" in metric.lower() or "mrr" in metric.lower()
        shown = "" if target is None else pounds(target) if is_money else f"{target:g}"
        title = (g.get("title") or "").strip()
        out.append(metric + (f", target {shown}" if shown else "") + (f" ({title})" if title else ""))
    return out


def render(template: str, values: dict) -> str:
    """Fill {{key}} from values; the template's opening comment is dropped. An unknown key is a mistake."""
    text = re.sub(r"\A\s*<!--.*?-->\s*", "", template, flags=re.S)

    def fill(m: re.Match) -> str:
        if m.group(1) not in values:
            raise KeyError(f"the charter template asks for '{m.group(1)}', which sp does not fill")
        return values[m.group(1)]
    return re.sub(r"\{\{(\w+)\}\}", fill, text)


def draft_charter(page: dict, tills: list[dict], every_hours, *, today: str, launched_on: str | None, cadence: str,
                  kill_on: str | None, stage: dict | None = None, envelope: dict | None = None,
                  template: str | None = None) -> str:
    """The charter from the template and what the tracker knows. Nothing is guessed: what is not known says
    "Owner to fill". `stage` is the tracker's classification when it has one; otherwise a site in its first two
    weeks is in the launch kit. `envelope` is the site's launch budget and maximum drawdown when the owner has set them
    (both are 0, spending off, until they do)."""
    p, s = page["project"], page.get("summary") or {}
    slug = p["slug"]
    hosts = [h["host"] if isinstance(h, dict) else h for h in page.get("hosts") or []]
    model = p.get("revenue_model") or ""

    on_sale = "; ".join(f"{t['name']} at {t['price']}" for t in tills if t.get("price"))
    buyer = (f"{TO_FILL} (the tracker: earns by {model or 'a model not chosen yet'}"
             + (f"; on sale: {on_sale}" if on_sale else "") + ")")
    moment = f"{TO_FILL} (the site's own question: \"{p['tagline']}\")" if p.get("tagline") else TO_FILL

    visitors = s.get("visitors_7d")
    seen = "not measured" if visitors is None else f"{visitors:,.0f}"
    if p.get("north_star"):
        target = p.get("north_star_target")
        shown = None if target is None else pounds(target) if "revenue" in p["north_star"].lower() else f"{target:g}"
        aim = f", target {shown}" if shown else ""
        growth = f"{p['north_star']}{aim} (the tracker's north star; visitors in the last 7 days: {seen})"
    else:
        growth = f"{TO_FILL} (visitors in the last 7 days: {seen})"
    took = "not recorded" if s.get("revenue_30d") is None else pounds(s["revenue_30d"])
    goals = money_goals(page.get("goals"))
    money_number = ("; ".join(goals) if goals else TO_FILL) + f" (revenue in the last 30 days: {took})"

    if tills:
        till = "; ".join(f"{t['name']}, {t.get('price') or 'price not shown'}, at {t.get('page') or 'no page recorded'}"
                         for t in tills)
        every = f"every {every_hours:g} hours" if every_hours else "daily"
        seen_last = "; ".join(f"{t['name']}: {len(t.get('checks') or [])} checks, last "
                              f"{t.get('state_word') or t.get('state') or 'not run'} at {t.get('checked_at') or 'never'}"
                              for t in tills)
        till_check = f"The tracker's till monitor walks it {every} without paying ({seen_last})."
    elif model == "ads":
        till = "Ads on the site's pages: there is no payment path to walk."
        till_check = "Ad revenue reaches the tracker through the daily traffic update (`sp revenue` shows it)."
    else:
        till = f"{TO_FILL}: the tracker's till monitor knows no payment path for this site."
        till_check = f"{TO_FILL}: put the path in the till monitor once there is one."

    if stage and stage.get("number") is not None:
        why = f": {stage['why']}" if stage.get("why") else ""
        named = (stage.get("name") or "").lower() or "as the tracker classified it"
        stage_text = f"Stage {stage['number']}, {named}{why}."
    elif launched_on and date.fromisoformat(today) < date.fromisoformat(launched_on) + timedelta(days=LAUNCH_KIT_DAYS):
        until = (date.fromisoformat(launched_on) + timedelta(days=LAUNCH_KIT_DAYS - 1)).isoformat()
        stage_text = (f"Stage 0, launch kit, from {launched_on} to {until}: make the site measured and findable, prove its "
                      f"till, list it where its buyers look, and draft the launch posts for {OWNER_REF}.")
    else:
        stage_text = f"{TO_FILL}."
    stage_text += (f" The tracker re-classifies the stage every day from its own analytics and revenue; {OWNER_REF} can pin "
                   f"one (`sp owner {slug} --stage N`).")

    level = (f"Level 1, propose: the owner reads everything, opens pull requests and proposes actions; {OWNER_REF} merges and "
             "approves. Three changes in a row merged with no harm earn level 2 (ship reversible changes on its own, "
             "each with an automatic undo if a number drops). Any harm sends it back to level 1.")
    if p.get("agent_mode") == "propose":
        level += f" {OWNER_REF} set this project to propose-only, so every change waits for them whatever the level."

    run_budget = ("$3 a week at stages 0 and 1, $8 at stage 2, $15 at stages 3 and 4 (US dollars of model cost)"
                  f". It runs {cadence}.")
    launch_gbp = (envelope or {}).get("launch_budget_gbp") or 0
    drawdown_gbp = (envelope or {}).get("max_drawdown_gbp") or 0
    spending = ("so spending is off" if not (launch_gbp and drawdown_gbp)
                else f"as {OWNER_REF} set them; the portfolio caps apply too (`sp spend` shows the headroom)")
    money_budget = (f"launch budget {pounds(launch_gbp)} and maximum drawdown {pounds(drawdown_gbp)}, {spending}. "
                    f"Only {OWNER_REF} sets them (`sp budget {slug} --launch <gbp> --drawdown <gbp>`, then their approval on the "
                    "Agent page). Every spend is a trial of at most 7 days with a business case: the owner proposes it, "
                    f"{OWNER_REF} approves it, the owner manages it for the week and reviews it.")

    park = f"With no paying customer by then, the owner proposes parking the site; {OWNER_REF} decides."
    if kill_on and launched_on and kill_on == kill_date(launched_on):
        kill = (f"{kill_on}: the launch day ({launched_on}) plus {LAUNCH_KIT_DAYS} days of launch kit and "
                f"{CHANNEL_DAYS} days of the channel. {park}")
    elif kill_on:
        kill = f"{kill_on}. {park}"
    else:
        kill = f"{TO_FILL}: {CHANNEL_DAYS} days after the channel starts. {park}"

    never = (f"- **{TO_FILL}:** what this site must never do (for example a promise its privacy page makes, or a "
             "source's own wording).")

    return render(template if template is not None else TEMPLATE.read_text(), {
        "owner_ref": OWNER_REF,
        "name": p["name"], "drafted_on": today, "url": p.get("url") or (f"https://{hosts[0]}" if hosts else TO_FILL),
        "tracker_url": f"{BASE}/#/p/{slug}", "buyer": buyer, "moment": moment, "growth_number": growth,
        "money_number": money_number, "channel": f"{TO_FILL}: one channel, where the buyer looks at the moment they need it.",
        "tested_against": f"{TO_FILL}: none tested yet. Test three cheaply, then keep the one that works.",
        "till": till, "till_check": till_check, "stage": stage_text, "level": level, "run_budget": run_budget,
        "money_budget": money_budget, "kill_date": kill, "never": never})


def missing_headings(text: str) -> list[str]:
    return [h for h in CHARTER_HEADINGS if not re.search(rf"^## {re.escape(h)}\s*$", text, flags=re.M)]


def place_charter(local_path: str | None, draft: str, slug: str) -> tuple[str, str, str]:
    """Write the draft as GROWTH.md in the project's folder when the tracker knows the folder and it is on this
    machine. Never overwrites and never commits. Returns (what happened, the charter to send, its charter_path)."""
    if not local_path:
        return "the tracker knows no folder for this project, so the charter is on the tracker only", draft, ""
    folder = Path(local_path).expanduser()
    if not folder.is_dir():
        return f"{folder} is not on this machine, so the charter is on the tracker only", draft, ""
    target = folder / CHARTER_FILE
    if target.exists():
        existing = target.read_text(errors="replace")
        if not missing_headings(existing):
            return f"kept the charter already in {target} (unchanged) and sent that", existing, CHARTER_FILE
        return (f"{target} exists and is not a charter, so it was left alone and the draft is on the tracker only",
                draft, "")
    target.write_text(draft)
    return (f"wrote {target}. It is not committed: correct it, commit it in that repository yourself, and send "
            f"changes with `sp owner {slug} --charter {target}`"), draft, CHARTER_FILE


def start_owner(slug: str, launched_on: str) -> None:
    """Give a newly launched project its site owner: level 1, daily for a focus product, a kill date, a charter.
    The stage is left to the tracker, which classifies a site in its first two weeks as stage 0."""
    page = call("GET", f"/api/projects/{slug}")
    p = page["project"]
    if p.get("agent_mode") == "off":
        print(f"no site owner: {slug} has agent_mode off, so the agent leaves it alone")
        return
    try:
        current = (call("GET", f"/api/projects/{slug}/owner").get("owner") or {})
    except Refused as e:
        if not missing_endpoint(e):
            raise
        current = {}
    if current.get("owner_enabled"):
        print(f"{slug} already has a site owner, left as it is (`sp owner {slug}` shows it)")
        return
    tills, every = find_tills(slug)
    cadence, kill_on = cadence_for(p.get("priority")), kill_date(launched_on)
    draft = draft_charter(page, tills, every, today=date.today().isoformat(), launched_on=launched_on,
                          cadence=cadence, kill_on=kill_on, envelope=envelope_of(slug))
    said, charter, charter_path = place_charter(p.get("local_path"), draft, slug)
    print(f"charter: {said}")
    holes = charter.count(TO_FILL)
    if holes:
        print(f"  {holes} place{'s' if holes != 1 else ''} say '{TO_FILL}'")
    body = {"owner_enabled": True, "level": 1, "cadence": cadence, "kill_on": kill_on, "charter_md": charter}
    if charter_path:
        body["charter_path"] = charter_path
    try:
        done = owner_write("PATCH", f"/api/projects/{slug}/owner", body, f"start the site owner of {slug}")
    except Refused as e:
        if not missing_endpoint(e):
            raise
        source = Path(p["local_path"]).expanduser() / CHARTER_FILE if charter_path else f"<file from sp charter {slug}>"
        print(NOT_YET.format(what="site owners", path=f"/api/projects/{slug}/owner") + ". Once it does: "
              f"sp owner {slug} --enable --level 1 --cadence {cadence} --kill-on {kill_on} --charter {source}")
        return
    if done:
        request = done.get("owner_enabled_request")
        if request and not done.get("owner_enabled"):           # an owner costs money: the tracker asks the owner first
            print(f"site owner asked for: level 1 (propose), runs {cadence}, kill date {kill_on}. It waits for {OWNER_REF}: "
                  f"approve action #{request.get('id')} on {BASE}/#/agent. The tracker sets the stage "
                  "(stage 0, launch kit, for the first two weeks).")
            return
        print(f"site owner on: level 1 (propose), runs {cadence}, kill date {kill_on}. The tracker sets the stage "
              "(stage 0, launch kit, for the first two weeks).")


def cmd_charter(a) -> int:
    """Print the charter the tracker would draft now. Writes nothing."""
    page = call("GET", f"/api/projects/{a.slug}")
    p = page["project"]
    stage, kill_on, cadence = None, None, cadence_for(p.get("priority"))
    try:
        owner = call("GET", f"/api/projects/{a.slug}/owner").get("owner") or {}
    except Refused as e:
        if not missing_endpoint(e):
            raise
        owner = {}
    if owner.get("stage") is not None:
        stage = {"number": owner["stage"], "name": owner.get("stage_name") or "", "why": owner.get("stage_why") or ""}
    cadence = owner.get("cadence") or cadence
    launched = p.get("launched_on")
    kill_on = owner.get("kill_on") or (kill_date(launched) if launched else None)
    tills, every = find_tills(a.slug)
    print(draft_charter(page, tills, every, today=date.today().isoformat(), launched_on=launched, cadence=cadence,
                        kill_on=kill_on, stage=stage, envelope=envelope_of(a.slug)), end="")
    return 0


def envelope_of(slug: str) -> dict | None:
    """The site's launch budget and maximum drawdown, when the tracker has a spend ledger."""
    try:
        return call("GET", f"/api/projects/{slug}/spend").get("envelope") or None
    except Refused:
        return None


def read_charter(path: str) -> str:
    f = Path(path).expanduser()
    try:
        text = f.read_text()
    except OSError as e:
        sys.exit(f"cannot read the charter {f}: {e.strerror or e}")
    if "{{" in text:
        sys.exit(f"{f} still has template fields ({{{{...}}}}): draft one with `sp charter SLUG` instead")
    if len(text) > 50_000:
        sys.exit(f"{f} is {len(text):,} characters; a charter is at most 50,000 (short and plain)")
    gaps = missing_headings(text)
    if gaps:
        print(f"note: {f} has no heading for {', '.join(gaps)}; the owner reads the charter by its headings",
              file=sys.stderr)
    return text


def show_owner(slug: str) -> int:
    try:
        b = call("GET", f"/api/projects/{slug}/owner")
    except Refused as e:
        if not missing_endpoint(e):
            raise
        print(NOT_YET.format(what="site owners", path=f"/api/projects/{slug}/owner"))
        return 1
    p, o = b.get("project") or {}, b.get("owner") or {}
    stage, level, charter = b.get("stage") or {}, b.get("level") or {}, b.get("charter") or {}
    print(f"{p.get('name') or slug}  ({slug})  site owner {'on' if o.get('owner_enabled') else 'off'}")
    why = o.get("stage_why") or stage.get("why") or "no reason given"
    print(f"  stage {o.get('stage')} {(o.get('stage_name') or stage.get('name') or '').lower()} "
          f"({o.get('stage_source') or stage.get('source') or 'auto'}): {why}")
    print(f"  level {o.get('level')} {(o.get('level_name') or level.get('name') or '').lower()}; merged in a row with "
          f"no harm: {level.get('merged_streak', o.get('merged_streak'))} of {level.get('promote_after', 3)}")
    for field, request in (("level", o.get("level_request") or level.get("waiting_for_owner")),
                           ("stage", o.get("stage_request") or stage.get("waiting_for_owner"))):
        if request:
            value = request.get("value")
            print(f"  {field}{' ' + str(value) if value is not None else ''} waiting for {OWNER_REF}: action #{request.get('id')}")
    due = "yes" if o.get("due") else f"no ({o['why_not_due']})" if o.get("why_not_due") else "no"
    print(f"  runs {o.get('cadence')}; due now: {due}; last run: {o.get('last_run_at') or 'never'}")
    print(f"  model budget this week: {usd(o.get('spent_week_usd'))} spent of {usd(o.get('weekly_budget_usd'))}, "
          f"{usd(o.get('remaining_usd'))} left")
    days = o.get("days_to_kill")
    print(f"  kill date: {o.get('kill_on') or 'not set'}" + (f" ({days} days)" if days is not None else "")
          + f"   channel: {o.get('channel') or 'not set'}   goal: {o.get('goal_metric') or 'not set'}")
    if charter.get("present") or o.get("charter_present"):
        lines = len((charter.get("markdown") or "").splitlines())
        where = f", {charter['path']} in the repository" if charter.get("path") else ""
        print(f"  charter: on the tracker ({lines} lines){where}")
    else:
        print(f"  charter: none yet (`sp charter {slug} > GROWTH.md`, correct it, then "
              f"`sp owner {slug} --charter GROWTH.md`)")
    e = b.get("experiment")
    print(f"  experiment running: #{e.get('id')} {e.get('title')}, read on {e.get('read_on') or 'not set'}" if e
          else "  experiment running: none")
    funnel = b.get("funnel") or {}
    for window, label in (("last_7_days", "7 days"), ("last_28_days", "28 days")):
        counts = funnel.get(window)
        if isinstance(counts, dict):
            print(f"  funnel, {label}: " + " · ".join(
                f"{step} {'not measured' if counts.get(step) is None else format(counts[step], ',.0f')}"
                for step in ("visit", "signup", "checkout", "paid")))
    spend = b.get("spend")
    if spend:
        env = spend.get("envelope") or {}
        print(f"  real money: launch budget {money(env.get('launch_budget_gbp') or 0)}, maximum drawdown "
              f"{money(env.get('max_drawdown_gbp') or 0)}; "
              + (f"headroom {money(spend.get('headroom_gbp') or 0)}" if spend.get("spending_on")
                 else f"spending off ({spend.get('why_not') or 'no envelope'})"))
    waiting = b.get("waiting_for_owner") or {}
    approvals, tasks = waiting.get("approvals") or [], waiting.get("tasks") or []
    if approvals or tasks:
        print(f"  waiting for {OWNER_REF}: {len(approvals)} approval{'s' if len(approvals) != 1 else ''}, "
              f"{len(tasks)} task{'s' if len(tasks) != 1 else ''}")
        for item in approvals[:5]:
            print(f"    #{item.get('id')} {item.get('title')}")
    print(f"  {BASE}/#/p/{slug}")
    return 0


# The owner changes the tracker holds for the owner (PATCH answers 202 with `{field}_request`), and how to name each.
HELD_FOR_OWNER = {
    "owner_enabled": lambda v: "the site owner",
    "level": lambda v: f"level {v}",
    "stage": lambda v: "unpinning the stage" if v is None else f"stage {v}",
    "kill_on": lambda v: "removing the kill date" if v is None else f"kill date {v}",
}


def cmd_owner(a) -> int:
    changes: dict = {}
    if a.enable or a.disable:
        changes["owner_enabled"] = bool(a.enable)
    if a.stage is not None:
        changes["stage"] = a.stage
    if a.unpin:
        changes["stage"] = None
    if a.level is not None:
        changes["level"] = a.level
    if a.cadence:
        changes["cadence"] = a.cadence
    if a.kill_on is not None:
        changes["kill_on"] = a.kill_on or None
    if a.channel is not None:
        changes["channel"] = a.channel
    if a.goal_metric is not None:
        changes["goal_metric"] = a.goal_metric
    if a.charter:
        changes["charter_md"] = read_charter(a.charter)
    if not changes:
        return show_owner(a.slug)
    try:
        done = owner_write("PATCH", f"/api/projects/{a.slug}/owner", changes, f"change the site owner of {a.slug}")
    except Refused as e:
        if not missing_endpoint(e):
            raise
        print(NOT_YET.format(what="site owners", path=f"/api/projects/{a.slug}/owner"))
        return 1
    if done:
        said, held = [], []
        for k, v in changes.items():
            if k == "charter_md":
                said.append(f"charter sent ({len(v.splitlines())} lines)")
                continue
            request = done.get(f"{k}_request") if k in HELD_FOR_OWNER else None
            if request and request.get("value") == v:               # the tracker holds this one for the owner
                shown = HELD_FOR_OWNER[k](v)
                held.append(f"{shown} waits for {OWNER_REF}: approve action #{request.get('id')} on {BASE}/#/agent")
                continue
            said.append(f"{k} = {'unpinned' if k == 'stage' and v is None else 'none' if v is None else done.get(k, v)}")
        if said:
            print(f"{a.slug}: " + ", ".join(said))
        for line in held:
            print(line)
    return 0


# ---- real money: the owner's envelopes and caps, and what was spent against them ----

def cmd_budget(a) -> int:
    """Ask for a launch budget and maximum drawdown (one project) or the portfolio's two caps. The tracker turns
    the request into an approval action; nothing changes until the owner approves it, unless a project's budget is inside
    the limits the owner delegated (the tracker then approves it at once, as their limit). This never approves anything."""
    project_figures = a.launch is not None or a.drawdown is not None
    portfolio_figures = a.portfolio_drawdown is not None or a.monthly is not None
    if a.slug:
        if portfolio_figures:
            sys.exit("the portfolio caps belong to no project: sp budget --portfolio-drawdown GBP --monthly GBP")
        if not project_figures:
            return cmd_spend(a)
        if a.launch is None or a.drawdown is None:
            sys.exit("give both: sp budget SLUG --launch GBP --drawdown GBP")
        body = {"launch_budget_gbp": a.launch, "max_drawdown_gbp": a.drawdown}
        path = f"/api/projects/{a.slug}/spend/envelope"
        what = f"{a.slug}'s launch budget {pounds(a.launch)} and maximum drawdown {pounds(a.drawdown)}"
    else:
        if project_figures:
            sys.exit("a launch budget and a maximum drawdown are per project: "
                     "sp budget SLUG --launch GBP --drawdown GBP")
        if a.portfolio_drawdown is None or a.monthly is None:
            sys.exit("give both: sp budget --portfolio-drawdown GBP --monthly GBP (or name a project)")
        body = {"portfolio_max_drawdown_gbp": a.portfolio_drawdown, "portfolio_monthly_cap_gbp": a.monthly}
        path = "/api/spend/settings"
        what = f"the portfolio's maximum drawdown {pounds(a.portfolio_drawdown)} and monthly cap {pounds(a.monthly)}"
    if a.note:
        body["note"] = a.note
    try:
        done = owner_write("PUT", path, body, f"ask for {what}")
    except Refused as e:
        if not missing_endpoint(e):
            raise
        print(NOT_YET.format(what="spend ledger", path=path))
        return 1
    if done:
        action = done.get("action") or {}
        print(f"asked for {what}.")
        if done.get("approved_under_limit"):
            print(f"Approved at once under {OWNER_REF}'s delegated limits (action #{action.get('id')}); see {BASE}/#/spend")
        else:
            print(f"Nothing changes until {OWNER_REF} approves action #{action.get('id')} on {BASE}/#/agent")
            if done.get("limit_why"):
                print(f"  outside their limits: {done['limit_why']}")
    return 0


def show_waiting(rows) -> None:
    for r in rows or []:
        print(f"  waiting for {OWNER_REF}: #{r.get('action_id')} {r.get('title')}")


def show_project_spend(s: dict) -> None:
    env = s.get("envelope") or {}
    print(f"{s.get('name') or s.get('project')}  ({s.get('project')})  real money, GBP")
    print(f"  launch budget {money(env.get('launch_budget_gbp') or 0)} · maximum drawdown "
          f"{money(env.get('max_drawdown_gbp') or 0)} · set {env.get('started_at') or 'never'}")
    known = "" if s.get("revenue_known", True) else " (not all of it is known)"
    print(f"  spent {money(s.get('spent_gbp') or 0)} · committed {money(s.get('committed_gbp') or 0)} · revenue since "
          f"the start {money(s.get('revenue_since_gbp') or 0)}{known} · drawdown {money(s.get('drawdown_gbp') or 0)}")
    if s.get("frozen"):
        print(f"  FROZEN since {s.get('frozen_at')}: {s.get('frozen_why')}")
    if s.get("portfolio_frozen"):
        print("  FROZEN: the whole portfolio is frozen")
    print(f"  headroom {money(s.get('headroom_gbp') or 0)}" if s.get("spending_on")
          else f"  spending off: {s.get('why_not') or 'no envelope set'}")
    for i in s.get("items") or []:
        approved = "-" if i.get("approved_gbp") is None else money(i["approved_gbp"])
        dated = i.get("starts_on") or i.get("ends_on")
        window = f"  {i.get('starts_on') or '?'} to {i.get('ends_on') or '?'}" if dated else ""
        print(f"    #{i.get('id')} [{i.get('status')}] {i.get('vendor')}: {i.get('what')}  asked "
              f"{money(i.get('amount_gbp') or 0)}, approved {approved}, spent {money(i.get('actual_gbp') or 0)}{window}")
    show_waiting(s.get("waiting_for_owner"))


def show_portfolio_spend(s: dict) -> None:
    cap, t = s.get("settings") or {}, s.get("totals") or {}
    state = f"FROZEN ({s.get('frozen_why')})" if s.get("frozen") else "on" if s.get("spending_on") else "off"
    print(f"Real money, GBP, {s.get('month') or 'this month'}: spending {state}")
    print(f"  portfolio caps: maximum drawdown {money(cap.get('portfolio_max_drawdown_gbp') or 0)} "
          f"({money(t.get('drawdown_left_gbp') or 0)} left), monthly cap "
          f"{money(cap.get('portfolio_monthly_cap_gbp') or 0)} ({money(t.get('month_left_gbp') or 0)} left)")
    print(f"  spent {money(t.get('actual_gbp') or 0)} ({money(t.get('spent_month_gbp') or 0)} this month) · committed "
          f"{money(t.get('committed_gbp') or 0)} · revenue since the start {money(t.get('revenue_since_gbp') or 0)} · "
          f"drawdown {money(t.get('drawdown_gbp') or 0)}")
    rows = s.get("projects") or []
    if not rows:
        print("  no project has a launch budget or a spend item yet")
    for r in rows:
        extra = (" FROZEN" if r.get("frozen") else "") + (f"  {r['live_items']} live" if r.get("live_items") else "") \
            + (f"  {r['waiting_items']} waiting" if r.get("waiting_items") else "")
        print(f"  {r.get('slug', ''):<24} launch {money(r.get('launch_budget_gbp') or 0):>10}  drawdown cap "
              f"{money(r.get('max_drawdown_gbp') or 0):>10}  spent {money(r.get('actual_gbp') or 0):>9}  drawdown "
              f"{money(r.get('drawdown_gbp') or 0):>9}  headroom {money(r.get('headroom_gbp') or 0):>9}{extra}")
    show_waiting(s.get("waiting_for_owner"))


def show_reviews() -> None:
    """The last trial reviews, when the tracker has them."""
    try:
        found = call("GET", "/api/spend/reviews?limit=10")
    except Refused:
        return
    rows = found.get("reviews") if isinstance(found, dict) else found
    if rows:
        print("Last trial reviews:")
    for r in rows or []:
        spent = r.get("actual_gbp", r.get("spend_gbp"))
        print(f"  {r.get('project') or r.get('site')}: {r.get('vendor') or r.get('platform')}, spent "
              f"{'?' if spent is None else money(spent)}, {r.get('verdict') or 'no verdict'}: "
              f"{r.get('learning') or r.get('learnings') or ''}".rstrip(": "))


def cmd_spend(a) -> int:
    slug = getattr(a, "slug", None)
    path = f"/api/projects/{slug}/spend" if slug else "/api/spend"
    try:
        found = call("GET", path)
    except Refused as e:
        if not missing_endpoint(e):
            raise
        print(NOT_YET.format(what="spend ledger", path=path))
        return 1
    if slug:
        show_project_spend(found)
    else:
        show_portfolio_spend(found)
        show_reviews()
    return 0


def cmd_task(a) -> int:
    body = {"project": a.slug, "title": a.title, "lane": a.lane, "kind": a.kind, "owner": a.owner, "priority": a.priority}
    if a.detail:
        body["detail"] = a.detail
    if a.due:
        body["due"] = a.due
    done = write("POST", "/api/tasks", body, f"task for {a.slug}: {a.title}")
    if done:
        print(f"task #{done['id']} added to {a.slug} [{done['lane']}]")
    return 0


def cmd_done(a) -> int:
    done = write("PATCH", f"/api/tasks/{a.task_id}", {"lane": "done"}, f"task {a.task_id} done")
    if done:
        print(f"task #{done['id']} done: {done['title']}")
    return 0


def cmd_note(a) -> int:
    body = {"project": a.slug, "title": a.title, "body": a.body or "", "kind": "decision" if a.decision else "note"}
    done = write("POST", "/api/notes", body, f"note on {a.slug}: {a.title}")
    if done:
        print(f"note #{done['id']} saved on {a.slug}")
    return 0


def cmd_metric(a) -> int:
    body = {"metric": a.name, "value": a.value, **({"day": a.day} if a.day else {})}
    done = write("POST", f"/api/projects/{a.slug}/metrics", body, f"{a.name} = {a.value} on {a.slug}")
    if done:
        print(f"{a.slug}: {done['metric']} = {done['value']} for {done['day']}")
    return 0


def cmd_status(a, status: str, word: str) -> int:
    if write("PATCH", f"/api/projects/{a.slug}", {"status": status}, f"{word} {a.slug}"):
        print(f"{a.slug} is {word}")
    return 0


def cmd_list(a) -> int:
    rows = call("GET", "/api/overview")["projects"]
    rows = [p for p in rows if (a.status == "all" or (p["status"] != "retired" if a.status == "current" else p["status"] == a.status))
            and (not a.earning or p["revenue_model"] in EARNING)
            and (not a.category or (p.get("category") or "").lower() == a.category.lower())]
    rows.sort(key=lambda p: (-(p["revenue_30d"] or 0), -(p["visitors_7d"] or 0), p["name"].lower()))
    for p in rows:
        visitors = "not measured" if p["measured"] is False and p["visitors_7d"] is None else f"{p['visitors_7d'] or 0:,.0f}"
        print(f"{p['slug']:<28} {('archived' if p['status'] == 'retired' else p['status']):<9} {(p.get('category') or '-'):<28} "
              f"{(p['revenue_model'] or '-'):<14} visitors 7d {visitors:>12}   revenue 30d {money(p['revenue_30d'])}")
    print(f"{len(rows)} projects")
    return 0


def cmd_progress_export(a) -> int:
    exporter = Path(__file__).resolve().parents[3] / "tools" / "public-progress" / "export.py"
    command = [sys.executable, str(exporter), "--config", a.config]
    if a.url:
        command.extend(["--url", a.url])
    return subprocess.run(command).returncode


def cmd_revenue(a) -> int:
    r = call("GET", "/api/revenue")
    amount = r["last_30d"]
    line = "Revenue: nothing recorded yet" if amount is None else f"Revenue, last 30 days to {r['to']}: £{amount:,.2f}"
    if r["target_gbp"] is None:
        print(f"{line}. No monthly target set.")
    else:
        line += f", against a target of £{r['target_gbp']:,.0f} a month"
        if amount is not None:
            line += f" ({r['pct_of_target']}%). Still to find: £{r['gap_gbp']:,.2f} a month"
        print(line + ".")
    for name in r.get("not_connected") or []:
        print(f"  NOT CONNECTED: {name} (its money is missing from every number here)")
    for line in r.get("failing") or []:
        print(f"  NOT ANSWERING: {line}")
    for p in r["projects"]:
        took = "not connected" if p["last_30d"] is None else f"£{p['last_30d']:,.2f}"
        per = f"   £{p['per_1000_visitors']:,.2f} per 1,000 visitors" if p["per_1000_visitors"] else ""
        print(f"  {p['name']:<28} {p['revenue_model']:<14} {took:>14}{per}")
    return 0


# ---- one item live with the owner: `/sideproject work task|action ID` ----

NEEDED = {
    "hands": f"only {OWNER_REF} could physically do it: sign, log in, their phone, hardware",
    "secret": f"a password, token or account approval only {OWNER_REF} may give",
    "judgement": f"a real decision only {OWNER_REF} can make",
    "access": "the agent lacked a tool, permission or standing approval it could be given",
    "agent": "an agent could have done it alone: its brief, rules or parking were wrong",
}
DRIVE_DOWN = ("access", "agent")
OUTCOMES = ("done", "partial", "parked")


def work_file() -> Path:
    """When each item's session started on this Mac, so `end` can count the minutes even when its record is queued."""
    return QUEUE.parent / "work.json"


def started_at() -> dict:
    try:
        found = json.loads(work_file().read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def keep_start(key: str, when: str | None) -> None:
    found = started_at()
    if when is None:
        found.pop(key, None)
    else:
        found[key] = when
    work_file().parent.mkdir(parents=True, exist_ok=True)
    work_file().write_text(json.dumps(found))


def utc_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def minutes_since(stamp: str | None) -> int | None:
    from datetime import datetime, timezone
    try:
        start = datetime.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    spent = (utc_now() - start).total_seconds() / 60
    return max(1, round(spent)) if 0 <= spent <= 720 else None


def clip(text, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def work_brief(b: dict) -> str:
    """The session's opening brief, from GET /api/sessions/brief."""
    kind, ref, it = b.get("kind"), b.get("ref"), b.get("item") or {}
    p = b.get("project") or {}
    lines = [f"# {kind.title()} #{ref}: {it.get('title')}", ""]
    if p:
        lines.append(f"- Project: {p.get('name')} ({p.get('slug')}) · {p.get('status')} · Gaffer mode {p.get('agent_mode')}"
                     + (f" · {p.get('url')}" if p.get("url") else ""))
    else:
        lines.append("- Project: none (portfolio-wide)")
    lines.append(f"- Folder: {b.get('folder')}")
    if kind == "task":
        lines.append(f"- Lane {it.get('lane')} · owner {OWNER_NAME if it.get('owner') == 'owner' else 'Gaffer'} · kind "
                     f"{it.get('kind')} · priority {it.get('priority')}" + (f" · due {it['due']}" if it.get("due") else ""))
    else:
        who = OWNER_NAME if it.get("author") == "owner" else ("Gaffer · " + it["project_name"] if it.get("project_name") else "Gaffer")
        lines.append(f"- {it.get('status')} · risk {it.get('risk')} · kind {it.get('kind')} · by {who}, "
                     f"{str(it.get('created_at') or '')[:10]}" + (f" · run {it['run_id']}" if it.get("run_id") else ""))
    lines.append(f"- Waits on: {b.get('waits_on')}")
    body = it.get("detail")
    if body:
        lines += ["", "## The task" if kind == "task" else "## What Gaffer wrote", "", clip(body, 6000)]
    if it.get("result"):
        lines += ["", "## Result so far", "", clip(it["result"], 2000)]
    request = b.get("owner_request")
    if request:
        lines += ["", f"Owner request: {request.get('field')} -> {request.get('value')}"]
    c = b.get("charter") or {}
    if any(c.get(k) for k in ("buyer", "goal", "channel")):
        lines += ["", f"## The charter{' (' + c['path'] + ')' if c.get('path') else ''}"]
        for k in ("buyer", "goal", "channel"):
            if c.get(k):
                lines += ["", f"**{k.title()}**", c[k]]
    elif p:
        lines += ["", "## The charter", "", "None on the tracker yet."]
    run = b.get("latest_run")
    if run:
        state = "still going" if not run.get("finished_at") else "ok" if run.get("ok") else "failed" if run.get("ok") is False else "finished"
        lines += ["", f"## Gaffer's latest run here (run {run.get('id')}, {str(run.get('started_at') or '')[:16]}, {state})",
                  "", clip(run.get("summary") or "No summary.", 3000)]
    named = (b.get("notes") or []) + (b.get("related_actions") or [])
    if named:
        lines += ["", "## Notes and actions that name it"]
        for n in b.get("notes") or []:
            lines += ["", f"**Note #{n.get('id')}: {n.get('title') or n.get('kind')}** ({str(n.get('created_at'))[:10]})",
                      clip(n.get("body"), 1500)]
        for a in b.get("related_actions") or []:
            lines += ["", f"**Action #{a.get('id')} [{a.get('status')}]: {a.get('title')}** ({str(a.get('created_at'))[:10]})",
                      clip(a.get("result") or a.get("detail"), 1500)]
    earlier = b.get("earlier_sessions") or []
    if earlier:
        lines += ["", "## Earlier sessions on it"]
        for e in earlier:
            minutes = f", {e['minutes']} min" if e.get("minutes") else ""
            lines.append(f"- {str(e.get('at'))[:10]}: needed {e.get('needed')}, {e.get('outcome')}{minutes}: {e.get('note')}"
                         + (f" (fix: {e['fix']})" if e.get("fix") else ""))
    link = b.get("open_in_claude")
    live = b.get("live")
    page = f"{BASE}/#/p/{p['slug']}" if p else f"{BASE}/#/plan"
    log_command = (f"    sp work end {kind} {ref} --needed <{'|'.join(NEEDED)}> "
                   f"--outcome <{'|'.join(OUTCOMES)}> --note \"...\" [--fix \"...\"]")
    if b.get("can_log") is False:
        log_command = "Read-only brief. The session was not logged. Only the operator can log work on this project."
    lines += ["", "## When you finish (always)", "", log_command,
              f"    python3 {Path(__file__).resolve().with_name('item_open.py')} finish {kind} {ref}"
              "      # then: closes this session 20 s later", "",
              f"Tracker: {page}" + ("" if link else " (this item has no Open in Claude Code button now)")]
    if live:
        lines.append(f"This item's session runs in herdr (Remote Control on{': ' + live['remote_url'] if live.get('remote_url') else ''}).")
    return "\n".join(lines)


def cmd_work(a) -> int:
    if a.step == "start":
        return work_start(a.kind, a.ref)
    return work_end(a)


def work_start(kind: str, ref: int) -> int:
    path = f"/api/sessions/brief?kind={kind}&ref={ref}"
    try:
        b = call("GET", path)
    except Refused as e:
        if missing_endpoint(e):
            print(NOT_YET.format(what="session log", path="/api/sessions").replace(
                "the growth-agent build", "the Open in Claude Code build"))
            return 1
        raise
    if b.get("can_log") is not False:
        when = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        write("POST", "/api/sessions", {"event": "started", "kind": kind, "ref": ref, "where": "cli"},
              f"session started on {kind} {ref}")
        keep_start(f"{kind}:{ref}", when)
    print(work_brief(b))
    return 0


def work_end(a) -> int:
    key = f"{a.kind}:{a.ref}"
    body = {"event": "ended", "kind": a.kind, "ref": a.ref, "where": "cli", "needed": a.needed,
            "outcome": a.outcome, "note": a.note}
    if a.fix:
        body["fix"] = a.fix
    if a.fix_owner:
        body["fix_owner"] = a.fix_owner
    minutes = a.minutes if a.minutes is not None else minutes_since(started_at().get(key))
    if minutes is not None:
        body["minutes"] = minutes
    done = write("POST", "/api/sessions", body, f"session ended on {a.kind} {a.ref}")
    keep_start(key, None)
    if not done:
        return 0
    took = f", {done['minutes']} min" if done.get("minutes") else ""
    print(f"recorded: {a.kind} #{a.ref} needed {done.get('needed')} ({NEEDED.get(done.get('needed'), '')}), "
          f"{done.get('outcome')}{took}")
    learning = done.get("learning_task")
    if learning:
        who = OWNER_NAME if learning.get("owner") == "owner" else "Gaffer"
        print(f"session-learning task #{learning.get('id')} for {who}: {learning.get('title')}")
    if a.kind == "task" and a.outcome == "done":
        print(f"the task itself is still open: `sp done {a.ref}` closes it")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("here"); c.add_argument("--path", default="."); c.set_defaults(fn=cmd_here)
    c = sub.add_parser("status"); c.add_argument("slug"); c.set_defaults(fn=lambda a: show(a.slug) or 0)
    c = sub.add_parser("add")
    c.add_argument("--name", required=True); c.add_argument("--slug"); c.add_argument("--path", default=".")
    c.add_argument("--kind", default="site", choices=["product", "site", "game", "api", "oss", "tool", "idea"])
    c.add_argument("--status", default="building", choices=["idea", "building", "live", "paused"])
    c.add_argument("--category"); c.add_argument("--tagline"); c.add_argument("--description"); c.add_argument("--url")
    c.add_argument("--repo"); c.add_argument("--hosting"); c.add_argument("--north-star", dest="north_star")
    c.add_argument("--revenue-model", dest="revenue_model", choices=["ads", "subscriptions", "one-off", "affiliate", "none"])
    c.add_argument("--host", action="append"); c.add_argument("--priority", type=int, choices=[1, 2, 3, 4, 5])
    c.add_argument("--launched-on", dest="launched_on"); c.set_defaults(fn=cmd_add)
    c = sub.add_parser("set"); c.add_argument("slug"); c.add_argument("pairs", nargs="+"); c.set_defaults(fn=cmd_set)
    c = sub.add_parser("host"); c.add_argument("slug"); c.add_argument("action", choices=["add", "rm"]); c.add_argument("host"); c.set_defaults(fn=cmd_host)
    c = sub.add_parser("launch"); c.add_argument("slug"); c.add_argument("--url"); c.add_argument("--day", type=iso_day)
    c.add_argument("--no-owner", dest="no_owner", action="store_true",
                   help="no site owner and no charter (for example a game made for the children)")
    c.set_defaults(fn=cmd_launch)
    c = sub.add_parser("charter"); c.add_argument("slug"); c.set_defaults(fn=cmd_charter)
    c = sub.add_parser("owner"); c.add_argument("slug")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--enable", action="store_true"); g.add_argument("--disable", action="store_true")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--stage", type=int, choices=range(5), help="pin the stage (0-4)")
    g.add_argument("--unpin", action="store_true", help="let the tracker classify the stage again")
    c.add_argument("--level", type=int, choices=[1, 2], help=f"2 waits for {OWNER_REF}'s approval unless the promotion rule is met")
    c.add_argument("--cadence", choices=["daily", "weekly"])
    c.add_argument("--kill-on", dest="kill_on", type=day_or_none, help="YYYY-MM-DD, or none")
    c.add_argument("--charter", help="a charter file (GROWTH.md) to send")
    c.add_argument("--channel"); c.add_argument("--goal-metric", dest="goal_metric")
    c.set_defaults(fn=cmd_owner)
    c = sub.add_parser("budget", help=f"{OWNER_REF} only: ask for a launch budget and maximum drawdown, or the portfolio caps")
    c.add_argument("slug", nargs="?")
    c.add_argument("--launch", type=gbp_amount); c.add_argument("--drawdown", type=gbp_amount)
    c.add_argument("--portfolio-drawdown", dest="portfolio_drawdown", type=gbp_amount)
    c.add_argument("--monthly", type=gbp_amount); c.add_argument("--note"); c.set_defaults(fn=cmd_budget)
    c = sub.add_parser("spend"); c.add_argument("slug", nargs="?"); c.set_defaults(fn=cmd_spend)
    c = sub.add_parser("task"); c.add_argument("slug"); c.add_argument("title"); c.add_argument("--detail")
    c.add_argument("--lane", default="next", choices=["now", "next", "later"]); c.add_argument("--kind", default="build", choices=["build", "growth", "ops", "fix"])
    c.add_argument("--owner", default="owner", choices=["owner", "agent"]); c.add_argument("--priority", type=int, default=3); c.add_argument("--due"); c.set_defaults(fn=cmd_task)
    c = sub.add_parser("done"); c.add_argument("task_id", type=int); c.set_defaults(fn=cmd_done)
    c = sub.add_parser("note"); c.add_argument("slug"); c.add_argument("title"); c.add_argument("--body"); c.add_argument("--decision", action="store_true"); c.set_defaults(fn=cmd_note)
    c = sub.add_parser("metric"); c.add_argument("slug"); c.add_argument("name"); c.add_argument("value", type=float); c.add_argument("--day"); c.set_defaults(fn=cmd_metric)
    c = sub.add_parser("archive"); c.add_argument("slug"); c.set_defaults(fn=lambda a: cmd_status(a, "retired", "archived"))
    c = sub.add_parser("restore"); c.add_argument("slug"); c.set_defaults(fn=lambda a: cmd_status(a, "paused", "restored as paused"))
    c = sub.add_parser("list"); c.add_argument("--earning", action="store_true"); c.add_argument("--category")
    c.add_argument("--status", default="current"); c.set_defaults(fn=cmd_list)
    c = sub.add_parser("revenue"); c.set_defaults(fn=cmd_revenue)
    c = sub.add_parser("progress-export", help="publish a static revenue progress page")
    c.add_argument("--config", default="public-progress.json")
    c.add_argument("--url", help="override the tracker base URL")
    c.set_defaults(fn=cmd_progress_export)
    c = sub.add_parser("flush"); c.set_defaults(fn=lambda a: (flush(quiet=False), 0)[1])
    c = sub.add_parser("work", help=f"one task or action live with {OWNER_REF}: start prints its brief, end records the session")
    steps = c.add_subparsers(dest="step", required=True)
    w = steps.add_parser("start"); w.add_argument("kind", choices=["task", "action"]); w.add_argument("ref", type=int)
    w.set_defaults(fn=cmd_work)
    w = steps.add_parser("end"); w.add_argument("kind", choices=["task", "action"]); w.add_argument("ref", type=int)
    w.add_argument("--needed", required=True, choices=list(NEEDED))
    w.add_argument("--outcome", required=True, choices=list(OUTCOMES))
    w.add_argument("--note", required=True); w.add_argument("--fix", default="")
    w.add_argument("--fix-owner", dest="fix_owner", choices=["owner", "agent"],
                   help="who the session-learning task is for (worked out from the fix when left out)")
    w.add_argument("--minutes", type=int, help="worked out from `sp work start` when left out")
    w.set_defaults(fn=cmd_work)
    a = ap.parse_args(argv)
    if a.cmd == "work" and a.step == "end" and a.needed in DRIVE_DOWN and not a.fix.strip():
        ap.error(f"--needed {a.needed} needs --fix: what would let an agent do it next time")
    if a.cmd == "work" and a.ref < 1:
        ap.error("the id is a positive number")
    try:
        if a.cmd not in ("flush", "progress-export"):
            flush(quiet=False)
        return a.fn(a) or 0
    except Unreachable as e:
        print(f"{e}", file=sys.stderr)
        return 2
    except Refused as e:
        print(f"the site said no ({e.status}): {e.detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
