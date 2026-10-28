"""
tune_threshold.py — precision/recall trade-off of the fine-tuned Gemma Model B as its
decision threshold rises above 0.5, to decide whether it should drive fusion_service.py's
travel-time adjustment (where a false positive costs a wrong prediction bump).

The threshold is chosen on the VALIDATION split only — the same stratified split
finetune_gemma.py trained with, rebuilt from the split ids saved in
finetune_gemma.metrics.json. Test-split numbers are printed alongside for reference,
not for choosing. Both splits are small (val: 32 positives, only 11 of them non-X), so
neighbouring thresholds can differ by a single post — read the trend, not the 3rd decimal.

Also checks the checkpoint loads faithfully on this machine: test probabilities computed
here (CPU, fp32) are compared with the ones saved on Colab (GPU, bf16).

Usage:
    python models/event_detection/tune_threshold.py
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from finetune_gemma import DEFAULT_CSV, binary_metrics, load_rows, run_tfidf  # noqa: E402
from gemma_classifier import CHECKPOINT_PATH, GemmaClassifier  # noqa: E402

THRESHOLDS = [0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95]
GROUPS = {"all": lambda r: True, "twitter": lambda r: r["source_type"] == "twitter",
          "other": lambda r: r["source_type"] != "twitter"}


def group_metrics(rows, probs, threshold) -> dict:
    return {g: binary_metrics([r["label"] for r in rows if keep(r)],
                              [int(p >= threshold) for r, p in zip(rows, probs) if keep(r)])
            for g, keep in GROUPS.items()}


def fmt(m) -> str:
    cm = m["confusion_matrix"]
    return f"{m['precision']:5.2f} {m['recall']:5.2f} {m['f1']:5.2f} ({cm['tp']:>2}/{cm['tp'] + cm['fp']:<3})"


def print_table(title, rows, probs, extra=None) -> dict:
    out = {}
    print(f"\n{title}")
    print(f"  {'thr':>5}  {'ALL  P     R     F1  (TP/flagged)':34} {'NON-X  P     R     F1  (TP/flagged)':36} {'X  P     R':12}")
    for t in THRESHOLDS:
        m = group_metrics(rows, probs, t)
        out[str(t)] = m
        print(f"  {t:5.2f}  {fmt(m['all']):34} {fmt(m['other']):36} {m['twitter']['precision']:5.2f} {m['twitter']['recall']:5.2f}")
    if extra:
        name, m = extra
        print(f"  {name:>5}  {fmt(m['all']):34} {fmt(m['other']):36} {m['twitter']['precision']:5.2f} {m['twitter']['recall']:5.2f}")
    return out


def main():
    p = argparse.ArgumentParser(description="Sweep Gemma Model B's decision threshold on the validation split.")
    p.add_argument("--labeled-csv", type=Path, default=DEFAULT_CSV)
    p.add_argument("--base-model", default=None)
    args = p.parse_args()

    meta = json.loads(CHECKPOINT_PATH.with_suffix(".metrics.json").read_text())
    by_id = {r["id"]: r for r in load_rows(args.labeled_csv)}
    splits = {k: [by_id[i] for i in ids] for k, ids in meta["dataset"]["split_ids"].items()}
    clf = GemmaClassifier.load(base_model=args.base_model)

    probs = {k: clf.predict_proba([r["text"] for r in splits[k]]) for k in ("val", "test")}

    saved = {d["id"]: d["gemma_prob"] for d in meta["test_predictions"]}
    diffs = [abs(p_ - saved[r["id"]]) for r, p_ in zip(splits["test"], probs["test"])]
    flips = sum((p_ >= 0.5) != (saved[r["id"]] >= 0.5) for r, p_ in zip(splits["test"], probs["test"]))
    print(f"\nload check vs Colab: test probabilities differ by max {max(diffs):.4f} (mean {sum(diffs) / len(diffs):.4f}); "
          f"{flips} of {len(diffs)} decisions at 0.5 flip")

    tfidf_test, _ = run_tfidf(splits)
    val_tbl = print_table(f"VALIDATION split (n={len(splits['val'])}) — choose the threshold here", splits["val"], probs["val"])
    test_tbl = print_table(f"TEST split (n={len(splits['test'])}) — reference only", splits["test"], probs["test"],
                           extra=("tfidf", tfidf_test))

    out = CHECKPOINT_PATH.with_suffix(".thresholds.json")
    out.write_text(json.dumps({"thresholds": THRESHOLDS, "val": val_tbl, "test": test_tbl, "tfidf_test": tfidf_test,
                               "load_check": {"max_abs_diff": round(max(diffs), 5), "flips_at_0.5": flips}}, indent=2))
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
