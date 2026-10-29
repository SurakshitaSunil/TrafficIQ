import math
import sqlite3
import sys
import threading
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException

from backend.database.queries import route_durations_sorted
from backend.schemas import AlternateSuggestion, HorizonForecast, PredictionResponse
from backend.services.routes_service import is_known_route
from fusion.fusion_service import APPLY_EVENT_ADJUSTMENT, get_event_adjustment
from models.prediction.naive_baseline import IST, MIN_SAMPLES_PER_BUCKET, build_speed_buckets, predict_naive

# route_forecaster.py imports its siblings (finetune_routes, pretrain_dae) as top-level modules
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "models" / "prediction"))
from route_forecaster import REPORT_HORIZONS_MIN, RouteForecaster  # noqa: E402

# Model A (fine-tuned DAE) is loaded once per process and its forecast for all routes is
# recomputed only when new route_observations arrive (~every 20 min), not per request.
_model_a: RouteForecaster | None = None
_model_a_forecast = None
_model_a_key = None
_model_a_lock = threading.Lock()

# PLACEHOLDER HEURISTICS, NOT VALIDATED NUMBERS (unlike fusion_service.py's event
# adjustment, which is measured by evaluation/event_effect.py). Flagging per explicit
# instruction rather than presenting these as tuned thresholds.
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


def _model_a_forecast_for(conn: sqlite3.Connection):
    global _model_a, _model_a_forecast, _model_a_key
    key = conn.execute("SELECT COUNT(*), MAX(collected_at) FROM route_observations").fetchone()
    with _model_a_lock:
        if _model_a is None:
            _model_a = RouteForecaster.load()
        if key != _model_a_key:
            _model_a_forecast, _model_a_key = _model_a.forecast(conn), key
        return _model_a, _model_a_forecast


