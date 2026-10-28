"""
naive_baseline.py — Model A's naive historical-average baseline.

Per the project's evaluation plan (see CLAUDE.md, "Standing decisions"), this is not
optional scaffolding — it is the comparison point every later Model A iteration
(pretrained on PeMS/METR-LA, fine-tuned on route_observations) has to beat on
MAE/RMSE/MAPE. It ships as a plain function, not a trained artifact: there's nothing
to fit besides grouping and averaging.

BUCKETING LOGIC (pseudocode — this is what to walk through in a presentation):

    # 1. Build the lookup table from history, once per route
    for each historical reading r of route R where status == 'ok':
        r.speed_kmh = distance_km(r) / (duration_minutes(r) / 60)
        r.local_dt  = to_ist(r.collected_at)              # stored timestamps are UTC;
                                                            # "hour of day" only means
                                                            # something in local time
        r.day_type  = WEEKEND if r.local_dt.weekday() in {Sat, Sun} else WEEKDAY
        r.hour      = r.local_dt.hour                      # 0-23, local clock
    optionally drop r if |distance_km(r) - median distance of R| / median > 30%
                                                            # Google took a different path

    bucket[(day_type, hour)]      = average(speed_kmh of every r in that bucket)
    hour_only[hour]               = average(speed_kmh of every r at that hour, either day_type)
    route_average                 = average(speed_kmh of every r for route R)

    # 2. Predict for route R at a target local datetime T
    key = (day_type(T), hour(T))
    if bucket[key] exists and has >= MIN_SAMPLES readings:
        predicted_speed = bucket[key]                       # level: exact bucket
    elif hour_only[hour(T)] exists:
        predicted_speed = hour_only[hour(T)]                 # level: hour-only fallback
    else:
        predicted_speed = route_average                      # level: route-average fallback

    predicted_duration = average_distance_km(R) / predicted_speed * 60

The three-level fallback exists because a fresh route or an unusual hour can have too
few (or zero) readings in its exact bucket to average meaningfully — dropping first to
"same hour, either day type" and then to the route's overall average keeps the
function total (it always returns a number if the route has *any* history), while
still preferring the most specific estimate available.
"""

import argparse
import re
import sqlite3
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "trafficiq.db"

# Fixed offset, not zoneinfo/pytz: India has one timezone and no DST, so this needs no
# tzdata package (zoneinfo has none bundled on Windows) to be correct.
IST = timezone(timedelta(hours=5, minutes=30))

# Below this many readings, an (day_type, hour) average is too noisy to trust on its
# own — fall back to a coarser bucket instead. 23 days of data at a 20-min poll interval
# gives ~30-40 readings per bucket normally, so this only bites for genuinely sparse cases.
MIN_SAMPLES_PER_BUCKET = 3

# A reading whose distance differs from its route's median by more than this fraction
# is treated as Google having routed a materially different physical path (diversion,
# closure, long detour) and dropped when exclude_distance_outliers=True. 30%, not 25%:
# vidhana_soudha_corridor's 2.0 km path sits 26% under its 2.7 km median but is
# Google's routine choice for 55-71% of 10:00-16:00 readings — 25% would gut that
# route's midday buckets. 30% still drops palace_grounds' 2.8 km path (39% under,
# only on 17-27 Sep, i.e. a temporary diversion) and every multi-km detour.
DISTANCE_OUTLIER_MAX_REL_DEV = 0.30

# Duplicated from backend/services/parsing.py (and scraping/maps_scraper.py) rather than
# imported: this repo keeps parsing helpers duplicated across its independently-run
# top-level stages instead of introducing a shared package for ~10 lines of regex. Keep
# the formula identical if any side changes.
DISTANCE_PATTERN = re.compile(r"([\d.]+)\s*(km|m)\b", re.IGNORECASE)


def parse_distance_to_km(text: str | None) -> float | None:
    if not text:
        return None
    m = DISTANCE_PATTERN.search(text)
    if not m:
        return None
    value = float(m.group(1))
    return value / 1000 if m.group(2).lower() == "m" else value


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def filter_distance_outliers(readings: list[dict], max_rel_dev: float = DISTANCE_OUTLIER_MAX_REL_DEV) -> list[dict]:
    """Drops readings whose distance_km is more than max_rel_dev away from the median
    distance_km of the readings passed in. Pass one route's readings at a time — the
    median is the "usual path" for that route. Works on any dicts with a distance_km
    key, so Model A's training pipeline can reuse it on its own reading format."""
    if not readings:
        return readings
    median_km = statistics.median(r["distance_km"] for r in readings)
    return [r for r in readings if abs(r["distance_km"] - median_km) / median_km <= max_rel_dev]


def _fetch_readings(conn: sqlite3.Connection, route_name: str, exclude_distance_outliers: bool = False) -> list[dict]:
    """One entry per successful, distance-parseable observation for route_name:
    {speed_kmh, distance_km, is_weekend, hour}, hour/is_weekend in IST.
    exclude_distance_outliers applies filter_distance_outliers() to the result."""
    rows = conn.execute(
        """
        SELECT collected_at, duration_minutes, distance_text
        FROM route_observations
        WHERE route_name = ? AND status = 'ok' AND duration_minutes IS NOT NULL
        """,
        (route_name,),
    ).fetchall()

    readings = []
    for row in rows:
        distance_km = parse_distance_to_km(row["distance_text"])
        if distance_km is None or row["duration_minutes"] <= 0:
            continue
        speed_kmh = distance_km / (row["duration_minutes"] / 60)
        local_dt = datetime.fromisoformat(row["collected_at"]).astimezone(IST)
        readings.append(
            {
                "speed_kmh": speed_kmh,
                "distance_km": distance_km,
                "is_weekend": local_dt.weekday() >= 5,  # Mon=0 ... Sat=5, Sun=6
                "hour": local_dt.hour,
            }
        )
    if exclude_distance_outliers:
        readings = filter_distance_outliers(readings)
    return readings


