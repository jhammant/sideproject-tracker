"""Build the demo database: the made-up projects in demo/, the pattern catalogue in seed/, and 35 days of made-up
visitors, revenue and uptime so every page has something to show.

    python demo/load.py            # writes data/demo.db and data/demo-seed/ (both safe to delete)

`make demo` runs this and then starts the app on them. Nothing here talks to the network.
"""
import json
import random
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, seed  # noqa: E402

DATA = ROOT / "data"
DB = DATA / "demo.db"
SEED = DATA / "demo-seed"
DAYS = 35
# host -> (visitors a day, revenue a day in pounds, GitHub stars). All made up.
TRAFFIC = {
    "kettlewatch.example": (180, 3.2, 41),
    "puddleplanner.example": (420, 1.9, 12),
    "invoiceotter.example": (95, 6.5, 88),
    "api.tidepool.example": (25, 4.0, 19),
    "pebblequest.example": (260, 0.0, 230),
}
PROJECT_OF = {"kettlewatch.example": "kettlewatch", "puddleplanner.example": "puddle-planner",
              "invoiceotter.example": "invoice-otter", "api.tidepool.example": "tidepool-api",
              "pebblequest.example": "pebble-quest"}


def main() -> None:
    DATA.mkdir(exist_ok=True)
    if SEED.exists():
        shutil.rmtree(SEED)
    SEED.mkdir()
    shutil.copy(ROOT / "seed" / "playbooks.json", SEED / "playbooks.json")
    shutil.copy(ROOT / "demo" / "projects.json", SEED / "projects.json")
    shutil.copy(ROOT / "demo" / "growth.json", SEED / "growth.json")
    for suffix in ("", "-wal", "-shm"):
        Path(str(DB) + suffix).unlink(missing_ok=True)

    rng = random.Random(7)
    today = date.today()
    with db.session(DB) as conn:
        db.init(conn)
        summary = seed.run(conn, SEED)
        ids = {r["slug"]: r["id"] for r in db.rows(conn, "SELECT id, slug FROM projects")}
        for n in range(DAYS, 0, -1):
            day = (today - timedelta(days=n)).isoformat()
            growth = 1 + (DAYS - n) / 60                      # a gentle upward trend
            for host, (visitors, revenue, stars) in TRAFFIC.items():
                v = round(visitors * growth * rng.uniform(0.8, 1.2))
                conn.execute("INSERT OR REPLACE INTO host_metrics(host, day, metric, value, source) "
                             "VALUES(?, ?, 'visitors', ?, 'demo')", (host, day, v))
                conn.execute("INSERT OR REPLACE INTO host_metrics(host, day, metric, value, source) "
                             "VALUES(?, ?, 'views', ?, 'demo')", (host, day, round(v * rng.uniform(1.6, 2.6))))
                pid = ids[PROJECT_OF[host]]
                if revenue:
                    conn.execute("INSERT OR REPLACE INTO project_metrics(project_id, day, metric, value, source) "
                                 "VALUES(?, ?, 'revenue_gbp', ?, 'demo')",
                                 (pid, day, round(revenue * growth * rng.uniform(0.5, 1.5), 2)))
                conn.execute("INSERT OR REPLACE INTO project_metrics(project_id, day, metric, value, source) "
                             "VALUES(?, ?, 'stars', ?, 'demo')", (pid, day, stars + (DAYS - n) // 7))
        checked = db.now()
        for host in TRAFFIC:
            down = host == "pebblequest.example"            # one host down, so the attention list has something
            conn.execute("INSERT OR REPLACE INTO host_status(host, checked_at, ok, status_code, ms, error, cert_days, "
                         "down_since) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                         (host, checked, 0 if down else 1, None if down else 200, None if down else rng.randint(80, 400),
                          "timed out after 10 s" if down else "", 63, checked if down else None))
        conn.commit()
    print(f"demo database: {DB} ({summary['projects_added']} projects, {DAYS} days of made-up numbers)")
    print(f"demo seed: {SEED}")


if __name__ == "__main__":
    main()
