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


class RouteHistoryResponse(BaseModel):
    route_name: str
    hours: int
    points: list[HistoryPoint]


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


class AlternateSuggestion(BaseModel):
    hour: int
    predicted_speed_kmh: float
    predicted_duration_minutes: float
    improvement_pct: float
    # same free-flow-ratio scale as PredictionResponse.congestion_level, always lower than it
    congestion_ratio: float
    congestion_level: str


class NearbyEventItem(BaseModel):
    id: int
    source_type: str
    source_name: str
    title: str | None = None
    url: str | None = None
    published_at: str | None = None
    traffic_relevant: bool


class NearbyEventsResponse(BaseModel):
    route_name: str
    days: int
    total: int
    limit: int
    offset: int
    items: list[NearbyEventItem]


class PredictionResponse(BaseModel):
    route_name: str
    target_datetime: str
    is_weekend: bool
    hour: int
    # Model A's naive baseline, unadjusted — kept alongside the adjusted_* fields below
    # so "with events vs without" stays directly comparable for the evaluation plan.
    predicted_speed_kmh: float | None = None
    predicted_duration_minutes: float | None = None
    distance_km: float | None = None
    bucket_level: str
    sample_size: int
    # Fusion layer (Model A baseline + Model B event detection, see fusion/fusion_service.py)
    adjustment_pct: float = 0
    adjusted_speed_kmh: float | None = None
    adjusted_duration_minutes: float | None = None
    confidence: str = "n/a"
    explanation: str = ""
    matched_events: list[MatchedEvent] = []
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
