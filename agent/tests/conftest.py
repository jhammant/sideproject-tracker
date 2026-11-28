"""Fixed before the runner is imported: the tracker's address the tests expect in links, and no .env file."""
import os

os.environ["SP_NO_DOTENV"] = "1"
os.environ["SP_OWNER_NAME"] = "You"
os.environ.pop("SP_TARGET_MONTHLY", None)
for setting in ("SP_ACCESS_TOKEN", "SP_AGENT_TOKEN", "SP_REQUIRE_TOKEN", "SP_OWNER_KEY"):
    os.environ.pop(setting, None)
os.environ["SP_SITE_URL"] = "https://sideprojects.labs.example"
