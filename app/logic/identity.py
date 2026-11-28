"""Display names for the growth agent and the operator.

The agent is "Gaffer" everywhere a person reads about it: the console, the summaries the API writes, and its
Discord posts (the webhook's username). Each site's owner run is "Gaffer · <Site>". API field names do not change:
an action's `author` is still "agent" and a task's `owner` still "agent".
"""
from .. import config

NAME = "Gaffer"
SEPARATOR = " · "
USERNAME_LIMIT = 80                    # Discord refuses a webhook username over 80 characters


def for_site(site: str | None) -> str:
    """'Gaffer · PailPal' for a site's owner run, plain 'Gaffer' without a site."""
    site = (site or "").strip()
    return f"{NAME}{SEPARATOR}{site}" if site else NAME


def username(site: str | None = None) -> str:
    """The Discord webhook username for a post Gaffer makes (for one site, when it is about one)."""
    name = for_site(site)
    return name if len(name) <= USERNAME_LIMIT else name[: USERNAME_LIMIT - 1].rstrip() + "…"


def author_name(author: str | None, site: str | None = None) -> str:
    """The operator, site agent, delegated limit or API caller as shown in the console and notifications."""
    if author == "agent":
        return for_site(site)
    if author == "owner":
        return config.OWNER_NAME
    if author == "limit":
        return "Your limit" if config.OWNER_NAME == "You" else f"{config.OWNER_NAME}'s limit"
    return "a caller outside the console" if author == "api" else author or ""
