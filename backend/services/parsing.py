"""Duration/distance -> implied speed helpers.

Deliberately duplicated from scraping/maps_scraper.py rather than imported: scraping/ and
backend/ aren't set up as a shared installable package, so cross-importing would need
sys.path hacks for ~10 lines of parsing logic. Keep the formula identical if either side
changes.
"""

import re

DISTANCE_PATTERN = re.compile(r"([\d.]+)\s*(km|m)\b", re.IGNORECASE)


def parse_distance_to_km(text: str | None) -> float | None:
    if not text:
        return None
    m = DISTANCE_PATTERN.search(text)
    if not m:
        return None
    value = float(m.group(1))
    return value / 1000 if m.group(2).lower() == "m" else value


def implied_speed_kmh(distance_text: str | None, duration_minutes: int | None) -> float | None:
    km = parse_distance_to_km(distance_text)
    if not km or not duration_minutes:
        return None
    return round(km / (duration_minutes / 60), 1)
