"""
keyword_matching.py — shared "does this raw_text_items row mention this route" logic.

Used by both fusion_service.py (event-aware prediction adjustment, items published
earlier on the target's IST day) and backend/services/nearby_events_service.py (the broader Nearby Events
feed, last N days). Extracted here so both features match on the exact same per-route
keyword list and the exact same matching rule, instead of two copies that could drift apart.

Matching rule: case-insensitive, and the keyword must start at a word boundary (nothing
alphanumeric right before it). Plain substring matching put a Hassan-district village,
"Akkihebbalu", on the Hebbal routes (fixed 2026-10-29). The end stays open, so
"Yeshwanthpura" still matches "yeshwanthpur" (BTP advisories use both spellings).
"""

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROUTES_CONFIG_PATH = ROOT / "scraping" / "routes_config.json"


def load_route_keywords(route_name: str) -> list[str]:
    with open(ROUTES_CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    for route in config.get("routes", []):
        if route["name"] == route_name:
            return [kw.lower() for kw in route.get("keywords", [])]
    return []


def fetch_keyword_matches(
    conn: sqlite3.Connection,
    keywords: list[str],
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[sqlite3.Row]:
    """raw_text_items whose title or body names at least one keyword (see module docstring),
    optionally bounded by published_at >= since and/or published_at <= until."""
    if not keywords:
        return []

    keyword_clause = " OR ".join(["LOWER(COALESCE(title, '') || ' ' || COALESCE(body, '')) LIKE ?"] * len(keywords))
    params: list = [f"%{kw}%" for kw in keywords]

    where = [f"({keyword_clause})"]
    if since is not None:
        where.append("published_at >= ?")
        params.append(since.isoformat())
    if until is not None:
        where.append("published_at <= ?")
        params.append(until.isoformat())

    rows = conn.execute(
        f"""
        SELECT id, source_type, source_name, title, body, url, published_at
        FROM raw_text_items
        WHERE {" AND ".join(where)}
        """,
        params,
    ).fetchall()
    # LIKE above is a substring prefilter; keep only matches that start at a word boundary
    pattern = re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, keywords)) + ")", re.IGNORECASE)
    return [r for r in rows if pattern.search(f"{r['title'] or ''} {r['body'] or ''}")]
