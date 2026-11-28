"""Rebuild the synthetic Pulse days and Wikipedia monthly series with the standard library."""
import json
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent
DAYS = ("2026-11-04", "2026-11-11", "2026-11-18", "2026-11-19")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def pulse_days():
    # An absent sample means the host did not appear in that day's file.
    visitors = {
        "glazefolio.example": (71, 84, 65, 91),
        "kilnroster.example": (26, 39, 34, 47),
        "tilebarter.example": (None, 22, 18, 31),
        "slipchart.example": (46, None, 53, 42),
        "wheel.studio.example": (19, 15, None, None),
        "sample.shed.example": (None, None, 12, 24),
    }
    star_series = {
        "FixtureGlazeDeck": (81, 94, 96),
        "fixture-kiln-dial": (25, 28, 33),
        "fixture-tile-roll": (14, 20, 19),
        "fixture-clay-index": (53, 64, 67),
    }
    for index, day in enumerate(DAYS):
        sites = {}
        for station, (host, series) in enumerate(visitors.items(), start=1):
            people = series[index]
            if people is None:
                continue
            callers = people + 7 * station
            sites[host] = {
                "visitors": people, "views": people * 3 + station,
                "errors": (station + index) % 4,
                "callers": callers, "calls": callers * 5 + station, "source": "edge",
            }
        stars = None
        if index:
            repos = {repo: samples[index - 1] for repo, samples in star_series.items()}
            stars = {"total": sum(repos.values()), "repos": repos}
        snapshot = {"day": day, "sites": sites, "stars": stars, "revenue": {},
                    "missing": ["PostHog", "AdSense", "Stripe"], "failed": []}
        if index >= 2:
            snapshot["unmeasured"] = {}
        write_json(FIXTURES / "pulse" / "days" / f"{day}.json", snapshot)


def wikipedia_months():
    # April through March for two years, with a seasonal peak and a larger second year.
    seasonal = (283, 328, 404, 351, 317, 255, 210, 178, 149, 165, 202, 241)
    items = []
    for offset in range(24):
        year, month = divmod(3 + offset, 12)
        items.append({"timestamp": f"{2024 + year}{month + 1:02d}0100",
                      "views": seasonal[offset % 12] + 67 * (offset // 12),
                      "article": "Orchard_pail_exchange"})
    write_json(FIXTURES / "radar" / "wikipedia_waste_collection.json", {"items": items})


if __name__ == "__main__":
    pulse_days()
    wikipedia_months()
