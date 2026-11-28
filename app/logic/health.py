"""Project health: a score 0-100, a grade and plain-English reasons. Pure functions: no database, no clock.

The score is a weighted average of the parts that can be judged for this project. A part that cannot be judged
(no probe yet, no repo, too little traffic to call a trend) is left out rather than counted as bad. Two caps sit on
top, because a site that is down is not "good" however tidy the rest is.
"""
from dataclasses import dataclass

# Every tunable number lives here.
WEIGHTS = {
    "availability": 25,   # is any host down right now
    "uptime": 15,         # uptime over the last 7 days
    "certificate": 10,    # days left on the TLS certificate
    "traffic": 10,        # visitors, last 7 days against the 7 before
    "measured": 10,       # do any numbers reach us at all
    "patterns": 10,       # share of the shared patterns that apply to its kind and are in place
    "speed": 5,           # response time
    "activity": 5,        # days since the last commit
    "tasks": 5,           # overdue tasks
    "goal": 5,            # has an open goal
}
LABELS = {
    "availability": "Up right now", "uptime": "Uptime, 7 days", "certificate": "Certificate",
    "traffic": "Traffic trend", "measured": "Measured", "patterns": "Shared patterns",
    "speed": "Response time", "activity": "Recent commits", "tasks": "Overdue tasks", "goal": "Has a goal",
}
GOOD, WATCH = 75, 50                                     # grade: good >= 75, watch >= 50, poor below
# "not_measured" sits just under GOOD: a live site nobody can count is "watch" at best, however well it answers.
CAPS = {"all_hosts_down": 30, "host_down": 60, "certificate_expired": 40, "not_measured": 74}
MIN_TRAFFIC = 50                                         # visitors in a week below which a trend is noise

# (threshold, score) pairs, best first. "at least" tables use >=, "at most" tables use <=. Past the last: 0.
UPTIME_AT_LEAST = ((99.9, 1.0), (99.5, 0.8), (99.0, 0.6), (97.0, 0.3))
CERT_DAYS_AT_LEAST = ((30, 1.0), (14, 0.6), (7, 0.3), (1, 0.1))
TRAFFIC_CHANGE_AT_LEAST = ((-0.10, 1.0), (-0.25, 0.7), (-0.40, 0.4))
RESPONSE_MS_AT_MOST = ((600, 1.0), (1200, 0.7), (2500, 0.3))
COMMIT_DAYS_AT_MOST = ((30, 1.0), (90, 0.6), (180, 0.3))
OVERDUE_AT_MOST = ((0, 1.0), (1, 0.5), (2, 0.25))

# Which parts are judged at each status. An idea or a retired project has nothing to judge.
ALL_PARTS = frozenset(WEIGHTS)
JUDGED = {
    "live": ALL_PARTS,
    "building": frozenset({"availability", "uptime", "certificate", "speed", "activity", "tasks", "goal"}),
    "paused": frozenset({"availability", "uptime", "certificate", "speed", "tasks"}),
}
PLANNING_PARTS = frozenset({"tasks", "goal"})            # always knowable; not enough alone to grade a project


@dataclass(frozen=True)
class HealthInputs:
    status: str = "live"
    hosts: int = 0                          # hosts that are probed
    hosts_down: tuple = ()                  # names of the probed hosts that are down right now
    uptime_7d: float | None = None          # percent
    response_ms: float | None = None
    cert_days: int | None = None            # fewest whole days left across its hosts; negative = expired
    visitors_7d: float | None = None        # both None unless the two weeks can be compared
    visitors_prev_7d: float | None = None
    measured: bool | None = None            # None = it has no host to measure
    analytics_installed: bool | None = None  # only changes the wording of the "not measured" reason
    days_since_commit: int | None = None
    overdue_tasks: int = 0
    has_goal: bool = False
    patterns_yes: int = 0
    patterns_applicable: int = 0
    patterns_known: int | None = None       # how many of those have been checked or set; None = all of them
    patterns_no: int | None = None          # how many were checked and found missing; None = not told


def at_least(value: float, table: tuple) -> float:
    return next((score for threshold, score in table if value >= threshold), 0.0)


def at_most(value: float, table: tuple) -> float:
    return next((score for threshold, score in table if value <= threshold), 0.0)


def grade_for(score: int | None) -> str:
    if score is None:
        return "unknown"
    return "good" if score >= GOOD else "watch" if score >= WATCH else "poor"


def traffic_change(current: float | None, previous: float | None) -> float | None:
    """Week-on-week change as a fraction (-0.5 = halved). None when either week is unknown or both are tiny."""
    if current is None or previous is None:
        return None
    if previous < MIN_TRAFFIC and current < MIN_TRAFFIC:
        return None
    if previous <= 0:
        return 1.0
    return (current - previous) / previous


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


# ---- one function per part: (score 0..1 or None when it cannot be judged, reason when below 1) ----

def availability(i: HealthInputs):
    if i.hosts <= 0:
        return None, None
    down = len(i.hosts_down)
    if down == 0:
        return 1.0, None
    names = ", ".join(i.hosts_down[:3]) + (" and more" if down > 3 else "")
    if down >= i.hosts:
        return 0.0, f"{names} is down" if down == 1 else f"All {down} hosts are down: {names}"
    return 0.5 * (i.hosts - down) / i.hosts, f"{names} is down ({down} of {plural(i.hosts, 'host')})"


