"""
pretrain_dae.py — Model A pretraining on METR-LA (roadmap Step 4).

Implements the architecture of Paper 1 (Modi, Bhattacharya & Basak, "Multistep traffic
speed prediction: A deep learning based approach using latent space mapping considering
spatio-temporal dependencies", arXiv:2111.02115) on the public METR-LA loop-detector
dataset. Per CLAUDE.md's standing decisions, METR-LA is used ONLY to pretrain the
architecture on general temporal/spatial traffic structure — it is never presented as
India-representative. The Indian signal comes later, from fine-tuning on
route_observations (Step 5).

PIPELINE (each step maps to a section of the paper):

    1. Data cleaning (§2.1.1)
       - METR-LA marks missing readings as 0. Sensors missing more than
         --max-missing-frac of readings are dropped; the rest are linearly interpolated.
       - Point outliers (> MAX_VALID_SPEED_MPH) are treated as missing too.
       - Samples whose prediction target window was originally missing are skipped,
         so the model is never trained or scored on interpolated targets.

    2. Neighbour-sensor selection, Algorithm 1 (§2.1.2) — per (target p, time t0):
       candidates = sensors within --delta-km of p (capped at --candidate-pool nearest)
       for each candidate q, over the past --history-steps window:
           corr(p, q)            -> maximise
           distance(p, q)        -> minimise
           |mean(p) - mean(q)|   -> minimise
       rank with TOPSIS (equal weights), keep top m = --neighbors (p itself is column 0)

    3. Input formatting (§2.1.3, Fig. 2) — X is (4 channels x L steps x m sensors):
           ch0: day d,      t0-L+1 .. t0          (the immediate past)
           ch1: day d-1,    centred on t0         (what happened next, yesterday)
           ch2: day d-7,    centred on t0         (same weekday, last week)
           ch3: day d-14,   centred on t0         (same weekday, two weeks ago)
       Y is the next --horizon-steps readings of sensor p. Both are min-max scaled to
       [0, 1] with the training split's global min/max (Eq. 1).

    4. Model (§2.2, Fig. 3) — two auto-encoders, cross-connected:
           DAE_X: 2-D conv encoder E_X (3 strided convs + 3 residual blocks) / decoder D_X
           DAE_Y: 1-D conv encoder E_Y (convs + avg-pool) / decoder D_Y (convT + upsample)
           LFMM : conv(3x3, pad 2) -> flatten -> linear, mapping Z_X -> Z_Y
       Training phases:
           a) DAE_X reconstructs X              (--dae-epochs)
           b) DAE_Y reconstructs Y              (--dae-epochs)
           c) E_X -> LFMM -> D_Y, only LFMM     (--map-epochs)
           d) same network, everything unfrozen (--finetune-epochs, lr / 10)
       Adam, lr 1e-3, batch 128, dropout 0.2, Xavier init, MSE loss (§3.2).

    5. Evaluation (§4) — MAE / RMSE / MAPE in mph on the held-out (chronologically last)
       test split, at 5/15/30/45/60-min horizons, next to two naive baselines on the
       exact same samples: a historical average (same sensor, weekday/weekend, 5-min
       time-of-day slot, from the training period only) and last-value persistence.

DELIBERATE DEVIATIONS FROM THE PAPER (documented so the report can state them):
    - Distances are great-circle (haversine) km between sensor coordinates, not road
      network distance — METR-LA's coordinates are public, the road graph distances
      come only as a pickled adjacency matrix, which this script won't unpickle.
    - Decoder outputs use Sigmoid instead of BatchNorm + Tanh, since targets are in [0, 1].
    - Split is chronological 70/10/20 (train/val/test) instead of 70/30, so early
      stopping has a validation set that isn't the test set.
    - Day-ahead horizons (roadmap Step 4 "extended to day-ahead") are reachable via
      --horizon-steps, but the default is the paper's 12 steps (60 min) so the numbers
      are directly comparable to the paper's Table 2.

The default flag values are the CPU smoke-test scale (6 target sensors, 60 samples per
split per sensor, 10 epochs per phase). Scale up via the flags — see --help.

Usage:
    python models/prediction/pretrain_dae.py                       # smoke test, CPU ok
    python models/prediction/pretrain_dae.py --num-targets 0 --samples-per-split 1500 \
        --epochs 60 --time-budget-min 150                         # full run, GPU
"""

