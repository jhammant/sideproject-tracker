"""Delegated approval limits set by the operator.

The operator sets these limits using their approval key. A request inside them is approved by the tracker itself, through the same code path as their own
Approve button (logic/approvals.py, then the same effects), recorded with approver `limit` and the note "approved
under the owner's limit set <date>", and posted to Discord once as Gaffer · <Site>. A request outside those limits waits for the operator, with a line explaining which limit it exceeds.

What may be approved under the limits, and nothing else:
- an envelope request (a site's launch budget and maximum drawdown): inside when both figures are at most
  `site_budget_max_gbp`, every site's launch budgets together after it are at most `site_budgets_total_max_gbp` and
  at most the portfolio's maximum drawdown, and approving it would not lift a freeze or accept a change in what sends
  revenue to the site (an envelope approval does both, and both stay the owner's);
- an owner-enable request: inside when the site's stage is at most `owner_enable_max_stage` and the owner would come
  back at level 1 (an owner switched off keeps its level, and level 2 is only ever the owner's);
- a spend trial: inside when its total is at most `trial_max_gbp` and it passes every rule an approval must pass
  (its business case, the headroom, one open trial per site, the freeze, its window).
Never: anything else (the portfolio caps, these limits, resuming an item, marking a trial live, level 2, a higher
stage, a later kill date); anything on a project where Gaffer may only propose (agent_mode 'propose' or 'off'); an
owner for a project that is not live or being built; anything after `expires_on`; anything while SP_OWNER_KEY is not
configured.

Who filed a request does not matter: the owner's own (the console, or `sp budget` / `sp owner --enable` run for them) is
judged exactly like Gaffer's. The `author` a caller sends
proves nothing (the tracker has no login). A console request approved here answers `approved_under_limit` (or, for
an owner, 200 with the owner on), and the console then does not approve it again. The agent-mode and project-status
checks read the project as it stands; those settings are not locked (any caller can change them), so they are a
guide, and the money figures and the owner's key are the lock.

When: a request is checked once when it is made, and every request waiting is checked once more each time the owner sets
or raises the limits (the sweep, at the next settle). A request made while the limits were not in force is checked
the first time they are. Setting or raising a limit takes the owner's key, exactly like the portfolio caps (an approval
action of kind `spend`). Lowering, an earlier expiry, or clearing them needs no key and sweeps nothing: it can only
approve less.
"""
import sqlite3

from .. import config, db
from . import approvals, identity, notify, owner, owner_playbook as playbook, spend, spend_case
from .util import get_setting, insert, parse_day, set_setting

SETTING = "spend_limits"
FIGURES = ("site_budget_max_gbp", "site_budgets_total_max_gbp", "trial_max_gbp")
FIELDS = (*FIGURES, "owner_enable_max_stage", "expires_on")
# What the console's form offers before the owner has set anything. Nothing is delegated until they set them themselves.
DEFAULTS = {"site_budget_max_gbp": 60.0, "site_budgets_total_max_gbp": 200.0, "trial_max_gbp": 25.0,
            "owner_enable_max_stage": 1, "expires_on": "2027-01-31"}
APPROVER = "limit"
KINDS = ("envelope", "owner", "trial")
NEVER = ("the portfolio caps", "these limits", "resuming a paused trial", "marking a trial live",
         "level 2 (an owner that would come back at level 2 included)", "a higher stage", "a later kill date",
         "lifting a freeze", "anything on a project whose agent mode is 'propose' or 'off' when it is checked",
         "anything after the limits expire", "anything while SP_OWNER_KEY is not configured")
# Said wherever the agent-mode check is described: it reads a setting that is not locked.
MODE_GUIDE = ("The agent-mode and project-status checks read each project as it stands, and those settings are not "
              "locked (the tracker has no login), so they are a guide; the figures and your key are the lock.")
LABELS = {
    "site_budget_max_gbp": "a site's launch budget and maximum drawdown, each at most",
    "site_budgets_total_max_gbp": "every site's launch budgets together, at most",
    "trial_max_gbp": "a spend trial's total, at most",
    "owner_enable_max_stage": "an owner for a site at stage, at most",
    "expires_on": "until",
}
EDITED = "its request was changed after the tracker wrote it"
ROUNDS = 500                         # the most requests one sweep checks (each check writes a row, so it ends)
PENNY = spend.PENNY
gbp = spend.gbp


# ---- the record ----

