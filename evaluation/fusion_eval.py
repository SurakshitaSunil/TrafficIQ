"""
fusion_eval.py — end-to-end evaluation (the project's evaluation plan): predicted vs actual
travel time on route-days with a detected nearby event vs route-days without one, to see
whether the fusion layer's event adjustment improves on the forecast alone.

Four forecasts are scored on identical samples:
    historical average            — /predict's fallback beyond Model A's 4 h horizon
    historical average + fusion   — what /predict serves there (the deployed combination)
    Model A                       — the fine-tuned DAE, what /predict serves within 4 h
    Model A + fusion              — NOT deployed (decided 2026-10-28: Model A already reads
                                    live travel times); scored as a check of that decision

NO LEAKAGE, BY CONSTRUCTION:
  - Evaluation period = Model A's test split start (2026-10-17 17:40 IST, never trained on)
    to the newest data. Samples are built exactly like finetune_routes.py's test set: t0
    07:00-22:00 IST, 12 future 20-min bins all actually observed, MAE in minutes.
  - The historical average uses only readings from before the evaluation period.
  - The fusion effect sizes are RE-MEASURED here with evaluation/event_effect.py's method
    on pre-evaluation data only (the deployed +6% / +3.5% were measured on all 8 weeks,
    including this period, so scoring them here would be circular). The deployed constants
    are scored too, labelled as in-sample.
  - A forecast issued at t0 only uses posts published by the end of bin t0.
  Residual leak, stated rather than hidden: the TF-IDF classifier's 620 training labels
  were sampled from raw_text_items across the whole period, eval period included.

Groups (route x IST day of the forecast's target time):
    no event      — no keyword-matched, TF-IDF-relevant item on that route that day
    event (any)   — at least one (news or X); fusion adjusts only for X posts
    event (X)     — at least one X post; the only route-days where fusion can change anything
95% intervals: bootstrap over route-days (2000 resamples, seed 0) of the MAE difference
(with fusion - without), since forecasts on the same route-day aren't independent.

Usage:
    python evaluation/fusion_eval.py             # prints the tables
    python evaluation/fusion_eval.py --json out.json
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "models" / "prediction"), str(ROOT / "evaluation")]
import event_effect as E  # noqa: E402
from finetune_routes import DB_PATH, build_split_samples, historical_average, load_route_grid  # noqa: E402
from fusion.fusion_service import RECENT_ADVISORY_PCT, RECENT_HOURS, SAME_DAY_ADVISORY_PCT  # noqa: E402
from pretrain_dae import Batcher, predict  # noqa: E402
from route_forecaster import RouteForecaster  # noqa: E402

N_BOOT = 2000
ADVISORY_SOURCES = {"twitter", "btp_advisory"}


def calibrate(conn, eval_start_utc) -> dict:
    """event_effect.py's X-post effects, measured on pre-evaluation observations only."""
    obs = E.load_observations(conn)
    obs = obs[obs["local"] < eval_start_utc]
    ev = E.detected_events(conn, sorted(obs["route_name"].unique()))
    ev_x = ev[ev["source_type"].isin(ADVISORY_SOURCES)]
    rng = np.random.default_rng(0)
    day = E.day_view(obs, ev_x, rng)[0]
    hour = next(r for r in E.hour_view(obs, ev_x, rng) if r["hours_after"] == RECENT_HOURS)
    return {"same_day_pct": day["effect_pct"], "same_day_ci": day["ci95_pct"], "same_day_route_days": day["event_route_days"],
            "recent_pct": hour["effect_pct"], "recent_ci": hour["ci95_pct"], "recent_route_days": hour["event_route_days"],
            "pre_period_obs": int(len(obs))}


