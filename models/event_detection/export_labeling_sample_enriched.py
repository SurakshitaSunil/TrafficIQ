"""
export_labeling_sample_enriched.py — keyword-filtered top-up for Model B's labeling
sample, aimed at the class-imbalance problem in traffic_relevance_sample.csv (a plain
random sample of raw_text_items came back with very few traffic-relevant positives).

This does NOT replace the random sample — it's a keyword-biased draw from the rows no
prior batch already covered, meant to be labeled and then concatenated with the earlier
files before re-running baseline_tfidf_lr.py. Biasing the *candidate pool* towards
likely positives this way is fine (it's just smarter sampling of what to label); it
would only bias the *model* if the enriched rows were treated as if they were still a
random sample when computing prevalence/dataset-level statistics.

Excludes ids from every CSV passed via --exclude-csv (default: both prior batches —
traffic_relevance_sample.csv and traffic_relevance_enriched_candidates.csv) so re-running
this for a further top-up batch never re-samples a row that's already been labeled or
sent out for labeling.

Usage:
    python models/event_detection/export_labeling_sample_enriched.py
    python models/event_detection/export_labeling_sample_enriched.py --sample-size 200 \
        --output data/labeled/traffic_relevance_enriched_candidates_2.csv
    python models/event_detection/export_labeling_sample_enriched.py --force
    # batch 5: every keyword-matching X post, topped up with randomly drawn other rows
    python models/event_detection/export_labeling_sample_enriched.py --sample-size 250         --include-all-source twitter --exclude-csv data/labeled/traffic_relevance_merged.csv         --output data/labeled/traffic_relevance_enriched_candidates_5.csv
"""

import argparse
import csv
import random
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "trafficiq.db"
SAMPLE_CSV = ROOT / "data" / "labeled" / "traffic_relevance_sample.csv"
ENRICHED_CSV = ROOT / "data" / "labeled" / "traffic_relevance_enriched_candidates.csv"
DEFAULT_EXCLUDE_CSVS = [SAMPLE_CSV, ENRICHED_CSV]
DEFAULT_OUTPUT = ROOT / "data" / "labeled" / "traffic_relevance_enriched_candidates.csv"
DEFAULT_SAMPLE_SIZE = 60

# Same seed every run, for the same reason as export_labeling_sample.py: re-running
# with the same exclude set and sample size reproduces the exact same draw instead of
# silently changing it. A different exclude set (e.g. adding a prior batch) naturally
# draws from a different remaining pool, so the batch still comes out different.
SEED = 42

KEYWORDS = [
    "traffic", "curbs", "curb", "closed", "closure", "accident", "overturn", "collapse",
    "protest", "rally", "procession", "immersion", "flyover", "underpass", "diversion",
    "roadblock", "convoy", "festival", "rush", "jam", "gridlock", "blocked", "toll",
    "construction", "roadwork", "fire", "chaos", "VIP", "stadium", "crowd", "gathering",
    "march", "bandh", "strike", "demonstration", "event",
    # Added 2026-10-03 to widen candidate recall for Bangalore-specific traffic/infra-
    # disruption terms not covered by the original list.
    "road cutting", "road repair", "pothole", "white topping", "whitetopping",
    "metro", "namma metro", "pipeline", "BWSSB", "BESCOM", "waterlogged",
    "water logging", "signal", "snarl", "bottleneck", "standstill", "barricade",
]


def load_already_sampled_ids(paths: list[Path]) -> set[int]:
    ids: set[int] = set()
    for path in paths:
        if not path.exists():
            continue
        with open(path, newline="", encoding="utf-8-sig") as f:
            ids.update(int(row["id"]) for row in csv.DictReader(f))
    return ids


def fetch_keyword_candidates(conn: sqlite3.Connection, excluded_ids: set[int]) -> list[sqlite3.Row]:
    """All raw_text_items rows not already sampled whose title or body contains at
    least one keyword from KEYWORDS, case-insensitive."""
    keyword_clause = " OR ".join(["LOWER(COALESCE(title, '') || ' ' || COALESCE(body, '')) LIKE ?"] * len(KEYWORDS))
    keyword_params = [f"%{kw.lower()}%" for kw in KEYWORDS]

    rows = conn.execute(
        f"""
        SELECT id, source_type, source_name, title, body, url, published_at
        FROM raw_text_items
        WHERE {keyword_clause}
        """,
        keyword_params,
    ).fetchall()

    return [r for r in rows if r["id"] not in excluded_ids]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export a keyword-filtered, not-already-sampled candidate set for labeling."
    )
    parser.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    parser.add_argument(
        "--exclude-csv",
        type=Path,
        action="append",
        default=None,
        help="CSV whose id column to exclude; repeatable (default: both prior batches)",
    )
    parser.add_argument(
        "--include-all-source",
        action="append",
        default=[],
        metavar="SOURCE_TYPE",
        help="take every candidate of this source_type (e.g. twitter) before random top-up; repeatable",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true", help="overwrite an existing output file")
    args = parser.parse_args()
    exclude_csvs = args.exclude_csv if args.exclude_csv is not None else DEFAULT_EXCLUDE_CSVS

    if args.output.exists() and not args.force:
        print(f"{args.output} already exists — refusing to overwrite possibly-labeled work.")
        print("Pass --force to regenerate a fresh candidate set (this discards any labels already saved there).")
        return

    already_sampled_ids = load_already_sampled_ids(exclude_csvs)
    excluded_names = ", ".join(p.name for p in exclude_csvs)
    print(f"{len(already_sampled_ids)} row id(s) already sampled across [{excluded_names}], excluding those.")

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    candidates = fetch_keyword_candidates(conn, already_sampled_ids)
    conn.close()

    print(f"Found {len(candidates)} candidate row(s) matching a keyword and not already sampled.")

    forced = [r for r in candidates if r["source_type"] in args.include_all_source]
    rest = [r for r in candidates if r["source_type"] not in args.include_all_source]
    if forced:
        print(f"Including all {len(forced)} candidate(s) from {args.include_all_source}.")
        if len(forced) > args.sample_size:
            print(f"  that alone exceeds --sample-size {args.sample_size}; nothing else is drawn.")

    rng = random.Random(SEED)
    top_up = max(0, min(args.sample_size - len(forced), len(rest)))
    sampled = forced + (rng.sample(rest, top_up) if top_up else [])
    rng.shuffle(sampled)  # don't present all the forced rows as one block while labeling

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"])
        for r in sampled:
            writer.writerow(
                [r["id"], r["source_type"], r["source_name"], r["title"], r["body"], r["url"], r["published_at"], ""]
            )

    print(f"Wrote {len(sampled)} row(s) to {args.output}")
    if sampled:
        print("Fill in 'label' for every row (1 = traffic-relevant, 0 = not), save, then merge it in")
        print("before re-running baseline_tfidf_lr.py.")


if __name__ == "__main__":
    main()
