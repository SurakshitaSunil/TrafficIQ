"""
baseline_tfidf_lr.py — TF-IDF + Logistic Regression traffic-relevance classifier.

FIRST-PASS PROTOTYPE, NOT MODEL B. Per CLAUDE.md, the project's actual event-detection
model (Model B) is a fine-tuned Gemma 3 270M (LoRA) doing traffic-relevance + event
type + location + date extraction in one pass, trained on a properly sized labeled
set. This script exists only to get an early, honest read on whether even the
simplest possible text classifier can separate traffic-relevant from non-relevant
items using a small hand-labeled sample — a sanity check and a floor to beat, not
a deliverable in its own right.

With ~150 labeled rows and an 80/20 split, the test set is ~30 rows: individual
metrics can swing by many percentage points depending on the random split alone.
The numbers below are reported honestly, including when they're mediocre — treat
them as "does this signal exist at all," not as a real evaluation of Model B.

Usage:
    python models/event_detection/baseline_tfidf_lr.py
    python models/event_detection/baseline_tfidf_lr.py --labeled-csv path/to/file.csv
"""

import argparse
import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    precision_score,
    recall_score,
)
from sklearn.model_selection import train_test_split

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_INPUT = ROOT / "data" / "labeled" / "traffic_relevance_sample.csv"
MODEL_PATH = ROOT / "models" / "event_detection" / "checkpoints" / "classifier.joblib"
SEED = 42
MIN_LABELED_ROWS = 20  # below this, train/test metrics are close to meaningless


def make_vectorizer_and_classifier() -> tuple[TfidfVectorizer, LogisticRegression]:
    """The prototype's exact configuration — also used by finetune_gemma.py so its
    TF-IDF comparison is this same model, not a re-tuned one."""
    vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), min_df=2, max_features=3000)
    return vectorizer, LogisticRegression(max_iter=1000, class_weight="balanced")


def load_labeled_rows(path: Path) -> tuple[list[str], list[int], int]:
    texts, labels, skipped = [], [], 0
    # utf-8-sig: transparently handles the BOM export_labeling_sample.py writes (and is a
    # no-op if the file was re-saved without one, e.g. by a tool that strips it).
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            label_raw = (row.get("label") or "").strip()
            if label_raw not in ("0", "1"):
                skipped += 1
                continue
            text = f"{row.get('title') or ''} {row.get('body') or ''}".strip()
            if not text:
                skipped += 1
                continue
            texts.append(text)
            labels.append(int(label_raw))
    return texts, labels, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description="Train/evaluate the TF-IDF + LogisticRegression baseline.")
    parser.add_argument("--labeled-csv", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--test-size", type=float, default=0.2)
    args = parser.parse_args()

    if not args.labeled_csv.exists():
        sys.exit(f"{args.labeled_csv} not found — run export_labeling_sample.py and label it first.")

    texts, labels, skipped = load_labeled_rows(args.labeled_csv)
    if skipped:
        print(f"Skipped {skipped} row(s): missing/invalid 'label' (must be 0 or 1) or empty text.")
    if len(texts) < MIN_LABELED_ROWS:
        sys.exit(
            f"Only {len(texts)} labeled rows found (< {MIN_LABELED_ROWS}) — too few to train/evaluate "
            f"meaningfully. Label more rows in {args.labeled_csv} and retry."
        )

    n_pos = sum(labels)
    n_neg = len(labels) - n_pos
    print(f"Loaded {len(texts)} labeled rows: {n_pos} traffic-relevant, {n_neg} not.")
    if n_pos < 5 or n_neg < 5:
        print("WARNING: one class has under 5 examples — the metrics below will be extremely unstable.")

    stratify = labels if min(n_pos, n_neg) >= 2 else None
    X_train_text, X_test_text, y_train, y_test = train_test_split(
        texts, labels, test_size=args.test_size, random_state=SEED, stratify=stratify
    )

    vectorizer, clf = make_vectorizer_and_classifier()
    X_train = vectorizer.fit_transform(X_train_text)
    X_test = vectorizer.transform(X_test_text)

    clf.fit(X_train, y_train)
    y_pred = clf.predict(X_test)

    print(f"\n--- Prototype TF-IDF + LogisticRegression results (test set n={len(y_test)}) ---")
    print(f"accuracy:  {accuracy_score(y_test, y_pred):.3f}")
    print(f"precision: {precision_score(y_test, y_pred, zero_division=0):.3f}")
    print(f"recall:    {recall_score(y_test, y_pred, zero_division=0):.3f}")
    print("\nconfusion matrix [[TN FP] [FN TP]]:")
    print(confusion_matrix(y_test, y_pred))
    print()
    print(classification_report(y_test, y_pred, target_names=["not_traffic", "traffic"], zero_division=0))

    print(
        f"This is a first-pass prototype standing in for the planned fine-tuned Model B "
        f"(Gemma 3 270M, LoRA) — a sanity check on {len(texts)} hand labels, not a final result."
    )

    # Persist a classifier fit on ALL labeled rows, not just the 80% train split above.
    # That split exists only to report an honest held-out estimate of accuracy/precision/
    # recall; the model actually served at request time (via fusion_service.py) shouldn't
    # throw away a fifth of an already-scarce positive class for no benefit once that
    # estimate is printed.
    full_vectorizer, full_clf = make_vectorizer_and_classifier()
    X_full = full_vectorizer.fit_transform(texts)
    full_clf.fit(X_full, labels)

    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "vectorizer": full_vectorizer,
            "classifier": full_clf,
            "trained_on_rows": len(texts),
            "trained_on_positive": n_pos,
            "trained_on_negative": n_neg,
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "held_out_test_metrics": {
                "test_size": len(y_test),
                "accuracy": round(accuracy_score(y_test, y_pred), 3),
                "precision": round(precision_score(y_test, y_pred, zero_division=0), 3),
                "recall": round(recall_score(y_test, y_pred, zero_division=0), 3),
            },
        },
        MODEL_PATH,
    )
    print(f"\nPersisted classifier (fit on all {len(texts)} labeled rows) to {MODEL_PATH}")


if __name__ == "__main__":
    main()
