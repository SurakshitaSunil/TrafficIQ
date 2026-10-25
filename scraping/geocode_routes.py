"""
geocode_routes.py — one-off: coordinates + map geometry for every route (FR10 navigation).

1. Geocodes each route's origin/destination text with OpenStreetMap's Nominatim and
   writes `origin_latlng` / `destination_latlng` ([lat, lng]) into routes_config.json.
   Routes that already have coordinates are left alone (so hand-corrected ones stick)
   unless --force. maps_scraper.py ignores these keys — it still sends the text to
   Google Maps, so the scraped data is unaffected.
2. Asks the public OSRM demo server (router.project-osrm.org) for a driving route
   between those coordinates and saves every polyline to
   frontend/public/route_geometry.json, which the dashboard reads as a static file —
   the demo server has no SLA, so the dashboard never calls it at runtime.
3. Sanity check: compares OSRM's distance with the distance Google Maps reported for the
   same route (latest distance_text in route_observations). Nominatim resolves "MG Road"
   or "KR Puram" to a single centroid that may not be where Google starts the trip, so a
   route off by more than DISTANCE_MISMATCH_FRAC is listed for a manual coordinate fix.

Usage policies respected: Nominatim — max 1 request/s, identifying User-Agent, results
cached so repeated place names are looked up once; OSRM demo — a handful of requests,
1/s. Both © OpenStreetMap contributors (ODbL); the map credits them.

    python scraping/geocode_routes.py            # geocode missing coords, refresh all geometry
    python scraping/geocode_routes.py --force    # re-geocode every route too
"""

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"
GEOMETRY_PATH = ROOT / "frontend" / "public" / "route_geometry.json"

USER_AGENT = "TrafficIQ/0.1 (MCA student project, PES University; route map geometry)"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"
BENGALURU_VIEWBOX = "77.30,13.30,77.90,12.70"  # lon/lat box around the city incl. the airport and Bidadi
REQUEST_GAP_SEC = 1.1
DISTANCE_MISMATCH_FRAC = 0.25
DISTANCE_PATTERN = re.compile(r"([\d.]+)\s*(km|m)\b", re.IGNORECASE)  # same as backend/services/parsing.py


def get_json(url: str, params: dict) -> object:
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def geocode(query: str) -> list[float] | None:
    parts = [p.strip() for p in query.split(",")]
    # "Place, Area, Bengaluru" sometimes misses where "Place, Bengaluru" hits
    attempts = [query] + ([f"{parts[0]}, {parts[-1]}"] if len(parts) > 2 else [])
    for q in attempts:
        hits = get_json(NOMINATIM_URL, {"q": q, "format": "jsonv2", "limit": 1, "countrycodes": "in",
                                        "viewbox": BENGALURU_VIEWBOX, "bounded": 1})
        time.sleep(REQUEST_GAP_SEC)
        if hits:
            print(f"    {q!r} -> {hits[0]['display_name'][:90]}")
            return [round(float(hits[0]["lat"]), 6), round(float(hits[0]["lon"]), 6)]
    print(f"    {query!r} -> NOT FOUND")
    return None


def osrm_route(a: list[float], b: list[float]) -> dict:
    coords = f"{a[1]},{a[0]};{b[1]},{b[0]}"  # OSRM wants lng,lat
    res = get_json(f"{OSRM_URL}/{coords}", {"overview": "full", "geometries": "geojson"})
    time.sleep(REQUEST_GAP_SEC)
    if res.get("code") != "Ok" or not res.get("routes"):
        raise ValueError(f"OSRM: {res.get('code')} {res.get('message', '')}")
    r = res["routes"][0]
    return {
        "coords": [[round(lat, 5), round(lng, 5)] for lng, lat in r["geometry"]["coordinates"]],  # Leaflet wants lat,lng
        "distance_km": round(r["distance"] / 1000, 2),
        "osrm_duration_minutes": round(r["duration"] / 60, 1),
    }


