import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

from backend.config import CORS_ORIGINS
from backend.database.connection import ensure_wal_mode, get_db
from backend.schemas import (
    EventsResponse,
    NearbyEventsResponse,
    PredictionResponse,
    RouteHistoryResponse,
    RouteLatest,
    StatusResponse,
)
from backend.services.events_service import get_events
from backend.services.history_service import get_route_history
from backend.services.nearby_events_service import get_nearby_events
from backend.services.prediction_service import get_route_prediction
from backend.services.routes_service import get_all_routes
from backend.services.status_service import get_status


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_wal_mode()
    yield


app = FastAPI(title="TrafficIQ API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/api/status", response_model=StatusResponse)
def read_status(conn: sqlite3.Connection = Depends(get_db)):
    return get_status(conn)


@app.get("/api/routes", response_model=list[RouteLatest])
def read_routes(conn: sqlite3.Connection = Depends(get_db)):
    return get_all_routes(conn)


@app.get("/api/routes/{route_name}/history", response_model=RouteHistoryResponse)
def read_route_history(
    route_name: str,
    hours: int = Query(72, ge=1, le=24 * 30),
    limit: int = Query(1000, ge=1, le=5000),
    conn: sqlite3.Connection = Depends(get_db),
):
    return get_route_history(conn, route_name, hours, limit)


@app.get("/api/routes/{route_name}/predict", response_model=PredictionResponse)
def read_route_prediction(
    route_name: str,
    date: str = Query(..., description="Target date, YYYY-MM-DD"),
    hour: int | None = Query(None, ge=0, le=23, description="Target hour, 0-23 IST (default: current hour)"),
    conn: sqlite3.Connection = Depends(get_db),
):
    return get_route_prediction(conn, route_name, date, hour)


@app.get("/api/routes/{route_name}/nearby-events", response_model=NearbyEventsResponse)
def read_nearby_events(
    route_name: str,
    days: int = Query(7, ge=1, le=90),
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    return get_nearby_events(conn, route_name, days, limit, offset)


@app.get("/api/events", response_model=EventsResponse)
def read_events(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    return get_events(conn, limit, offset)
