"""
export_labeling_sample.py — pulls a random sample of raw_text_items for manual
hand-labeling as a first pass toward Model B (event detection).

This only produces the CSV a human labels by hand; it doesn't label anything itself.
Open the output, fill in `label` for every row (1 = traffic-relevant, 0 = not), save
it in place, then run baseline_tfidf_lr.py against it.

Usage:
    python models/event_detection/export_labeling_sample.py
    python models/event_detection/export_labeling_sample.py --sample-size 200
    python models/event_detection/export_labeling_sample.py --force   # regenerate, discarding existing labels
"""

import argparse
import csv
import random
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "trafficiq.db"
DEFAULT_OUTPUT = ROOT / "data" / "labeled" / "traffic_relevance_sample.csv"
DEFAULT_SAMPLE_SIZE = 150

# Fixed so re-running (without --force) is reproducible rather than silently
# drawing a different sample each time.
SEED = 42


def fetch_all_ids(conn: sqlite3.Connection) -> list[int]:
    return [row[0] for row in conn.execute("SELECT id FROM raw_text_items").fetchall()]


def fetch_rows(conn: sqlite3.Connection, ids: list[int]) -> list[sqlite3.Row]:
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""
        SELECT id, source_type, source_name, title, body, url, published_at
        FROM raw_text_items
        WHERE id IN ({placeholders})
        """,
        ids,
    ).fetchall()
    by_id = {r["id"]: r for r in rows}
    return [by_id[i] for i in ids]  # preserve the sampled order


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a random labeling sample from raw_text_items.")
    parser.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true", help="overwrite an existing output file")
    args = parser.parse_args()

    if args.output.exists() and not args.force:
        print(f"{args.output} already exists — refusing to overwrite possibly-labeled work.")
        print("Pass --force to regenerate a fresh sample (this discards any labels already saved there).")
        return

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    all_ids = fetch_all_ids(conn)
    if not all_ids:
        print("raw_text_items is empty — nothing to sample.")
        conn.close()
        return

    rng = random.Random(SEED)
    sample_size = min(args.sample_size, len(all_ids))
    sampled_ids = rng.sample(all_ids, sample_size)
    rows = fetch_rows(conn, sampled_ids)
    conn.close()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig, not utf-8: Excel on Windows only auto-detects UTF-8 CSVs with a BOM —
    # without it, curly quotes/apostrophes from RSS titles show up as mojibake.
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"])
        for r in rows:
            writer.writerow(
                [r["id"], r["source_type"], r["source_name"], r["title"], r["body"], r["url"], r["published_at"], ""]
            )

    print(f"Wrote {len(rows)} rows to {args.output}")
    print("Fill in the 'label' column for every row: 1 = traffic-relevant, 0 = not. Save in place, then run:")
    print(f"  python models/event_detection/baseline_tfidf_lr.py --labeled-csv {args.output}")


if __name__ == "__main__":
    main()
