"""
maps_scraper.py — TrafficIQ live route-time collector

Polls Google Maps for each configured route and records the *currently
displayed* driving duration (which bakes in live traffic conditions) into
SQLite. This is the real, India-specific ground truth Model A fine-tunes on.

No API key, no Google Cloud account, no registered developer app — this
opens Google Maps the same way a browser would and reads what's on the
page, via Playwright browser automation.

IMPORTANT — Google's page markup changes over time. If this script starts
returning "not_found" for every route, run it once with HEADLESS = False
below to see the live page, inspect the duration element in devtools, and
update DURATION_SELECTORS accordingly. That's expected maintenance for a
scraper, not a sign something is fundamentally broken.

Usage:
    python maps_scraper.py                 # one collection pass, all routes
    python maps_scraper.py --route NAME     # just one route (debugging)
"""

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"
DEBUG_DIR = ROOT / "data" / "raw" / "routes" / "_debug_screenshots"

HEADLESS = True            # set False locally to watch the browser and fix selectors
NAV_TIMEOUT_MS = 25_000
RETRIES_PER_ROUTE = 3
RETRY_BACKOFF_SEC = 8

# Multiple fallback selectors — Google renames classes periodically, so we
# try several known patterns rather than depending on one fragile string.
DURATION_SELECTORS = [
    "div.Fk3sm",                     # common duration-badge class (subject to change)
    "[data-trip-index] .Fk3sm",
    "div[jstcache] span.delay-emphasis",
    "text=/\\d+\\s*(min|hour|hr)/i",  # last-resort: any element whose text looks like a duration
]

