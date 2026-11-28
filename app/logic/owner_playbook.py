"""What a project's owner does at each stage and level: the growth plan (docs/GROWTH.md, "Stages and what an owner
does"), in one place. The owner brief (GET /api/projects/{slug}/owner) and
the Owner panel read it from here, and app/logic/owner.py reads the numbers (thresholds, budgets) from here too.
"""
from .. import config

# ---- stages: the work changes with traffic ----

LAUNCH_DAYS = 14                 # stage 0 lasts the first two weeks after launch
FOUND_BELOW = 100                # visitors a week: below this a test cannot tell a win from noise
CONVERSION_ABOVE = 1000          # visitors a week: above this, test the sign-up and checkout pages
SEARCH_IMPRESSIONS = 10_000      # search impressions a month that make search tests worth running early
REVENUE_CUSTOMERS = 10           # paying customers that make a site stage 4

STAGES = {
    0: {
        "name": "Launch kit",
        "when": "The first two weeks after launch",
        "work": [
            "Make the site measured: page views, plus the funnel events (signup, checkout, paid) sent with "
            "hl.track from the shared loader, once the site's privacy page allows it",
            "Make it findable: sitemap, Search Console, Bing, IndexNow",
            "Prove the till works: walk the payment path without paying",
            "List the site where its buyers look: free directories, registries, app stores",
            f"Draft the launch posts for {config.OWNER_REF} (they are posted in their name, so each one waits for their approval)",
        ],
        "tests": "No A/B tests: there is no traffic to read them on yet.",
    },
    1: {
        "name": "Getting found",
        "when": f"Under {FOUND_BELOW} visitors a week",
        "work": [
            "Work the one channel in the charter: ship pages built from the site's own data, submit listings, "
            "draft the outbound batch, find up to five demand threads",
            "Track the trend week on week",
        ],
        "tests": "No A/B tests: below about 100 visitors a week a test cannot tell a win from noise.",
    },
    2: {
        "name": "Search tests",
        "when": f"{FOUND_BELOW} to {CONVERSION_ABOVE:,} visitors a week, or {SEARCH_IMPRESSIONS:,}+ search "
                "impressions a month",
        "work": [
            "Run split tests on page groups (titles, descriptions, internal links), read from Search Console. "
            "Impressions run 10 to 100 times higher than visits, so these tests work early. This is the "
            "PailPal method: each test has a metric, a minimum count, a read-on date and an automatic stop on "
            "harm",
            "Keep working the channel between tests",
        ],
        "tests": "One experiment at a time: POST /api/experiments/{id}/start, then /read on or after read_on.",
    },
    3: {
        "name": "Conversion tests",
        "when": f"Over {CONVERSION_ABOVE:,} visitors a week",
        "work": [
            "Test the sign-up and checkout pages",
            "Test which promo-slot offer to show on which pages, and keep what wins",
        ],
        "tests": "One experiment at a time, read on the funnel (visit, signup, checkout, paid).",
    },
    4: {
        "name": "Revenue",
        "when": f"{REVENUE_CUSTOMERS} or more paying customers",
        "work": [
            "Work on getting customers started, keeping them and getting referrals",
            "Run the \"very disappointed\" survey (Sean Ellis: aim for 40%) - the survey is a mailing, so it "
            f"waits for {config.OWNER_REF}",
            f"Propose prices (prices always wait for {config.OWNER_REF})",
        ],
        "tests": "One experiment at a time, read on paying customers and revenue.",
    },
}

# Every stage, every site: Google treats pages made at scale mainly to rank as spam ("scaled content abuse").
ALWAYS = [
    "No page without data behind it: every page answers a real question from data the site holds",
    "One channel per site (the charter names it); the others are only tested cheaply",
    "Each week: one experiment, or one batch of channel work, and one line for Monday's summary",
    "Every month: a scorecard, the kill rule (no paying customer by the kill date parks the site), and a "
    "proposal to move up or down a stage",
]

# ---- levels: autonomy it earns ----

PROMOTE_AFTER = 3                # merged changes in a row, with no harm, that earn level 2

LEVELS = {
    1: {
        "name": "Propose",
        "may": [
            "Read everything: the site, its repository, the tracker and its analytics",
            f"Open pull requests and propose actions; {config.OWNER_REF} merges and approves",
            "Log experiments and their results, tasks and notes",
        ],
        "moves": f"Up to level 2 after {PROMOTE_AFTER} pull requests in a row are merged and none did harm "
                 "(POST /api/projects/{slug}/owner/outcome with each pull request's address). The third merge "
                 f"asks {config.OWNER_REF} to confirm the raise, with the pull requests listed, because the tracker cannot check "
                 f"merges itself yet. {config.OWNER_REF} can also raise it by hand.",
    },
    2: {
        "name": "Ship within limits",
        "may": [
            "Everything level 1 may do",
            "Ship reversible changes on its own, each with an automatic undo if a number drops: titles, "
            "descriptions and internal links; pages built from the site's data; promo-slot offers; free "
            "directory listings; split tests",
        ],
        "moves": "It stays at this level. Any harm sends the site back to level 1.",
    },
}

NEVER = [
    f"Anything in {config.OWNER_REF}'s name (posts, emails, messages, submissions)",
    "Any mailing to users or subscribers",
    "Money: ads, paid listings, a new domain, a paid plan. A spend can only be proposed, with the exact amount",
    "Prices",
    "Deleting or migrating data",
    "New accounts",
    "Legal text: licences, privacy and terms pages, claims that are not measured",
]

# ---- what an owner's runs may cost (US dollars a week, as the engines report cost) ----

BUDGET_USD = {0: 3.0, 1: 3.0, 2: 8.0, 3: 15.0, 4: 15.0}

CADENCES = ("daily", "weekly")


def stage_text(number: int) -> dict:
    """One stage as the brief shows it: its name, when it applies, the week's work and the rules for every stage."""
    found = STAGES[number]
    return {"number": number, **found, "always": ALWAYS}


def level_text(number: int) -> dict:
    """One level as the brief shows it: what the owner may do now, how it moves, and what it never does."""
    return {"number": number, **LEVELS[number], "never": NEVER}