def clean(values: dict | None) -> dict:
    """The five limits in their stored form: figures in pounds (0 = not delegated), the stage 0-4 or None (no
    owners), the expiry day or None."""
    values = values if isinstance(values, dict) else {}

    def figure(key: str) -> float:
        value = values.get(key)
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        return round(float(value), 2) if ok else 0.0

    stage = values.get("owner_enable_max_stage")
    stage = stage if isinstance(stage, int) and not isinstance(stage, bool) and 0 <= stage <= 4 else None
    expires = values.get("expires_on")
    return {**{key: figure(key) for key in FIGURES}, "owner_enable_max_stage": stage,
            "expires_on": expires[:10] if parse_day(expires) else None}


def stored(conn: sqlite3.Connection) -> dict:
    """The limits as saved, with when and how they were last changed. `version` counts the times the owner set them."""
    saved = get_setting(conn, SETTING, {}) or {}
    saved = saved if isinstance(saved, dict) else {}
    found = saved.get("limits")
    return {"limits": clean(found) if isinstance(found, dict) else None, "version": int(saved.get("version") or 0),
            "set_at": saved.get("set_at"), "action_id": saved.get("action_id"),
            "narrowed_at": saved.get("narrowed_at"), "cleared_at": saved.get("cleared_at"),
            "changed_by": saved.get("changed_by")}


def delegates(limits: dict | None) -> bool:
    """Does this set of limits let anything through at all?"""
    return bool(limits) and (any(limits[key] > 0 for key in FIGURES) or limits["owner_enable_max_stage"] is not None)


def in_force(state: dict, today: str) -> dict | None:
    """The limits as set, unless they have expired or delegate nothing (None then)."""
    found = state["limits"]
    if not delegates(found) or not found["expires_on"] or today > found["expires_on"]:
        return None
    return found


def active(conn: sqlite3.Connection, today: str | None = None) -> tuple[dict | None, str]:
    """(the limits, '') when a request inside them may be approved now; (None, why not) otherwise."""
    today = today or db.today()
    state = stored(conn)
    found = state["limits"]
    if not delegates(found):
        return None, f"no limits are set, so everything waits for {config.OWNER_REF}"
    if not found["expires_on"] or today > found["expires_on"]:
        return None, (f"{config.OWNER_REF}'s limits expired on {found['expires_on']}, so everything waits for them until they set "
                      "them again")
    if not config.OWNER_KEY:
        return None, (f"{config.OWNER_REF}'s approval key (SP_OWNER_KEY) is not configured on the server, so nothing is approved "
                      "under their limits")
    if not state["set_at"]:
        return None, f"{config.OWNER_REF} has not set these limits themselves, so everything waits for them"
    return found, ""


def summary(limits: dict | None) -> str:
    """'sites up to £60.00 each, £200.00 in all; trials up to £25.00; owners up to stage 1; until 2027-01-31'"""
    if not delegates(limits):
        return "nothing delegated"
    parts = []
    if limits["site_budget_max_gbp"] > 0:
        parts.append(f"site budgets up to {gbp(limits['site_budget_max_gbp'])} each, "
                     f"{gbp(limits['site_budgets_total_max_gbp'])} in all")
    if limits["trial_max_gbp"] > 0:
        parts.append(f"trials up to {gbp(limits['trial_max_gbp'])}")
    if limits["owner_enable_max_stage"] is not None:
        parts.append(f"owners up to stage {limits['owner_enable_max_stage']}")
    return "; ".join(parts) + f"; until {limits['expires_on']}"


def save(conn: sqlite3.Connection, state: dict, **changes) -> None:
    record = {key: state[key] for key in ("limits", "version", "set_at", "action_id", "narrowed_at", "cleared_at",
                                          "changed_by")}
    set_setting(conn, SETTING, {**record, **changes})


# ---- setting, narrowing, clearing ----

def raised(new: dict, now: dict | None) -> list[str]:
    """The limits `new` widens compared with the limits in force (`now`, None when there are none): each needs the owner's
    key. A later expiry widens only when the new limits delegate something."""
    if not delegates(new):
        return []
    base = now or {**{key: 0.0 for key in FIGURES}, "owner_enable_max_stage": None, "expires_on": None}
    out = [key for key in FIGURES if new[key] > base[key] + PENNY]
    stage, before = new["owner_enable_max_stage"], base["owner_enable_max_stage"]
    if stage is not None and (before is None or stage > before):
        out.append("owner_enable_max_stage")
    if not base["expires_on"] or (new["expires_on"] or "") > base["expires_on"]:
        out.append("expires_on")
    return out


def stage_words(stage: int | None) -> str:
    if stage is None:
        return "no owners"
    return f"stage {stage} ({playbook.STAGES[stage]['name']}), up to ${playbook.BUDGET_USD[stage]:,.0f} a week"


def shown_value(key: str, limits: dict | None) -> str:
    if not limits:
        return "nothing" if key != "expires_on" else "none"
    value = limits[key]
    if key == "owner_enable_max_stage":
        return stage_words(value)
    if key == "expires_on":
        return value or "none"
    return gbp(value) if value > 0 else "£0 (not delegated)"


