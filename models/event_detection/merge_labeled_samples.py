"""
merge_labeled_samples.py — combines the two Model B labeling-candidate files into one
fully-labeled training set.

Concatenates traffic_relevance_sample.csv (the original 150-row random sample) and
traffic_relevance_enriched_candidates.csv (the 60-row keyword-filtered top-up drawn
to fix the random sample's near-zero positive rate — see
export_labeling_sample_enriched.py), then applies a hand-reviewed list of
traffic-relevant row ids: label=1 for those ids, label=0 for everything else.

The positive-id list below is not derived from anything in this repo — it's the
result of manually reviewing both candidate files. Edit POSITIVE_IDS directly if the
reviewed set changes; there's no CLI flag for it since it's a one-off labeling
decision, not a repeatable parameter.

Usage:
    python models/event_detection/merge_labeled_samples.py
    python models/event_detection/merge_labeled_samples.py --force
"""

import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LABELED_DIR = ROOT / "data" / "labeled"
SAMPLE_CSV = LABELED_DIR / "traffic_relevance_sample.csv"
ENRICHED_CSV = LABELED_DIR / "traffic_relevance_enriched_candidates.csv"
DEFAULT_OUTPUT = LABELED_DIR / "traffic_relevance_merged.csv"

COLUMNS = ["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"]

POSITIVE_IDS = {
    7073, 29185, 53123, 41912, 13161, 52018, 68071, 70932, 41173, 903, 16030, 23229, 59471,
}


def load_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge and label the two Model B candidate CSVs.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true", help="overwrite an existing output file")
    args = parser.parse_args()

    if args.output.exists() and not args.force:
        print(f"{args.output} already exists — refusing to overwrite. Pass --force to regenerate it.")
        return

    for path in (SAMPLE_CSV, ENRICHED_CSV):
        if not path.exists():
            print(f"missing input file: {path}")
            return

    sample_rows = load_rows(SAMPLE_CSV)
    enriched_rows = load_rows(ENRICHED_CSV)
    merged = sample_rows + enriched_rows

    seen_ids = set()
    duplicate_ids = set()
    for row in merged:
        row_id = int(row["id"])
        if row_id in seen_ids:
            duplicate_ids.add(row_id)
        seen_ids.add(row_id)
    if duplicate_ids:
        print(f"WARNING: {len(duplicate_ids)} id(s) appear in both input files: {sorted(duplicate_ids)}")

    for row in merged:
        row["label"] = "1" if int(row["id"]) in POSITIVE_IDS else "0"

    missing_positive_ids = POSITIVE_IDS - seen_ids
    if missing_positive_ids:
        print(f"WARNING: {len(missing_positive_ids)} id(s) from POSITIVE_IDS not found in either file: "
              f"{sorted(missing_positive_ids)}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in merged:
            writer.writerow({col: row.get(col, "") for col in COLUMNS})

    n_pos = sum(1 for row in merged if row["label"] == "1")
    n_neg = len(merged) - n_pos
    print(f"Wrote {len(merged)} rows to {args.output}")
    print(f"  label=1 (traffic-relevant): {n_pos}")
    print(f"  label=0 (not):              {n_neg}")


if __name__ == "__main__":
    main()
