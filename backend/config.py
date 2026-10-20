import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("TRAFFICIQ_DB_PATH", str(ROOT / "data" / "trafficiq.db")))
ROUTES_CONFIG_PATH = ROOT / "scraping" / "routes_config.json"

CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]


def poll_interval_minutes() -> int:
    with open(ROUTES_CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    return config.get("poll_interval_minutes", 20)


# how stale the newest observation can be before /api/status reports collection as stopped —
# gives headroom for scraper retries/backoff and the offline-reconnect cooldown in scheduler.py
def freshness_threshold_minutes() -> int:
    override = os.environ.get("TRAFFICIQ_FRESHNESS_OVERRIDE_MINUTES")
    if override:
        return int(override)
    with open(ROUTES_CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    return max(3 * config.get("poll_interval_minutes", 20), 60)