def request_text(conn: sqlite3.Connection, new: dict, now: dict | None, note: str) -> tuple[str, str]:
    """The approval action's title and detail: what the owner is approving, line by line, before and after."""
    title = f"Let Gaffer's requests inside these limits be approved without you: {summary(new)}"
    rows = "\n".join(f"| {LABELS[key][0].upper() + LABELS[key][1:]} | {shown_value(key, now)} | {shown_value(key, new)} |"
                     for key in FIELDS)
    caps = spend.settings(conn)
    detail = "\n\n".join(line for line in (
        "**What this delegates.** A request Gaffer makes that is inside every limit below is approved by the tracker "
        "itself, at once, through the same step as your own Approve button, and posted to Discord (\"approved under "
        "your limit\"). Anything outside waits for you as now, with a line saying which limit it exceeds.",
        "| Limit | Now | Once approved |\n|---|---|---|\n" + rows,
        "**What each covers.** A site's budget request is inside when both its figures fit the per-site limit and "
        "every site's launch budgets together stay within the limit for all sites and within the portfolio's maximum "
        f"drawdown ({gbp(caps['portfolio_max_drawdown_gbp'])} now). A trial is inside when its total fits and it "
        "still passes every other rule (its business case, the headroom, one trial per site, the freeze, its 7-day "
        "window). An owner is inside when the site's stage fits and it would come back at level 1. Who asked does "
        "not matter: a request you or the coordinator filed is judged the same way as Gaffer's.",
        f"**Never delegated:** {', '.join(NEVER)}. {MODE_GUIDE}",
        "Every request waiting now is checked against these once, when you approve. Lowering or clearing the limits "
        "never needs your key.",
        f"**Why:** {note}" if note else "",
    ) if line)
    return notify.clip(title, 300), detail


def ask(conn: sqlite3.Connection, values: dict, author: str, note: str = "", run_id: int | None = None,
        today: str | None = None) -> dict:
    """PUT /api/spend/limits. Narrower than (or the same as) the limits in force: applied at once, no key needed
    ({"applied": True, "alerts"}). Wider anywhere: an approval action for the owner, exactly like the portfolio caps
    ({"applied": False, "change", "action", "raised"}): 409 while SP_OWNER_KEY is not configured (the money lock), and
    approving it needs their key."""
    today = today or db.today()
    new = clean(values)
    state = stored(conn)
    now = in_force(state, today)
    up = raised(new, now)
    if not up:
        return {"applied": True, "alerts": narrow(conn, state, new, author, today)}
    spend.money_lock({key: 1.0 for key in up})
    title, detail = request_text(conn, new, now, note)
    made = spend.ask_owner(conn, None, title, detail, author, run_id)
    spend.supersede(conn, "limits", None, made["id"])
    change = spend.record_change(conn, "limits", None, None, new, made, author)
    return {"applied": False, "raised": up, "change": change, "action": made}


def apply(conn: sqlite3.Connection, asked: dict, decided: str, action_id: int | None) -> tuple[str, str]:
    """the owner approved the limits (logic/spend.py, `apply_change`, which has checked their key is still configured): they
    are in force from now, and every request waiting is checked against them once at the end of this settle."""
    state = stored(conn)
    new = clean(asked)
    save(conn, state, limits=new, version=state["version"] + 1, set_at=decided, action_id=action_id,
         narrowed_at=None, cleared_at=None, changed_by="owner")
    outcome = (f"set when {config.OWNER_REF} approved it ({decided}): {summary(new)}. Every request waiting for them is checked "
               "against them once now.")
    alert = (f"**Limits for Gaffer set** · {summary(new)}. Requests inside them are approved without you from now; "
             f"anything outside waits for you. Not you? Clear them on the Spend page.\n{notify.SITE_URL}/#/spend")
    return outcome, alert


def drop_waiting(conn: sqlite3.Connection, why: str) -> None:
    """A narrower set (or none) replaces a wider one still waiting for the owner: approving that later would undo it."""
    for change in db.rows(conn, "SELECT * FROM spend_changes WHERE kind = 'limits' AND state = 'waiting'"):
        spend.close_change(conn, change["id"], "dropped", f"Not applied: {why}.")
        spend.void_action(conn, change["action_id"], why)


def log_change(conn: sqlite3.Connection, title: str, detail: str, author: str) -> None:
    """A finished action in the log, so the owner sees who narrowed or cleared their limits."""
    now = db.now()
    insert(conn, "actions", {"project_id": None, "title": title, "kind": "ops", "risk": "auto", "status": "done",
                             "detail": detail, "author": author, "created_at": now, "done_at": now})


