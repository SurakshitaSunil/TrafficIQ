"""
merge_enriched_batch_2.py — folds the second enriched candidate batch
(traffic_relevance_enriched_candidates_2.csv, 200 rows) into the existing merged
Model B training file (traffic_relevance_merged.csv, already fully labeled from
traffic_relevance_sample.csv + traffic_relevance_enriched_candidates.csv).

Existing labels already saved in traffic_relevance_merged.csv are left untouched —
only the new batch gets labeled here, via a hand-reviewed list of its positive ids.
NEW_POSITIVE_IDS is not derived from anything in this repo; it's the result of
manually reviewing the 200-row batch. Edit it directly if the reviewed set changes.

Usage:
    python models/event_detection/merge_enriched_batch_2.py
"""

import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LABELED_DIR = ROOT / "data" / "labeled"
MERGED_CSV = LABELED_DIR / "traffic_relevance_merged.csv"
BATCH2_CSV = LABELED_DIR / "traffic_relevance_enriched_candidates_2.csv"

COLUMNS = ["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"]

NEW_POSITIVE_IDS = {
    904, 75855, 1327, 7944, 38118, 47925, 65086, 65718, 76866, 48945,
    60906, 12334, 7206, 3302, 41048, 77799, 72050, 15847, 84089, 56880,
    29179, 52065,
}


def load_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fold the second enriched batch into traffic_relevance_merged.csv.")
    parser.add_argument("--merged-csv", type=Path, default=MERGED_CSV)
    parser.add_argument("--batch-csv", type=Path, default=BATCH2_CSV)
    args = parser.parse_args()

    for path in (args.merged_csv, args.batch_csv):
        if not path.exists():
            print(f"missing input file: {path}")
            return

    existing_rows = load_rows(args.merged_csv)  # labels already set here — left untouched
    batch_rows = load_rows(args.batch_csv)

    batch_ids = {int(r["id"]) for r in batch_rows}
    missing = NEW_POSITIVE_IDS - batch_ids
    if missing:
        print(
            f"WARNING: {len(missing)} id(s) from NEW_POSITIVE_IDS not found in {args.batch_csv.name}: "
            f"{sorted(missing)}"
        )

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
