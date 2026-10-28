import json
import sqlite3
from datetime import datetime, timezone

from backend.config import DB_PATH, freshness_threshold_minutes
from backend.database.queries import events_summary, observations_summary
from backend.schemas import StatusResponse

X_STATUS_PATH = DB_PATH.parent / "x_status.json"  # written by scraping/x_status.py after every X run
X_ALERT_AFTER_FAILURES = 2  # same as scraping/x_status.ALERT_AFTER_FAILURES


def _x_status(conn: sqlite3.Connection) -> dict:
    try:
        status = json.loads(X_STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    # no status file yet (fresh install): fall back to when X posts last arrived
    last_success = status.get("last_success") or conn.execute(
        "SELECT MAX(collected_at) FROM raw_text_items WHERE source_type = 'twitter'").fetchone()[0]
    failures = status.get("consecutive_failures", 0)
    return {
        "x_last_success": last_success,
        "x_last_attempt": status.get("last_attempt"),
        "x_consecutive_failures": failures,
        "x_last_error": status.get("last_error"),
        "x_is_healthy": last_success is not None and failures < X_ALERT_AFTER_FAILURES,
    }


def get_status(conn: sqlite3.Connection) -> StatusResponse:
    obs = observations_summary(conn)
    evt = events_summary(conn)
    threshold_min = freshness_threshold_minutes()

    is_collecting = False
    if obs["latest"]:
        latest_dt = datetime.fromisoformat(obs["latest"])
        age_minutes = (datetime.now(timezone.utc) - latest_dt).total_seconds() / 60
        is_collecting = age_minutes <= threshold_min

    return StatusResponse(
        total_observations=obs["total"],
        observations_earliest=obs["earliest"],
        observations_latest=obs["latest"],
        total_events=evt["total"],
        events_earliest=evt["earliest"],
        events_latest=evt["latest"],
        is_collecting=is_collecting,
        freshness_threshold_minutes=threshold_min,
        **_x_status(conn),
    )
