"""Deciding an action: the one code path for an approval, whoever gives it.

The owner approves with the Approve button (POST /api/actions/{id}/approve, app/api/agent.py), and the tracker approves a
request inside the limits the owner delegated (app/logic/limits.py). Both come here, so an approval has the same effects
either way: the action is marked approved (or rejected) with who decided, and an owner request is carried out at once
(logic/owner.py, `after_decision`); a spend request takes effect when the spend module next settles (or at once, for
the limits, which settle it themselves).
"""
import sqlite3

from .. import db
from . import agent, owner
from .util import update

APPROVERS = ("owner", "api", "limit")   # the console's own page, any other caller, the owner's delegated limits


def decide(conn: sqlite3.Connection, action_id: int, decision: str, note: str = "", approver: str = "owner") -> dict:
    """Approve or reject an action (decision 'approve' | 'reject'). Raises Refused (409) when its status does not
    allow it. `approver` is recorded on an approval. Returns the action as stored after the decision."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")      # read the status only once no other decision can change it
    found = agent.action(conn, action_id)
    agent.check_decision(found, decision)
    status = "approved" if decision == "approve" else "rejected"
    values = {"status": status, "decided_at": db.now()}
    if status == "approved":
        values["approver"] = approver if approver in APPROVERS else "api"
    if note.strip():
        heading = "Approved" if status == "approved" else "Rejected"
        values["result"] = (found["result"] + "\n\n" if found["result"] else "") + f"**{heading}:** {note.strip()}"
    update(conn, "actions", action_id, values)
    from . import radar_tests
    decided = agent.action(conn, action_id)
    if decided["kind"] in radar_tests.APPROVAL_KINDS:
        radar_tests.after_decision(conn, decided)
    else:
        owner.after_decision(conn, decided)      # an owner request is carried out on approval
    return agent.action(conn, action_id)
