"""stage: every project's growth stage (0 launch kit .. 4 revenue), worked out once a day from numbers the tracker
already holds: visitors in the last 7 days, search impressions over 30 days (the `gsc` collector) and paying
customers. Nothing is fetched from outside. A stage the owner pinned is kept; the job still records what the numbers
say and why. The rules are in app/logic/owner.py (`classify`) and app/logic/owner_playbook.py.
"""
from ..logic import owner


def collect(conn) -> str:
    return owner.classify_all(conn)