def uptime(i: HealthInputs):
    if i.uptime_7d is None:
        return None, None
    score = at_least(i.uptime_7d, UPTIME_AT_LEAST)
    return score, None if score == 1 else f"Uptime was {i.uptime_7d:.1f}% over the last 7 days"


def certificate(i: HealthInputs):
    if i.cert_days is None:
        return None, None
    score = at_least(i.cert_days, CERT_DAYS_AT_LEAST)
    if score == 1:
        return score, None
    if i.cert_days < 0:
        return score, "The certificate has expired"
    if i.cert_days == 0:                    # whole days are rounded down: it is still valid for some hours
        return score, "The certificate expires today"
    return score, f"The certificate expires in {plural(i.cert_days, 'day')}"


def traffic(i: HealthInputs):
    change = traffic_change(i.visitors_7d, i.visitors_prev_7d)
    if change is None:
        return None, None
    score = at_least(change, TRAFFIC_CHANGE_AT_LEAST)
    if score == 1:
        return score, None
    return score, (f"Visitors are down {abs(change) * 100:.0f}% week on week "
                   f"({i.visitors_prev_7d:,.0f} to {i.visitors_7d:,.0f})")


def measured(i: HealthInputs):
    if i.measured is None:
        return None, None
    if i.measured:
        return 1.0, None
    if i.analytics_installed:
        return 0.0, "Analytics is on the page but no numbers are arriving (see Sources)"
    return 0.0, "Not measured: no visitor numbers in the last 30 days"


def patterns(i: HealthInputs):
    """Unchecked patterns count as missing, but only once something has been checked: before the first audit
    (or the first cell set by hand) there is nothing to judge."""
    if i.patterns_applicable <= 0 or i.patterns_known == 0:
        return None, None
    score = min(1.0, i.patterns_yes / i.patterns_applicable)
    if score == 1:
        return score, None
    reason = f"{i.patterns_yes} of {i.patterns_applicable} shared patterns are in place"
    if i.patterns_no is None:
        return score, reason
    unchecked = i.patterns_applicable - (i.patterns_known if i.patterns_known is not None else i.patterns_applicable)
    detail = [f"{i.patterns_no} missing"] + ([f"{unchecked} not checked"] if unchecked > 0 else [])
    return score, f"{reason} ({', '.join(detail)})"


def speed(i: HealthInputs):
    if i.response_ms is None:
        return None, None
    score = at_most(i.response_ms, RESPONSE_MS_AT_MOST)
    return score, None if score == 1 else f"Slow to respond: {i.response_ms:,.0f} ms"


def activity(i: HealthInputs):
    if i.days_since_commit is None:
        return None, None
    score = at_most(i.days_since_commit, COMMIT_DAYS_AT_MOST)
    return score, None if score == 1 else f"No commits for {plural(i.days_since_commit, 'day')}"


def tasks(i: HealthInputs):
    score = at_most(i.overdue_tasks, OVERDUE_AT_MOST)
    if score == 1:
        return score, None
    return score, f"{plural(i.overdue_tasks, 'task')} {'is' if i.overdue_tasks == 1 else 'are'} overdue"


def goal(i: HealthInputs):
    return (1.0, None) if i.has_goal else (0.0, "No open goal")


PARTS = {"availability": availability, "uptime": uptime, "certificate": certificate, "traffic": traffic,
         "measured": measured, "patterns": patterns, "speed": speed, "activity": activity, "tasks": tasks,
         "goal": goal}


def score_health(i: HealthInputs) -> dict:
    """{"score": 0-100 or None, "grade": good|watch|poor|unknown, "reasons": [...], "components": [...]}."""
    judged = JUDGED.get(i.status)
    if not judged:
        why = {"idea": "An idea: nothing to judge yet", "retired": "Retired"}.get(i.status, "Nothing to judge yet")
        return {"score": None, "grade": "unknown", "reasons": [why], "components": []}

    components = []
    for key, weight in WEIGHTS.items():
        if key not in judged:
            continue
        part, reason = PARTS[key](i)
        components.append({"key": key, "label": LABELS[key], "weight": weight, "score": part,
                           "points": None if part is None else round(weight * part, 1), "reason": reason})

    known = [c for c in components if c["score"] is not None]
    if not any(c["key"] not in PLANNING_PARTS for c in known):
        return {"score": None, "grade": "unknown", "reasons": ["Nothing to judge yet: no checks or numbers have come in"],
                "components": components}

    score = round(100 * sum(c["weight"] * c["score"] for c in known) / sum(c["weight"] for c in known))
    if i.hosts > 0 and i.hosts_down:
        score = min(score, CAPS["all_hosts_down"] if len(i.hosts_down) >= i.hosts else CAPS["host_down"])
    if i.cert_days is not None and i.cert_days < 0 and "certificate" in judged:
        score = min(score, CAPS["certificate_expired"])
    if i.measured is False and "measured" in judged:
        score = min(score, CAPS["not_measured"])

    lost = sorted((c for c in known if c["reason"]), key=lambda c: -c["weight"] * (1 - c["score"]))
    reasons = [c["reason"] for c in lost] or ["Nothing needs attention"]
    return {"score": score, "grade": grade_for(score), "reasons": reasons, "components": components}
