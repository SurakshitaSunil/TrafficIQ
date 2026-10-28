"""
event_effect.py — do route travel times actually differ when the fusion layer would have
detected a nearby traffic-relevant event? This is the evidence behind the size and shape
of fusion/fusion_service.py's adjustment, so the adjustment isn't an invented number.

Same event definition fusion uses: raw_text_items matching a route's keywords
(fusion/keyword_matching.py) that the TF-IDF classifier (fusion/classifier.py, the
classifier fusion is deliberately kept on) marks traffic-relevant.

Travel times are compared with the route's own normal for that kind of slot:
    excess = log(observed duration / median duration for route x weekday/weekend x hour)
over all observations 07:00-22:00 IST, so a route that is always slow at 18:00 doesn't
look "event-affected" at 18:00. Reported as % = exp(mean excess difference) - 1.

Two views:
  day   — route-days with >= 1 detected event published within +/-W days, vs route-days
          with none (what fusion's date-level lookup can actually act on). W = 0, 1, 3.
  hours — observations within the N hours after a detected event's published_at, vs
          all others on the same route (is the effect concentrated in time?).
95% intervals are a bootstrap over route-days (day view) / over route-days containing
the observations (hour view), 2000 resamples, seed 0.

Usage:
    python evaluation/event_effect.py              # prints the tables
    python evaluation/event_effect.py --json out.json
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fusion.classifier import load_classifier, predict_traffic_relevant  # noqa: E402
from fusion.keyword_matching import fetch_keyword_matches, load_route_keywords  # noqa: E402

DB_PATH = ROOT / "data" / "trafficiq.db"
LOCAL_TZ = "Asia/Kolkata"
FIRST_HOUR, LAST_HOUR = 7, 22
DAY_WINDOWS = (0, 1, 3)
HOUR_WINDOWS = (1, 3, 6)
N_BOOT = 2000


def load_observations(conn) -> pd.DataFrame:
    df = pd.read_sql("SELECT collected_at, route_name, duration_minutes FROM route_observations "
                     "WHERE status = 'ok' AND duration_minutes > 0", conn)
    df["local"] = pd.to_datetime(df["collected_at"], utc=True, format="ISO8601").dt.tz_convert(LOCAL_TZ)
    df = df[(df["local"].dt.hour >= FIRST_HOUR) & (df["local"].dt.hour < LAST_HOUR)].copy()
    df["day"] = df["local"].dt.date
    df["weekend"] = df["local"].dt.dayofweek >= 5
    df["hour"] = df["local"].dt.hour
    normal = df.groupby(["route_name", "weekend", "hour"])["duration_minutes"].transform("median")
    df["excess"] = np.log(df["duration_minutes"] / normal)
    return df


def detected_events(conn, routes) -> pd.DataFrame:
    model = load_classifier()
    rows = []
    for route in routes:
        cands = fetch_keyword_matches(conn, load_route_keywords(route))
        if not cands:
            continue
        relevant = predict_traffic_relevant(model, [f"{r['title'] or ''} {r['body'] or ''}".strip() for r in cands])
        rows += [{"route_name": route, "item_id": r["id"], "source_type": r["source_type"],
                  "published": r["published_at"]} for r, ok in zip(cands, relevant) if ok]
    ev = pd.DataFrame(rows, columns=["route_name", "item_id", "source_type", "published"])
    ev["local"] = pd.to_datetime(ev["published"], utc=True, format="ISO8601").dt.tz_convert(LOCAL_TZ)
    ev["day"] = ev["local"].dt.date
    return ev


def pct(x: float) -> float:
    return round(float(np.expm1(x)) * 100, 2)


def boot_diff(a: np.ndarray, b: np.ndarray, rng) -> tuple[float, float]:
    diffs = [rng.choice(a, len(a)).mean() - rng.choice(b, len(b)).mean() for _ in range(N_BOOT)]
    return pct(np.percentile(diffs, 2.5)), pct(np.percentile(diffs, 97.5))


def day_view(obs, ev, rng) -> list[dict]:
    days = obs.groupby(["route_name", "day"])["excess"].mean().rename("excess").reset_index()
    first_day, last_day = obs["day"].min(), obs["day"].max()
    ev = ev[(ev["day"] >= first_day - pd.Timedelta(days=3)) & (ev["day"] <= last_day + pd.Timedelta(days=3))]
    out = []
    for w in DAY_WINDOWS:
        counts = {}
        for route, day in ev[["route_name", "day"]].itertuples(index=False):
            for k in range(-w, w + 1):
                key = (route, day + pd.Timedelta(days=k))
                counts[key] = counts.get(key, 0) + 1
        n_ev = np.array([counts.get((r, d), 0) for r, d in days[["route_name", "day"]].itertuples(index=False)])
        x = days["excess"].to_numpy()
        a, b = x[n_ev > 0], x[n_ev == 0]
        row = {"window_days": w, "event_route_days": int(len(a)), "other_route_days": int(len(b)),
               "effect_pct": pct(a.mean() - b.mean()) if len(a) else None,
               "ci95_pct": boot_diff(a, b, rng) if len(a) > 1 else None,
               "by_event_count": {}}
        for label, mask in (("1", n_ev == 1), ("2-3", (n_ev >= 2) & (n_ev <= 3)), ("4+", n_ev >= 4)):
            if mask.sum():
                row["by_event_count"][label] = {"route_days": int(mask.sum()), "effect_pct": pct(x[mask].mean() - b.mean())}
        out.append(row)
    return out


def hour_view(obs, ev, rng) -> list[dict]:
    out = []
    for h in HOUR_WINDOWS:
        hit = np.zeros(len(obs), dtype=bool)
        for route, grp in ev.groupby("route_name"):
            idx = np.where(obs["route_name"].to_numpy() == route)[0]
            t = obs["local"].to_numpy()[idx]
            for start in grp["local"].to_numpy():
                hit[idx[(t >= start) & (t < start + np.timedelta64(h, "h"))]] = True
        x = obs["excess"].to_numpy()
        key = (obs["route_name"] + "|" + obs["day"].astype(str)).to_numpy()
        # bootstrap over route-days so readings 20 min apart on the same day don't count as independent
        a_days = pd.Series(x[hit]).groupby(key[hit]).mean().to_numpy()
        b_days = pd.Series(x[~hit]).groupby(key[~hit]).mean().to_numpy()
        out.append({"hours_after": h, "event_obs": int(hit.sum()), "event_route_days": int(len(a_days)),
                    "effect_pct": pct(x[hit].mean() - x[~hit].mean()) if hit.any() else None,
                    "ci95_pct": boot_diff(a_days, b_days, rng) if len(a_days) > 1 else None})
    return out


def main():
    ap = argparse.ArgumentParser(description="Travel-time effect of fusion-detected events (TF-IDF Model B).")
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    obs = load_observations(conn)
    ev = detected_events(conn, sorted(obs["route_name"].unique()))
    conn.close()
    in_range = ev[(ev["day"] >= obs["day"].min()) & (ev["day"] <= obs["day"].max())]
    rng = np.random.default_rng(0)

    print(f"observations 07-22h IST: {len(obs):,} on {obs.groupby(['route_name', 'day']).ngroups} route-days "
          f"({obs['day'].min()} .. {obs['day'].max()})")
    print(f"detected events (keyword match + TF-IDF relevant) inside that range: {len(in_range)} "
          f"on {in_range[['route_name', 'day']].drop_duplicates().shape[0]} route-days; by source: "
          + ", ".join(f"{k}={v}" for k, v in in_range["source_type"].value_counts().items()))

    result = {"day_view": day_view(obs, ev, rng), "hour_view": hour_view(obs, ev, rng),
              "n_obs": int(len(obs)), "n_events_in_range": int(len(in_range))}

    print("\nDAY VIEW — mean excess travel time on route-days with a detected event within +/-W days vs without")
    for r in result["day_view"]:
        print(f"  W={r['window_days']}: {r['event_route_days']:>4} event route-days vs {r['other_route_days']:>4}: "
              f"{r['effect_pct']:+6.2f}%  CI95 {r['ci95_pct']}   by #events: "
              + ", ".join(f"{k}: {v['effect_pct']:+.2f}% (n={v['route_days']})" for k, v in r["by_event_count"].items()))
    print("\nHOUR VIEW — observations within N hours after a detected event's publication vs all others")
    for r in result["hour_view"]:
        print(f"  N={r['hours_after']}h: {r['event_obs']:>5} obs on {r['event_route_days']:>3} route-days: "
              f"{r['effect_pct']:+6.2f}%  CI95 {r['ci95_pct']}")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
