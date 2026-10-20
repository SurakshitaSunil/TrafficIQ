"""
reddit_fetcher.py — TrafficIQ social-signal collector (Reddit)

Reads Reddit's public, unauthenticated .json endpoints (e.g.
reddit.com/r/<subreddit>/new.json) — no app registration, no OAuth token,
no API key. This is a documented, publicly reachable read-only surface;
we just need a descriptive User-Agent header so Reddit doesn't rate-limit
us as an anonymous/generic client.

Usage:
    python reddit_fetcher.py
"""

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"

# Reddit asks anonymous clients to identify themselves descriptively —
# this is NOT an API key, just good citizenship so requests aren't blocked.
HEADERS = {"User-Agent": "TrafficIQ-MCA-Project/1.0 (by /u/surakshita_sunil)"}

REQUEST_TIMEOUT_SEC = 15
DELAY_BETWEEN_SUBREDDITS_SEC = 3


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def init_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS raw_text_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,   -- 'reddit' or 'rss'
            source_name TEXT NOT NULL,
            title TEXT,
            body TEXT,
            url TEXT,
            published_at TEXT,
            external_id TEXT UNIQUE      -- prevents duplicate storage on re-runs
        )
        """
    )
    conn.commit()
    return conn


def fetch_subreddit_new(subreddit: str, limit: int = 25) -> list[dict]:
    url = f"https://www.reddit.com/r/{subreddit}/new.json"
    resp = requests.get(url, headers=HEADERS, params={"limit": limit}, timeout=REQUEST_TIMEOUT_SEC)
    resp.raise_for_status()
    payload = resp.json()

    posts = []
    for child in payload.get("data", {}).get("children", []):
        d = child.get("data", {})
        posts.append(
            {
                "external_id": d.get("name"),                       # reddit's own fullname id, e.g. t3_xxxxx
                "title": d.get("title", ""),
                "body": d.get("selftext", ""),
                "url": f"https://reddit.com{d.get('permalink', '')}",
                "published_at": datetime.fromtimestamp(
                    d.get("created_utc", 0), tz=timezone.utc
                ).isoformat() if d.get("created_utc") else None,
            }
        )
    return posts


def save_items(conn: sqlite3.Connection, subreddit: str, posts: list[dict]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for post in posts:
        try:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO raw_text_items
                    (collected_at, source_type, source_name, title, body, url, published_at, external_id)
                VALUES (?, 'reddit', ?, ?, ?, ?, ?, ?)
                """,
                (now, subreddit, post["title"], post["body"], post["url"], post["published_at"], post["external_id"]),
            )
            if cur.rowcount:  # 0 if a duplicate external_id was ignored, 1 if a new row landed
                inserted += 1
        except sqlite3.Error as e:
            print(f"  [x] failed to store post {post.get('external_id')}: {e}")
    conn.commit()
    return inserted


def run() -> None:
    config = load_config()
    subreddits = config.get("reddit_subreddits", [])
    conn = init_db()

    print(f"[{datetime.now().isoformat(timespec='seconds')}] fetching {len(subreddits)} subreddit(s)...")
    for subreddit in subreddits:
        try:
            posts = fetch_subreddit_new(subreddit)
            inserted = save_items(conn, subreddit, posts)
            print(f"  OK  r/{subreddit:<20} {len(posts)} fetched, {inserted} new")
        except requests.RequestException as e:
            print(f"  !!  r/{subreddit:<20} request failed — {e}")
        time.sleep(DELAY_BETWEEN_SUBREDDITS_SEC)

    conn.close()
    print("done.\n")


if __name__ == "__main__":
    run()
