"""The attention list: what needs the owner or the agent today, across every project. Pure functions over plain dicts.

Each item: {"kind", "severity" (high | medium | low), "project" (slug or None), "project_name", "title", "detail",
"ref" (what to open: {"type": "host" | "project" | "cost" | "task" | "action", "id"})}.
"""
from . import health
from .util import days_between

CERT_DAYS = 14            # certificates with fewer days left than this
TRAFFIC_DROP = 0.40       # visitors down by more than this, week on week
RENEWAL_DAYS = 30         # renewals due within this many days
URGENT_DAYS = 7           # inside this, a certificate or renewal moves up a severity
KIND_ORDER = ("host_down", "cert_expiring", "approval_waiting", "traffic_drop", "task_overdue", "renewal",
              "not_measured")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def item(kind: str, severity: str, title: str, detail: str, project: dict | None, ref: dict) -> dict:
    return {"kind": kind, "severity": severity, "project": project["slug"] if project else None,
            "project_name": project["name"] if project else "", "title": title, "detail": detail, "ref": ref}


def probed_hosts(project: dict) -> list[dict]:
    return [h for h in project.get("hosts", []) if h.get("probe") and h.get("status")]


def hosts_down(project: dict) -> list[dict]:
    found = []
    for host in probed_hosts(project):
        status = host["status"]
        if status.get("ok"):
            continue
        since = status.get("down_since")
        cause = status.get("error") or (f"HTTP {status['status_code']}" if status.get("status_code") else "no response")
        detail = f"{cause}; down since {since}" if since else cause
        found.append(item("host_down", "high", f"{host['host']} is down", detail, project,
                          {"type": "host", "id": host["host"]}))
    return found


def certificates(project: dict) -> list[dict]:
    found = []
    for host in probed_hosts(project):
        days = host["status"].get("cert_days")
        if days is None or days >= CERT_DAYS:
            continue
        if days < 0:
            title = f"The certificate for {host['host']} has expired"
        elif days == 0:                   # whole days are rounded down: it is valid for some hours yet
            title = f"The certificate for {host['host']} expires today"
        else:
            title = f"The certificate for {host['host']} expires in {health.plural(days, 'day')}"
        severity = "high" if days < URGENT_DAYS else "medium"
        found.append(item("cert_expiring", severity, title, "Renew it before browsers start refusing the site",
                          project, {"type": "host", "id": host["host"]}))
    return found


def traffic_drop(project: dict) -> list[dict]:
    """Only when the two weeks can be compared (`traffic_days`, from portfolio.compare_weeks): a week with days
    missing, or one counted a different way, is not a drop. A project with no `traffic_days` is taken as given."""
    current, previous = project.get("visitors_7d"), project.get("visitors_prev_7d")
    days = project.get("traffic_days")
    if days is not None:
        if not days.get("comparable"):
            return []
        current = current or 0            # every day was reported and none had a visitor
    if current is None or previous is None or previous < health.MIN_TRAFFIC:
        return []
    change = (current - previous) / previous
    if change >= -TRAFFIC_DROP:
        return []
    return [item("traffic_drop", "medium", f"Visitors down {abs(change) * 100:.0f}% week on week",
                 f"{previous:,.0f} visitors the week before, {current:,.0f} in the last 7 days", project,
                 {"type": "project", "id": project["slug"]})]


def not_measured(project: dict) -> list[dict]:
    if project.get("status") != "live" or project.get("measured") is not False:
        return []
    evidence = (project.get("analytics_evidence") or "").lower()
    readable = "a.js" in evidence or "posthog" in evidence
    if project.get("analytics_installed") and "google" in evidence and not readable:
        detail = ("Google Analytics is on the page, but its numbers cannot be read here: add the shared analytics "
                  "loader beside it, or set Analytics to n/a on the Patterns tab to stop this reminder")
    elif project.get("analytics_installed"):
        detail = "Analytics is on the page but no numbers are arriving: connect the source under Sources"
    else:
        detail = ("No visitor numbers in the last 30 days: add the shared analytics loader, or set Analytics to n/a "
                  "on the Patterns tab if this project should not be measured")
    return [item("not_measured", "low", "Live but not measured", detail, project,
                 {"type": "project", "id": project["slug"]})]


def renewals(costs: list[dict], today: str) -> list[dict]:
    found = []
    for cost in costs:
        days = days_between(today, cost.get("renews_on") or "")
        if days is None or days < 0 or days > RENEWAL_DAYS:
            continue
        when = "today" if days == 0 else f"in {health.plural(days, 'day')}"
        project = {"slug": cost["project"], "name": cost.get("project_name", "")} if cost.get("project") else None
        found.append(item("renewal", "medium" if days <= URGENT_DAYS else "low", f"{cost['item']} renews {when}",
                          f"£{cost.get('amount_gbp') or 0:,.2f} on {cost['renews_on']}", project,
                          {"type": "cost", "id": cost["id"]}))
    return found


def overdue_tasks(tasks: list[dict], today: str) -> list[dict]:
    found = []
    for task in tasks:
        late = days_between(task.get("due") or "", today)
        if task.get("lane") == "done" or late is None or late <= 0:
            continue
        project = {"slug": task["project"], "name": task.get("project_name", "")} if task.get("project") else None
        found.append(item("task_overdue", "medium" if late > URGENT_DAYS else "low", f"Overdue: {task['title']}",
                          f"Due {task['due']}, {health.plural(late, 'day')} ago", project,
                          {"type": "task", "id": task["id"]}))
    return found


def approvals(actions: list[dict]) -> list[dict]:
    found = []
    for action in actions:
        if action.get("status") != "proposed" or action.get("risk") != "approval":
            continue
        project = {"slug": action["project"], "name": action.get("project_name", "")} if action.get("project") else None
        found.append(item("approval_waiting", "medium", f"Waiting for approval: {action['title']}",
                          f"Proposed {action.get('created_at') or ''}".strip(), project,
                          {"type": "action", "id": action["id"]}))
    return found


def build_attention(projects: list[dict], costs: list[dict], tasks: list[dict], actions: list[dict],
                    today: str) -> list[dict]:
    """Everything that needs a look today, most serious first. Retired projects are left out."""
    found = []
    priority = {}
    for project in projects:
        priority[project["slug"]] = project.get("priority", 3)
        if project.get("status") == "retired":
            continue
        found += hosts_down(project) + certificates(project) + traffic_drop(project) + not_measured(project)
    retired = {p["slug"] for p in projects if p.get("status") == "retired"}
    found += [i for i in renewals(costs, today) + overdue_tasks(tasks, today) if i["project"] not in retired]
    found += approvals(actions)
    found.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], KIND_ORDER.index(i["kind"]),
                              priority.get(i["project"], 3), i["title"]))
    return found
