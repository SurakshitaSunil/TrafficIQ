"""
fusion_service.py — combines Model B's event detection with Model A's travel-time
forecast into one explainable prediction: the event adjustment plus a plain-language
"why" for the dashboard.

Lives in fusion/ rather than models/event_detection/ — this is the project's
designated "combine Model A + Model B into one explainable prediction" stage per
CLAUDE.md's architecture, not part of Model B itself.

Event detection = raw_text_items matching a route's keywords (fusion/keyword_matching.py,
shared with the Nearby Events feed) that the TF-IDF classifier (fusion/classifier.py)
marks traffic-relevant. Fusion deliberately stays on TF-IDF, not Gemma — see
fusion/classifier.py and CLAUDE.md (decided 2026-10-28 on the validation-split sweep).
Nearby Events badges any keyword match from Gemma's stored probabilities; this module
only cares about traffic-disrupting events.

ADJUSTMENT SIZES ARE MEASURED, NOT INVENTED. evaluation/event_effect.py compared real
travel times (route_observations, 07-22h IST, 2026-09-04 .. 2026-10-28: 34,350 readings
on 825 route-days) against each route's own normal for that weekday/weekend x hour, with
and without a detected event (run 2026-10-28, 95% bootstrap intervals over route-days):

    detected event source            window                          effect   95% CI
    X post (BTP / city accounts)     1-3 h after it was posted       +6.0%    ~0 .. +11%
    X post                           same day (whole-day average)    +3.5%    +0.5 .. +7.2%
    RSS news                         same day / 1-6 h after          +0.7..1.4%  includes 0
    any                              +/-3 days (the old window)      -0.1%    -1.5 .. +1.4%

So the adjustment is:
  - +6% if a detected X post was published 0-3 h before the target time ("recent"),
  - otherwise +3.5% if one was published earlier on the target's IST day,
  - otherwise 0%. News articles get no numeric adjustment: they had no measurable effect,
    so they're named in the explanation only.
  - No per-event stacking: 2-3 or 4+ events showed no larger effect than one.
Re-run evaluation/event_effect.py as data accumulates and update these constants.

The effect was measured against the route's normal for that slot — exactly what the
historical-average baseline predicts — so the adjustment is applied on top of that
baseline only. Model A (the fine-tuned DAE, used for targets within 4 h of the newest
data) already reads the last 20 h of live travel times, so a live incident is already in
its input. Its test-week errors after X posts (+0.3% vs -2.7% elsewhere) rest on 4
route-days and moved the same way after news, so there's no evidence yet for adding a
bump on top of it. With Model A, events are still named in the explanation, adjustment 0.

Known limit: Model B doesn't extract an event's own date yet, so a post announcing a
diversion "this Sunday" counts on the day it was posted, not on Sunday.
"""

import html
import re
import sqlite3
from datetime import datetime, timezone

from fusion.classifier import load_classifier, predict_traffic_relevant
from fusion.keyword_matching import fetch_keyword_matches, load_route_keywords

ADVISORY_SOURCES = {"twitter", "btp_advisory"}  # btp_advisory: same BTP advisories, no rows yet to measure
RECENT_HOURS = 3
RECENT_ADVISORY_PCT = 6.0
SAME_DAY_ADVISORY_PCT = 3.5
EXPLANATION_TITLE_CHARS = 90
EVIDENCE = "evaluation/event_effect.py, 825 route-days of our own data"

SOURCE_LABELS = {"twitter": "X post", "btp_advisory": "BTP advisory", "rss": "news item", "reddit": "Reddit post"}


def _text(row) -> str:
    return " ".join(f"{row['title'] or ''} {row['body'] or ''}".split())


def _short(row) -> str:
    """Display snippet: the title alone when there is one (RSS bodies are HTML), else the text."""
    t = row["title"] if row["title"] and row["source_type"] not in ADVISORY_SOURCES else _text(row)
    # drop straight double quotes entirely: BTP posts open with a quoted heading ("Traffic Advisory")
    # and the snippet is itself wrapped in “ ”
    t = " ".join(html.unescape(re.sub(r"<[^>]+>|<!--.*?-->", " ", t)).replace('"', "").split()).strip("“” ")
    return t if len(t) <= EXPLANATION_TITLE_CHARS else t[: EXPLANATION_TITLE_CHARS - 1].rstrip() + "…"


