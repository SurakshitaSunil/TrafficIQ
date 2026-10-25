import math
import sqlite3
from datetime import date, datetime

from fastapi import HTTPException

from backend.database.queries import route_durations_sorted
from backend.schemas import AlternateSuggestion, PredictionResponse
from backend.services.routes_service import is_known_route
from fusion.fusion_service import get_event_adjustment
from models.prediction.naive_baseline import IST, MIN_SAMPLES_PER_BUCKET, build_speed_buckets, predict_naive

# PLACEHOLDER HEURISTICS, NOT VALIDATED NUMBERS — same status as fusion_service.py's
# adjustment formula. Flagging per explicit instruction rather than presenting these
# as tuned thresholds.
ALTERNATE_WINDOW_HOURS = 4  # how far either side of the requested hour to look for a better slot

# Congestion level — drives both the map colour (FR10) and the alternate-time suggestion,
# also placeholder heuristics: predicted duration / free-flow duration,
# where free-flow is the route's own FREE_FLOW_PERCENTILE duration (same definition as
# models/prediction/finetune_routes.py). The extra-minutes floor stops very short routes
# from turning red on rounding alone — Google reports whole minutes, so a 2-min route
# at 4 min is already "2x".
FREE_FLOW_PERCENTILE = 5
MODERATE_RATIO, HIGH_RATIO = 1.3, 1.8
MODERATE_MIN_EXTRA_MINUTES, HIGH_MIN_EXTRA_MINUTES = 1.5, 3.0


LEVEL_RANK = {"low": 0, "moderate": 1, "high": 2}


def _free_flow_minutes(conn: sqlite3.Connection, route_name: str) -> float | None:
    durations = route_durations_sorted(conn, route_name)
    if not durations:
        return None
    return float(durations[max(0, math.ceil(FREE_FLOW_PERCENTILE / 100 * len(durations)) - 1)])  # nearest-rank


def _classify(predicted_minutes: float, free_flow: float) -> tuple[float, str]:
    ratio = predicted_minutes / free_flow
    extra = predicted_minutes - free_flow
    if ratio >= HIGH_RATIO and extra >= HIGH_MIN_EXTRA_MINUTES:
        return ratio, "high"
    if ratio >= MODERATE_RATIO and extra >= MODERATE_MIN_EXTRA_MINUTES:
        return ratio, "moderate"
    return ratio, "low"


def _congestion(free_flow: float | None, predicted_minutes: float | None) -> dict:
    if free_flow is None:
        return {}
    if predicted_minutes is None:
        return {"free_flow_minutes": free_flow}
    ratio, level = _classify(predicted_minutes, free_flow)
    return {"free_flow_minutes": free_flow, "congestion_ratio": round(ratio, 2), "congestion_level": level}


def _suggest_alternate_hour(
    conn: sqlite3.Connection,
    route_name: str,
    is_weekend: bool,
    hour: int,
    current_speed_kmh: float | None,
    current: dict,
    free_flow: float | None,
) -> AlternateSuggestion | None:
    """Only offered when the requested slot is moderate/high congestion, and only for an
    hour whose congestion_level is strictly lower — the same free-flow-ratio levels the
    map is coloured by, so the suggestion can never disagree with the map.

    Model A buckets only — no re-running fusion/classifier per candidate hour, both
    for cost and because the point is just "is there a plausibly better window," not a
    fully event-aware prediction for every hour in range."""
    current_level = current.get("congestion_level")
    if free_flow is None or current_speed_kmh is None or LEVEL_RANK.get(current_level, 0) == 0:
        return None  # unknown or already low congestion — nothing worth suggesting

    buckets, _hour_only, overall = build_speed_buckets(conn, route_name)
    if overall is None:
        return None

    best: AlternateSuggestion | None = None
    for delta in range(-ALTERNATE_WINDOW_HOURS, ALTERNATE_WINDOW_HOURS + 1):
        if delta == 0:
            continue
        candidate_hour = (hour + delta) % 24
        bucket = buckets.get((is_weekend, candidate_hour))
        if not bucket or bucket["n"] < MIN_SAMPLES_PER_BUCKET or not bucket["avg_speed_kmh"]:
            continue

        # same duration formula as predict_naive, so the ratio is comparable to the current one
        duration = overall["avg_distance_km"] / bucket["avg_speed_kmh"] * 60
        ratio, level = _classify(duration, free_flow)
        if LEVEL_RANK[level] >= LEVEL_RANK[current_level]:
            continue
        if best is None or ratio < best.congestion_ratio:
            best = AlternateSuggestion(
                hour=candidate_hour,
                predicted_speed_kmh=round(bucket["avg_speed_kmh"], 1),
                predicted_duration_minutes=round(duration, 1),
                improvement_pct=round((bucket["avg_speed_kmh"] - current_speed_kmh) / current_speed_kmh * 100, 1),
                congestion_ratio=round(ratio, 2),
                congestion_level=level,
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

    free_flow = _free_flow_minutes(conn, route_name)
    congestion = _congestion(free_flow, adjusted_duration_minutes)
    alternate_suggestion = _suggest_alternate_hour(
        conn, route_name, baseline["is_weekend"], baseline["hour"], adjusted_speed_kmh, congestion, free_flow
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
        **congestion,
    )
