"""Discord: one line when something waits for the owner's approval, and the summary when an agent run closes.

Nothing is sent unless SP_DISCORD_WEBHOOK is set. A post that fails is logged and forgotten: it never fails the
request that caused it. The webhook URL is a secret, so it is never logged or returned.

Posts from the agent go out under its name, Gaffer (the webhook's `username`; "Gaffer · <Site>" for a site's
owner run): such a text is a `Said`, a plain string that also carries the username, so every caller that hands
`post` a string keeps working. Alerts the tracker raises itself (a freeze, a budget set) keep the webhook's name.
"""
import importlib
import logging

from .. import config
from . import identity

log = logging.getLogger("sideprojects.notify")
SITE_URL = config.SITE_URL
LIMIT = 1900                           # Discord refuses a message over 2,000 characters


class Said(str):
    """A Discord text with the username it goes out under (the agent's own posts)."""
    username: str | None = None


def as_gaffer(text: str, site: str | None = None) -> Said:
    """`text`, posted as Gaffer (or "Gaffer · <Site>")."""
    said = Said(text)
    said.username = identity.username(site)
    return said


def clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def approval_heading() -> str:
    if config.OWNER_NAME == "You":
        return "**Waiting for approval**"
    return f"**Waiting for {config.OWNER_NAME}'s approval**"


def approval_text(action: dict, extra: str = "") -> str:
    """One line for an action that waits for the owner. The agent's own proposals are posted as Gaffer (· <Site>).
    `extra` is one more line, e.g. which of the owner's delegated limits the request exceeds."""
    site = action.get("project_name") or action.get("project")
    where = f"{site}: " if action.get("project") else ""
    more = f"\n{clip(extra, 600)}" if extra else ""
    text = clip(f"{approval_heading()} · {where}{clip(action['title'], 300)}{more}\n{SITE_URL}/#/agent", LIMIT)
    return as_gaffer(text, site if action.get("project") else None) if action.get("author") == "agent" else text


def spend_text(item: dict, why: str = "") -> Said:
    """One line for a new spend proposal (waiting for the owner) or a proposal waiting for a budget, as Gaffer · <Site>,
    with the link to the item on the Spend page."""
    site = item.get("project_name") or item.get("project") or ""
    amount = f"£{item['amount_gbp']:,.2f}"
    window = f"{item.get('starts_on')} to {item.get('ends_on')}" if item.get("starts_on") else ""
    head = "**Needs a budget**" if item.get("state") == "needs_budget" else approval_heading()
    line = (f"{head} · {site}: trial #{item['id']}, {amount} with {item['vendor']} on {item['kind']}"
            + (f", {window}" if window else "") + (f". {why}" if why else ""))
    tail = f"{SITE_URL}/#/spend/{item['id']}"
    return as_gaffer(f"{clip(line, LIMIT - len(tail) - 1)}\n{tail}", site)


def run_text(run: dict) -> str:
    """The summary of a finished run, posted as Gaffer (or "Gaffer · <Site>" for a site's owner run)."""
    state = {True: "finished", False: "finished with a failure"}.get(run.get("ok"), "finished")
    counts = f"{run.get('actions', 0)} actions, {run.get('actions_done', 0)} done"
    if run.get("actions_waiting"):
        counts += f", {run['actions_waiting']} waiting for approval"
    site = run.get("project_name")
    head = f"**{identity.for_site(site)}: run {run['id']} {state}** · {counts}"
    tail = f"{SITE_URL}/#/agent"
    summary = clip(run.get("summary") or "No summary was given.", LIMIT - len(head) - len(tail) - 2)
    return as_gaffer(f"{head}\n{summary}\n{tail}", site)


def target_line(revenue: dict | None) -> str | None:
    """Report measured revenue, progress against an optional target, and any missing feeds."""
    if not revenue:
        return None
    goal = revenue.get("target_gbp")
    trouble = [f"{name} not connected" for name in revenue.get("not_connected") or []]
    trouble += [f"{line.split(':', 1)[0]} not answering" for line in revenue.get("failing") or []]
    tail = f" ({', '.join(trouble)})" if trouble else ""
    if revenue.get("last_30d") is None:
        line = "Revenue: nothing recorded yet"
        if goal is not None:
            line += f" against £{goal:,.0f} a month"
    else:
        line = f"Revenue, last 30 days: £{revenue['last_30d']:,.2f}"
        if goal is not None:
            line += f" of £{goal:,.0f} a month ({revenue['pct_of_target']:.1f}%)"
    return line + tail


