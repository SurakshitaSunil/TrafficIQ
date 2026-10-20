"""
classifier.py — loads and caches the persisted Model B prototype classifier
(models/event_detection/checkpoints/classifier.joblib, produced by
models/event_detection/baseline_tfidf_lr.py), plus the shared vectorize+predict step.

Used by fusion_service.py (event-aware prediction adjustment) and
backend/services/nearby_events_service.py (per-item traffic_relevant flag) so both
features share one cached model instance rather than loading/refitting it twice.

IMPORTANT — this is the first-pass TF-IDF + LogisticRegression prototype, not the
planned fine-tuned Gemma 3 270M Model B. Its precision/recall on the traffic-relevant
class have been weak and noisy across labeling rounds (see baseline_tfidf_lr.py's run
history) — treat its predictions as illustrative of the pipeline, not a trustworthy
signal yet.
"""

from pathlib import Path

import joblib

ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "models" / "event_detection" / "checkpoints" / "classifier.joblib"

_model_cache: dict | None = None  # {"vectorizer", "classifier", "trained_on_rows", ...}


def load_classifier() -> dict:
    """Loads and caches the persisted classifier for the process lifetime."""
    global _model_cache
    if _model_cache is None:
        if not MODEL_PATH.exists():
            raise FileNotFoundError(
                f"{MODEL_PATH} not found — run models/event_detection/baseline_tfidf_lr.py first "
                f"to train and persist the classifier."
            )
        _model_cache = joblib.load(MODEL_PATH)
        print(
            f"[fusion.classifier] loaded classifier trained on {_model_cache['trained_on_rows']} rows "
            f"({_model_cache['trained_on_positive']} positive / {_model_cache['trained_on_negative']} negative) "
            f"at {_model_cache['trained_at']}"
        )
    return _model_cache


def predict_traffic_relevant(model: dict, texts: list[str]) -> list[bool]:
    X = model["vectorizer"].transform(texts)
    predictions = model["classifier"].predict(X)
    return [bool(p) for p in predictions]
