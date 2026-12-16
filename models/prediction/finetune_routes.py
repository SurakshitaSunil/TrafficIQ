"""
finetune_routes.py — Model A fine-tuning on our own route_observations (roadmap Step 5).

Starts from the METR-LA checkpoint written by pretrain_dae.py and fine-tunes it on the
Google Maps travel times the scraper collects into data/trafficiq.db. METR-LA only gave
the network a sensible starting point (it is never treated as India-representative); this is
where the Bengaluru signal comes in.

HOW OUR DATA IS MADE TO LOOK LIKE THE PRETRAINING DATA:

    - Time steps: the scraper polls every route about every 20 min, so one step here is
      20 min (72 per day) instead of METR-LA's 5 min. The network shape is unchanged
      (L = 60 history steps, H = 12 horizon steps, m = 10 series), so the pretrained
      weights load as-is — but in wall-clock terms the input now covers the past 20 h
      and the forecast reaches 4 h ahead. Readings are binned onto a 20-min grid in
      Asia/Kolkata local time; empty bins are linearly interpolated for the inputs only.
    - Values: METR-LA is speed (high = free-flowing). Travel time runs the other way,
      so each route's duration is turned into a relative speed
          rel = free_flow_minutes / duration_minutes
      where free_flow_minutes is that route's --ff-percentile duration over the training
      period. --scaling metr (default) then puts rel on the scale the pretrained network
      expects: rel * METR_FREE_FLOW_MPH, clipped and min-max scaled with the base
      checkpoint's own mph range — "free flow" lands where METR-LA free flow did (~0.97).
      --scaling minmax instead min-max scales rel with our training split's range; that
      left free flow near 0.5, against METR-LA's ~0.9, and the pretrained weights started
      far off (kept for comparison).
    - Neighbours: Algorithm 1 over the other 14 routes, by correlation and mean
      difference. The distance criterion is dropped (we don't store route coordinates):
      select_neighbors is given an all-zero distance matrix, which makes that TOPSIS
      column constant, and a constant column adds nothing to either ideal distance.
    - Samples: t0 between 7:00 and 22:00 local (paper §3.1), needing a d-14 window, and
      only targets whose 12 future bins were all actually observed (never interpolated).
      Chronological 70/10/20 split of the usable range, Y kept inside its split.

TRAINING / COMPARISON:
    fine-tuned : pretrained weights, then pretrain_dae's phase 4 (E_X + LFMM + D_Y, low lr)
    scratch    : same data, all four phases from random init (skip with --no-scratch)
    baselines  : historical average (route x weekday/weekend x 20-min slot, training
                 period only) and last-value persistence, on the exact same test samples.
All metrics are in minutes of travel time, at 20 min / 1 h / 2 h / 3 h / 4 h ahead.

Usage:
    python models/prediction/finetune_routes.py
    python models/prediction/finetune_routes.py --no-scratch --epochs 20   # quicker
"""

import argparse
import json
import math
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pretrain_dae import (  # noqa: E402 — sibling module, not an installed package
    DAY_OFFSETS, Batcher, CrossConnectedDAE, metrics, predict, run_phase, select_neighbors,
)

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "trafficiq.db"
CKPT_DIR = ROOT / "models" / "prediction" / "checkpoints"

STEP_MINUTES = 20  # scraper poll interval
STEPS_PER_DAY = 24 * 60 // STEP_MINUTES
LOCAL_TZ = "Asia/Kolkata"
FIRST_HOUR, LAST_HOUR = 7, 22
REPORT_HORIZONS_MIN = (20, 60, 120, 180, 240)
SPLIT_FRACTIONS = (0.7, 0.8)  # train | val | test boundaries over the usable range
# METR-LA's free-flow speed: median over its 207 sensors of each sensor's 95th-percentile
# observed speed (computed once from METR-LA.csv). Our p5 duration is the mirror image.
METR_FREE_FLOW_MPH = 67.75


# --------------------------------------------------------------------------- data

def load_route_grid(db_path: Path):
    """Returns (durations [T, n] minutes, interpolated; observed [T, n] bool; local timestamps; route names)."""
    conn = sqlite3.connect(db_path)
    try:
        return route_grid_from_conn(conn)
    finally:
        conn.close()


