"""
nearby_events_service.py — the "Nearby Events" feature from Presentation 1: genuine local
happenings people might want to attend (festivals, melas, concerts, exhibitions, cultural
events) — "an insight beyond just traffic." Distinct from traffic advisories and from
fusion_service.py; independent of Model B except for the per-item badge below.

TWO SCOPES, NEVER A BLANK SECTION (decided 2026-10-29):
  route — "Near your route": an event-term match that also names one of this route's
          places: its routes_config.json keywords plus the venues in ROUTE_VENUES
          (KTPO -> Whitefield, Palace Grounds, BIEC, Chinnaswamy, Kanteerava, ...).
  city  — "Also happening in Bengaluru this week": when the route has no match in the
          window, Bengaluru event-term matches from anywhere in the city (looking back up
          to CITY_FALLBACK_MAX_DAYS, and labelled with that window, if the week is empty).

WHY THIS SHAPE (measured 2026-10-29 on 14,836 items, 1 Sep - 28 Oct): the sources do carry
real happenings — about 22 distinct Bengaluru events in 8 weeks, mostly city news — but
news describes them by venue and date, not by the roads our routes use: route keywords
plus event terms found 1 genuine event in 8 weeks (Urdu Habba at Vidhana Soudha). Hence
the venue list, and the city-wide fallback so the section is never empty.

EVENT_TERMS are whole-word matches (an earlier substring list matched "fest" inside
"festive"). Measured and left out as mostly noise: "fair" (53 matches, nearly all the
adjective: "is this fair?"), "celebration" (69, crackers complaints and private
functions), "workshop" (28, mostly corporate/government training), "gathering",
"parade" (the "East Parade" road). SERVICE_MELA drops government service camps
("e-Khata Mela", "job mela"); NOT_EVENT_TITLE drops festival-related news that
isn't an event to attend (festival waste, crackers, toll-plaza rush, special trains).
Ranga Shankara (JP Nagar) and other south-Bengaluru venues map to no route: none of the
15 routes passes near them, so their events appear only in the city-wide scope.

MODEL B badge: the fine-tuned Gemma 3 270M's stored probability (event_classifications,
filled by the scheduler via models/event_detection/classify_events.py — never run per
request); traffic_relevant=None until an item is classified. Unchanged by this feature.
"""

import re
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend.database.queries import event_probabilities
from backend.schemas import NearbyEventItem, NearbyEventsResponse
from backend.services.routes_service import is_known_route
from fusion.keyword_matching import load_route_keywords

GEMMA_MODEL_NAME = "gemma3-270m-lora"  # = classify_events.MODEL_NAME (not imported: that pulls in torch)
BADGE_THRESHOLD = 0.5  # the checkpoint's own decision threshold; see tune_threshold.py before changing

EVENT_TERMS = [
    "festival", "fest", "mela", "carnival", "concert", "expo", "utsav", "utsava", "habba",
    "jatre", "jaatre", "mahotsav", "mahotsava", "cultural programme", "cultural program",
]
_EVENT_RE = re.compile(r"(?<![a-z])(?:" + "|".join(map(re.escape, EVENT_TERMS)) + r")s?(?![a-z])", re.IGNORECASE)
_EXHIBITION_RE = re.compile(r"(?<![a-z])exhibitions?(?![a-z])(?!\s+cent(?:re|er))", re.IGNORECASE)  # not BIEC's name
NOT_EVENT_TITLE = re.compile(r"waste|garbage|crackers|toll plaza|special trains?|raid|rush chokes", re.IGNORECASE)
# "mela" is also the word for government service camps (e-Khata, job, loan, Aadhaar...)
SERVICE_MELA = re.compile(r"(?:e-?khata|khata|job|loan|aadhaa?r|ration|pension|grievance|udyoga)\s+mela", re.IGNORECASE)

# Venues and landmarks beyond each route's routes_config.json keywords. Left-boundary
# matching like fusion/keyword_matching.py: "Yeshwanthpura" matches, "Akkihebbalu" doesn't.
ROUTE_VENUES = {
    "phoenix_marketcity_whitefield_corridor": ["ktpo", "phoenix marketcity", "whitefield", "mahadevapura", "brookefield"],
    "palace_grounds_corridor": ["palace grounds", "bangalore palace", "bengaluru palace", "tripura vasini", "gayathri vihar"],
    "biec_exhibition_corridor": ["biec", "bangalore international exhibition", "tumkur road", "yeshwanthpur"],
    "chinnaswamy_stadium_corridor": ["chinnaswamy", "mg road", "church street", "brigade road", "cubbon road"],
    "kanteerava_stadium_corridor": ["kanteerava", "double road"],
    "freedom_park_corridor": ["freedom park", "town hall", "ravindra kalakshetra", "kalasipalya", "kr market"],
    "vidhana_soudha_corridor": ["vidhana soudha", "cubbon park", "race course road", "chitrakala parishath", "ngma"],
    "iskcon_janmashtami_corridor": ["iskcon", "rajajinagar", "mahalakshmi layout", "malleswaram", "malleshwaram"],
    "ganesha_immersion_ulsoor_corridor": ["ulsoor", "halasuru", "tannery road"],
    "hebbal_airport_road_corridor": ["hebbal", "kempegowda international airport", "bengaluru airport"],
    "phoenix_mall_of_asia_corridor": ["phoenix mall of asia", "hebbal", "ballari road"],
    "silk_board_to_ecity": ["electronic city", "electronics city", "silk board"],
    "kr_puram_banaswadi_corridor": ["kr puram", "k r puram", "banaswadi"],
    "hal_airport_road_corridor": ["marathahalli", "murugeshpalya", "hal airport"],
    "nice_road_mysore_exit": ["kengeri", "bidadi", "nice road"],
}