DURATION_PATTERN = re.compile(
    r"(?:(\d+)\s*hr)?\s*(?:(\d+)\s*min)?", re.IGNORECASE
)


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def init_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS route_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collected_at TEXT NOT NULL,
            route_name TEXT NOT NULL,
            origin TEXT NOT NULL,
            destination TEXT NOT NULL,
            duration_minutes INTEGER,
            duration_text TEXT,
            distance_text TEXT,
            status TEXT NOT NULL,
            weekday INTEGER,
            hour INTEGER
        )
        """
    )
    conn.commit()
    return conn


def parse_duration_to_minutes(text: str) -> int | None:
    """'1 hr 5 min' -> 65, '23 min' -> 23. Returns None if unparseable."""
    if not text:
        return None
    m = DURATION_PATTERN.search(text)
    if not m or (not m.group(1) and not m.group(2)):
        return None
    hours = int(m.group(1)) if m.group(1) else 0
    minutes = int(m.group(2)) if m.group(2) else 0
    return hours * 60 + minutes


DISTANCE_PATTERN = re.compile(r"([\d.]+)\s*(km|m)\b", re.IGNORECASE)
SUSPECT_SPEED_KMH = 10.0  # below this, likely walking-mode / bad-route contamination, not real traffic


def parse_distance_to_km(text: str) -> float | None:
    """'10.8 km' -> 10.8, '750 m' -> 0.75. Returns None if unparseable."""
    if not text:
        return None
    m = DISTANCE_PATTERN.search(text)
    if not m:
        return None
    value = float(m.group(1))
    return value / 1000 if m.group(2).lower() == "m" else value


def implied_speed_kmh(distance_km: float | None, duration_minutes: int | None) -> float | None:
    if not distance_km or not duration_minutes:
        return None
    return distance_km / (duration_minutes / 60)


def build_maps_url(origin: str, destination: str) -> str:
    return (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote(origin)}&destination={quote(destination)}&travelmode=driving"
    )


def extract_duration(page) -> tuple[str | None, str | None, str | None]:
    """Try each selector in turn; return (duration_text, distance_text, matched_selector)."""
    for selector in DURATION_SELECTORS:
        try:
            el = page.locator(selector).first
            if el.count() > 0:
                duration_text = el.inner_text(timeout=3000).strip()
                if duration_text:
                    # distance often sits in a sibling node; best-effort grab
                    distance_text = None
                    try:
                        distance_text = page.locator("div.ivN21e").first.inner_text(timeout=1500).strip()
                    except Exception:
                        pass
                    return duration_text, distance_text, selector
        except Exception:
            continue
    return None, None, None


def scrape_route(page, route: dict) -> dict:
    url = build_maps_url(route["origin"], route["destination"])
    now = datetime.now(timezone.utc)
    result = {
        "collected_at": now.isoformat(),
        "route_name": route["name"],
        "origin": route["origin"],
        "destination": route["destination"],
        "duration_minutes": None,
        "duration_text": None,
        "distance_text": None,
        "status": "error",
        "weekday": now.weekday(),
        "hour": now.hour,
    }

    for attempt in range(1, RETRIES_PER_ROUTE + 1):
        try:
            page.goto(url, timeout=NAV_TIMEOUT_MS, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)  # let the route panel render

            duration_text, distance_text, matched_selector = extract_duration(page)
            if duration_text:
                result["duration_text"] = duration_text
                result["distance_text"] = distance_text
                result["duration_minutes"] = parse_duration_to_minutes(duration_text)
                result["status"] = "ok"
                fallback_note = " (last-resort regex fallback)" if matched_selector == DURATION_SELECTORS[-1] else ""
                print(f"      matched selector: {matched_selector}{fallback_note}")

                speed = implied_speed_kmh(parse_distance_to_km(distance_text), result["duration_minutes"])
                result["implied_speed_kmh"] = speed
                if speed is not None and speed < SUSPECT_SPEED_KMH:
                    print(
                        f"      [SUSPECT] implied speed {speed:.1f} km/h is below "
                        f"{SUSPECT_SPEED_KMH:.0f} km/h — possible walking-mode or bad-route "
                        f"contamination, review manually"
                    )
                return result

            raise ValueError("duration element not found with any known selector")

        except (PlaywrightTimeoutError, ValueError) as e:
            if attempt == RETRIES_PER_ROUTE:
                result["status"] = "not_found"
                _save_debug_screenshot(page, route["name"])
                print(f"  [!] {route['name']}: gave up after {attempt} attempts ({e})")
            else:
                print(f"  [retry {attempt}/{RETRIES_PER_ROUTE}] {route['name']}: {e}")
                time.sleep(RETRY_BACKOFF_SEC)
        except Exception as e:
            result["status"] = "error"
            print(f"  [x] {route['name']}: unexpected error — {e}")
            break

    return result


def _save_debug_screenshot(page, route_name: str) -> None:
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = DEBUG_DIR / f"{route_name}_{stamp}.png"
        page.screenshot(path=str(path))
        print(f"      saved debug screenshot -> {path}")
    except Exception:
        pass  # never let debug screenshotting crash a collection run


def save_result(conn: sqlite3.Connection, result: dict) -> None:
    conn.execute(
        """
        INSERT INTO route_observations
            (collected_at, route_name, origin, destination,
             duration_minutes, duration_text, distance_text, status, weekday, hour)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            result["collected_at"], result["route_name"], result["origin"], result["destination"],
            result["duration_minutes"], result["duration_text"], result["distance_text"],
            result["status"], result["weekday"], result["hour"],
        ),
    )
    conn.commit()


def run(single_route: str | None = None) -> None:
    config = load_config()
    routes = config["routes"]
    if single_route:
        routes = [r for r in routes if r["name"] == single_route]
        if not routes:
            print(f"No route named '{single_route}' in routes_config.json")
            sys.exit(1)

    conn = init_db()
    print(f"[{datetime.now().isoformat(timespec='seconds')}] collecting {len(routes)} route(s)...")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        page = browser.new_page()
        for route in routes:
            result = scrape_route(page, route)
            save_result(conn, result)
            symbol = "OK " if result["status"] == "ok" else "!! "
            speed = result.get("implied_speed_kmh")
            speed_note = ""
            if speed is not None:
                suspect = " SUSPECT" if speed < SUSPECT_SPEED_KMH else ""
                speed_note = f"  ({result['distance_text']}, {speed:.1f} km/h{suspect})"
            print(f"  {symbol} {route['name']:<25} {result['duration_text'] or '(none)'}{speed_note}")
        browser.close()

    conn.close()
    print("done.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collect live route travel times from Google Maps.")
    parser.add_argument("--route", help="Only collect this one route (by name), for debugging")
    args = parser.parse_args()
    run(single_route=args.route)
