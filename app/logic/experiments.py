"""An owner's tests, run the PailPal way: one at a time per project, each with a metric, a minimum count and a
day it is read on, and never read early unless it was stopped because it did harm.

    start   POST /api/experiments/{id}/start   an idea becomes the project's one running experiment
    read    POST /api/experiments/{id}/read    the verdict, on or after read_on (or early, stopped for harm)

The same rules hold for the plain PATCH /api/experiments/{id} and POST /api/experiments (see check_create and
check_change), so neither can be used to get round them: whatever the route, an experiment starts only from an
idea, with a metric, a minimum count and a read_on after today, and only when its project has none running; a
running one never goes back to being an idea (which would let it start again with an earlier read_on), and is not
given a verdict before read_on. An experiment already running before these rules (no read_on) can still be closed
at any time.
"""
import json
import sqlite3

from .. import db
from .agent import Refused
from .util import days_between, update

NEEDED_TO_START = ("metric", "min_count", "read_on")


def running(conn: sqlite3.Connection, project_id: int, other_than: int | None = None) -> dict | None:
    """The project's running experiment (the oldest, if an older rule let several start); None when there is none."""
    return db.row(conn, """
        SELECT e.id, e.title, e.started, e.read_on, p.name AS project_name FROM experiments e
        JOIN projects p ON p.id = e.project_id
        WHERE e.project_id = ? AND e.status = 'running' AND e.id IS NOT ?
        ORDER BY e.started, e.id LIMIT 1""", (project_id, other_than))


def check_one_running(conn: sqlite3.Connection, project_id: int, other_than: int | None = None) -> None:
    found = running(conn, project_id, other_than)
    if found:
        since = f", started {found['started']}" if found["started"] else ""
        raise Refused(409, f"{found['project_name']} already has an experiment running (#{found['id']} "
                           f"\"{found['title']}\"{since}): read it or drop it first. One test at a time per project "
                           "is what makes its answer clear")


def check_ready(merged: dict, today: str) -> None:
    """Can this experiment start? It needs a metric, a minimum count and a read_on after today. Raises 422."""
    missing = [name for name in NEEDED_TO_START if merged.get(name) in (None, "")]
    if missing:
        raise Refused(422, f"an experiment needs {', '.join(missing)} before it starts (what it is read on, the "
                           "fewest events worth reading, and the day to read it): send them with the start")
    if merged["read_on"] <= today:
        raise Refused(422, f"read_on must be after today ({today}): a test needs time to collect its "
                           f"{merged['min_count']} events")


def check_idea(experiment: dict) -> None:
    """Only an idea can start. Raises 409."""
    if experiment["status"] == "running":
        raise Refused(409, f"experiment #{experiment['id']} is already running")
    if experiment["status"] != "idea":
        raise Refused(409, f"experiment #{experiment['id']} is {experiment['status']}: only an idea can start. Add "
                           "it again as a new idea to run it again")


def start(conn: sqlite3.Connection, experiment: dict, values: dict, today: str) -> None:
    """Make an idea the project's running experiment. `values` may fill in metric, min_count, read_on, pages and
    baseline in the same call. Raises Refused (409 or 422) when a rule says no."""
    check_idea(experiment)
    check_ready({**experiment, **values}, today)
    check_one_running(conn, experiment["project_id"], experiment["id"])
    changes = dict(values)
    if "pages" in changes:
        changes["pages"] = json.dumps(changes["pages"])
    changes.update(status="running", started=today, ended=None)
    update(conn, "experiments", experiment["id"], changes)


def read(conn: sqlite3.Connection, experiment: dict, values: dict, today: str) -> None:
    """Close a running experiment with its verdict. Before read_on only when it was stopped for harm."""
    if experiment["status"] != "running":
        raise Refused(409, f"only a running experiment can be read: #{experiment['id']} is {experiment['status']}")
    early = experiment["read_on"] and today < experiment["read_on"]
    if early and not values.get("stopped_for_harm"):
        wait = days_between(today, experiment["read_on"])
        raise Refused(409, f"experiment #{experiment['id']} is read on {experiment['read_on']} ({wait} days from now): "
                           "reading it sooner calls it on too few events. Only a test stopped because it did harm "
                           "is read early: send \"stopped_for_harm\": true and say what the harm was in learnings")
    update(conn, "experiments", experiment["id"], {
        "status": "done", "verdict": values["verdict"], "result": values.get("result"),
        "learnings": values.get("learnings") or experiment["learnings"], "ended": today,
        "stopped_for_harm": int(bool(values.get("stopped_for_harm")))})


def check_create(conn: sqlite3.Connection, values: dict, project_id: int, today: str) -> None:
    """POST /api/experiments: one that starts as running needs what a start needs, and has to be the project's only
    running one."""
    if values.get("status") == "running":
        check_ready(values, today)
        check_one_running(conn, project_id)


def check_change(conn: sqlite3.Connection, existing: dict, values: dict, today: str) -> None:
    """PATCH /api/experiments/{id}: the start and read rules, for the fields a PATCH can send."""
    project_id = values.get("project_id", existing["project_id"])
    status = values.get("status", existing["status"])
    starting = status == "running" and existing["status"] != "running"
    if starting:
        check_idea(existing)
        check_ready({**existing, **values}, today)
    if status == "running" and (starting or project_id != existing["project_id"]):
        check_one_running(conn, project_id, existing["id"])
    if values.get("status") == "idea" and existing["status"] != "idea":
        raise Refused(409, f"experiment #{existing['id']} is {existing['status']}: it cannot go back to being an idea "
                           "(that would let it start again on a new read_on). Add it again as a new idea to run it "
                           "again")
    if existing["status"] != "running" or not existing.get("read_on") or existing.get("stopped_for_harm"):
        return
    reading = values.get("status") == "done" or bool(values.get("verdict"))
    if reading and today < existing["read_on"]:
        raise Refused(409, f"experiment #{existing['id']} is read on {existing['read_on']}: read it then with "
                           f"POST /api/experiments/{existing['id']}/read (sooner only when it was stopped for harm)")
    if "read_on" in values and (values["read_on"] is None or values["read_on"] < existing["read_on"]):
        raise Refused(409, f"while experiment #{existing['id']} runs, its read_on ({existing['read_on']}) can only "
                           "move later")

