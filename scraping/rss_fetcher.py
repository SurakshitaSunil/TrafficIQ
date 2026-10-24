"""
rss_fetcher.py — TrafficIQ social-signal collector (news / event RSS)

RSS is a decades-old open syndication format — fetching a feed URL is not
an API call in any meaningful sense: no key, no registration, no auth,
just a public XML document at a public URL.

Usage:
    python rss_fetcher.py
"""

import json
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import feedparser

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"

DELAY_BETWEEN_FEEDS_SEC = 3  # general courtesy gap between any two feed requests

# Reddit's anonymous rate limit turned out to be much tighter than expected: a bare
# feedparser.parse() against a reddit.com .rss URL comes back with x-ratelimit-remaining
# already at 0 (used=1) and a reset window of ~15-60s, measured empirically — i.e. roughly
# one anonymous request per IP per that window, not per-endpoint. A flat 3s gap between our
# two reddit.com-hosted feeds (.rss and search.rss) still tripped HTTP 429 on every run, so
# consecutive requests to the *same host* get a much longer gap instead.
SAME_HOST_DELAY_SEC = 65
FETCH_TIMEOUT_SEC = 30  # per socket operation (connect / each read)


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def init_db() -> sqlite3.Connection:
    # Same schema/table as reddit_fetcher.py — both write into raw_text_items
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS raw_text_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_name TEXT NOT NULL,
            title TEXT,
            body TEXT,
            url TEXT,
            published_at TEXT,
            external_id TEXT UNIQUE
        )
        """
    )
    conn.commit()
    return conn


def fetch_feed(feed_url: str) -> list[dict]:
    # Download ourselves: feedparser.parse(url) has no network timeout, and one stalled
    # socket hung this job (and so the whole single-threaded scheduler) for 8 h on 2026-10-24.
    req = urllib.request.Request(feed_url, headers={"User-Agent": feedparser.USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SEC) as resp:
        body = resp.read()
        content_type = resp.headers.get("Content-Type", "")
    parsed = feedparser.parse(body, response_headers={"content-type": content_type})
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"could not parse feed ({parsed.bozo_exception})")

    items = []
    for entry in parsed.entries:
        published = None
        if getattr(entry, "published_parsed", None):
            published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc).isoformat()

        items.append(
            {
                "external_id": entry.get("id") or entry.get("link"),
                "title": entry.get("title", ""),
                "body": entry.get("summary", ""),
                "url": entry.get("link", ""),
                "published_at": published,
            }
        )
    return items


def save_items(conn: sqlite3.Connection, feed_url: str, items: list[dict]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for item in items:
        if not item["external_id"]:
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO raw_text_items
                (collected_at, source_type, source_name, title, body, url, published_at, external_id)
            VALUES (?, 'rss', ?, ?, ?, ?, ?, ?)
            """,
            (now, feed_url, item["title"], item["body"], item["url"], item["published_at"], item["external_id"]),
        )
        if cur.rowcount:  # 0 if a duplicate external_id was ignored, 1 if a new row landed
            inserted += 1
    conn.commit()
    return inserted


def run() -> None:
    config = load_config()
    feeds = config.get("rss_feeds", [])
    conn = init_db()

    print(f"[{datetime.now().isoformat(timespec='seconds')}] fetching {len(feeds)} feed(s)...")
    for i, feed_url in enumerate(feeds):
        try:
            items = fetch_feed(feed_url)
            inserted = save_items(conn, feed_url, items)
            print(f"  OK  {feed_url:<45} {len(items)} fetched, {inserted} new")
        except Exception as e:
            print(f"  !!  {feed_url:<45} failed — {e}")

        if i < len(feeds) - 1:
            same_host = urlparse(feed_url).netloc == urlparse(feeds[i + 1]).netloc
            time.sleep(SAME_HOST_DELAY_SEC if same_host else DELAY_BETWEEN_FEEDS_SEC)

    conn.close()
    print("done.\n")


if __name__ == "__main__":
    run()
