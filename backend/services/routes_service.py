import sqlite3

from backend.database.queries import latest_observation_per_route
from backend.database.routes_config import load_routes
from backend.schemas import RouteLatest
from backend.services.parsing import implied_speed_kmh


def get_all_routes(conn: sqlite3.Connection) -> list[RouteLatest]:
    configured = load_routes()
    latest_by_name = {row["route_name"]: row for row in latest_observation_per_route(conn)}

    results = []
    for route in configured:
        latest = latest_by_name.get(route["name"])
        if latest is None:
            results.append(
                RouteLatest(name=route["name"], origin=route["origin"], destination=route["destination"])
            )
            continue

        results.append(
            RouteLatest(
                name=route["name"],
                origin=route["origin"],
                destination=route["destination"],
                status=latest["status"],
                duration_text=latest["duration_text"],
                distance_text=latest["distance_text"],
                duration_minutes=latest["duration_minutes"],
                implied_speed_kmh=implied_speed_kmh(latest["distance_text"], latest["duration_minutes"]),
                collected_at=latest["collected_at"],
            )
        )
    return results


def is_known_route(route_name: str) -> bool:
    return any(r["name"] == route_name for r in load_routes())