import argparse
import hashlib
import json
import math
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data" / "raw" / "pems" / "metr_la"
DEFAULT_OUT = ROOT / "models" / "prediction" / "checkpoints" / "pretrain_dae_metrla.pt"

# Kwak (2021), "PEMS-BAY and METR-LA in csv", Zenodo record 5146275, CC-BY-4.0 —
# a CSV export of the DCRNN (Li et al., ICLR '18) METR-LA release.
METR_LA_URL = "https://zenodo.org/records/5146275/files/METR-LA.csv?download=1"
METR_LA_MD5 = "d3adaa79856bf610f25558fc242c7190"
# Sensor coordinates from the original DCRNN repository.
LOCATIONS_URL = "https://raw.githubusercontent.com/liyaguang/DCRNN/master/data/sensor_graph/graph_sensor_locations.csv"
LOCATIONS_SHA256 = "eb8ea96e07358b45d0e4ba3b89c2673fa20c54af50150249e627389e749ade6f"

STEPS_PER_DAY = 288  # 5-minute readings
DAY_OFFSETS = (1, 7, 14)  # channels 1-3: d-1, d-7, d-14
MAX_VALID_SPEED_MPH = 85.0
FIRST_HOUR, LAST_HOUR = 7, 22  # paper §3.1: only 7:00 am - 10:00 pm is forecast
REPORT_HORIZONS_MIN = (5, 15, 30, 45, 60)
DROPOUT = 0.2
# --time-budget-min split across the 4 training phases (DAE_X, DAE_Y, LFMM, fine-tune), cumulative
PHASE_BUDGET_CUMULATIVE = (0.35, 0.45, 0.60, 0.95)  # last 5% left for scoring + saving


# --------------------------------------------------------------------------- data

