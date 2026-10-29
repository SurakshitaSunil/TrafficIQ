"""
show.py: read-only terminal views of TrafficIQ's data and results, for demos (see docs/demo.md).

Nothing here writes to the database, the checkpoints or any other file, so it is safe to run
while the scheduler and backend are live.

    python demo/show.py data                      # what has been collected so far
    python demo/show.py pretrain                  # Model A stage 1: METR-LA pretraining results (Colab run)
    python demo/show.py model-a                   # Model A test results vs the baselines
    python demo/show.py model-b                   # Model B test results, Gemma vs TF-IDF
    python demo/show.py model-b --gemma           # ...and classify sample posts live with Gemma (~10 s)
    python demo/show.py predict silk_board_to_ecity 2026-10-28 10   # ask the live backend
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DB_PATH = ROOT / "data" / "trafficiq.db"
PRETRAIN_METRICS = ROOT / "models" / "prediction" / "checkpoints" / "pretrain_dae_metrla.metrics.json"
MODEL_A_METRICS = ROOT / "models" / "prediction" / "checkpoints" / "finetune_routes.metrics.json"
MODEL_B_METRICS = ROOT / "models" / "event_detection" / "checkpoints" / "finetune_gemma.metrics.json"
API = "http://127.0.0.1:8000"

# real collected posts (external_id, what it is): a police advisory on X, a Reddit traffic
# complaint and an unrelated news story; text is title + body, exactly as fusion reads it
SAMPLE_POSTS = [
    ("x:2115273008311115783", "@blrcitytraffic advisory (X)"),
    ("t3_1xdzyaw", "r/bangalore post (RSS)"),
    ("article-71619506", "The Hindu article (RSS)"),
]


def connect():
    return sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)


def cmd_data(_):
    c = connect()
    n, first, last, routes = c.execute(
        "SELECT COUNT(*), MIN(collected_at), MAX(collected_at), COUNT(DISTINCT route_name) FROM route_observations"
    ).fetchone()
    ok = c.execute("SELECT COUNT(*) FROM route_observations WHERE status = 'ok'").fetchone()[0]
    days = c.execute("SELECT COUNT(DISTINCT substr(collected_at, 1, 10)) FROM route_observations").fetchone()[0]
    print("ROUTE READINGS (Google Maps, every 20 min)")
    print(f"  {n:,} readings on {routes} routes over {days} days ({ok / n:.1%} successful)")
    print(f"  first {first[:16]} UTC, newest {last[:16]} UTC")
    print("\nTEXT ITEMS (news RSS feeds and X posts)")
    for src, cnt in c.execute("SELECT source_type, COUNT(*) FROM raw_text_items GROUP BY 1 ORDER BY 2 DESC"):
        print(f"  {src:10s} {cnt:,}")
    print("\nMODEL B CLASSIFICATIONS (Gemma, stored by the scheduler)")
    total, rel = c.execute("SELECT COUNT(*), SUM(probability >= 0.5) FROM event_classifications").fetchone()
    print(f"  {total:,} items classified, {rel or 0:,} traffic-relevant at threshold 0.5")
    c.close()
    status = ROOT / "data" / "x_status.json"
    if status.exists():
        s = json.loads(status.read_text(encoding="utf-8"))
        print(f"\nX FETCH HEALTH: last success {s.get('last_success')}, failures in a row: {s.get('consecutive_failures', 0)}")


def _metric_table(rows, horizons, key):
    print(f"  {'':24s}" + "".join(f"{h.replace('all_steps', 'overall'):>9s}" for h in horizons))
    for name, m in rows:
        print(f"  {name:24s}" + "".join(f"{m[h][key]:9.2f}" for h in horizons))


def cmd_pretrain(_):
    d = json.loads(PRETRAIN_METRICS.read_text())
    t = d["test_metrics_mph"]
    horizons = ["5min", "15min", "30min", "60min", "all_steps"]
    rows = [("Cross-connected DAE", t["model"]), ("Historical average", t["historical_average"]),
            ("Persistence (no change)", t["persistence"])]
    print(f"MODEL A, STAGE 1: pretraining on METR-LA (Los Angeles loop detectors, public), "
          f"{len(d['target_sensor_ids'])} target sensors")
    print(f"Trained on a Colab GPU for {d['train_minutes']:.0f} min; test set {d['samples']['test']:,} samples. "
          f"Speeds in mph, 5-60 min ahead.\n")
    for key, label in (("mae", "MAE (mph, lower is better)"), ("mape", "MAPE (%)")):
        print(label)
        _metric_table(rows, horizons, key)
        print()
    print("Only the architecture's learned weights carry over to Bengaluru; METR-LA is never used as Indian data.")


def cmd_model_a(_):
    d = json.loads(MODEL_A_METRICS.read_text())
    t = d["test_metrics_minutes"]
    horizons = ["20min", "60min", "120min", "240min", "all_steps"]
    rows = [("Model A (fine-tuned)", t["finetuned"]), ("Same model, no pretrain", t["scratch"]),
            ("Historical average", t["historical_average"]), ("Persistence (no change)", t["persistence"])]
    lo, hi = d["split_ranges"]["test"]
    print(f"MODEL A: fine-tuned cross-connected DAE, {len(d['route_names'])} routes, forecasts 20-240 min ahead")
    print(f"Test period {lo} -> {hi} IST ({d['samples']['test']:,} forecasts, never seen in training)\n")
    for key, label in (("mae", "MAE (minutes, lower is better)"), ("rmse", "RMSE (minutes)"), ("mape", "MAPE (%)")):
        print(label)
        _metric_table(rows, horizons, key)
        print()
    a, b = t["finetuned"]["all_steps"]["mae"], t["historical_average"]["all_steps"]["mae"]
    print(f"Model A's error is {1 - a / b:.0%} lower than the historical-average baseline ({a:.2f} vs {b:.2f} min MAE).")


def cmd_model_b(args):
    d = json.loads(MODEL_B_METRICS.read_text())
    tm = d["test_metrics"]
    ds = d["dataset"]
    print(f"MODEL B: is a post traffic-relevant? {ds['rows']} hand-labelled posts ({ds['positive']} relevant), "
          f"test split {ds['splits']['test']['rows']}\n")
    print(f"  {'model':26s}{'subset':8s}{'n':>5s}{'precision':>11s}{'recall':>8s}{'F1':>7s}")
    for model, label in (("gemma3_270m_lora", "Gemma 3 270M + LoRA"), ("tfidf_lr", "TF-IDF + LogReg")):
        for subset in ("all", "twitter", "other"):
            m = tm[model][subset]
            print(f"  {label if subset == 'all' else '':26s}{subset:8s}{m['n']:5d}{m['precision']:11.2f}{m['recall']:8.2f}{m['f1']:7.2f}")
    print("\n  'twitter' = traffic police / civic X posts, 'other' = news. Fusion uses TF-IDF (higher precision on news).")

    c = connect()
    rows = [c.execute("SELECT title, body FROM raw_text_items WHERE external_id = ?", (eid,)).fetchone()
            for eid, _ in SAMPLE_POSTS]
    c.close()
    texts = [" ".join(f"{t or ''} {b or ''}".split()) for t, b in rows]

    from fusion.classifier import load_classifier, predict_traffic_relevant
    tfidf = predict_traffic_relevant(load_classifier(), texts)
    probs = None
    if args.gemma:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")  # use the cached base weights, no download
        from models.event_detection.gemma_classifier import GemmaClassifier
        probs = GemmaClassifier.load().predict_proba(texts)
    print("\nREAL COLLECTED POSTS, CLASSIFIED NOW")
    for i, ((_, kind), text) in enumerate(zip(SAMPLE_POSTS, texts)):
        gem = f"   Gemma p={probs[i]:.2f}" if probs else ""
        start = text.find('"Traffic advisory"')
        english = re.sub(r"<[^>]+>|\s+", " ", text[start:] if start >= 0 else text)  # skip the Kannada half of BTP posts
        print(f"  {kind}\n    TF-IDF: {'RELEVANT' if tfidf[i] else 'not relevant'}{gem}\n    {english[:110]}...")


def cmd_predict(args):
    q = urllib.parse.urlencode({"date": args.date, "hour": args.hour})
    url = f"{API}/api/routes/{urllib.parse.quote(args.route)}/predict?{q}"
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            p = json.load(r)
    except urllib.error.URLError as e:
        sys.exit(f"backend not reachable at {API} ({e}) - is it running?")
    print(f"{args.route}, {args.date} {args.hour:02d}:00 IST")
    print(f"  predicted: {p['adjusted_duration_minutes']} min, {p['adjusted_speed_kmh']} km/h, "
          f"{p['congestion_level']} congestion, confidence: {p['confidence']}")
    print(f"  usual for this hour: {p['historical_average_duration_minutes']} min")
    print(f"  forecast from: {p['forecast_model']}" +
          (f"  (Model A not used: {p['model_a_unavailable_reason']})" if p.get("model_a_unavailable_reason") else ""))
    print(f"  explanation: {p['explanation']}")
    for ev in p["matched_events"][:3]:
        print(f"  source: {ev['source_label']} - {ev['url']}")
    if p.get("alternate_suggestion"):
        s = p["alternate_suggestion"]
        print(f"  suggestion: leave around {s['hour']:02d}:00 instead ({s['predicted_duration_minutes']} min)")


def main():
    ap = argparse.ArgumentParser(description="Read-only demo views of TrafficIQ.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("data").set_defaults(fn=cmd_data)
    sub.add_parser("pretrain").set_defaults(fn=cmd_pretrain)
    sub.add_parser("model-a").set_defaults(fn=cmd_model_a)
    b = sub.add_parser("model-b")
    b.add_argument("--gemma", action="store_true", help="also load Gemma and classify the sample posts")
    b.set_defaults(fn=cmd_model_b)
    p = sub.add_parser("predict")
    p.add_argument("route")
    p.add_argument("date", help="YYYY-MM-DD")
    p.add_argument("hour", type=int)
    p.set_defaults(fn=cmd_predict)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
