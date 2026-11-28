"""Analytics: channels, referrers, landing pages, countries, devices, search and conversions, for the whole
portfolio and for one project, with the findings worked out from them."""
import importlib

from fastapi import APIRouter

from ..logic import analytics
from .common import Conn, project_or_404

router = APIRouter(prefix="/api")


def gsc_configured() -> bool | None:
    """Whether a Search Console key is in place; None when that cannot be told (the collectors are imported on
    first use, as on the Sources page: a broken collectors package must not take this page down)."""
    try:
        return importlib.import_module("..collectors.gsc", __package__).credentials() is not None
    except Exception:
        return None


@router.get("/analytics")
def portfolio_analytics(conn=Conn):
    return analytics.portfolio(conn, gsc_configured=gsc_configured())


@router.get("/analytics/findings")
def analytics_findings(conn=Conn):
    """Only the findings (a few kB): what the growth agent reads before choosing what to work on."""
    return analytics.findings(conn)


@router.get("/projects/{slug}/analytics")
def project_analytics(slug: str, conn=Conn):
    project_or_404(conn, slug)
    return analytics.project(conn, slug, gsc_configured=gsc_configured())
