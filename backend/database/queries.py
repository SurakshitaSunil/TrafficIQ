"""Parameterized, SELECT-only SQL against data/trafficiq.db. No writes belong here."""

import sqlite3


def latest_observation_per_route(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT ro.*
        FROM route_observations ro
        INNER JOIN (
            SELECT route_name, MAX(collected_at) AS latest
            FROM route_observations
            GROUP BY route_name
        ) m ON ro.route_name = m.route_name AND ro.collected_at = m.latest
        """
    ).fetchall()


def route_history(
    conn: sqlite3.Connection, route_name: str, since_iso: str, limit: int
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT collected_at, duration_minutes, duration_text, distance_text
        FROM route_observations
        WHERE route_name = ?
          AND status = 'ok'
          AND duration_minutes IS NOT NULL
          AND collected_at >= ?
        ORDER BY collected_at ASC
        LIMIT ?
        """,
        (route_name, since_iso, limit),
    ).fetchall()


def route_durations_sorted(conn: sqlite3.Connection, route_name: str) -> list[int]:
    rows = conn.execute(
        """
        SELECT duration_minutes
        FROM route_observations
        WHERE route_name = ?
          AND status = 'ok'
          AND duration_minutes > 0
        ORDER BY duration_minutes ASC
        """,
        (route_name,),
    ).fetchall()
    return [row[0] for row in rows]


def event_probabilities(conn: sqlite3.Connection, item_ids: list[int], model: str) -> dict[int, float]:
    """Stored Model B probabilities (written by models/event_detection/classify_events.py).
    Items not classified yet are simply absent; so is everything if the table doesn't
    exist yet (classify_events.py creates it on its first run)."""
    if not item_ids:
        return {}
    try:
        rows = conn.execute(
            f"""
            SELECT item_id, probability
            FROM event_classifications
            WHERE model = ? AND item_id IN ({",".join("?" * len(item_ids))})
            """,
            (model, *item_ids),
        ).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return {}
        raise
    return {row[0]: row[1] for row in rows}


def recent_events(conn: sqlite3.Connection, limit: int, offset: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, source_type, source_name, title, url, published_at, collected_at
        FROM raw_text_items
        ORDER BY COALESCE(published_at, collected_at) DESC
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()


def events_total_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM raw_text_items").fetchone()[0]


def observations_summary(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute(
        "SELECT COUNT(*) AS total, MIN(collected_at) AS earliest, MAX(collected_at) AS latest "
        "FROM route_observations"
    ).fetchone()


def events_summary(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute(
        "SELECT COUNT(*) AS total, MIN(collected_at) AS earliest, MAX(collected_at) AS latest "
        "FROM raw_text_items"
    ).fetchone()
