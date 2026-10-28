"""
classify_events.py — runs Model B (gemma_classifier.py) over raw_text_items and stores
each item's traffic-relevance probability in the event_classifications table, so the
backend reads stored results instead of running a 270M-parameter model per request.

raw_text_items rows never change, so each item is classified once per checkpoint:
items with no row yet, or a row from an older checkpoint, are picked newest first
(highest id = most recently collected). A run stops at --time-budget-sec, so a large
backlog (the first run, or after retraining) drains over several runs without holding
up the scheduler's other jobs.

The scheduler runs this as a subprocess right after each RSS/BTP and X fetch, so the
~1 GB model is freed as soon as it finishes instead of staying resident between runs.

Only the probability is stored; consumers apply their own threshold (see
backend/services/nearby_events_service.py).

Usage:
    python models/event_detection/classify_events.py                      # one budgeted run
    python models/event_detection/classify_events.py --time-budget-sec 0  # until the backlog is empty
"""

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Load the Gemma base weights from the local HF cache only, never the network: on
# 2026-10-28 a stalled Hugging Face CDN download hung a model load for 20+ minutes, and
# this runs inside the scheduler loop. Needs the base model cached once (hf auth login +
# any one online load); set HF_HUB_OFFLINE=0 in the environment to override.
os.environ.setdefault("HF_HUB_OFFLINE", "1")

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "trafficiq.db"
MODEL_NAME = "gemma3-270m-lora"  # event_classifications.model; also what the backend looks up
CHUNK = 32  # items per DB round trip (commits after each, so an interrupted run keeps its work)
DEFAULT_TIME_BUDGET_SEC = 150


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS event_classifications (
            item_id INTEGER NOT NULL REFERENCES raw_text_items(id),
            model TEXT NOT NULL,
            checkpoint_created_utc TEXT NOT NULL,
            probability REAL NOT NULL,
            classified_at TEXT NOT NULL,
            PRIMARY KEY (item_id, model)
        )
        """
    )
    conn.commit()


def pending_items(conn: sqlite3.Connection, checkpoint: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT r.id, r.title, r.body
        FROM raw_text_items r
        LEFT JOIN event_classifications c ON c.item_id = r.id AND c.model = ?
        WHERE c.item_id IS NULL OR c.checkpoint_created_utc != ?
        ORDER BY r.id DESC
        LIMIT ?
        """,
        (MODEL_NAME, checkpoint, limit),
    ).fetchall()


def count_pending(conn: sqlite3.Connection, checkpoint: str) -> int:
    return conn.execute(
        """
        SELECT COUNT(*) FROM raw_text_items r
        LEFT JOIN event_classifications c ON c.item_id = r.id AND c.model = ?
        WHERE c.item_id IS NULL OR c.checkpoint_created_utc != ?
        """,
        (MODEL_NAME, checkpoint),
    ).fetchone()[0]


def run(time_budget_sec: float = DEFAULT_TIME_BUDGET_SEC, db_path: Path = DB_PATH, base_model: str | None = None) -> dict:
    started = time.time()
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    ensure_table(conn)

    from gemma_classifier import GemmaClassifier  # heavy import, only once there's a DB to work on

    clf = GemmaClassifier.load(base_model=base_model)
    checkpoint = clf.meta["created_utc"]

    done = 0
    while not time_budget_sec or time.time() - started < time_budget_sec:
        rows = pending_items(conn, checkpoint, CHUNK)
        if not rows:
            break
        probs = clf.predict_proba([f"{r['title'] or ''} {r['body'] or ''}".strip() for r in rows])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.executemany(
            "INSERT OR REPLACE INTO event_classifications VALUES (?, ?, ?, ?, ?)",
            [(r["id"], MODEL_NAME, checkpoint, round(p, 5), now) for r, p in zip(rows, probs)],
        )
        conn.commit()
        done += len(rows)

    remaining = count_pending(conn, checkpoint)
    conn.close()
    elapsed = time.time() - started
    summary = {"classified": done, "remaining": remaining, "seconds": round(elapsed, 1)}
    print(f"event classification: {done} item(s) classified in {elapsed:.0f}s, {remaining} still pending")
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description="Store Model B (Gemma) traffic-relevance probabilities for raw_text_items.")
    p.add_argument("--time-budget-sec", type=float, default=DEFAULT_TIME_BUDGET_SEC, help="0 = no limit")
    p.add_argument("--db", type=Path, default=DB_PATH)
    p.add_argument("--base-model", default=None, help="override the checkpoint's base model id/path")
    args = p.parse_args()
    run(args.time_budget_sec, args.db, args.base_model)


if __name__ == "__main__":
    main()
