"""
merge_enriched_batch_3.py — folds the third enriched candidate batch
(traffic_relevance_enriched_candidates_3.csv, 150 rows) into the existing merged
Model B training file (traffic_relevance_merged.csv).

traffic_relevance_merged.csv already contains batches 1+2 (350 rows: the original
150-row random sample + the 60-row and 200-row enriched candidates, already labeled
by merge_labeled_samples.py / merge_enriched_batch_2.py) — do NOT re-concatenate
candidates_2.csv here, that would duplicate its 200 rows. This script only adds
candidates_3.csv, and re-validates that the batch-2 rows already in the merged file
carry the labels BATCH_2_POSITIVE_IDS implies, in case that's ever in doubt.

NEW_POSITIVE_IDS (batch 3) is not derived from anything in this repo; it's the result
of manually reviewing the 150-row batch. Edit it directly if the reviewed set changes.

Usage:
    python models/event_detection/merge_enriched_batch_3.py
"""

import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LABELED_DIR = ROOT / "data" / "labeled"
MERGED_CSV = LABELED_DIR / "traffic_relevance_merged.csv"
BATCH3_CSV = LABELED_DIR / "traffic_relevance_enriched_candidates_3.csv"

COLUMNS = ["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"]

# For re-validating labels already saved in traffic_relevance_merged.csv from the
# batch-2 merge — not re-applied to any row here.
BATCH_2_POSITIVE_IDS = {
    904, 75855, 1327, 7944, 38118, 47925, 65086, 65718, 76866, 48945,
    60906, 12334, 7206, 3302, 41048, 77799, 72050, 15847, 84089, 56880,
    29179, 52065,
}

NEW_POSITIVE_IDS = {
    1342, 38491, 25666, 78426, 80511, 70996, 83881, 44302, 5601, 52719,
    75221, 67101, 482, 77212, 80397, 15453, 1340,
}


def load_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fold the third enriched batch into traffic_relevance_merged.csv.")
    parser.add_argument("--merged-csv", type=Path, default=MERGED_CSV)
    parser.add_argument("--batch-csv", type=Path, default=BATCH3_CSV)
    args = parser.parse_args()

    for path in (args.merged_csv, args.batch_csv):
        if not path.exists():
            print(f"missing input file: {path}")
            return

    existing_rows = load_rows(args.merged_csv)  # labels already set here — left untouched
    batch_rows = load_rows(args.batch_csv)

    # Re-validate batch-2 rows already inside the merged file against the id list
    # pasted again this turn, rather than assume last turn's merge was correct.
    mismatches = []
    for row in existing_rows:
        row_id = int(row["id"])
        if row_id in BATCH_2_POSITIVE_IDS and row["label"] != "1":
            mismatches.append((row_id, row["label"], "expected 1"))
    found_batch2_positive_ids = {int(r["id"]) for r in existing_rows if int(r["id"]) in BATCH_2_POSITIVE_IDS}
    unmatched_batch2_ids = BATCH_2_POSITIVE_IDS - found_batch2_positive_ids
    if mismatches:
        print(f"WARNING: {len(mismatches)} row(s) already in {args.merged_csv.name} have a label inconsistent "
              f"with BATCH_2_POSITIVE_IDS: {mismatches}")
    if unmatched_batch2_ids:
        print(f"WARNING: {len(unmatched_batch2_ids)} id(s) from BATCH_2_POSITIVE_IDS not found in "
              f"{args.merged_csv.name} at all: {sorted(unmatched_batch2_ids)}")
    if not mismatches and not unmatched_batch2_ids:
        print(f"Verified: all {len(BATCH_2_POSITIVE_IDS)} batch-2 positive ids are present in "
              f"{args.merged_csv.name} and already labeled 1.")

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