def route_grid_from_conn(conn: sqlite3.Connection):
    """load_route_grid on an open connection (route_forecaster.py reuses the backend's)."""
    df = pd.read_sql(
        "SELECT collected_at, route_name, duration_minutes FROM route_observations "
        "WHERE status = 'ok' AND duration_minutes > 0", conn)
    # collected_at is UTC; the stored hour/weekday columns are UTC too, so derive local time here
    local = pd.to_datetime(df["collected_at"], utc=True, format="ISO8601").dt.tz_convert(LOCAL_TZ)
    df["bin"] = local.dt.floor(f"{STEP_MINUTES}min")
    grid = df.pivot_table(index="bin", columns="route_name", values="duration_minutes", aggfunc="mean")
    grid = grid.reindex(pd.date_range(grid.index.min(), grid.index.max(), freq=f"{STEP_MINUTES}min"))
    observed = grid.notna().to_numpy()
    durations = grid.interpolate(limit_direction="both").to_numpy(dtype=np.float32)
    return durations, observed, grid.index, [str(c) for c in grid.columns]


def build_split_samples(rel, observed, timestamps, bounds, history, horizon, neighbors):
    """Per split -> dict(p, t0, neigh) numpy arrays."""
    n = rel.shape[1]
    no_dist = np.zeros((n, n))  # see module docstring: drops the distance criterion
    hours = timestamps.hour.to_numpy()
    in_hours = (hours >= FIRST_HOUR) & (hours < LAST_HOUR)
    csum = np.vstack([np.zeros((1, n), dtype=np.int64), np.cumsum(observed, axis=0)])
    splits = {}
    for name, (lo, hi) in bounds.items():
        t_all = np.arange(lo, hi - horizon)  # Y must stay inside the split
        t_all = t_all[in_hours[t_all]]
        ps, ts, ns = [], [], []
        for p in range(n):
            full_y = (csum[t_all + horizon + 1, p] - csum[t_all + 1, p]) == horizon
            t_ok = t_all[full_y]
            ns.append(select_neighbors(rel, no_dist, p, t_ok, neighbors, math.inf, n, history))
            ps.append(np.full(len(t_ok), p, dtype=np.int64))
            ts.append(t_ok)
        splits[name] = {"p": np.concatenate(ps), "t0": np.concatenate(ts), "neigh": np.concatenate(ns)}
        print(f"  {name:5s}: {len(splits[name]['t0']):>7,d} samples "
              f"({timestamps[lo]:%Y-%m-%d %H:%M} .. {timestamps[hi - 1]:%Y-%m-%d %H:%M})")
    return splits


def historical_average(durations, observed, timestamps, train_end):
    """[n, 2 day-types, 72 slots] mean observed duration over the training period."""
    slot = (timestamps.hour.to_numpy() * 60 + timestamps.minute.to_numpy()) // STEP_MINUTES
    weekend = (timestamps.dayofweek.to_numpy() >= 5).astype(int)
    n = durations.shape[1]
    sums = np.zeros((n, 2, STEPS_PER_DAY))
    counts = np.zeros((n, 2, STEPS_PER_DAY))
    for t in range(train_end):
        o = observed[t]
        sums[o, weekend[t], slot[t]] += durations[t, o]
        counts[o, weekend[t], slot[t]] += 1
    fallback = np.nanmean(np.where(observed[:train_end], durations[:train_end], np.nan), axis=0)
    return np.where(counts > 0, sums / np.maximum(counts, 1), fallback[:, None, None]), slot, weekend


def score_test(model_preds, test, durations, observed, timestamps, train_end, horizon):
    p, t0 = test["p"], test["t0"]
    fut = t0[:, None] + np.arange(1, horizon + 1)[None, :]
    actual = durations[fut, p[:, None]]  # all originally observed (enforced when sampling)
    ha, slot, weekend = historical_average(durations, observed, timestamps, train_end)
    preds = model_preds | {
        "historical_average": ha[p[:, None], weekend[fut], slot[fut]],
        "persistence": np.repeat(durations[t0, p][:, None], horizon, axis=1),
    }
    report = {}
    for name, pred in preds.items():
        per_h = {}
        for minutes in REPORT_HORIZONS_MIN:
            step = minutes // STEP_MINUTES
            if step <= horizon:
                per_h[f"{minutes}min"] = metrics(actual[:, step - 1], pred[:, step - 1])
        per_h["all_steps"] = metrics(actual, pred)
        report[name] = per_h
    return report


def print_report(report):
    cols = [k for k in next(iter(report.values())) if k != "all_steps"] + ["all_steps"]
    print("\nTest set (minutes)        " + "".join(f"{c:>12s}" for c in cols))
    for name, per_h in report.items():
        for metric in ("mae", "rmse", "mape"):
            label = f"{name} {metric.upper()}"
            print(f"  {label:24s}" + "".join(f"{per_h[c][metric]:12.3f}" for c in cols))