def _model_a_prediction(conn: sqlite3.Connection, route_name: str, target: datetime) -> tuple[dict | None, str | None, dict | None]:
    """(prediction, reason, live). prediction is None (with a reason) when Model A doesn't cover
    this route/time; live = {"anchor", "horizons"} whenever Model A can forecast the route at
    all, even if the requested target is outside its 4 h — the dashboard chart always shows
    it. Never raises: a Model A failure falls back to the historical average."""
    try:
        model, forecast = _model_a_forecast_for(conn)
    except Exception:
        traceback.print_exc()
        return None, "Model A failed to run (see backend log).", None
    if route_name not in forecast.minutes:
        return None, "Model A wasn't trained on this route.", None
    if forecast.usable[route_name]:
        return None, forecast.usable[route_name], None
    minutes = forecast.minutes[route_name]
    live = {
        "anchor": forecast.anchor,
        "horizons": [
            HorizonForecast(minutes_ahead=h, target_time=(forecast.anchor + timedelta(minutes=h)).isoformat(),
                            predicted_duration_minutes=round(float(minutes[h // model.step_minutes - 1]), 1))
            for h in REPORT_HORIZONS_MIN
        ],
    }
    step = model.step_for(forecast, target)
    if step is None and target < forecast.anchor:
        return None, f"Model A only forecasts forward from the newest traffic data ({forecast.anchor:%d %b %H:%M} IST).", live
    if step is None:
        last = forecast.anchor + timedelta(minutes=model.H * model.step_minutes)
        return None, f"Model A only covers the 4 h after the newest traffic data (up to {last:%d %b %H:%M} IST).", live
    return {"duration": float(minutes[step - 1]), "horizon_minutes": step * model.step_minutes,
            "anchor": forecast.anchor}, None, live


NORMAL_BAND_PCT = 5  # live forecast within ±5% of the usual time reads as "about normal"


def _plain_summary(event: dict, forecast_model: str, duration: float | None, usual: float | None,
                   is_weekend: bool, hour: int) -> str:
    """One plain-language line for the dashboard, with no model names or evidence citations
    (those are in technical_explanation)."""
    pct = event["adjustment_pct"]
    kind = event["event_kind"]
    if kind == "recent_advisory" and pct:
        line = f"Traffic is about {pct:g}% busier than usual due to a nearby reported incident."
    elif kind == "same_day_advisory" and pct:
        line = f"Traffic is about {pct:g}% busier than usual due to a traffic advisory near this route earlier in the day."
    elif forecast_model == "model_a_dae" and duration and usual:
        diff = (duration - usual) / usual * 100
        if abs(diff) < NORMAL_BAND_PCT:
            line = "Traffic looks about normal for this time of day, based on current road conditions."
        else:
            line = (f"Traffic is about {abs(diff):.0f}% {'busier' if diff > 0 else 'lighter'} than usual "
                    "for this time of day, based on current road conditions.")
    else:
        line = f"Expect typical {'weekend' if is_weekend else 'weekday'} traffic for {hour:02d}:00."
        if kind == "none":
            line += " No incidents reported near this route so far."
    # explanation-only fusion (pct == 0): the incident is named, not priced in
    if kind == "recent_advisory" and not pct:
        line += " Traffic police reported an incident near this route shortly before this time, which may add delay."
    elif kind == "same_day_advisory" and not pct:
        line += " Traffic police reported an incident near this route earlier that day."
    if kind == "news":
        line += " A news report mentions this area, but news reports rarely change travel times, so the estimate is unchanged."
    return line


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

    historical_average_minutes = baseline["predicted_duration_minutes"]
    model_a, model_a_reason, model_a_live = _model_a_prediction(conn, route_name, target_datetime)
    if model_a is not None and baseline["distance_km"]:
        forecast_model = "model_a_dae"
        baseline_duration = round(model_a["duration"], 1)
        baseline_speed = round(baseline["distance_km"] / model_a["duration"] * 60, 1)
        basis = (f"Model A forecast for {model_a['horizon_minutes']} min after the newest traffic reading "
                 f"({model_a['anchor']:%H:%M} IST): {baseline_duration:g} min.")
    else:
        forecast_model = "historical_average"
        baseline_duration = historical_average_minutes
        baseline_speed = baseline["predicted_speed_kmh"]
        basis = (f"Historical average for a {'weekend' if baseline['is_weekend'] else 'weekday'} at {hour}:00: "
                 f"{baseline_duration:g} min. {model_a_reason or 'Model A unavailable.'}")
        model_a = None

    # explanation-only since 2026-10-29 (APPLY_EVENT_ADJUSTMENT); if re-enabled, the measured
    # effect is relative to the slot's historical normal, so only on top of that baseline —
    # see fusion/fusion_service.py's docstring
    event_adjustment = get_event_adjustment(conn, route_name, target_datetime,
                                            apply_adjustment=APPLY_EVENT_ADJUSTMENT
                                            and forecast_model == "historical_average")

    adjusted_duration_minutes = None
    adjusted_speed_kmh = None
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
        **(baseline | {"predicted_duration_minutes": baseline_duration, "predicted_speed_kmh": baseline_speed}),
        forecast_model=forecast_model,
        forecast_horizon_minutes=model_a["horizon_minutes"] if model_a else None,
        forecast_anchor=model_a_live["anchor"].isoformat() if model_a_live else None,
        model_a_horizons=model_a_live["horizons"] if model_a_live else [],
        model_a_unavailable_reason=model_a_reason,
        historical_average_duration_minutes=historical_average_minutes,
        adjustment_pct=event_adjustment["adjustment_pct"],
        adjusted_duration_minutes=adjusted_duration_minutes,
        adjusted_speed_kmh=adjusted_speed_kmh,
        confidence=event_adjustment["confidence"],
        explanation=_plain_summary(event_adjustment, forecast_model, baseline_duration, historical_average_minutes,
                                   baseline["is_weekend"], hour),
        technical_explanation=f"{basis} {event_adjustment['explanation']}",
        matched_events=event_adjustment["matched_events"],
        alternate_suggestion=alternate_suggestion,
        **congestion,
    )