def adjustment(ev, routes, p, issued, targets, recent_pct, day_pct) -> np.ndarray:
    """Fusion's rule (fusion_service.get_event_adjustment) per forecast point, in %:
    recent X post (<= RECENT_HOURS before target) -> recent_pct, else X post earlier that
    IST day -> day_pct, else 0; only posts published by `issued` count."""
    adj = np.zeros(targets.shape)
    x = ev[ev["source_type"].isin(ADVISORY_SOURCES)]
    for i, route in enumerate(routes):
        rows = p == i
        if not rows.any():
            continue
        pubs = x.loc[x["route_name"] == route, "local"].dt.tz_localize(None).to_numpy()
        tt, iss = targets[rows], issued[rows][:, None]
        recent = np.zeros(tt.shape, bool)
        same_day = np.zeros(tt.shape, bool)
        for pub in pubs:
            known = pub <= iss
            recent |= known & (pub <= tt) & (pub >= tt - np.timedelta64(RECENT_HOURS, "h"))
            same_day |= known & (pub <= tt) & (tt.astype("datetime64[D]") == pub.astype("datetime64[D]"))
        adj[rows] = np.where(recent, recent_pct, np.where(same_day, day_pct, 0.0))
    return adj


def mae_by_route_day(err, keys):
    """Per route-day mean absolute error, so the bootstrap resamples route-days."""
    uniq, inv = np.unique(keys, return_inverse=True)
    return np.bincount(inv, weights=err) / np.bincount(inv)


def boot_ci(base_err, new_err, keys, rng):
    b, n = mae_by_route_day(base_err, keys), mae_by_route_day(new_err, keys)
    counts = np.bincount(np.unique(keys, return_inverse=True)[1])
    diffs = []
    for _ in range(N_BOOT):
        i = rng.integers(0, len(b), len(b))
        diffs.append(np.average(n[i], weights=counts[i]) - np.average(b[i], weights=counts[i]))
    return [round(float(np.percentile(diffs, 2.5)), 3), round(float(np.percentile(diffs, 97.5)), 3)]


