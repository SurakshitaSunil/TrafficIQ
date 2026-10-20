import sqlite3
from datetime import date, datetime

from fastapi import HTTPException

from backend.schemas import AlternateSuggestion, PredictionResponse
from backend.services.routes_service import is_known_route
from fusion.fusion_service import get_event_adjustment
from models.prediction.naive_baseline import IST, MIN_SAMPLES_PER_BUCKET, build_speed_buckets, predict_naive

# PLACEHOLDER HEURISTICS, NOT VALIDATED NUMBERS — same status as fusion_service.py's
# adjustment formula. Flagging per explicit instruction rather than presenting these
# as tuned thresholds.
CONGESTION_THRESHOLD_PCT = 20  # fused speed this much below the route's own historical average counts as "high congestion"
ALTERNATE_MIN_IMPROVEMENT_PCT = 15  # candidate hour must beat the requested hour's fused speed by at least this much
ALTERNATE_WINDOW_HOURS = 4  # how far either side of the requested hour to look for a better slot


def _suggest_alternate_hour(
    conn: sqlite3.Connection,
    route_name: str,
    is_weekend: bool,
    hour: int,
    current_speed_kmh: float | None,
) -> AlternateSuggestion | None:
    """Model A buckets only — no re-running fusion/classifier per candidate hour, both
    for cost and because the point is just "is there a plausibly better window," not a
    fully event-aware prediction for every hour in range."""
    if current_speed_kmh is None:
        return None

    buckets, _hour_only, overall = build_speed_buckets(conn, route_name)
    if overall is None:
        return None

    if current_speed_kmh > overall["avg_speed_kmh"] * (1 - CONGESTION_THRESHOLD_PCT / 100):
        return None  # not congested enough relative to this route's own average to bother suggesting anything

    best: AlternateSuggestion | None = None
    for delta in range(-ALTERNATE_WINDOW_HOURS, ALTERNATE_WINDOW_HOURS + 1):
        if delta == 0:
            continue
        candidate_hour = (hour + delta) % 24
        bucket = buckets.get((is_weekend, candidate_hour))
        if not bucket or bucket["n"] < MIN_SAMPLES_PER_BUCKET:
            continue

        improvement_pct = (bucket["avg_speed_kmh"] - current_speed_kmh) / current_speed_kmh * 100
        if improvement_pct >= ALTERNATE_MIN_IMPROVEMENT_PCT and (best is None or improvement_pct > best.improvement_pct):
            best = AlternateSuggestion(
                hour=candidate_hour,
                predicted_speed_kmh=round(bucket["avg_speed_kmh"], 1),
                improvement_pct=round(improvement_pct, 1),
            )

    return best


def get_route_prediction(
    conn: sqlite3.Connection, route_name: str, date_str: str, hour: int | None
) -> PredictionResponse:
    if not is_known_route(route_name):
        raise HTTPException(status_code=404, detail=f"unknown route '{route_name}'")

    try:
        target_date = date.fromisoformat(date_str)
    except ValueError:
        raise HTTPException(status_code=400, detail="date must be in YYYY-MM-DD format")

    if hour is None:
        hour = datetime.now(IST).hour
    target_datetime = datetime(target_date.year, target_date.month, target_date.day, hour, tzinfo=IST)

    baseline = predict_naive(conn, route_name, target_datetime)
    if baseline is None:
        raise HTTPException(status_code=404, detail=f"no historical observations yet for route '{route_name}'")

    event_adjustment = get_event_adjustment(conn, route_name, target_date)

    adjusted_duration_minutes = None
    adjusted_speed_kmh = None
    baseline_duration = baseline["predicted_duration_minutes"]
    baseline_speed = baseline["predicted_speed_kmh"]
    if baseline_duration is not None and baseline_speed is not None:
        factor = 1 + event_adjustment["adjustment_pct"] / 100
        adjusted_duration_minutes = round(baseline_duration * factor, 1)
        adjusted_speed_kmh = round(baseline_speed / factor, 1)

    alternate_suggestion = _suggest_alternate_hour(
        conn, route_name, baseline["is_weekend"], baseline["hour"], adjusted_speed_kmh
    )

    return PredictionResponse(
        route_name=route_name,
        **baseline,
        adjustment_pct=event_adjustment["adjustment_pct"],
        adjusted_duration_minutes=adjusted_duration_minutes,
        adjusted_speed_kmh=adjusted_speed_kmh,
        confidence=event_adjustment["confidence"],
        explanation=event_adjustment["explanation"],
        matched_events=event_adjustment["matched_events"],
        alternate_suggestion=alternate_suggestion,
    )
