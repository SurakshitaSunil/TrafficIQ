"""
merge_enriched_batch_5.py — folds the fifth enriched candidate batch
(traffic_relevance_enriched_candidates_5.csv, 250 rows: every keyword-matching X post
plus a random top-up of RSS rows, exported with --include-all-source twitter) into the
existing merged Model B training file (traffic_relevance_merged.csv).

NEW_POSITIVE_IDS (batch 5) is the result of manually reviewing the 250-row batch
(159 positive / 91 negative). Edit it directly if the reviewed set changes.

Rows whose id is already in the merged file are skipped rather than duplicated, so
re-running this script is a no-op.

Usage:
    python models/event_detection/merge_enriched_batch_5.py
"""

import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LABELED_DIR = ROOT / "data" / "labeled"
MERGED_CSV = LABELED_DIR / "traffic_relevance_merged.csv"
BATCH5_CSV = LABELED_DIR / "traffic_relevance_enriched_candidates_5.csv"

COLUMNS = ["id", "source_type", "source_name", "title", "body", "url", "published_at", "label"]

BATCH_4_POSITIVE_IDS = {
    15639, 31888, 84017, 1346, 77131, 41909,
}

NEW_POSITIVE_IDS = {
    36627, 44184, 65146, 83959, 84142, 94012, 94608, 96399, 96993, 97578,
    100417, 100418, 100419, 100420, 100421, 100422, 100423, 100624, 100625, 100626,
    100627, 100628, 100629, 100823, 101788, 101789, 102246, 102843, 104630, 104631,
    105685, 105698, 106934, 106935, 106936, 106937, 106948, 107532, 109194, 109195,
    109196, 109197, 109474, 110212, 110213, 110214, 110222, 111006, 111007, 111019,
    113670, 113672, 113673, 115407, 115408, 115409, 115410, 115411, 117326, 117336,
    119710, 120905, 124046, 124047, 124058, 124509, 124510, 124842, 125310, 125311,
    127259, 127260, 127261, 127262, 127716, 127717, 127727, 128266, 128831, 128832,
    128833, 128834, 128835, 128836, 130954, 130955, 131980, 133141, 133142, 133143,
    133144, 135386, 135389, 135390, 135391, 135395, 135398, 136109, 136110, 136111,
    136112, 136113, 136575, 136576, 136577, 139406, 139407, 139408, 139409, 139410,
    139411, 139995, 139996, 139997, 139998, 139999, 140000, 140001, 140010, 140594,
    141193, 142384, 142385, 143494, 143571, 143572, 143573, 143574, 144168, 144169,
    145956, 147073, 147074, 147075, 147076, 147077, 147078, 147079, 147080, 147081,
    147082, 147672, 148874, 149488, 150073, 150074, 150075, 150661, 150662, 150675,
    154145, 169243, 169245, 169246, 169247, 169248, 169249, 169250, 169251,
}


def load_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fold the fifth enriched batch into traffic_relevance_merged.csv.")
    parser.add_argument("--merged-csv", type=Path, default=MERGED_CSV)
    parser.add_argument("--batch-csv", type=Path, default=BATCH5_CSV)
    args = parser.parse_args()

    for path in (args.merged_csv, args.batch_csv):
        if not path.exists():
            print(f"missing input file: {path}")
            return

    existing_rows = load_rows(args.merged_csv)
    batch_rows = load_rows(args.batch_csv)

    found_batch4_positive_ids = {int(r["id"]) for r in existing_rows if int(r["id"]) in BATCH_4_POSITIVE_IDS}
    unmatched_batch4_ids = BATCH_4_POSITIVE_IDS - found_batch4_positive_ids
    if unmatched_batch4_ids:
        print(f"WARNING: {len(unmatched_batch4_ids)} id(s) from BATCH_4_POSITIVE_IDS not found in "
              f"{args.merged_csv.name}: {sorted(unmatched_batch4_ids)}")
    else:
        print(f"Verified: all {len(BATCH_4_POSITIVE_IDS)} batch-4 positive ids are present in {args.merged_csv.name}.")

    batch_ids = {int(r["id"]) for r in batch_rows}
    missing = NEW_POSITIVE_IDS - batch_ids
    if missing:
        print(f"WARNING: {len(missing)} id(s) from NEW_POSITIVE_IDS not found in {args.batch_csv.name}: {sorted(missing)}")

    existing_ids = {int(r["id"]) for r in existing_rows}
    overlap = existing_ids & batch_ids
    if overlap:
        print(f"Skipping {len(overlap)} id(s) already in {args.merged_csv.name}: {sorted(overlap)}")

    new_rows = [r for r in batch_rows if int(r["id"]) not in existing_ids]
    for row in new_rows:
        row["label"] = "1" if int(row["id"]) in NEW_POSITIVE_IDS else "0"

    merged = existing_rows + new_rows

    with open(args.merged_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in merged:
            writer.writerow({col: row.get(col, "") for col in COLUMNS})

    n_pos = sum(1 for row in merged if row["label"] == "1")
    n_neg = len(merged) - n_pos
    print(f"Appended {len(new_rows)} row(s) from {args.batch_csv.name}")
    print(f"Wrote {len(merged)} rows to {args.merged_csv}")
    print(f"  label=1 (traffic-relevant): {n_pos}")
    print(f"  label=0 (not):              {n_neg}")


if __name__ == "__main__":
    main()