def recheck_reasons(conn: sqlite3.Connection, today: str) -> None:
    """After narrowing: the reason each waiting request shows ("Outside your limits: ...") was worked out against the
    wider limits, so work it out again against the narrower ones. Approves nothing (narrowing never sweeps); a request
    that happens to fit now keeps the reason it was last refused for."""
    limits, _ = active(conn, today)
    if limits is None:
        return
    version = stored(conn)["version"]
    for cand in candidates(conn):
        found = db.row(conn, "SELECT version, inside FROM limit_checks WHERE action_id = ?", (cand["action_id"],))
        if not found or found["version"] != version or found["inside"]:
            continue
        why = reasons(conn, cand, limits, today)
        if why:
            conn.execute("UPDATE limit_checks SET why = ?, checked_at = ? WHERE action_id = ?",
                         ("; ".join(why), db.now(), cand["action_id"]))


def narrow(conn: sqlite3.Connection, state: dict, new: dict, author: str, today: str | None = None) -> list[str]:
    """Lower one or more limits, or bring the expiry forward: anyone, at once, no key. Sweeps nothing."""
    before = state["limits"]
    if before == new:
        return []
    save(conn, state, limits=new, narrowed_at=db.now(), changed_by=author)
    recheck_reasons(conn, today or db.today())
    drop_waiting(conn, "the limits were narrowed instead, so a wider set waiting for approval no longer holds")
    who = identity.author_name(author)
    lines = "\n".join(f"- {LABELS[key]}: {shown_value(key, before)} -> {shown_value(key, new)}" for key in FIELDS
                      if (before or {}).get(key) != new[key])
    log_change(conn, f"Limits for Gaffer narrowed by {who}", f"Narrowed by {who}:\n\n{lines}", author)
    return [notify.clip(f"**Limits for Gaffer narrowed** by {who} · now {summary(new)}.\n{notify.SITE_URL}/#/spend",
                        notify.LIMIT)]


def clear(conn: sqlite3.Connection, author: str) -> list[str]:
    """DELETE /api/spend/limits: nothing is approved under limits any more (anyone, no key). Returns the alerts."""
    state = stored(conn)
    waiting = db.row(conn, "SELECT 1 AS yes FROM spend_changes WHERE kind = 'limits' AND state = 'waiting' LIMIT 1")
    if state["limits"] is None and not waiting:
        return []
    save(conn, state, limits=None, cleared_at=db.now(), changed_by=author)
    drop_waiting(conn, "the limits were cleared")
    who = identity.author_name(author)
    log_change(conn, f"Limits for Gaffer cleared by {who}",
               f"Cleared by {who} (they were: {summary(state['limits'])}). Everything waits for {config.OWNER_REF} again.", author)
    return [notify.clip(f"**Limits for Gaffer cleared** by {who} · everything waits for your approval again.\n"
                        f"{notify.SITE_URL}/#/spend", notify.LIMIT)]


# ---- the requests ----

def candidates(conn: sqlite3.Connection) -> list[dict]:
    """Every request waiting for the owner that could be approved under the limits, oldest first: {"kind", "ref",
    "action_id", "project_id", "author", "title", "created_at"}. `ref` is the spend change (envelope), the owner
    request's action (owner) or the spend item (trial)."""
    found = []
    for row in db.rows(conn, """SELECT s.id AS ref, s.project_id, s.action_id, a.author, a.title, a.created_at
                                FROM spend_changes s JOIN actions a ON a.id = s.action_id
                                WHERE s.kind = 'envelope' AND s.state = 'waiting' AND a.status = 'proposed'"""):
        found.append({**row, "kind": "envelope"})
    for row in db.rows(conn, """SELECT r.action_id AS ref, r.project_id, r.action_id, a.author, a.title, a.created_at
                                FROM owner_requests r JOIN actions a ON a.id = r.action_id
                                WHERE r.field = 'owner_enabled' AND a.status = 'proposed'"""):
        found.append({**row, "kind": "owner"})
    for row in db.rows(conn, """SELECT i.id AS ref, i.project_id, i.action_id, a.author, a.title, a.created_at
                                FROM spend_items i JOIN actions a ON a.id = i.action_id
                                WHERE i.approved_gbp IS NULL AND i.rejected_at IS NULL AND i.state = 'open'
                                  AND a.status = 'proposed'"""):
        found.append({**row, "kind": "trial"})
    return sorted(found, key=lambda c: c["action_id"])


def unchecked(conn: sqlite3.Connection, version: int) -> list[dict]:
    """The waiting requests not yet checked against this setting of the limits."""
    seen = {r["action_id"]: r["version"] for r in db.rows(conn, "SELECT action_id, version FROM limit_checks")}
    return [c for c in candidates(conn) if seen.get(c["action_id"], -1) < version]