BENGALURU_RE = re.compile(r"(?<![a-z])(?:bengaluru|bangalore|b['’]luru|blr)(?![a-z])", re.IGNORECASE)
BENGALURU_SOURCES = ("reddit.com/r/bangalore", "x.com/")  # every item from these is about the city
CITY_FALLBACK_MAX_DAYS = 30
ROUTE_LABEL = "Near your route"
CITY_LABEL = "Also happening in Bengaluru"  # + " this week" / " (last N days)", see _window


def _window(days: int) -> str:
    return " this week" if days == 7 else f" (last {days} days)"


def _text(row: sqlite3.Row) -> str:
    return re.sub(r"<[^>]+>", " ", f"{row['title'] or ''} {row['body'] or ''}")


def _is_event(row: sqlite3.Row) -> bool:
    text = _text(row)
    return (bool(_EVENT_RE.search(text) or _EXHIBITION_RE.search(text))
            and not NOT_EVENT_TITLE.search(row["title"] or "") and not SERVICE_MELA.search(text))


def _in_bengaluru(row: sqlite3.Row) -> bool:
    return any(s in row["source_name"] for s in BENGALURU_SOURCES) or bool(BENGALURU_RE.search(_text(row)))


def _route_place(route_name: str, text: str) -> str | None:
    """The first of this route's keywords/venues the text names, or None."""
    for name in dict.fromkeys(load_route_keywords(route_name) + ROUTE_VENUES.get(route_name, [])):
        if re.search(r"(?<![a-z0-9])" + re.escape(name), text, re.IGNORECASE):
            return name
    return None


def _event_candidates(conn: sqlite3.Connection, since: datetime) -> list[sqlite3.Row]:
    """Rows published since `since` that read as an event (SQL LIKE prefilter, regex after)."""
    terms = EVENT_TERMS + ["exhibition"]
    like = " OR ".join(["LOWER(COALESCE(title, '') || ' ' || COALESCE(body, '')) LIKE ?"] * len(terms))
    rows = conn.execute(
        f"SELECT id, source_type, source_name, title, body, url, published_at FROM raw_text_items "
        f"WHERE published_at >= ? AND ({like})",
        [since.isoformat(), *[f"%{t}%" for t in terms]],
    ).fetchall()
    return [r for r in rows if _is_event(r)]


def _dedupe(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Newest first, one item per title (e.g. Bengaluru Jatre was posted 8 times)."""
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: r["published_at"] or "", reverse=True):
        key = re.sub(r"\W+", " ", (r["title"] or "").lower()).strip()[:60]
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def get_nearby_events(
    conn: sqlite3.Connection, route_name: str, days: int, limit: int, offset: int
) -> NearbyEventsResponse:
    if not is_known_route(route_name):
        raise HTTPException(status_code=404, detail=f"unknown route '{route_name}'")

    now = datetime.now(timezone.utc)
    candidates = _event_candidates(conn, now - timedelta(days=max(days, CITY_FALLBACK_MAX_DAYS)))
    since = (now - timedelta(days=days)).isoformat()
    in_window = [r for r in candidates if (r["published_at"] or "") >= since]

    venue_of = {r["id"]: place for r in in_window if (place := _route_place(route_name, _text(r)))}
    rows = [r for r in in_window if r["id"] in venue_of]
    scope, label, days_used = "route", ROUTE_LABEL, days
    if not rows:  # never a blank section: fall back to city-wide happenings
        city = [r for r in candidates if _in_bengaluru(r)]
        rows = [r for r in city if (r["published_at"] or "") >= since]
        scope, label = "city", CITY_LABEL + _window(days)
        if not rows:  # nothing city-wide this week either: look further back, and say so
            days_used = max(days, CITY_FALLBACK_MAX_DAYS)
            rows, label = city, CITY_LABEL + _window(days_used)
    rows = _dedupe(rows)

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
            matched_place=venue_of.get(row["id"]),
            traffic_relevant=(probabilities[row["id"]] >= BADGE_THRESHOLD) if row["id"] in probabilities else None,
            traffic_relevance_probability=probabilities.get(row["id"]),
        )
        for row in page
    ]
    return NearbyEventsResponse(
        route_name=route_name, days=days_used, total=total, limit=limit, offset=offset, items=items,
        scope=scope, scope_label=label,
    )
