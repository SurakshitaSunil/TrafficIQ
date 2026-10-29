from pydantic import BaseModel


class RouteLatest(BaseModel):
    name: str
    origin: str
    destination: str
    status: str | None = None
    duration_text: str | None = None
    distance_text: str | None = None
    duration_minutes: int | None = None
    implied_speed_kmh: float | None = None
    collected_at: str | None = None


class HistoryPoint(BaseModel):
    collected_at: str
    duration_minutes: int
    duration_text: str | None = None
    distance_text: str | None = None


class AveragePoint(BaseModel):
    at: str  # IST, middle of the hour
    duration_minutes: float


class RouteHistoryResponse(BaseModel):
    route_name: str
    hours: int
    points: list[HistoryPoint]
    # historical-average baseline per hour (same buckets as /predict's fallback), from the
    # window start to AVERAGE_LOOKAHEAD_HOURS ahead, so the chart can show "typical" vs actual
    historical_average: list[AveragePoint] = []


class EventItem(BaseModel):
    id: int
    source_type: str
    source_name: str
    title: str | None = None
    url: str | None = None
    published_at: str | None = None
    collected_at: str


class EventsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[EventItem]


class MatchedEvent(BaseModel):
    id: int
    title: str | None = None
    url: str | None = None
    published_at: str | None = None
    source_type: str | None = None
    source_label: str | None = None  # e.g. "Traffic Advisory — Bengaluru Traffic Police"
    text: str | None = None  # full original post (line breaks kept), shown once on the dashboard


class AlternateSuggestion(BaseModel):
    hour: int
    predicted_speed_kmh: float
    predicted_duration_minutes: float
    improvement_pct: float
    # same free-flow-ratio scale as PredictionResponse.congestion_level, always lower than it
    congestion_ratio: float
    congestion_level: str


class HorizonForecast(BaseModel):
    minutes_ahead: int  # after PredictionResponse.forecast_anchor
    target_time: str
    predicted_duration_minutes: float


class NearbyEventItem(BaseModel):
    id: int
    source_type: str
    source_name: str
    title: str | None = None
    url: str | None = None
    published_at: str | None = None
    matched_place: str | None = None  # route keyword/venue the item names (route scope only)
    # Model B (Gemma) verdict from the stored event_classifications; None = not classified yet
    traffic_relevant: bool | None = None
    traffic_relevance_probability: float | None = None


class NearbyEventsResponse(BaseModel):
    route_name: str
    days: int
    total: int
    limit: int
    offset: int
    items: list[NearbyEventItem]
    scope: str = "route"  # "route" (venue/place match) | "city" (city-wide fallback)
    scope_label: str = "Near your route"


class PredictionResponse(BaseModel):
    route_name: str
    target_datetime: str
    is_weekend: bool
    hour: int
    # The travel-time forecast before any event adjustment — kept alongside the adjusted_*
    # fields below so "with events vs without" stays directly comparable for evaluation.
    # From Model A (fine-tuned DAE) when the target is within its 4 h horizon of the newest
    # data, else the historical average (bucket_level/sample_size describe that baseline).
    predicted_speed_kmh: float | None = None
    predicted_duration_minutes: float | None = None
    distance_km: float | None = None
    bucket_level: str
    sample_size: int
    forecast_model: str = "historical_average"  # "model_a_dae" | "historical_average"
    forecast_horizon_minutes: int | None = None  # Model A step used: 20, 40, ... 240
    forecast_anchor: str | None = None  # IST start of the newest 20-min bin Model A forecasts from
    # Model A at 20/60/120/180/240 min ahead of forecast_anchor — present whenever Model A can
    # forecast this route, even when the requested target itself fell back to the average
    model_a_horizons: list[HorizonForecast] = []
    model_a_unavailable_reason: str | None = None
    historical_average_duration_minutes: float | None = None  # always present, for comparison
    # Fusion layer (forecast + Model B event detection, see fusion/fusion_service.py);
    # explanation = one plain-language line for users (no model/file names);
    # technical_explanation = which forecast was used, the evidence behind the adjustment
    adjustment_pct: float = 0
    adjusted_speed_kmh: float | None = None
    adjusted_duration_minutes: float | None = None
    confidence: str = "n/a"
    explanation: str = ""
    technical_explanation: str = ""
    matched_events: list[MatchedEvent] = []  # lead post first
    # Alternate time-slot suggestion (Model A buckets only, see prediction_service.py) —
    # offered only when congestion_level is moderate/high, for an hour with a lower level
    alternate_suggestion: AlternateSuggestion | None = None
    # Congestion of the event-adjusted prediction vs the route's free-flow time — drives the
    # green/amber/red route colour on the map (see prediction_service._congestion)
    free_flow_minutes: float | None = None
    congestion_ratio: float | None = None
    congestion_level: str = "unknown"  # "low" | "moderate" | "high" | "unknown"


class StatusResponse(BaseModel):
    total_observations: int
    observations_earliest: str | None
    observations_latest: str | None
    total_events: int
    events_earliest: str | None
    events_latest: str | None
    is_collecting: bool
    freshness_threshold_minutes: int
    # X/Twitter collection health (scraping/x_status.py) — X is the one source that can
    # silently break (locked/logged-out account), so its staleness is surfaced on its own
    x_last_success: str | None = None
    x_last_attempt: str | None = None
    x_consecutive_failures: int = 0
    x_last_error: str | None = None
    x_is_healthy: bool = False