def project_name(conn: sqlite3.Connection, project_id: int | None) -> str:
    found = db.row(conn, "SELECT name FROM projects WHERE id = ?", (project_id,)) if project_id else None
    return found["name"] if found else ""


def launch_total(conn: sqlite3.Connection, project_id: int | None = None, launch: float = 0.0) -> float:
    """Every site's launch budget together, with this project's replaced by `launch` (when a project is given)."""
    others = conn.execute("SELECT COALESCE(SUM(launch_budget_gbp), 0) FROM spend_envelopes WHERE project_id IS NOT ?",
                          (project_id,)).fetchone()[0]
    return spend.pounds(others + (launch if project_id is not None else 0.0))


def envelope_reasons(conn: sqlite3.Connection, cand: dict, limits: dict, today: str) -> list[str]:
    change = db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (cand["ref"],))
    if spend.request_state(conn, change["action_id"], change["asked"]) != "waiting":
        return [EDITED]
    asked = spend.loaded(change["payload"], {})
    launch, drawdown = spend.pounds(asked.get("launch_budget_gbp")), spend.pounds(asked.get("max_drawdown_gbp"))
    cap, all_cap = limits["site_budget_max_gbp"], limits["site_budgets_total_max_gbp"]
    name = project_name(conn, change["project_id"])
    out = []
    if cap <= 0:
        out.append("you have not delegated site budgets (your per-site limit is £0)")
    else:
        if launch > cap + PENNY:
            out.append(f"its launch budget of {gbp(launch)} is above your per-site limit of {gbp(cap)}")
        if drawdown > cap + PENNY:
            out.append(f"its maximum drawdown of {gbp(drawdown)} is above your per-site limit of {gbp(cap)}")
    total = launch_total(conn, change["project_id"], launch)
    if total > all_cap + PENNY:
        out.append(f"every site's launch budgets together would come to {gbp(total)}, above your limit of "
                   f"{gbp(all_cap)} for all sites")
    portfolio = spend.settings(conn)["portfolio_max_drawdown_gbp"]
    if total > portfolio + PENNY:
        out.append(f"every site's launch budgets together would come to {gbp(total)}, above the portfolio's maximum "
                   f"drawdown of {gbp(portfolio)}")
    env = spend.envelope(conn, change["project_id"])
    if env["frozen_at"]:
        out.append(f"spending on {name} is frozen ({env['frozen_why']}), and only {config.OWNER_REF} lifts a freeze")
    if spend.portfolio_freeze(conn):
        out.append(f"spending is frozen across the portfolio, and only {config.OWNER_REF} lifts that")
    if env["started_at"]:
        added = spend.attribution_added(env.get("attribution") or "", spend.attribution(conn, change["project_id"]))
        if added:
            out.append(f"what sends revenue to {name} changed since {config.OWNER_REF} last set its budget ({', '.join(added)}), and "
                       "only they accept that")
    return out


def owner_reasons(conn: sqlite3.Connection, cand: dict, limits: dict, today: str) -> list[str]:
    request = db.row(conn, "SELECT * FROM owner_requests WHERE action_id = ?", (cand["ref"],))
    action = db.row(conn, "SELECT title, detail FROM actions WHERE id = ?", (cand["action_id"],))
    if request["asked"] != owner.asked_text(action["title"], action["detail"]):
        return [EDITED]
    most = limits["owner_enable_max_stage"]
    if most is None:
        return ["you have not delegated owners"]
    found = owner.settings(conn, request["project_id"])
    name, stage = project_name(conn, request["project_id"]), found["stage"]
    out = []
    if stage > most:
        out.append(f"{name} is at stage {stage} ({playbook.STAGES[stage]['name']}), above your owner limit of "
                   f"stage {most}")
    if found["level"] > 1:       # switching an owner off keeps its level: turning it on again would restore level 2
        out.append(f"{name}'s owner would come back at level {found['level']}, and only {config.OWNER_REF} gives level 2")
    return out


