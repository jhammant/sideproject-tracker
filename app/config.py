"""Settings, all from the environment (or a `.env` file next to this repo), with safe defaults.

Every setting is listed, with what it does, in `.env.example`. Nothing here names a real machine, account or site:
anything that connects to an outside service stays off until its setting is given.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """KEY=value lines from `path` into the environment, never over a value the environment already has.
    Blank lines and # comments are skipped; one pair of surrounding quotes is removed. No interpolation."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


if os.environ.get("SP_NO_DOTENV") != "1":          # the tests set this, so a developer's .env never reaches them
    _load_dotenv(Path(os.environ.get("SP_ENV_FILE", str(ROOT / ".env"))))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_list(name: str, default: str = "") -> tuple[str, ...]:
    """A comma-separated setting as a tuple of trimmed, lower-case, non-empty parts."""
    return tuple(p.strip().lower() for p in env(name, default).split(",") if p.strip())


def monthly_target() -> float | None:
    raw = env("SP_TARGET_MONTHLY").strip()
    if not raw:
        return None
    message = "SP_TARGET_MONTHLY must be a GBP amount between 0.01 and 10000000"
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(message) from error
    if not 0.01 <= value <= 10_000_000:
        raise ValueError(message)
    return round(value, 2)


TARGET_MONTHLY = monthly_target()
OWNER_NAME = env("SP_OWNER_NAME").strip() or "You"
# Third-person references in agent instructions must distinguish the operator from the agent being addressed.
OWNER_REF = "the owner" if OWNER_NAME == "You" else OWNER_NAME
DB_PATH = Path(env("SP_DB", str(ROOT / "data" / "sideprojects.db")))
SEED_DIR = Path(env("SP_SEED_DIR", str(ROOT / "seed")))
STATIC_DIR = ROOT / "static"
# Optional read-only sources. A path that does not exist means "source not connected", never an error.
PULSE_DIR = Path(env("SP_PULSE_DIR", str(ROOT / "data" / "pulse")))     # daily stats files (days/*.json)
LOOM_REGISTRY = Path(env("SP_LOOM_REGISTRY", str(ROOT / "data" / "loom-registry.json")))
GITHUB_USER = env("GITHUB_USER")                                     # whose public repos to list; empty: off
GITHUB_TOKEN = env("GITHUB_TOKEN")                                   # optional
POSTHOG_API_KEY = env("POSTHOG_API_KEY")                             # optional
POSTHOG_HOST = env("POSTHOG_HOST", "https://eu.posthog.com")
POSTHOG_PROJECT = env("POSTHOG_PROJECT")
DISCORD_WEBHOOK = env("SP_DISCORD_WEBHOOK")                          # optional
COLLECT = env("SP_COLLECT", "0") == "1"                              # run the background collectors
# Optional. When set, approving anything that spends money also needs this key (header X-Owner-Key), which only the
# approver's browser holds. Until it is set no spending can be approved at all (the money lock).
OWNER_KEY = env("SP_OWNER_KEY")
# Only a known loopback bind may run without credentials.
ACCESS_TOKEN = env("SP_ACCESS_TOKEN").strip()
AGENT_TOKEN = env("SP_AGENT_TOKEN").strip()
REQUIRE_TOKEN = env("SP_REQUIRE_TOKEN") == "1"
INTERNAL_HOSTS = env_list("SP_INTERNAL_HOSTS", "web:8080,sideprojects:8080")
# The console's address, put in Discord messages so a link opens it.
SITE_URL = env("SP_SITE_URL", "http://127.0.0.1:8765").rstrip("/")
USER_AGENT = env("SP_USER_AGENT", "sideprojects-monitor/1.0")
# Host names (and everything under them) internal to your own network: never discovered or requested, e.g.
# "apps.myhome.example,vpn.example.net". *.ts.net, .local, .lan, .internal and the like are always private.
PRIVATE_DOMAINS = env_list("SP_PRIVATE_DOMAINS")
# The analytics loader script your sites share, if any (e.g. "stats.example.com/a.js"): the audit names it.
SHARED_LOADER = env("SP_SHARED_LOADER").strip().lower()
# The catalogues the till and demand collectors read (formats in config/README.md). A missing file: nothing to do.
TILLS_FILE = Path(env("SP_TILLS_FILE", str(ROOT / "config" / "tills.json")))
DEMAND_FILE = Path(env("SP_DEMAND_FILE", str(ROOT / "config" / "demand.json")))
# "Open in Claude Code": a session starts in the project's own folder only when that is under DEV_ROOT and not
# under any SESSION_EXCLUDE folder; otherwise in TRACKER_DIR (this repo by default).
HOME = env("SP_HOME", os.path.expanduser("~"))
DEV_ROOT = env("SP_DEV_ROOT", f"{HOME}/dev")
TRACKER_DIR = env("SP_TRACKER_DIR", str(ROOT))
SESSION_EXCLUDE = tuple(p.strip().rstrip("/") for p in env("SP_SESSION_EXCLUDE").split(",") if p.strip())
