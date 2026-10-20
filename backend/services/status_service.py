import sqlite3
from datetime import datetime, timezone

from backend.config import freshness_threshold_minutes
from backend.database.queries import events_summary, observations_summary
from backend.schemas import StatusResponse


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
    )