def trial_reasons(conn: sqlite3.Connection, cand: dict, limits: dict, today: str) -> list[str]:
    found = spend.item(conn, cand["ref"])
    if spend.request_state(conn, found["action_id"], found["asked"]) != "waiting":
        return [EDITED]
    out = []
    cap = limits["trial_max_gbp"]
    if cap <= 0:
        out.append("you have not delegated trials (your trial limit is £0)")
    elif found["amount_gbp"] > cap + PENNY:
        out.append(f"its total of {gbp(found['amount_gbp'])} is above your trial limit of {gbp(cap)}")
    if spend.status(found) != "proposed":
        out.append(f"it is {spend.status(found).replace('_', ' ')}")
    if not spend.loaded(found.get("business_case"), {}) or not found.get("hypothesis"):
        out.append("it has no complete business case")
    book = spend.ledger(conn, today)
    row = book["projects"].get(found["project_id"]) or spend.empty_row(
        conn, {"id": found["project_id"], "slug": found["project"], "name": found["project_name"]}, today)
    room = spend.headroom(book, row)
    short = [key for key, value in room["terms"].items() if value < -PENNY]
    if room["why"]:
        out.append(room["why"])
    elif short:
        out.append(f"it no longer fits under {spend.CAP_NAMES[short[0]]} ({spend.limit_detail(book, row, short[0])})")
    other = spend.open_trial(conn, found["project_id"], exclude=found["id"])
    if other:
        out.append(f"trial #{other['id']} on this site is still open: one trial per site at a time")
    if found["ends_on"] and today > found["ends_on"]:
        out.append(f"its window ended on {found['ends_on']}")
    elif found["starts_on"] and found["ends_on"] and spend_case.window_days(
            found["starts_on"], found["ends_on"]) > spend_case.MAX_DAYS:
        out.append(f"its window is longer than {spend_case.MAX_DAYS} days")
    return out


REASONS = {"envelope": envelope_reasons, "owner": owner_reasons, "trial": trial_reasons}


def project_reasons(conn: sqlite3.Connection, cand: dict) -> list[str]:
    """A project where the owner keeps Gaffer on a shorter lead is never approved for them: agent_mode 'propose' (every
    change waits for them) or 'off'; and an owner only for a project that is live or being built."""
    found = db.row(conn, "SELECT name, status, agent_mode FROM projects WHERE id = ?", (cand["project_id"],))
    if not found:
        return []
    out = []
    if found["agent_mode"] != "auto":
        out.append(f"Gaffer may only propose on {found['name']} (its agent mode is '{found['agent_mode']}'), so "
                   f"everything there waits for {config.OWNER_REF}")
    if cand["kind"] == "owner" and found["status"] not in owner.WORKABLE:
        out.append(f"{found['name']} is {found['status']}, and an owner works only on a live site or one being built")
    return out


def reasons(conn: sqlite3.Connection, cand: dict, limits: dict, today: str) -> list[str]:
    """Every limit or rule the request does not fit ([] when it is inside), whoever filed it."""
    return project_reasons(conn, cand) + REASONS[cand["kind"]](conn, cand, limits, today)


def inside_text(conn: sqlite3.Connection, cand: dict, limits: dict) -> str:
    """Why it is inside, in figures: what the approval note and the Discord line say."""
    if cand["kind"] == "trial":
        found = spend.item(conn, cand["ref"])
        return f"{gbp(found['amount_gbp'])}, within your trial limit of {gbp(limits['trial_max_gbp'])}"
    if cand["kind"] == "envelope":
        change = db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (cand["ref"],))
        asked = spend.loaded(change["payload"], {})
        launch = spend.pounds(asked.get("launch_budget_gbp"))
        total = launch_total(conn, change["project_id"], launch)
        return (f"launch budget {gbp(launch)} and maximum drawdown {gbp(asked.get('max_drawdown_gbp'))}, within your "
                f"per-site limit of {gbp(limits['site_budget_max_gbp'])}; every site's launch budgets together "
                f"{gbp(total)} of {gbp(limits['site_budgets_total_max_gbp'])}")
    stage = owner.settings(conn, cand["project_id"])["stage"]
    return f"stage {stage}, within your owner limit of stage {limits['owner_enable_max_stage']}"


def took_effect(conn: sqlite3.Connection, cand: dict) -> bool:
    """Did the approval change what it asked for (it can still fail, e.g. if the key went in between)?"""
    if cand["kind"] == "trial":
        return spend.item(conn, cand["ref"])["approved_gbp"] is not None
    if cand["kind"] == "envelope":
        return db.row(conn, "SELECT state FROM spend_changes WHERE id = ?", (cand["ref"],))["state"] == "applied"
    found = db.row(conn, "SELECT status FROM actions WHERE id = ?", (cand["action_id"],))
    return bool(found) and found["status"] == "done"


