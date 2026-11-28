"""GET /api/overview, /api/growth and the weekly review."""
from fastapi import APIRouter

from ..logic import (agent as agent_logic, demand as demand_logic, growth as growth_logic, notify, portfolio,
                     radar as radar_logic, revenue as revenue_logic, review as review_logic,
                     scorecard as scorecard_logic, tills)
from ..logic import spend_trials
from . import schemas
from .common import Conn

router = APIRouter(prefix="/api")


@router.get("/overview")
def overview(conn=Conn):
    return portfolio.overview(conn)


@router.get("/growth")
def growth(conn=Conn):
    return growth_logic.growth(conn)


@router.get("/scorecard")
def scorecard(conn=Conn):
    """Week by week: revenue, what the agent cost, what was shipped, and what is stuck waiting to be shipped."""
    return scorecard_logic.scorecard(conn)


@router.get("/rollouts")
def rollouts(conn=Conn):
    """Each shared pattern across every live project: who has it, who is missing it, who was never checked."""
    return {"rollouts": growth_logic.rollouts(portfolio.load(conn))}


@router.get("/review/weekly")
def weekly_review(conn=Conn):
    return review_logic.weekly(conn)


@router.post("/review/weekly", status_code=201)
def save_weekly_review(body: schemas.ReviewSave, conn=Conn):
    return review_logic.save(conn, body.text, body.title)


@router.post("/review/weekly/send")
def send_weekly_review(conn=Conn):
    """Post the short weekly summary to Discord (the scheduled Monday job calls this). `sent` is false when no
    webhook is set or Discord refused it; the text is returned either way. It carries the tills' state and this
    week's demand list and the demand radar's eight (top_by_lane: its top change and top new idea named) as they
    were last found (the till and demand collectors
    and the radar pass make them; this only reads)."""
    waiting = sum(1 for a in agent_logic.actions(conn, status="proposed", limit=500)
                  if a["risk"] == "approval")
    text = notify.weekly_text(review_logic.weekly(conn), waiting, revenue_logic.headline(conn),
                              scorecard_logic.scorecard(conn), tills.summary_line(tills.overview(conn)),
                              radar_logic.summary_lines(conn, notify.SITE_URL)
                              + demand_logic.summary_lines(conn, notify.SITE_URL), spend_trials.monday_line(conn))
    return {"sent": notify.post(text), "text": text, "waiting": waiting}