def google_distances_km() -> dict[str, float]:
    """Latest Google-reported distance per route, from the scraper's own data."""
    if not DB_PATH.exists():
        return {}
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT route_name, distance_text FROM route_observations o WHERE id = ("
        "  SELECT MAX(id) FROM route_observations WHERE route_name = o.route_name AND distance_text IS NOT NULL)"
    ).fetchall()
    conn.close()
    out = {}
    for name, text in rows:
        m = DISTANCE_PATTERN.search(text or "")
        if m:
            out[name] = float(m.group(1)) / (1000 if m.group(2).lower() == "m" else 1)
    return out


def dump_config(config: dict) -> str:
    """indent=2 like the hand-written file, but keep short scalar lists (keywords, coords) on one line."""
    text = json.dumps(config, indent=2, ensure_ascii=False)

    def collapse(m: re.Match) -> str:
        items = [s.strip() for s in m.group(1).split(",\n")]
        one_line = "[" + ", ".join(items) + "]"
        return one_line if len(one_line) <= 90 else m.group(0)

    return re.sub(r"\[\n((?:\s+[^\[\]{}\n]+,?\n)+?)\s*\]", collapse, text) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="re-geocode routes that already have coordinates")
    args = ap.parse_args()

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cache: dict[str, list[float] | None] = {}
    not_found = []
    print("geocoding (Nominatim) ...")
    for route in config["routes"]:
        for end in ("origin", "destination"):
            key = f"{end}_latlng"
            if route.get(key) and not args.force:
                continue
            if route[end] not in cache:
                cache[route[end]] = geocode(route[end])
            if cache[route[end]] is None:
                not_found.append(f"{route['name']}.{key} ({route[end]!r})")
                continue
            route[key] = cache[route[end]]
            # after every hit, so a crash loses nothing; temp file + replace, since the
            # running scraper re-reads this file every cycle and must never see half of it
            tmp = CONFIG_PATH.with_suffix(".json.tmp")
            tmp.write_text(dump_config(config), encoding="utf-8")
            tmp.replace(CONFIG_PATH)
    print(f"  coordinates saved in {CONFIG_PATH.name}")

    print("routing (OSRM demo server) ...")
    google = google_distances_km()
    geometry, flagged = {}, []
    for route in config["routes"]:
        name = route["name"]
        if not (route.get("origin_latlng") and route.get("destination_latlng")):
            continue
        g = osrm_route(route["origin_latlng"], route["destination_latlng"])
        g["google_distance_km"] = google.get(name)
        if g["google_distance_km"]:
            g["distance_ratio"] = round(g["distance_km"] / g["google_distance_km"], 2)
            if abs(g["distance_ratio"] - 1) > DISTANCE_MISMATCH_FRAC:
                flagged.append(name)
        geometry[name] = g
        print(f"  {name:<40} OSRM {g['distance_km']:6.2f} km   Google {g['google_distance_km'] or '?':>6} km")

    GEOMETRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    GEOMETRY_PATH.write_text(json.dumps({
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "OSRM demo server over OpenStreetMap data (© OpenStreetMap contributors, ODbL)",
        "routes": geometry,
    }, separators=(",", ":")), encoding="utf-8")
    print(f"  wrote {len(geometry)} polylines to {GEOMETRY_PATH.relative_to(ROOT)}")

    if not_found:
        print(f"\nNominatim found nothing for {len(not_found)} place(s) — add [lat, lng] by hand in "
              f"{CONFIG_PATH.name}, then re-run:\n  " + "\n  ".join(not_found))
    if flagged:
        print(f"\n{len(flagged)} route(s) differ from Google's distance by more than {DISTANCE_MISMATCH_FRAC:.0%} — "
              "the drawn line may not be the road Google timed. Fix origin_latlng/destination_latlng by hand "
              "in routes_config.json, then re-run (without --force):")
        for name in flagged:
            g = geometry[name]
            print(f"  {name}: OSRM {g['distance_km']} km vs Google {g['google_distance_km']} km")
    if not_found or flagged:
        sys.exit(1)


if __name__ == "__main__":
    main()