# ------------------------------------------------------------------------- main

def parse_args():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--base-checkpoint", type=Path, default=CKPT_DIR / "pretrain_dae_metrla.pt", help="pretrain_dae.py output")
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--out", type=Path, default=CKPT_DIR / "finetune_routes.pt", help="checkpoint path (metrics JSON is written next to it)")
    ap.add_argument("--epochs", type=int, default=40, help="max epochs per phase (fine-tune and each scratch phase)")
    ap.add_argument("--patience", type=int, default=8, help="early-stopping patience (epochs without val improvement)")
    ap.add_argument("--lr", type=float, default=1e-4, help="fine-tune learning rate (pretrain_dae's phase-4 rate)")
    ap.add_argument("--scratch-lr", type=float, default=1e-3, help="learning rate for the from-scratch comparison (phase 4 uses / 10)")
    ap.add_argument("--no-scratch", action="store_true", help="skip the from-scratch comparison model")
    ap.add_argument("--ff-percentile", type=float, default=5.0, help="per-route duration percentile used as free-flow time")
    ap.add_argument("--scaling", choices=("metr", "minmax"), default="metr", help="how relative speed is scaled to [0, 1] (see module docstring)")
    ap.add_argument("--batch-size", type=int, default=128)
    ap.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    ap.add_argument("--seed", type=int, default=42)
    return ap.parse_args()


def save_checkpoint(args, model, meta, L, m, H) -> Path:
    meta["created_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "model_state": model.state_dict(),
        "config": vars(args) | {k: str(getattr(args, k)) for k in ("base_checkpoint", "db", "out")}
                  | {"history_steps": L, "neighbors": m, "horizon_steps": H},
        **meta,
    }, args.out)
    metrics_path = args.out.with_suffix(".metrics.json")
    metrics_path.write_text(json.dumps(meta, indent=2))
    return metrics_path


def train(model, phases, splits, batcher, args):
    losses = {}
    for name, params, forward, lr in phases:
        for q in model.parameters():
            q.requires_grad_(False)
        for q in params:
            q.requires_grad_(True)
        losses[name] = run_phase(name, model, params, forward, batcher, splits, args, lr, args.epochs, math.inf)
    return losses


