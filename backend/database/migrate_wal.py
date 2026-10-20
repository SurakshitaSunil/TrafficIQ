"""
migrate_wal.py — one-time switch of data/trafficiq.db to WAL journal mode.

The scraper (scraping/maps_scraper.py, rss_fetcher.py) commits frequently — up to once
per route per collection cycle — under SQLite's default rollback-journal mode, briefly
taking a lock on each commit. A concurrent reader (the backend API) can hit "database is
locked" during that window. WAL mode lets readers and a writer proceed without blocking
each other, which is what this project needs since the scraper runs continuously in the
background while the backend serves live reads from the same file.

Journal mode is stored in the database file itself, so this only needs to run once, ever.
Safe to run while scraping/scheduler.py is alive — its connections are short-lived, not
long-held transactions.

Usage:
    python backend/database/migrate_wal.py
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.config import DB_PATH  # noqa: E402


def migrate() -> None:
    if not DB_PATH.exists():
        print(f"No database found at {DB_PATH} — nothing to migrate.")
        return

    conn = sqlite3.connect(DB_PATH)
    try:
        current = conn.execute("PRAGMA journal_mode").fetchone()[0]
        print(f"current journal_mode: {current}")

        if current.lower() == "wal":
            print("already in WAL mode, nothing to do.")
            return

        new_mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        conn.execute("PRAGMA synchronous=NORMAL")
        print(f"journal_mode is now: {new_mode}")

        if new_mode.lower() != "wal":
            print("WARNING: SQLite did not switch to WAL mode as requested.")
    finally:
        conn.close()


if __name__ == "__main__":
    migrate()