def main():
    ap = argparse.ArgumentParser(description="Fusion vs forecast alone on event vs non-event route-days.")
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    fc = RouteForecaster.load()
    durations, observed, timestamps, routes = load_route_grid(DB_PATH)
    cols = [routes.index(r) for r in fc.routes]
    durations, rel, norm = fc._prepare(durations, routes)
    observed = observed[:, cols]
    eval_start = datetime.fromisoformat(fc.meta["split_ranges"]["test"][0]).replace(tzinfo=timestamps.tz)
    b, T = int((timestamps < eval_start).sum()), len(timestamps)

    print(f"evaluation period: {timestamps[b]:%Y-%m-%d %H:%M} .. {timestamps[T - 1]:%Y-%m-%d %H:%M} IST")
    samples = build_split_samples(rel, observed, timestamps, {"eval": (b, T)}, fc.L, fc.H, fc.m)["eval"]
    p, t0 = samples["p"], samples["t0"]
    fut = t0[:, None] + np.arange(1, fc.H + 1)[None, :]
    actual = durations[fut, p[:, None]]

    batcher = Batcher(norm, fc.L, fc.H, steps_per_day=fc.steps_per_day)
    model_a = fc._to_minutes(predict(fc.model, batcher, {k: torch.as_tensor(v) for k, v in samples.items()}, 1024), p)
    ha_table, slot, weekend = historical_average(durations, observed, timestamps, b)  # pre-period readings only
    hist_avg = ha_table[p[:, None], weekend[fut], slot[fut]]

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    eval_start_utc = eval_start
    cal = calibrate(conn, eval_start_utc)
    ev = E.detected_events(conn, fc.routes)
    conn.close()

    ts_local = timestamps.tz_localize(None).to_numpy()
    targets = ts_local[fut]
    issued = ts_local[t0] + np.timedelta64(20, "m")  # data up to the end of bin t0
    variants = {
        "pre-period calibrated": (cal["recent_pct"], cal["same_day_pct"]),
        "deployed constants (in-sample)": (RECENT_ADVISORY_PCT, SAME_DAY_ADVISORY_PCT),
    }

    # route-day groups by the target's IST day
    tday = targets.astype("datetime64[D]")
    keys = np.char.add(np.array(fc.routes)[p][:, None].astype(str).repeat(fc.H, 1), tday.astype(str))
    ev_days = {(r, str(np.datetime64(d.tz_localize(None), "D"))) for r, d in ev[["route_name", "local"]].itertuples(index=False)}
    x_days = {(r, str(np.datetime64(d.tz_localize(None), "D")))
              for r, d, s in ev[["route_name", "local", "source_type"]].itertuples(index=False) if s in ADVISORY_SOURCES}
    route_of = np.array(fc.routes)[p][:, None].repeat(fc.H, 1)
    pairs = list(zip(route_of.ravel(), tday.astype(str).ravel()))
    any_ev = np.array([k in ev_days for k in pairs]).reshape(actual.shape)
    x_ev = np.array([k in x_days for k in pairs]).reshape(actual.shape)
    groups = {"no event": ~any_ev, "event (any source)": any_ev, "event (X post)": x_ev}

    rng = np.random.default_rng(0)
    result = {"evaluation_period": [f"{timestamps[b]:%Y-%m-%dT%H:%M}", f"{timestamps[T - 1]:%Y-%m-%dT%H:%M}"],
              "samples": int(len(t0)), "forecast_points": int(actual.size), "calibration_pre_period": cal, "variants": {}}
    print(f"samples: {len(t0):,} forecasts x {fc.H} horizons = {actual.size:,} points on "
          f"{len(np.unique(keys)):,} route-days")
    print(f"fusion effects re-measured on pre-evaluation data ({cal['pre_period_obs']:,} readings): "
          f"recent X post {cal['recent_pct']:+.2f}% CI{cal['recent_ci']} ({cal['recent_route_days']} route-days), "
          f"same day {cal['same_day_pct']:+.2f}% CI{cal['same_day_ci']} ({cal['same_day_route_days']} route-days)")

    for vname, (recent_pct, day_pct) in variants.items():
        adj = adjustment(ev, fc.routes, p, issued, targets, recent_pct, day_pct)
        fired = adj > 0
        forecasts = {
            "historical average": hist_avg, "historical average + fusion": hist_avg * (1 + adj / 100),
            "Model A": model_a, "Model A + fusion": model_a * (1 + adj / 100),
        }
        errs = {k: np.abs(v - actual) for k, v in forecasts.items()}
        table = {}
        for gname, mask in list(groups.items()) + [("adjustment fired", fired)]:
            if not mask.any():
                continue
            row = {"points": int(mask.sum()), "route_days": int(len(np.unique(keys[mask])))}
            for k, e in errs.items():
                row[k] = round(float(e[mask].mean()), 3)
            for k in ("historical average", "Model A"):  # signed: > 0 = forecast too slow already
                row[f"{k} bias"] = round(float((forecasts[k] - actual)[mask].mean()), 3)
                row[f"{k} actual vs forecast %"] = round(float((actual / forecasts[k] - 1)[mask].mean() * 100), 2)
            for base in ("historical average", "Model A"):
                row[f"{base}: fusion delta CI95"] = boot_ci(errs[base][mask], errs[f"{base} + fusion"][mask], keys[mask], rng)
            table[gname] = row
        result["variants"][vname] = {"recent_pct": recent_pct, "same_day_pct": day_pct, "groups": table}

        print(f"\n=== {vname}: +{recent_pct:.2f}% within {RECENT_HOURS} h of an X post, +{day_pct:.2f}% same day ===")
        print(f"  {'group':20} {'points':>7} {'rt-days':>7} | {'HistAvg':>7} {'+fusion':>8} {'Δ CI95':>17} | {'Model A':>7} {'+fusion':>8} {'Δ CI95':>17}")
        for gname, r in table.items():
            ci_h, ci_a = r["historical average: fusion delta CI95"], r["Model A: fusion delta CI95"]
            print(f"  {gname:20} {r['points']:>7,} {r['route_days']:>7} | {r['historical average']:7.3f} {r['historical average + fusion']:8.3f} "
                  f"{str(ci_h):>17} | {r['Model A']:7.3f} {r['Model A + fusion']:8.3f} {str(ci_a):>17}")
        print("  signed bias (forecast - actual, min) / actual vs forecast (%):  "
              + "; ".join(f"{g}: HA {r['historical average bias']:+.2f} ({r['historical average actual vs forecast %']:+.1f}%), "
                          f"A {r['Model A bias']:+.2f} ({r['Model A actual vs forecast %']:+.1f}%)" for g, r in table.items()))

    if args.json:
        args.json.write_text(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
