"""Revenue: the monthly target, the total, and the split by site, family and source."""
from fastapi import APIRouter

from ..logic import revenue
from . import schemas
from .common import Conn

router = APIRouter(prefix="/api")


@router.get("/revenue")
def revenue_page(conn=Conn):
    return revenue.summary(conn)


@router.post("/revenue/target")
def set_target(body: schemas.RevenueTarget, conn=Conn):
    """Change the monthly target (pounds). Everything that shows progress reads it from here."""
    revenue.set_target(conn, body.monthly_gbp)
    return revenue.headline(conn)
