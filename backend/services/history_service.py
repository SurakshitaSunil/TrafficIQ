import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend.database.queries import route_history
from backend.schemas import HistoryPoint, RouteHistoryResponse
from backend.services.routes_service import is_known_route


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
    return RouteHistoryResponse(route_name=route_name, hours=hours, points=points)