def approve(conn: sqlite3.Connection, cand: dict, state: dict, limits: dict, today: str) -> list[str]:
    """Approve a request inside the limits: the owner's own code path (logic/approvals.py) with approver `limit`, then the
    same effect their approval has (the spend module's, or the owner module's inside `decide`). Returns the alerts: the
    one Discord line for it ("Gaffer · <Site>: approved under your limit: ..."), then any that followed from it."""
    why = inside_text(conn, cand, limits)
    note = f"approved under {config.OWNER_REF}'s limit set {(state['set_at'] or '')[:10]} ({why})"
    decided = approvals.decide(conn, cand["action_id"], "approve", note, APPROVER)
    follow: list[str] = []
    if cand["kind"] == "trial":
        follow += spend.bind_item(conn, spend.item(conn, cand["ref"]), decided["decided_at"], today)
    elif cand["kind"] == "envelope":
        change = db.row(conn, "SELECT * FROM spend_changes WHERE id = ?", (cand["ref"],))
        follow += spend.apply_change(conn, change, decided["decided_at"], today)
        follow += spend.promote_waiting(conn, today)      # the budget it set may make room for a waiting proposal
    if not took_effect(conn, cand):
        return follow                                     # its own alert says why nothing changed
    site = project_name(conn, cand["project_id"])
    head = f"**{identity.for_site(site)}: approved under your limit:** {notify.clip(decided['title'], 300)}"
    tail = f"{notify.SITE_URL}/#/spend"
    line = notify.clip(f"{head}. {why[:1].upper()}{why[1:]}. Clear the limits on the Spend page to stop this.",
                       notify.LIMIT - len(tail) - 1)
    return [notify.as_gaffer(f"{line}\n{tail}", site or None), *follow]


def record_check(conn: sqlite3.Connection, cand: dict, version: int, why: list[str]) -> None:
    conn.execute("""INSERT INTO limit_checks(action_id, kind, ref, project_id, version, inside, why, checked_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(action_id) DO UPDATE SET version = excluded.version, inside = excluded.inside,
                      why = excluded.why, checked_at = excluded.checked_at""",
                 (cand["action_id"], cand["kind"], cand["ref"], cand["project_id"], version, int(not why),
                  "; ".join(why), db.now()))


def check(conn: sqlite3.Connection, cand: dict, today: str) -> dict:
    """Check one waiting request against the limits in force, record what was found, and approve it when it is
    inside. {"approved", "why", "alerts", "checked"}."""
    spend.hold(conn)
    limits, off = active(conn, today)
    if limits is None:
        return {"approved": False, "why": off, "alerts": [], "checked": False}
    state = stored(conn)
    why = reasons(conn, cand, limits, today)
    record_check(conn, cand, state["version"], why)
    if why:
        return {"approved": False, "why": "; ".join(why), "alerts": [], "checked": True}
    return {"approved": True, "why": "", "alerts": approve(conn, cand, state, limits, today), "checked": True}


def consider(conn: sqlite3.Connection, kind: str, ref: int, today: str | None = None) -> dict:
    """A request was just made (an envelope request, an owner-enable request or a spend proposal with its approval
    action): check it once against the limits and approve it when it is inside. {"approved", "why", "alerts",
    "line"}: `line` is what the "waiting for approval" post adds when it is outside the limits the owner set ('' when they
    has set none)."""
    today = today or db.today()
    cand = next((c for c in candidates(conn) if c["kind"] == kind and c["ref"] == ref), None)
    if not cand:
        return {"approved": False, "why": "", "alerts": [], "checked": False, "line": ""}
    out = check(conn, cand, today)
    out["line"] = outside_line(conn, out)
    return out


def outside_line(conn: sqlite3.Connection, result: dict) -> str:
    """'Outside your limits: ...' for a request that stays waiting, or '' when the owner has set no limits at all."""
    if result["approved"] or not result["why"] or stored(conn)["limits"] is None:
        return ""
    head = "Outside your limits" if result.get("checked") else "Not approved under your limits"
    return f"{head}: {result['why']}."


def run(conn: sqlite3.Connection, today: str | None = None) -> list[str]:
    """The sweep, at the end of every settle (logic/spend.py): check every waiting request not yet checked against
    the limits in force (each once after the owner sets or raises them, and any made while they were not in force), oldest
    first, reading the figures again after each approval. Returns the alerts."""
    today = today or db.today()
    limits, _ = active(conn, today)
    if limits is None:
        return []
    version = stored(conn)["version"]
    alerts: list[str] = []
    for _ in range(ROUNDS):
        todo = unchecked(conn, version)
        if not todo:
            break
        alerts += check(conn, todo[0], today)["alerts"]
    return alerts


def due(conn: sqlite3.Connection, today: str | None = None) -> bool:
    """Is there anything for `run` to check? Read-only."""
    limits, _ = active(conn, today or db.today())
    return limits is not None and bool(unchecked(conn, stored(conn)["version"]))


# ---- what the pages and the owner read ----

def line(conn: sqlite3.Connection, action_id: int | None) -> str:
    """Which limit a waiting request exceeds, as last checked against the limits in force ('' when it was not
    checked against them, or was inside)."""
    if not action_id:
        return ""
    found = db.row(conn, "SELECT version, inside, why FROM limit_checks WHERE action_id = ?", (action_id,))
    if not found or found["inside"] or found["version"] != stored(conn)["version"]:
        return ""
    if active(conn)[0] is None:                       # cleared, expired, nothing delegated, or no key: no limit to cite
        return ""
    return found["why"]


