"""
nearby_events_service.py — the "Nearby Events" feed from the original pitch deck
(not present in the later requirements doc — see conversation): route-scoped
raw_text_items matched by a two-layer filter, independent of Model B's classifier.

Deliberately broader than fusion_service.py's event-aware adjustment: a cultural
fair or exhibition Model B correctly labels traffic-irrelevant (it doesn't disrupt
traffic) is still worth surfacing here as a "nearby happening." Model B's verdict is
only used to set a traffic_relevant flag per item for the frontend to badge — never to
exclude anything, unlike fusion_service.py.

MODEL B HERE IS THE FINE-TUNED GEMMA 3 270M (since 2026-10-28), read from the
event_classifications table that the scheduler fills via
models/event_detection/classify_events.py — never run per request (~0.2-0.5 s per item
on CPU). An item the scheduler hasn't reached yet gets traffic_relevant=None (no badge).
fusion_service.py deliberately still uses the TF-IDF prototype: Gemma's precision on
non-X content (0.36 on the test split) isn't yet trusted to drive the travel-time
adjustment, while a wrong badge here costs nothing.

TWO-LAYER FILTER:
  1. Location layer (fusion.keyword_matching, shared with fusion_service.py) — does
     the item mention this route's locality/landmark keywords at all.
  2. Event-type layer (EVENT_TYPE_PHRASES below, local to this feature) — does the
     item actually read as an event worth attending, not just route-adjacent news.

EVENT_TYPE_PHRASES is deliberately multi-word. An earlier single-word list (festival,
mela, exhibition, fair, gig, concert, procession, expo, carnival, celebration,
marathon, tournament, fest, program, workshop, performance) was sanity-checked
against 14 days of raw_text_items: 184 keyword hits, but a manual review of the first
20 found only ~5-6 genuine events — the rest were single ambiguous words matching
unrelated political/legal/sports/retail-marketing content (worst offenders: bare
"fest" matching "festive season" marketing copy, bare "fair" matching "fair use"/
"fair share", bare "program"/"programme" matching government and academic programs,
bare "performance" matching sports results, bare "celebration" matching a retail
product-collection name). Replaced with tight phrases instead of re-adding those
words — prefer under-matching to repeating that noise.
"""

import re
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend.database.queries import event_probabilities
from backend.schemas import NearbyEventItem, NearbyEventsResponse
from backend.services.routes_service import is_known_route
from fusion.keyword_matching import fetch_keyword_matches, load_route_keywords

GEMMA_MODEL_NAME = "gemma3-270m-lora"  # = classify_events.MODEL_NAME (not imported: that pulls in torch)
BADGE_THRESHOLD = 0.5  # the checkpoint's own decision threshold; see tune_threshold.py before changing

EVENT_TYPE_PHRASES = [
    "food festival",
    "cultural programme",
    "literary fest",
    "exhibition",
    "mela",
    "carnival",
    "immersion procession",
]

# Word-boundary, not substring: plain "mela" in phrase matched "melatonin" in a Reddit
# post's body text during verification (same class of bug as bare "fest" matching
# "festive" in the original 16-word list) — \b prevents that without weakening the
# multi-word phrases, which were already effectively safe as substrings.
_EVENT_TYPE_PATTERNS = [re.compile(r"\b" + re.escape(phrase) + r"\b", re.IGNORECASE) for phrase in EVENT_TYPE_PHRASES]


def _is_event_type_match(row: sqlite3.Row) -> bool:
    text = f"{row['title'] or ''} {row['body'] or ''}"
    return any(pattern.search(text) for pattern in _EVENT_TYPE_PATTERNS)


def get_nearby_events(
    conn: sqlite3.Connection, route_name: str, days: int, limit: int, offset: int
) -> NearbyEventsResponse:
    if not is_known_route(route_name):
        raise HTTPException(status_code=404, detail=f"unknown route '{route_name}'")

    keywords = load_route_keywords(route_name)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = fetch_keyword_matches(conn, keywords, since=since)  # layer 1: location
    rows = [r for r in rows if _is_event_type_match(r)]  # layer 2: event-type
    rows = sorted(rows, key=lambda r: r["published_at"] or "", reverse=True)

    total = len(rows)
    page = rows[offset : offset + limit]

    probabilities = event_probabilities(conn, [row["id"] for row in page], GEMMA_MODEL_NAME)

    items = [
        NearbyEventItem(
            id=row["id"],
            source_type=row["source_type"],
            source_name=row["source_name"],
            title=row["title"],
            url=row["url"],
            published_at=row["published_at"],
            traffic_relevant=(probabilities[row["id"]] >= BADGE_THRESHOLD) if row["id"] in probabilities else None,
            traffic_relevance_probability=probabilities.get(row["id"]),
        )
        for row in page
    ]
    return NearbyEventsResponse(
        route_name=route_name, days=days, total=total, limit=limit, offset=offset, items=items
    )
