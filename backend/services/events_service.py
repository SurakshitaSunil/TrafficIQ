import sqlite3

from backend.database.queries import events_total_count, recent_events
from backend.schemas import EventItem, EventsResponse


def get_events(conn: sqlite3.Connection, limit: int, offset: int) -> EventsResponse:
    rows = recent_events(conn, limit, offset)
    total = events_total_count(conn)

    items = [
        EventItem(
            id=row["id"],
            source_type=row["source_type"],
            source_name=row["source_name"],
            title=row["title"],
            url=row["url"],
            published_at=row["published_at"],
            collected_at=row["collected_at"],
        )
        for row in rows
    ]
    return EventsResponse(total=total, limit=limit, offset=offset, items=items)