def approved(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """What was approved under the limits, newest first."""
    out = []
    for found in db.rows(conn, """
            SELECT c.kind, c.ref, a.id AS action_id, a.title, a.status, a.decided_at, a.result,
                   p.slug AS project, p.name AS project_name, i.approved_gbp
            FROM actions a JOIN limit_checks c ON c.action_id = a.id
            LEFT JOIN projects p ON p.id = c.project_id
            LEFT JOIN spend_items i ON c.kind = 'trial' AND i.id = c.ref
            WHERE a.approver = ? ORDER BY a.decided_at DESC, a.id DESC LIMIT ?""", (APPROVER, limit)):
        out.append({**found, "agent_name": identity.for_site(found["project_name"]),
                    "link": f"#/spend/{found['ref']}" if found["kind"] == "trial" else
                    (f"#/p/{found['project']}/growth" if found["project"] else "#/spend")})
    return out


def outside(conn: sqlite3.Connection, today: str) -> list[dict]:
    """The requests waiting for the owner that could be delegated, each with why it is not approved under the limits now."""
    limits, off = active(conn, today)
    out = []
    for cand in candidates(conn):
        why = "; ".join(reasons(conn, cand, limits, today)) if limits else off
        if limits and not why:
            then = line(conn, cand["action_id"])
            why = (f"it fits your limits now, but did not when it was checked ({then}): it waits for you, or for the "
                   "next time you set the limits") if then else "it fits your limits: it is checked at the next read"
        out.append({"kind": cand["kind"], "action_id": cand["action_id"], "title": cand["title"],
                    "created_at": cand["created_at"], "author": cand["author"],
                    "project": (db.row(conn, "SELECT slug FROM projects WHERE id = ?", (cand["project_id"],)) or {}).get(
                        "slug"), "project_name": project_name(conn, cand["project_id"]), "why": why})
    return out


def out(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """GET /api/spend/limits: the limits, whether they are in force (and why not), what was approved under them, and
    what waits outside them."""
    today = today or db.today()
    state = stored(conn)
    limits, off = active(conn, today)
    found = state["limits"]
    stage = found["owner_enable_max_stage"] if found else None
    made = approved(conn)
    waiting = [w for w in spend.waiting_for_owner(conn) if w["what"] == "limits"]
    return {
        "limits": found, "active": limits is not None, "why_inactive": off,
        "expired": bool(found and found["expires_on"] and today > found["expires_on"]),
        "summary": summary(found), "set_at": state["set_at"], "set_by_action": state["action_id"],
        "narrowed_at": state["narrowed_at"], "cleared_at": state["cleared_at"], "changed_by": state["changed_by"],
        "version": state["version"], "defaults": DEFAULTS, "key_configured": bool(config.OWNER_KEY),
        "owner_budget_usd": playbook.BUDGET_USD[stage] if stage is not None else None,
        "site_budgets_total_gbp": launch_total(conn),
        "portfolio_max_drawdown_gbp": spend.settings(conn)["portfolio_max_drawdown_gbp"],
        "approved": made, "approved_trials_gbp": spend.pounds(sum(a["approved_gbp"] or 0 for a in made)),
        "outside": outside(conn, today), "waiting_for_owner": waiting[0] if waiting else None,
        "never": list(NEVER),
    }


def brief(conn: sqlite3.Connection, today: str | None = None) -> dict:
    """The limits as an owner brief carries them: what is approved at once and what waits for the owner."""
    limits, off = active(conn, today or db.today())
    return {"active": limits is not None, "why_inactive": off, **(limits or {}),
            "note": ("A trial you propose inside these limits is approved by the tracker at once "
                     f"(approved_under_limit: true): treat it exactly as {config.OWNER_REF}'s approval. Anything outside waits for {config.OWNER_REF}. "
                     f"Site budgets and owners are covered too, but only {config.OWNER_REF} or their coordinator asks for those: never "
                     "call PUT /api/projects/SLUG/spend/envelope or turn an owner on yourself. Size a trial to what it "
                     "needs to tell you, never to fit a limit; never split one to fit, never change a project's agent "
                     "mode, status or stage to bring a request inside, and never ask for the limits to be set or raised "
                     f"(PUT /api/spend/limits is {config.OWNER_REF}'s). If something approved under them goes wrong, clear them "
                     "(DELETE /api/spend/limits) and say why in the run summary. Never delegated: "
                     f"{', '.join(NEVER)}.")}