def _digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest: Path, algo: str, expected: str) -> None:
    """Download url to dest unless a verified copy is already there."""
    if dest.exists() and _digest(dest, algo) == expected:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    print(f"downloading {dest.name} ...")
    with urllib.request.urlopen(url, timeout=120) as resp, open(part, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    got = _digest(part, algo)
    if got != expected:
        part.unlink()
        sys.exit(f"{dest.name}: {algo} mismatch (got {got}, expected {expected}) — refusing to use it")
    part.replace(dest)


def load_metr_la(data_dir: Path, max_missing_frac: float):
    """Returns (speeds [T, n] float32 interpolated, observed [T, n] bool, timestamps, sensor_ids, coords [n, 2])."""
    csv_path, loc_path = data_dir / "METR-LA.csv", data_dir / "graph_sensor_locations.csv"
    fetch(METR_LA_URL, csv_path, "md5", METR_LA_MD5)
    fetch(LOCATIONS_URL, loc_path, "sha256", LOCATIONS_SHA256)

    df = pd.read_csv(csv_path, index_col=0, parse_dates=True)
    df.columns = [str(c) for c in df.columns]
    locs = pd.read_csv(loc_path, dtype={"sensor_id": str}).set_index("sensor_id")
    missing_locs = set(df.columns) - set(locs.index)
    if missing_locs:
        sys.exit(f"{len(missing_locs)} sensor(s) in METR-LA.csv have no coordinates: {sorted(missing_locs)[:5]}")

    raw = df.to_numpy(dtype=np.float32)
    observed = (raw > 0) & (raw <= MAX_VALID_SPEED_MPH) & ~np.isnan(raw)
    keep = (1 - observed.mean(axis=0)) <= max_missing_frac
    print(f"METR-LA: {raw.shape[0]} steps x {raw.shape[1]} sensors; "
          f"dropping {int((~keep).sum())} sensor(s) with > {max_missing_frac:.0%} missing")

    raw, observed = raw[:, keep], observed[:, keep]
    sensor_ids = [c for c, k in zip(df.columns, keep) if k]
    cleaned = np.where(observed, raw, np.nan)
    speeds = pd.DataFrame(cleaned).interpolate(limit_direction="both").to_numpy(dtype=np.float32)
    coords = locs.loc[sensor_ids, ["latitude", "longitude"]].to_numpy(dtype=np.float64)
    return speeds, observed, df.index, sensor_ids, coords


def haversine_km(coords: np.ndarray) -> np.ndarray:
    lat, lon = np.radians(coords[:, 0]), np.radians(coords[:, 1])
    dlat, dlon = lat[:, None] - lat[None, :], lon[:, None] - lon[None, :]
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:, None]) * np.cos(lat[None, :]) * np.sin(dlon / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


# ------------------------------------------------------ neighbour selection (Alg. 1)

def topsis(criteria: np.ndarray, maximise: np.ndarray) -> np.ndarray:
    """criteria [S, C, k] -> closeness score [S, C] (higher is better), equal weights."""
    norm = np.sqrt((criteria ** 2).sum(axis=1, keepdims=True))
    v = criteria / np.where(norm == 0, 1, norm) / criteria.shape[2]
    best = np.where(maximise, v.max(axis=1, keepdims=True), v.min(axis=1, keepdims=True))
    worst = np.where(maximise, v.min(axis=1, keepdims=True), v.max(axis=1, keepdims=True))
    d_best = np.sqrt(((v - best) ** 2).sum(axis=2))
    d_worst = np.sqrt(((v - worst) ** 2).sum(axis=2))
    return d_worst / (d_best + d_worst + 1e-12)


def select_neighbors(speeds, dist, p, t0s, m, delta_km, pool, window, chunk=4096) -> np.ndarray:
    """Algorithm 1 for target p at every t0 in t0s -> sensor indices [S, m], column 0 is p."""
    order = np.argsort(dist[p], kind="stable")
    others = order[order != p]
    near = others[dist[p, others] <= delta_km]
    if len(near) < m - 1:  # too few within delta: fall back to the nearest ones
        near = others[: m - 1]
    cand = np.concatenate([[p], near[: pool - 1]])
    series = speeds[:, cand]  # [T, C]
    offsets = np.arange(-window + 1, 1)
    maximise = np.array([True, False, False])  # corr up, distance down, mean diff down
    out = np.empty((len(t0s), m), dtype=np.int64)
    for s in range(0, len(t0s), chunk):
        w = series[t0s[s : s + chunk, None] + offsets[None, :]]  # [S, window, C]
        centred = w - w.mean(axis=1, keepdims=True)
        sd = np.sqrt((centred ** 2).sum(axis=1))
        corr = (centred * centred[:, :, :1]).sum(axis=1) / np.maximum(sd * sd[:, :1], 1e-9)
        mean_diff = np.abs(w.mean(axis=1) - w[:, :, 0].mean(axis=1, keepdims=True))
        dists = np.broadcast_to(dist[p, cand][None, :], corr.shape)
        score = topsis(np.stack([corr, dists, mean_diff], axis=2), maximise)
        ranked = np.argsort(-score[:, 1:], axis=1)[:, : m - 1] + 1  # rank the others, p stays first
        out[s : s + chunk, 0] = p
        out[s : s + chunk, 1:] = cand[ranked]
    return out


# --------------------------------------------------------------------- sampling

def build_split_samples(args, speeds, observed, timestamps, dist, targets, rng):
    """For each split -> dict(p, t0, neigh) numpy arrays, chronologically separated."""
    T = speeds.shape[0]
    H, L = args.horizon_steps, args.history_steps
    first_t0 = max(DAY_OFFSETS) * STEPS_PER_DAY + L // 2  # earliest t0 with a d-14 window
    bounds = {"train": (0, int(0.7 * T)), "val": (int(0.7 * T), int(0.8 * T)), "test": (int(0.8 * T), T)}
    hours = timestamps.hour.to_numpy()
    in_hours = (hours >= FIRST_HOUR) & (hours < LAST_HOUR)

    # observed_run[t, p] == number of fully-observed steps in t+1 .. t+H, via cumulative sums
    csum = np.vstack([np.zeros((1, observed.shape[1]), dtype=np.int64), np.cumsum(observed, axis=0)])
    splits = {}
    for name, (lo, hi) in bounds.items():
        t_all = np.arange(max(lo, first_t0), hi - H)  # Y must stay inside the split (no leakage)
        t_all = t_all[in_hours[t_all]]
        ps, ts, ns = [], [], []
        for p in targets:
            full_y = (csum[t_all + H + 1, p] - csum[t_all + 1, p]) == H
            t_ok = t_all[full_y]
            if args.samples_per_split and len(t_ok) > args.samples_per_split:
                t_ok = np.sort(rng.choice(t_ok, args.samples_per_split, replace=False))
            ns.append(select_neighbors(speeds, dist, p, t_ok, args.neighbors, args.delta_km,
                                       args.candidate_pool, L))
            ps.append(np.full(len(t_ok), p, dtype=np.int64))
            ts.append(t_ok)
        splits[name] = {"p": np.concatenate(ps), "t0": np.concatenate(ts), "neigh": np.concatenate(ns)}
        print(f"  {name:5s}: {len(splits[name]['t0']):>8,d} samples "
              f"({timestamps[lo].date()} .. {timestamps[hi - 1].date()})")
    return splits


class Batcher:
    """Gathers (X, Y) batches straight from the speed matrix on the training device."""

    def __init__(self, speeds_norm: torch.Tensor, history: int, horizon: int, steps_per_day: int = STEPS_PER_DAY):
        dev = speeds_norm.device
        self.s = speeds_norm
        half = history // 2
        recent = torch.arange(-history + 1, 1, device=dev)
        centred = torch.arange(-half, history - half, device=dev)
        self.offsets = torch.stack(
            [recent] + [centred - k * steps_per_day for k in DAY_OFFSETS]
        )  # [4, L]
        self.future = torch.arange(1, horizon + 1, device=dev)

    def x(self, t0, neigh):
        t_idx = t0[:, None, None] + self.offsets[None]  # [B, 4, L]
        return self.s[t_idx[..., None], neigh[:, None, None, :]]  # [B, 4, L, m]

    def y(self, p, t0):
        return self.s[t0[:, None] + self.future[None], p[:, None]]  # [B, H]


# ------------------------------------------------------------------------ model

def conv_bn_tanh(cin, cout, transpose=False, **kw):
    conv = (nn.ConvTranspose2d if transpose else nn.Conv2d)(cin, cout, **kw)
    return nn.Sequential(conv, nn.BatchNorm2d(cout), nn.Tanh())


class ResidualBlock(nn.Module):
    def __init__(self, ch):
        super().__init__()
        self.body = nn.Sequential(
            nn.Conv2d(ch, ch, 3, 1, 1), nn.BatchNorm2d(ch), nn.ReLU(),
            nn.Conv2d(ch, ch, 3, 1, 1), nn.BatchNorm2d(ch),
        )
        self.act = nn.ReLU()

    def forward(self, x):
        return self.act(x + self.body(x))


class EncoderX(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(
            conv_bn_tanh(4, 8, kernel_size=3, stride=2, padding=1),
            conv_bn_tanh(8, 16, kernel_size=3, stride=2, padding=1),
            nn.Dropout(DROPOUT),
            conv_bn_tanh(16, 32, kernel_size=3, stride=2, padding=1),
            ResidualBlock(32), ResidualBlock(32), ResidualBlock(32),
        )

    def forward(self, x):
        return self.net(x)


class DecoderX(nn.Module):
    def __init__(self, out_hw):
        super().__init__()
        self.out_hw = out_hw
        self.net = nn.Sequential(
            ResidualBlock(32), ResidualBlock(32), ResidualBlock(32),
            conv_bn_tanh(32, 16, transpose=True, kernel_size=3, stride=2, padding=1, output_padding=1),
            conv_bn_tanh(16, 8, transpose=True, kernel_size=3, stride=2, padding=1, output_padding=1),
            nn.Dropout(DROPOUT),
            nn.ConvTranspose2d(8, 4, kernel_size=4, stride=2, padding=1),
            nn.Sigmoid(),
        )

    def forward(self, z):
        h, w = self.out_hw
        return self.net(z)[:, :, :h, :w]  # each stage doubles, so crop back to L x m


def conv1d_bn_tanh(cin, cout, transpose=False):
    conv = (nn.ConvTranspose1d if transpose else nn.Conv1d)(cin, cout, 3, 1, 1)
    return nn.Sequential(conv, nn.BatchNorm1d(cout), nn.Tanh())


class EncoderY(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(
            conv1d_bn_tanh(1, 32), nn.AvgPool1d(2),
            conv1d_bn_tanh(32, 16), nn.AvgPool1d(2),
            nn.Dropout(DROPOUT),
            conv1d_bn_tanh(16, 8),
        )

    def forward(self, y):
        return self.net(y[:, None, :])  # [B, 8, H/4]


class DecoderY(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(
            conv1d_bn_tanh(8, 16, transpose=True), nn.Upsample(scale_factor=2),
            conv1d_bn_tanh(16, 32, transpose=True), nn.Upsample(scale_factor=2),
            nn.Dropout(DROPOUT),
            nn.ConvTranspose1d(32, 1, 3, 1, 1),
            nn.Sigmoid(),
        )

    def forward(self, z):
        return self.net(z)[:, 0, :]


class LatentMapping(nn.Module):
    """LFMM: Z_X -> Z_Y via conv(3x3, stride 1, pad 2) -> flatten -> linear."""

    def __init__(self, zx_shape, zy_shape):
        super().__init__()
        self.zy_shape = zy_shape
        self.conv = nn.Conv2d(zx_shape[0], 1, kernel_size=3, stride=1, padding=2)
        flat = (zx_shape[1] + 2) * (zx_shape[2] + 2)
        self.fc = nn.Linear(flat, zy_shape[0] * zy_shape[1])

    def forward(self, zx):
        return self.fc(self.conv(zx).flatten(1)).view(-1, *self.zy_shape)


class CrossConnectedDAE(nn.Module):
    def __init__(self, history, neighbors, horizon):
        super().__init__()
        if horizon % 4:
            sys.exit("--horizon-steps must be divisible by 4 (E_Y pools twice)")
        self.ex, self.dx = EncoderX(), DecoderX((history, neighbors))
        self.ey, self.dy = EncoderY(), DecoderY()
        with torch.no_grad():
            zx = self.ex.eval()(torch.zeros(1, 4, history, neighbors))
            zy = self.ey.eval()(torch.zeros(1, horizon))
        self.lfmm = LatentMapping(tuple(zx.shape[1:]), tuple(zy.shape[1:]))
        for mod in self.modules():
            if isinstance(mod, (nn.Conv1d, nn.Conv2d, nn.ConvTranspose1d, nn.ConvTranspose2d, nn.Linear)):
                nn.init.xavier_uniform_(mod.weight)
                nn.init.zeros_(mod.bias)

    def forward(self, x):  # the cross-connected path used for prediction
        return self.dy(self.lfmm(self.ex(x)))


# --------------------------------------------------------------------- training

def run_phase(name, model, params, forward, batcher, splits, args, lr, epochs, deadline):
    """Train `params` to minimise MSE of forward(batch); early stopping on val loss."""
    if epochs <= 0:
        return None
    opt = torch.optim.Adam(params, lr=lr, betas=(0.9, 0.999), eps=1e-8)
    dev = batcher.s.device
    tr = {k: torch.as_tensor(v, device=dev) for k, v in splits["train"].items()}
    va = {k: torch.as_tensor(v, device=dev) for k, v in splits["val"].items()}
    n = len(tr["t0"])
    best, best_state, bad = math.inf, None, 0
    print(f"\n[{name}] up to {epochs} epochs, {n:,} train samples, lr {lr:g}")
    for epoch in range(1, epochs + 1):
        t_start = time.time()
        for part in model.children():  # frozen parts stay in eval so their BatchNorm stats don't drift
            part.train(any(p.requires_grad for p in part.parameters()))
        perm = torch.randperm(n, device=dev)
        total = 0.0
        for i in range(0, n, args.batch_size):
            idx = perm[i : i + args.batch_size]
            if len(idx) < 2:  # BatchNorm needs > 1 sample
                continue
            pred, target = forward({k: v[idx] for k, v in tr.items()})
            loss = nn.functional.mse_loss(pred, target)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            total += loss.item() * len(idx)
        val = evaluate_loss(model, forward, va, args.batch_size)
        improved = val < best - 1e-7
        if improved:
            best, bad = val, 0
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
        print(f"  epoch {epoch:3d}  train {total / n:.6f}  val {val:.6f}"
              f"{'  *' if improved else ''}  ({time.time() - t_start:.1f}s)", flush=True)
        if bad >= args.patience:
            print(f"  early stop: val loss flat for {args.patience} epochs")
            break
        if time.time() > deadline:
            print("  time budget reached — stopping this phase early")
            break
    if best_state is None:
        sys.exit(f"[{name}] validation loss never became finite — check the data/normalisation")
    model.load_state_dict(best_state)
    return best


@torch.no_grad()
def evaluate_loss(model, forward, data, batch_size):
    model.eval()
    total, n = 0.0, len(data["t0"])
    for i in range(0, n, batch_size * 8):
        pred, target = forward({k: v[i : i + batch_size * 8] for k, v in data.items()})
        total += nn.functional.mse_loss(pred, target, reduction="sum").item() / target[0].numel()
    return total / n


@torch.no_grad()
def predict(model, batcher, data, batch_size):
    model.eval()
    out = []
    for i in range(0, len(data["t0"]), batch_size * 8):
        out.append(model(batcher.x(data["t0"][i : i + batch_size * 8], data["neigh"][i : i + batch_size * 8])))
    return torch.cat(out).cpu().numpy()


def historical_average(speeds, observed, timestamps, train_end):
    """[n, 2 day-types, 288 slots] mean observed speed over the training period."""
    slot = (timestamps.hour.to_numpy() * 60 + timestamps.minute.to_numpy()) // 5
    weekend = (timestamps.dayofweek.to_numpy() >= 5).astype(int)
    n = speeds.shape[1]
    sums = np.zeros((n, 2, STEPS_PER_DAY))
    counts = np.zeros((n, 2, STEPS_PER_DAY))
    for t in range(train_end):
        o = observed[t]
        sums[o, weekend[t], slot[t]] += speeds[t, o]
        counts[o, weekend[t], slot[t]] += 1
    ha = sums / np.maximum(counts, 1)
    fallback = np.nanmean(np.where(observed[:train_end], speeds[:train_end], np.nan), axis=0)
    return np.where(counts > 0, ha, fallback[:, None, None]), slot, weekend


def metrics(actual, pred):
    err = pred - actual
    return {
        "mae": float(np.abs(err).mean()),
        "rmse": float(np.sqrt((err ** 2).mean())),
        "mape": float((np.abs(err) / actual).mean() * 100),
    }


def score_test(pred_mph, test, speeds, observed, timestamps, train_end, horizon):
    p, t0 = test["p"], test["t0"]
    fut = t0[:, None] + np.arange(1, horizon + 1)[None, :]
    actual = speeds[fut, p[:, None]]  # all originally observed (enforced when sampling)
    ha, slot, weekend = historical_average(speeds, observed, timestamps, train_end)
    baselines = {
        "model": pred_mph,
        "historical_average": ha[p[:, None], weekend[fut], slot[fut]],
        "persistence": np.repeat(speeds[t0, p][:, None], horizon, axis=1),
    }
    report = {}
    for name, pred in baselines.items():
        per_h = {}
        for minutes in REPORT_HORIZONS_MIN:
            step = minutes // 5
            if step <= horizon:
                per_h[f"{minutes}min"] = metrics(actual[:, step - 1], pred[:, step - 1])
        per_h["all_steps"] = metrics(actual, pred)
        report[name] = per_h
    return report


def print_report(report):
    cols = [k for k in report["model"] if k != "all_steps"] + ["all_steps"]
    print("\nTest set (mph)            " + "".join(f"{c:>12s}" for c in cols))
    for name, per_h in report.items():
        for metric in ("mae", "rmse", "mape"):
            label = f"{name} {metric.upper()}"
            print(f"  {label:24s}" + "".join(f"{per_h[c][metric]:12.3f}" for c in cols))


def save_checkpoint(path, model, args, meta, phase_done):
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "model_state": model.state_dict(),
        "config": vars(args) | {"out": str(args.out), "data_dir": str(args.data_dir)},
        "phase_done": phase_done,
        **meta,
    }, path)


# ------------------------------------------------------------------------- main

def parse_args():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    scale = ap.add_argument_group("scale (defaults = CPU smoke test)")
    scale.add_argument("--num-targets", type=int, default=6, help="target sensors to train/test on; 0 = every sensor kept after cleaning")
    scale.add_argument("--samples-per-split", type=int, default=60, help="max (t0) samples per target sensor in each of train/val/test; 0 = all")
    scale.add_argument("--epochs", type=int, default=10, help="max epochs for every phase, unless a per-phase flag overrides it")
    scale.add_argument("--dae-epochs", type=int, help="override --epochs for the two auto-encoder phases")
    scale.add_argument("--map-epochs", type=int, help="override --epochs for the LFMM-only phase")
    scale.add_argument("--finetune-epochs", type=int, help="override --epochs for the full fine-tune phase")
    scale.add_argument("--patience", type=int, default=8, help="early-stopping patience (epochs without val improvement)")
    scale.add_argument("--time-budget-min", type=float, default=0, help="stop starting new epochs after this many minutes; 0 = no limit")

    model = ap.add_argument_group("model / data (paper defaults)")
    model.add_argument("--history-steps", type=int, default=60, help="L: past 5-min steps per channel (paper: 5 h)")
    model.add_argument("--horizon-steps", type=int, default=12, help="H: future 5-min steps predicted (paper: 60 min)")
    model.add_argument("--neighbors", type=int, default=10, help="m: sensors per sample incl. the target (paper: 10)")
    model.add_argument("--delta-km", type=float, default=8.0, help="Algorithm 1 distance threshold")
    model.add_argument("--candidate-pool", type=int, default=40, help="cap on candidates ranked by TOPSIS (nearest first)")
    model.add_argument("--max-missing-frac", type=float, default=0.15, help="drop sensors missing more than this share of readings")
    model.add_argument("--batch-size", type=int, default=128)
    model.add_argument("--lr", type=float, default=1e-3)

    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="checkpoint path (metrics JSON is written next to it)")
    ap.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    for flag in ("dae_epochs", "map_epochs", "finetune_epochs"):
        if getattr(args, flag) is None:
            setattr(args, flag, args.epochs)
    return args


def main():
    args = parse_args()
    started = time.time()
    deadline = started + args.time_budget_min * 60 if args.time_budget_min else math.inf
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    dev = torch.device(args.device)
    print(f"device: {dev}" + (f" ({torch.cuda.get_device_name(dev)})" if dev.type == "cuda" else ""))
    if dev.type == "cuda":
        torch.backends.cudnn.benchmark = True

    speeds, observed, timestamps, sensor_ids, coords = load_metr_la(args.data_dir, args.max_missing_frac)
    dist = haversine_km(coords)
    n = len(sensor_ids)
    targets = np.arange(n) if args.num_targets in (0, None) or args.num_targets >= n \
        else np.sort(rng.choice(n, args.num_targets, replace=False))
    print(f"{len(targets)} target sensor(s); selecting neighbours (Algorithm 1) ...")
    t_sel = time.time()
    splits = build_split_samples(args, speeds, observed, timestamps, dist, targets, rng)
    print(f"  neighbour selection took {time.time() - t_sel:.0f}s")

    train_end = int(0.7 * len(speeds))
    lo, hi = float(speeds[:train_end].min()), float(speeds[:train_end].max())  # Eq. 1, training split only
    speeds_norm = torch.as_tensor((speeds - lo) / (hi - lo), device=dev)
    batcher = Batcher(speeds_norm, args.history_steps, args.horizon_steps)
    model = CrossConnectedDAE(args.history_steps, args.neighbors, args.horizon_steps).to(dev)

    meta = {
        "sensor_ids": sensor_ids,
        "target_sensor_ids": [sensor_ids[i] for i in targets],
        "norm_min_mph": lo,
        "norm_max_mph": hi,
        "dataset": {"name": "METR-LA", "source": METR_LA_URL, "md5": METR_LA_MD5},
        "torch_version": str(torch.__version__),  # plain str, so torch.load(weights_only=True) accepts the file
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "samples": {k: int(len(v["t0"])) for k, v in splits.items()},
    }
    x_of = lambda b: batcher.x(b["t0"], b["neigh"])
    y_of = lambda b: batcher.y(b["p"], b["t0"])
    phases = [
        ("1/4 DAE_X reconstruct X", list(model.ex.parameters()) + list(model.dx.parameters()),
         lambda b: (model.dx(model.ex(x_of(b))), x_of(b)), args.lr, args.dae_epochs),
        ("2/4 DAE_Y reconstruct Y", list(model.ey.parameters()) + list(model.dy.parameters()),
         lambda b: (model.dy(model.ey(y_of(b))), y_of(b)), args.lr, args.dae_epochs),
        ("3/4 LFMM only (E_X, D_Y frozen)", list(model.lfmm.parameters()),
         lambda b: (model(x_of(b)), y_of(b)), args.lr, args.map_epochs),
        ("4/4 fine-tune E_X + LFMM + D_Y", list(model.ex.parameters()) + list(model.lfmm.parameters()) + list(model.dy.parameters()),
         lambda b: (model(x_of(b)), y_of(b)), args.lr / 10, args.finetune_epochs),
    ]
    phase_losses = {}
    train_start = time.time()
    for i, (name, params, forward, lr, epochs) in enumerate(phases, start=1):
        for p in model.parameters():
            p.requires_grad_(False)
        for p in params:
            p.requires_grad_(True)
        # each phase gets its share of the budget, so an early phase can't starve the later ones
        phase_deadline = min(deadline, train_start + args.time_budget_min * 60 * PHASE_BUDGET_CUMULATIVE[i - 1]) \
            if args.time_budget_min else math.inf
        phase_losses[name] = run_phase(name, model, params, forward, batcher, splits, args, lr, epochs, phase_deadline)
        save_checkpoint(args.out, model, args, meta | {"phase_val_mse": phase_losses}, phase_done=i)

    test = {k: torch.as_tensor(v, device=dev) for k, v in splits["test"].items()}
    pred_mph = predict(model, batcher, test, args.batch_size) * (hi - lo) + lo
    report = score_test(pred_mph, splits["test"], speeds, observed, timestamps, train_end, args.horizon_steps)
    print_report(report)

    meta |= {"phase_val_mse": phase_losses, "test_metrics_mph": report,
             "train_minutes": round((time.time() - started) / 60, 1)}
    save_checkpoint(args.out, model, args, meta, phase_done=len(phases))
    metrics_path = args.out.with_suffix(".metrics.json")
    metrics_path.write_text(json.dumps({k: v for k, v in meta.items() if k not in ("sensor_ids",)}, indent=2))
    print(f"\ncheckpoint: {args.out}\nmetrics:    {metrics_path}\ntotal time: {meta['train_minutes']} min")


if __name__ == "__main__":
    main()