def _source(row) -> str:
    name = row["source_name"] or ""
    return "@" + name.split("x.com/", 1)[1] if "x.com/" in name else name


def _published(row) -> datetime:
    return datetime.fromisoformat(row["published_at"].replace("Z", "+00:00"))


def _hours_before(target: datetime, row) -> float:
    return (target - _published(row)).total_seconds() / 3600


def get_event_adjustment(conn: sqlite3.Connection, route_name: str, target_datetime: datetime,
                         apply_adjustment: bool = True) -> dict:
    """Detected events for this route on the target's IST day, up to the target time.

    target_datetime must be timezone-aware (IST). apply_adjustment=False (Model A path)
    keeps the explanation but leaves adjustment_pct at 0 — see module docstring.

    Returns:
        {
            "adjustment_pct": float,
            "confidence": "n/a" | "low" | "medium",
            "explanation": str,
            "matched_events": [{"id", "title", "url", "published_at"}, ...],
        }
    """
    day_start = target_datetime.replace(hour=0, minute=0, second=0, microsecond=0)
    # published_at is stored in UTC, and the lookup compares ISO strings, so bounds go in as UTC
    candidates = fetch_keyword_matches(conn, load_route_keywords(route_name), since=day_start.astimezone(timezone.utc),
                                       until=target_datetime.astimezone(timezone.utc))
    if candidates:
        relevant = predict_traffic_relevant(load_classifier(), [_text(r) for r in candidates])
        matched = sorted((r for r, ok in zip(candidates, relevant) if ok), key=_published, reverse=True)
    else:
        matched = []

    if not matched:
        return {"adjustment_pct": 0.0, "confidence": "n/a", "matched_events": [],
                "explanation": "No traffic-relevant events detected near this route earlier on this day."}

    advisories = [r for r in matched if r["source_type"] in ADVISORY_SOURCES]
    recent = [r for r in advisories if _hours_before(target_datetime, r) <= RECENT_HOURS]
    news = [r for r in matched if r["source_type"] not in ADVISORY_SOURCES]

    if recent:
        lead, pct, confidence = recent[0], RECENT_ADVISORY_PCT, "medium"
        why = (f"in the {RECENT_HOURS} h after such posts, travel times on the matching route ran about "
               f"{RECENT_ADVISORY_PCT:g}% above normal")
    elif advisories:
        lead, pct, confidence = advisories[0], SAME_DAY_ADVISORY_PCT, "low"
        why = f"on days with such posts, travel times on the matching route averaged about {SAME_DAY_ADVISORY_PCT:g}% above normal"
    else:
        lead, pct, confidence = None, 0.0, "n/a"
        why = None

    parts = []
    if lead is not None:
        hrs = _hours_before(target_datetime, lead)
        when = f"{hrs * 60:.0f} min" if hrs < 1 else f"{hrs:.1f} h"
        parts.append(f"{SOURCE_LABELS.get(lead['source_type'], lead['source_type'])} from {_source(lead)} "
                     f"{when} before this time: “{_short(lead)}”.")
        if apply_adjustment:
            parts.append(f"Added +{pct:g}%: {why} ({EVIDENCE}).")
        else:
            parts.append("Not added on top of this forecast: it already uses live travel times from the last 20 h, "
                         "which reflect a current incident.")
            pct, confidence = 0.0, "n/a"
        others = len(advisories) - 1
        if others:
            parts.append(f"{others} more official post(s) the same day; several posts don't add more delay in our data.")
    if news:
        noun = "news item also mentions" if len(news) == 1 else "news items also mention"
        parts.append(f"{len(news)} {noun} this area (latest: “{_short(news[0])}”), "
                     "but news mentions haven't measurably changed travel times, so they don't change the number.")

    return {
        "adjustment_pct": pct,
        "confidence": confidence,
        "explanation": " ".join(parts),
        "matched_events": [
            {"id": r["id"], "title": r["title"], "url": r["url"], "published_at": r["published_at"]} for r in matched
        ],
    }