def build_speed_buckets(conn: sqlite3.Connection, route_name: str, exclude_distance_outliers: bool = False):
    """Groups every historical reading for route_name and averages speed_kmh within
    each grouping. Returns (buckets, hour_only, overall):
      buckets:   {(is_weekend, hour): {"avg_speed_kmh": float, "n": int}}
      hour_only: {hour: {"avg_speed_kmh": float, "n": int}}          # day-type collapsed
      overall:   {"avg_speed_kmh": float, "avg_distance_km": float, "n": int} or None
    """
    readings = _fetch_readings(conn, route_name, exclude_distance_outliers)

    by_bucket: dict[tuple[bool, int], list[float]] = {}
    by_hour: dict[int, list[float]] = {}
    for r in readings:
        by_bucket.setdefault((r["is_weekend"], r["hour"]), []).append(r["speed_kmh"])
        by_hour.setdefault(r["hour"], []).append(r["speed_kmh"])

    buckets = {k: {"avg_speed_kmh": statistics.mean(v), "n": len(v)} for k, v in by_bucket.items()}
    hour_only = {k: {"avg_speed_kmh": statistics.mean(v), "n": len(v)} for k, v in by_hour.items()}

    overall = None
    if readings:
        overall = {
            "avg_speed_kmh": statistics.mean(r["speed_kmh"] for r in readings),
            "avg_distance_km": statistics.mean(r["distance_km"] for r in readings),
            "n": len(readings),
        }

    return buckets, hour_only, overall


def speed_for_slot(buckets, hour_only, overall, is_weekend: bool, hour: int) -> tuple[float, int, str]:
    """(avg_speed_kmh, sample_size, bucket_level) for one day-type x hour, falling back
    to the hour across day-types, then the route average, when the bucket is thin."""
    exact = buckets.get((is_weekend, hour))
    if exact and exact["n"] >= MIN_SAMPLES_PER_BUCKET:
        return exact["avg_speed_kmh"], exact["n"], "day_type_and_hour"
    if hour in hour_only:
        return hour_only[hour]["avg_speed_kmh"], hour_only[hour]["n"], "hour_only"
    return overall["avg_speed_kmh"], overall["n"], "route_average"


def predict_naive(
    conn: sqlite3.Connection, route_name: str, target_datetime: datetime, exclude_distance_outliers: bool = False
) -> dict | None:
    """Naive historical-average prediction for one route at one local datetime.

    target_datetime should be timezone-aware; a naive datetime is assumed to already
    be IST wall-clock time. Only the weekday and hour of target_datetime matter — this
    baseline has no notion of "this specific date," just "this kind of day and hour."

    exclude_distance_outliers defaults to False so the backend (which imports this)
    keeps serving exactly what it did before the filter existed.

    Returns None if the route has no usable historical readings yet at all.
    """
    if target_datetime.tzinfo is None:
        target_datetime = target_datetime.replace(tzinfo=IST)
    else:
        target_datetime = target_datetime.astimezone(IST)

    is_weekend = target_datetime.weekday() >= 5
    hour = target_datetime.hour

    buckets, hour_only, overall = build_speed_buckets(conn, route_name, exclude_distance_outliers)
    if overall is None:
        return None

    predicted_speed_kmh, sample_size, bucket_level = speed_for_slot(buckets, hour_only, overall, is_weekend, hour)

    distance_km = overall["avg_distance_km"]
    predicted_duration_minutes = (distance_km / predicted_speed_kmh) * 60 if predicted_speed_kmh else None

    return {
        "target_datetime": target_datetime.isoformat(),
        "is_weekend": is_weekend,
        "hour": hour,
        "predicted_speed_kmh": round(predicted_speed_kmh, 1) if predicted_speed_kmh is not None else None,
        "predicted_duration_minutes": round(predicted_duration_minutes, 1)
        if predicted_duration_minutes is not None
        else None,
        "distance_km": round(distance_km, 2) if distance_km is not None else None,
        "bucket_level": bucket_level,
        "sample_size": sample_size,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Naive historical-average prediction for one route.")
    parser.add_argument("route", help="route_name as it appears in scraping/routes_config.json")
    parser.add_argument("date", help="target date, YYYY-MM-DD")
    parser.add_argument("--hour", type=int, default=None, help="target hour 0-23 IST (default: current hour)")
    parser.add_argument(
        "--exclude-distance-outliers",
        action="store_true",
        help=f"drop readings >{DISTANCE_OUTLIER_MAX_REL_DEV * 100:.0f}%% off the route's median distance",
    )
    args = parser.parse_args()

    target_date = date.fromisoformat(args.date)
    hour = args.hour if args.hour is not None else datetime.now(IST).hour
    target_dt = datetime(target_date.year, target_date.month, target_date.day, hour, tzinfo=IST)

    db_conn = _connect()
    result = predict_naive(db_conn, args.route, target_dt, args.exclude_distance_outliers)
    db_conn.close()

    if result is None:
        print(f"No historical data yet for route '{args.route}'.")
    else:
        day_type = "weekend" if result["is_weekend"] else "weekday"
        print(f"{args.route} @ {result['target_datetime']} ({day_type}, hour {result['hour']}):")
        print(f"  predicted speed:    {result['predicted_speed_kmh']} km/h")
        print(
            f"  predicted duration: {result['predicted_duration_minutes']} min "
            f"(over {result['distance_km']} km)"
        )
        print(f"  bucket level used:  {result['bucket_level']} (n={result['sample_size']})")
