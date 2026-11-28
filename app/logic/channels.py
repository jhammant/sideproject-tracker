"""Which channel a page view arrived through, worked out from its referring domain and utm_source.

    classify(referring_domain, utm_source, own_hosts) -> one of CHANNELS

Six channels, in the order they are shown:

    search    a search engine's results page
    social    social networks, communities and messaging apps (LinkedIn, Reddit, Hacker News, WhatsApp ...)
    ai        an AI assistant (ChatGPT, Perplexity, Claude, Gemini, Copilot ...)
    referral  any other site, and tagged links (a utm_source) that name none of the above
    direct    no referrer: a typed address, a bookmark, an app, or a browser that hides where it came from
    internal  one of the owner's own tracked sites, the page's own site included (moving around, not arriving)

Pure functions, no I/O. The lists are short on purpose: they name what really shows up in the data, plus the
obvious ones. Anything not recognised is a referral, which is the honest default.
"""
import re

CHANNELS = ("search", "social", "ai", "referral", "direct", "internal")
LABELS = {
    "search": "Search engines",
    "social": "Social and communities",
    "ai": "AI assistants",
    "referral": "Other sites and tagged links",
    "direct": "Direct or unknown",
    "internal": "Your own sites",
}
DIRECT = ("", "$direct", "direct", "(direct)", "none", "null")

# A domain matches an entry when it is that name or a subdomain of it.
AI_DOMAINS = (
    "chatgpt.com", "chat.openai.com", "openai.com", "perplexity.ai", "claude.ai", "anthropic.com",
    "gemini.google.com", "bard.google.com", "aistudio.google.com", "notebooklm.google.com",
    "copilot.microsoft.com", "copilot.com", "you.com", "phind.com", "poe.com", "deepseek.com", "meta.ai",
    "grok.com", "x.ai", "mistral.ai", "duck.ai", "felo.ai", "andisearch.com",
)
SEARCH_DOMAINS = (
    "bing.com", "duckduckgo.com", "ecosia.org", "search.brave.com", "startpage.com", "qwant.com", "baidu.com",
    "kagi.com", "ask.com", "search.aol.com", "search.naver.com", "seznam.cz", "sogou.com", "privacywall.org",
    "presearch.com", "mojeek.com", "swisscows.com", "metager.org",
    "com.google.android.googlequicksearchbox", "com.microsoft.bing", "com.duckduckgo.mobile.android",
)
SOCIAL_DOMAINS = (
    "linkedin.com", "lnkd.in", "com.linkedin.android", "facebook.com", "fb.com", "fb.me", "com.facebook.katana",
    "com.facebook.orca", "messenger.com", "instagram.com", "com.instagram.android", "twitter.com", "t.co", "x.com",
    "com.twitter.android", "reddit.com", "com.reddit.frontpage", "news.ycombinator.com", "hckrnews.com",
    "youtube.com", "youtu.be", "tiktok.com", "pinterest.com", "pinterest.co.uk", "threads.net", "threads.com",
    "bsky.app", "mastodon.social", "whatsapp.com", "wa.me", "com.whatsapp", "t.me", "telegram.org",
    "org.telegram.messenger", "discord.com", "discordapp.com", "slack.com", "com.slack", "snapchat.com",
    "tumblr.com", "quora.com", "producthunt.com", "indiehackers.com", "lobste.rs", "dev.to", "nextdoor.com",
    "nextdoor.co.uk", "mumsnet.com", "teams.microsoft.com",
)
# Google's search results come from google.<tld> itself; its other subdomains are products (Mail, Docs, Classroom).
GOOGLE_SEARCH = re.compile(r"^(?:www\.|m\.|cse\.)?google\.[a-z]{2,3}(?:\.[a-z]{2})?$")
YANDEX = re.compile(r"(?:^|\.)yandex\.[a-z.]{2,6}$")
MASTODON = re.compile(r"(?:^|\.)(?:mastodon|mstdn|fosstodon|hachyderm)\.[a-z.]+$")
# A utm_source is free text ("linkedin", "chatgpt.com", "newsletter"): these words place the ones that name a channel.
UTM_WORDS = (
    ("ai", ("chatgpt", "openai", "perplexity", "claude", "gemini", "copilot", "deepseek", "grok")),
    ("social", ("linkedin", "twitter", "facebook", "instagram", "reddit", "hackernews", "hacker_news", "hn",
                "youtube", "tiktok", "whatsapp", "telegram", "discord", "mastodon", "bluesky", "producthunt")),
    ("search", ("google", "bing", "duckduckgo", "yahoo", "ecosia")),
)


def clean(domain) -> str:
    """'WWW.Google.com:443' -> 'google.com'. Lowercase, no port, no leading www."""
    d = str(domain or "").strip().lower()
    d = d.split("/", 1)[0].split(":", 1)[0].rstrip(".")
    return d.removeprefix("www.")


def _matches(domain: str, names: tuple) -> bool:
    return any(domain == name or domain.endswith("." + name) for name in names)


def of_domain(domain: str) -> str | None:
    """The channel a (cleaned) referring domain belongs to, or None when it is not one we recognise."""
    if _matches(domain, AI_DOMAINS):
        return "ai"                                   # before search: gemini.google.com is not a results page
    if GOOGLE_SEARCH.match(domain) or YANDEX.search(domain) or _matches(domain, SEARCH_DOMAINS) \
            or domain.startswith("search.") or ".search." in domain:
        return "search"
    if _matches(domain, SOCIAL_DOMAINS) or MASTODON.search(domain):
        return "social"
    return None


def of_utm(utm_source: str) -> str | None:
    """The channel a utm_source names, or None when it names none ('newsletter', 'deploy-check')."""
    source = clean(utm_source)
    if not source:
        return None
    found = of_domain(source)
    if found:
        return found
    words = set(re.split(r"[^a-z0-9_]+", source))
    for channel, names in UTM_WORDS:
        if any(name in words or (len(name) >= 5 and source.startswith(name)) for name in names):
            return channel
    return None


def classify(referring_domain, utm_source=None, own_hosts=frozenset()) -> str:
    """The channel of one page view. `own_hosts` are the owner's tracked hosts, already cleaned (no www)."""
    domain = clean(referring_domain)
    tagged = of_utm(utm_source) if utm_source else None
    if tagged == "ai":
        return "ai"                                   # ChatGPT tags its links and often sends no referrer at all
    if domain in DIRECT:
        if tagged:
            return tagged
        return "referral" if clean(utm_source) else "direct"      # a tagged link was followed from somewhere
    if domain in own_hosts:
        return "internal"
    return of_domain(domain) or "referral"
