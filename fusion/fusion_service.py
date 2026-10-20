"""
fusion_service.py — combines Model B's (prototype) event detection with Model A's
naive baseline, producing the event-aware adjustment layered on top of a route's
predicted travel time.

Lives in fusion/ rather than models/event_detection/ — this is the project's
designated "combine Model A + Model B into one explainable prediction" stage per
CLAUDE.md's architecture, not part of Model B itself.

Keyword matching (load_route_keywords/fetch_keyword_matches) and classifier loading
(load_classifier/predict_traffic_relevant) live in fusion/keyword_matching.py and
fusion/classifier.py — both are shared with the broader Nearby Events feed
(backend/services/nearby_events_service.py), which matches the same per-route
keywords but deliberately does NOT filter by the classifier the way this module does:
this module only cares about traffic-disrupting events, Nearby Events surfaces any
locally interesting happening a keyword matches.

ADJUSTMENT FORMULA IS A PLACEHOLDER HEURISTIC, NOT A VALIDATED MODEL:
    adjustment_pct = min(10 * num_matched_events, 40)
i.e. +10% predicted duration per matched event, capped at +40%. This number was not
fit or validated against any ground truth of how much a given event actually slows a
route down — it exists so the fusion layer has *something* end-to-end to wire up and
evaluate later. Tune or replace it once there's event-day vs. non-event-day actuals
to calibrate against (see CLAUDE.md's evaluation plan).
"""

import sqlite3
from datetime import date, datetime, timedelta, timezone

from fusion.classifier import load_classifier, predict_traffic_relevant
from fusion.keyword_matching import fetch_keyword_matches, load_route_keywords

EVENT_WINDOW_DAYS = 3
PCT_PER_EVENT = 10
MAX_ADJUSTMENT_PCT = 40
EXPLANATION_TITLE_LIMIT = 3  # how many matched titles to name before "and N more"

_NO_EVENTS = {
    "adjustment_pct": 0,
    "confidence": "n/a",
    "explanation": "No traffic-relevant events detected near this route/date.",
    "matched_events": [],
}


def _confidence_for(n_matched: int) -> str:
    if n_matched == 0:
        return "n/a"
    if n_matched == 1:
        return "low"
    if n_matched <= 3:
        return "medium"
    return "high"


def _build_explanation(matched_titles: list[str]) -> str:
    shown = matched_titles[:EXPLANATION_TITLE_LIMIT]
    rest = len(matched_titles) - len(shown)
    joined = "; ".join(shown)
    if rest > 0:
        joined += f"; and {rest} more"
    return f"{len(matched_titles)} event(s) detected: {joined}"


def get_event_adjustment(conn: sqlite3.Connection, route_name: str, target_date: date) -> dict:
    """Returns:
        {
            "adjustment_pct": float,
            "confidence": "n/a" | "low" | "medium" | "high",
            "explanation": str,
            "matched_events": [{"id", "title", "url", "published_at"}, ...],
        }
    """
    keywords = load_route_keywords(route_name)
    window_start = datetime.combine(target_date - timedelta(days=EVENT_WINDOW_DAYS), datetime.min.time(), timezone.utc)
    window_end = datetime.combine(target_date + timedelta(days=EVENT_WINDOW_DAYS), datetime.max.time(), timezone.utc)
    candidates = fetch_keyword_matches(conn, keywords, since=window_start, until=window_end)

    if not candidates:
        return _NO_EVENTS

    model = load_classifier()
    texts = [f"{row['title'] or ''} {row['body'] or ''}".strip() for row in candidates]
    is_relevant = predict_traffic_relevant(model, texts)

    matched = [row for row, relevant in zip(candidates, is_relevant) if relevant]
    if not matched:
        return _NO_EVENTS

    adjustment_pct = min(PCT_PER_EVENT * len(matched), MAX_ADJUSTMENT_PCT)
    return {
        "adjustment_pct": adjustment_pct,
        "confidence": _confidence_for(len(matched)),
        "explanation": _build_explanation([row["title"] for row in matched]),
        "matched_events": [
            {"id": row["id"], "title": row["title"], "url": row["url"], "published_at": row["published_at"]}
            for row in matched
        ],
    }