def agent_line(card: dict | None) -> str | None:
    """"Agent last week: $4.10, 2 changes shipped, 3 proposed", then what is stuck, from the scorecard."""
    if not card:
        return None
    done = next((w for w in card["weeks"] if w["complete"]), None)
    if not done:
        return None
    unknown = done.get("unpriced_runs") or done["agent_cost_usd"] is None
    cost = "cost unknown" if unknown else f"${done['agent_cost_usd']:,.2f}"
    line = (f"Agent last week: {cost} over {done['agent_runs']} runs, "
            f"{done['shipped']} changes shipped, {done['proposed']} proposed")
    stuck = card["stuck"]["proposals_open"] + card["stuck"]["your_tasks_now"]
    return line + (f". Waiting to be shipped or decided: {stuck}" if stuck else "")


def weekly_text(review: dict, waiting: int, revenue: dict | None = None, card: dict | None = None,
                till: str | None = None, demand: list[str] | None = None, trials: str | None = None) -> str:
    """The short weekly message: the totals, the three biggest movers, the tills, the paid trials, this week's demand
    list and what is waiting for the owner. `till` and `trials` are one line each (tills.summary_line,
    spend_trials.monday_line); `demand` is a few (demand.summary_lines)."""
    totals = review["totals"]
    change = totals.get("visitors_change_pct")
    week_revenue = totals.get("revenue_7d")          # not `revenue`: that is the 30-day headline (BT-645)
    lines = [
        f"**Side Project Tracker, week to {review['week']['to']}**",
        f"Visitors {totals['visitors_7d']:,.0f}" + (f" ({change:+.1f}% like for like)" if change is not None else "")
        + " · Revenue " + ("not connected" if week_revenue is None else f"£{week_revenue:,.2f}"),
        f"Done: {totals['tasks_done']} tasks, {totals['actions_done']} agent actions, "
        f"{totals['experiments_ended']} experiments read",
    ]
    if target_line(revenue):
        lines.append(target_line(revenue))
    if agent_line(card):
        lines.append(agent_line(card))
    moved = sorted((r for r in review["projects"] if r.get("visitors_change_pct") is not None),
                   key=lambda r: abs((r["visitors_7d"] or 0) - (r["visitors_prev_7d"] or 0)), reverse=True)[:3]
    if moved:
        lines.append("Biggest moves: " + ", ".join(
            f"{r['name']} {r['visitors_7d'] or 0:,.0f} ({r['visitors_change_pct']:+.0f}%)" for r in moved))
    if till:
        lines.append(till)
    if trials:
        lines.append(clip(trials, 400))
    lines.append(f"Waiting for your approval: {waiting}" if waiting else "Nothing is waiting for your approval.")
    tail = f"{SITE_URL}/#/growth"
    room = LIMIT - len("\n".join(lines + [tail])) - 1
    for line in demand or []:                    # last, and only as much as fits: the link must survive the clip
        if len(line) + 1 > room:
            break
        lines.append(line)
        room -= len(line) + 1
    lines.append(tail)
    return clip("\n".join(lines), LIMIT)


def payload(text: str) -> dict:
    """What goes to the webhook: the text, no mentions, and Gaffer's name when the text is one of its posts."""
    body = {"content": clip(text, LIMIT), "allowed_mentions": {"parse": []}}
    name = getattr(text, "username", None)
    if name:
        body["username"] = name
    return body


def post(text: str) -> bool:
    """Send one message to the webhook. True when Discord took it; never raises."""
    url = config.DISCORD_WEBHOOK
    if not url:
        return False
    try:
        net = importlib.import_module("..collectors.net", __package__)     # the app's one network helper
        with net.client() as http:
            sent = net.fetch(http, url, method="POST", max_bytes=0, json=payload(text))
    except Exception as error:                                              # noqa: BLE001
        log.warning("Discord post failed: %s", type(error).__name__)
        return False
    if not sent.ok:
        log.warning("Discord post failed: %s", sent.error.split(":", 1)[0] if sent.error else f"HTTP {sent.status}")
    return sent.ok
