import sqlite3

from backend.config import DB_PATH


def ensure_wal_mode() -> None:
    """Defensive check on backend startup — self-heals if the DB file was ever recreated
    from scratch (scraping/*.py's init_db() uses CREATE TABLE IF NOT EXISTS, and a fresh
    SQLite file defaults back to rollback-journal mode)."""
    conn = sqlite3.connect(DB_PATH)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if mode.lower() != "wal":
            print(f"[backend] journal_mode was '{mode}', switching to WAL")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
    finally:
        conn.close()


def get_db():
    """FastAPI dependency — yields a connection scoped to one request.
    Read-only by convention: everything in database/queries.py is a SELECT.

    check_same_thread=False: FastAPI runs sync path operations and their sync
    dependencies via anyio's threadpool, which does not guarantee this generator's
    setup and the endpoint body that uses its connection run on the same OS thread.
    The connection is still only ever touched sequentially within one request (never
    genuinely accessed from two threads at once), so disabling sqlite3's same-thread
    check is the correct fix here, not a real concurrency risk."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
