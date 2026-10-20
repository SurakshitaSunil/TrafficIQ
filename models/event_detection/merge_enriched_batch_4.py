"""
merge_enriched_batch_4.py — folds the fourth enriched candidate batch
(traffic_relevance_enriched_candidates_4.csv, 60 rows) into the existing merged
Model B training file (traffic_relevance_merged.csv).

NEW_POSITIVE_IDS (batch 4) is the result of manually reviewing the 60-row batch.
Edit it directly if the reviewed set changes.

Usage:
    python models/event_detection/merge_enriched_batch_4.py
"""

import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LABELED_DIR = ROOT / "data" / "labeled"
MERGED_CSV = LABELED_DIR / "traffic_relevance_merged.csv"
BATCH4_CSV = LABELED_DIR / "traffic_relevance_enriched_candidates_4.csv"

COLUMNS = ["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"]

BATCH_3_POSITIVE_IDS = {
    1342, 38491, 25666, 78426, 80511, 70996, 83881, 44302, 5601, 52719,
    75221, 67101, 482, 77212, 80397, 15453, 1340,
}

NEW_POSITIVE_IDS = {
    15639, 31888, 84017, 1346, 77131, 41909,
}


def load_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fold the fourth enriched batch into traffic_relevance_merged.csv.")
    parser.add_argument("--merged-csv", type=Path, default=MERGED_CSV)
    parser.add_argument("--batch-csv", type=Path, default=BATCH4_CSV)
    args = parser.parse_args()

    for path in (args.merged_csv, args.batch_csv):
        if not path.exists():
            print(f"missing input file: {path}")
            return

    existing_rows = load_rows(args.merged_csv)
    batch_rows = load_rows(args.batch_csv)

    found_batch3_positive_ids = {int(r["id"]) for r in existing_rows if int(r["id"]) in BATCH_3_POSITIVE_IDS}
    unmatched_batch3_ids = BATCH_3_POSITIVE_IDS - found_batch3_positive_ids
    if unmatched_batch3_ids:
        print(f"WARNING: {len(unmatched_batch3_ids)} id(s) from BATCH_3_POSITIVE_IDS not found in "
              f"{args.merged_csv.name}: {sorted(unmatched_batch3_ids)}")
    else:
        print(f"Verified: all {len(BATCH_3_POSITIVE_IDS)} batch-3 positive ids are present in {args.merged_csv.name}.")

    batch_ids = {int(r["id"]) for r in batch_rows}
    missing = NEW_POSITIVE_IDS - batch_ids
    if missing:
        print(f"WARNING: {len(missing)} id(s) from NEW_POSITIVE_IDS not found in {args.batch_csv.name}: {sorted(missing)}")

    existing_ids = {int(r["id"]) for r in existing_rows}
    overlap = existing_ids & batch_ids
    if overlap:
        print(f"WARNING: {len(overlap)} id(s) appear in both files, duplicated in output: {sorted(overlap)}")

    for row in batch_rows:
        row["label"] = "1" if int(row["id"]) in NEW_POSITIVE_IDS else "0"

    merged = existing_rows + batch_rows

    with open(args.merged_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in merged:
            writer.writerow({col: row.get(col, "") for col in COLUMNS})

    n_pos = sum(1 for row in merged if row["label"] == "1")
    n_neg = len(merged) - n_pos
    print(f"Wrote {len(merged)} rows to {args.merged_csv}")
    print(f"  label=1 (traffic-relevant): {n_pos}")
    print(f"  label=0 (not):              {n_neg}")


if __name__ == "__main__":
    main()