def main():
    args = parse_args()
    started = time.time()
    torch.manual_seed(args.seed)
    dev = torch.device(args.device)

    if not args.base_checkpoint.exists():
        sys.exit(f"{args.base_checkpoint} not found — run pretrain_dae.py (or download its Colab output) first")
    base = torch.load(args.base_checkpoint, weights_only=True, map_location=dev)
    cfg = base["config"]
    L, m, H = cfg["history_steps"], cfg["neighbors"], cfg["horizon_steps"]
    print(f"base checkpoint: {args.base_checkpoint.name} ({base['dataset']['name']}, {base['created_utc']}), "
          f"L={L} m={m} H={H}")

    durations, observed, timestamps, routes = load_route_grid(args.db)
    T, n = durations.shape
    if n < m:
        sys.exit(f"only {n} routes with data, but the model needs m={m} series per sample")
    print(f"route_observations: {n} routes, {T:,} x {STEP_MINUTES}-min bins "
          f"({timestamps[0]:%Y-%m-%d} .. {timestamps[-1]:%Y-%m-%d}), {observed.mean():.1%} of bins observed")

    first_t0 = max(DAY_OFFSETS) * STEPS_PER_DAY + L // 2  # earliest t0 with a d-14 window
    if first_t0 >= T - H:
        sys.exit(f"need at least {max(DAY_OFFSETS)} days of history before any target — not enough data yet")
    usable = T - first_t0
    b1, b2 = (first_t0 + int(f * usable) for f in SPLIT_FRACTIONS)
    bounds = {"train": (first_t0, b1), "val": (b1, b2), "test": (b2, T)}

    # everything derived from values (free-flow, scaling, HA) uses the training period only
    ff = np.array([np.percentile(durations[:b1][observed[:b1, p], p], args.ff_percentile) for p in range(n)],
                  dtype=np.float32)
    rel = ff[None, :] / durations
    if args.scaling == "metr":
        value_scale = METR_FREE_FLOW_MPH
        lo, hi = float(base["norm_min_mph"]), float(base["norm_max_mph"])
        series = np.clip(rel * value_scale, lo, hi)  # faster-than-p5 readings cap at METR-LA's max
    else:
        value_scale = 1.0
        lo, hi = float(rel[:b1].min()), float(rel[:b1].max())
        series = rel
    print(f"free-flow minutes (p{args.ff_percentile:g}): " + ", ".join(f"{r}={f:g}" for r, f in zip(routes, ff)))
    print("selecting neighbours (Algorithm 1, no distance criterion) ...")
    splits = build_split_samples(rel, observed, timestamps, bounds, L, H, m)

    batcher = Batcher(torch.as_tensor((series - lo) / (hi - lo), device=dev), L, H, steps_per_day=STEPS_PER_DAY)
    x_of = lambda b: batcher.x(b["t0"], b["neigh"])
    y_of = lambda b: batcher.y(b["p"], b["t0"])
    test = {k: torch.as_tensor(v, device=dev) for k, v in splits["test"].items()}
    to_minutes = lambda pred_norm: ff[splits["test"]["p"]][:, None] * value_scale / (pred_norm * (hi - lo) + lo)

    # fine-tuned: pretrained weights + phase 4 only
    finetuned = CrossConnectedDAE(L, m, H).to(dev)
    finetuned.load_state_dict(base["model_state"])
    ft_losses = train(finetuned, [
        ("fine-tune E_X + LFMM + D_Y (from METR-LA)",
         list(finetuned.ex.parameters()) + list(finetuned.lfmm.parameters()) + list(finetuned.dy.parameters()),
         lambda b: (finetuned(x_of(b)), y_of(b)), args.lr),
    ], splits, batcher, args)
    model_preds = {"finetuned": to_minutes(predict(finetuned, batcher, test, args.batch_size))}

    meta = {
        "route_names": routes,
        "free_flow_minutes": [float(f) for f in ff],
        # minutes = free_flow_minutes * value_scale / (model_output * (norm_max - norm_min) + norm_min)
        "scaling": args.scaling,
        "value_scale": value_scale,
        "norm_min": lo,
        "norm_max": hi,
        "step_minutes": STEP_MINUTES,
        "steps_per_day": STEPS_PER_DAY,
        "local_tz": LOCAL_TZ,
        "base_checkpoint": {"path": str(args.base_checkpoint), "dataset": base["dataset"]["name"],
                            "created_utc": base["created_utc"]},
        "split_ranges": {k: [f"{timestamps[lo_]:%Y-%m-%dT%H:%M}", f"{timestamps[hi_ - 1]:%Y-%m-%dT%H:%M}"]
                         for k, (lo_, hi_) in bounds.items()},
        "samples": {k: int(len(v["t0"])) for k, v in splits.items()},
        "phase_val_mse": {"finetuned": ft_losses, "scratch": None},
        "test_metrics_minutes": None,
        "torch_version": str(torch.__version__),  # plain str, so torch.load(weights_only=True) accepts the file
    }
    save_checkpoint(args, finetuned, meta, L, m, H)  # saved now, so a killed scratch run can't lose it

    scratch_losses = None
    if not args.no_scratch:
        sc = CrossConnectedDAE(L, m, H).to(dev)
        scratch_losses = train(sc, [
            ("scratch 1/4 DAE_X", list(sc.ex.parameters()) + list(sc.dx.parameters()),
             lambda b: (sc.dx(sc.ex(x_of(b))), x_of(b)), args.scratch_lr),
            ("scratch 2/4 DAE_Y", list(sc.ey.parameters()) + list(sc.dy.parameters()),
             lambda b: (sc.dy(sc.ey(y_of(b))), y_of(b)), args.scratch_lr),
            ("scratch 3/4 LFMM", list(sc.lfmm.parameters()),
             lambda b: (sc(x_of(b)), y_of(b)), args.scratch_lr),
            ("scratch 4/4 E_X + LFMM + D_Y", list(sc.ex.parameters()) + list(sc.lfmm.parameters()) + list(sc.dy.parameters()),
             lambda b: (sc(x_of(b)), y_of(b)), args.scratch_lr / 10),
        ], splits, batcher, args)
        model_preds["scratch"] = to_minutes(predict(sc, batcher, test, args.batch_size))

    report = score_test(model_preds, splits["test"], durations, observed, timestamps, b1, H)
    print_report(report)

    meta["phase_val_mse"]["scratch"] = scratch_losses
    meta["test_metrics_minutes"] = report
    meta["train_minutes"] = round((time.time() - started) / 60, 1)
    metrics_path = save_checkpoint(args, finetuned, meta, L, m, H)
    print(f"\ncheckpoint: {args.out}\nmetrics:    {metrics_path}\ntotal time: {meta['train_minutes']} min")


if __name__ == "__main__":
    main()
