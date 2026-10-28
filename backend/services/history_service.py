import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend.database.queries import route_history
from backend.schemas import AveragePoint, HistoryPoint, RouteHistoryResponse
from backend.services.routes_service import is_known_route
from models.prediction.naive_baseline import IST, build_speed_buckets, speed_for_slot

AVERAGE_LOOKAHEAD_HOURS = 4  # matches Model A's forecast horizon, so both reach the same point


def _historical_average(conn: sqlite3.Connection, route_name: str, since: datetime) -> list[AveragePoint]:
    buckets, hour_only, overall = build_speed_buckets(conn, route_name)
    if overall is None:
        return []
    t = since.astimezone(IST).replace(minute=30, second=0, microsecond=0)
    end = datetime.now(IST) + timedelta(hours=AVERAGE_LOOKAHEAD_HOURS)
    points = []
    while t <= end:
        speed, _, _ = speed_for_slot(buckets, hour_only, overall, t.weekday() >= 5, t.hour)
        if speed:
            points.append(AveragePoint(at=t.isoformat(), duration_minutes=round(overall["avg_distance_km"] / speed * 60, 1)))
        t += timedelta(hours=1)
    return points


def get_route_history(
    conn: sqlite3.Connection, route_name: str, hours: int, limit: int
) -> RouteHistoryResponse:
    if not is_known_route(route_name):
        raise HTTPException(status_code=404, detail=f"unknown route '{route_name}'")

    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = route_history(conn, route_name, since.isoformat(), limit)

    points = [
        HistoryPoint(
            collected_at=row["collected_at"],
            duration_minutes=row["duration_minutes"],
            duration_text=row["duration_text"],
            distance_text=row["distance_text"],
        )
        for row in rows
    ]
    return RouteHistoryResponse(route_name=route_name, hours=hours, points=points,
                                historical_average=_historical_average(conn, route_name, since))
