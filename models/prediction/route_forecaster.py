"""
route_forecaster.py — inference wrapper for Model A: the cross-connected DAE fine-tuned on
our route_observations by finetune_routes.py (checkpoints/finetune_routes.pt).

The network is rebuilt from the checkpoint's own saved config (history_steps L,
neighbors m, horizon_steps H) and loaded with strict=True, so its structure can't drift
from what was trained; the parameter count is checked against the checkpoint's tensors.
Inputs are prepared with finetune_routes.py's own functions and the checkpoint's saved
free-flow minutes and scaling, never values recomputed from today's data.

WHAT MODEL A CAN AND CAN'T FORECAST: it is a short-horizon forecaster. From the latest
20-min bin (the "anchor", t0) it reads the past 20 h plus the same window 1, 7 and 14
days earlier, and outputs the next H = 12 bins: 20, 40, ... 240 min ahead. A target more
than 4 h after the newest data is outside what it was trained or evaluated on, so the
backend falls back to the historical-average baseline there. It was also only trained
with t0 between 07:00 and 22:00 IST (paper §3.1), so an anchor outside those hours
falls back too.

Usage:
    python models/prediction/route_forecaster.py           # forecast every route from the latest data
    python models/prediction/route_forecaster.py --verify  # reproduce the saved test-set MAE
"""

import argparse
import json
import math
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from finetune_routes import (  # noqa: E402
    DB_PATH, FIRST_HOUR, LAST_HOUR, REPORT_HORIZONS_MIN, SPLIT_FRACTIONS, build_split_samples,
    load_route_grid, route_grid_from_conn,
)
from pretrain_dae import DAY_OFFSETS, Batcher, CrossConnectedDAE, metrics, predict, select_neighbors  # noqa: E402

CHECKPOINT_PATH = Path(__file__).resolve().parent / "checkpoints" / "finetune_routes.pt"
MAX_TARGET_STALENESS_BINS = 3  # the target route itself must have a real reading in the last hour


@dataclass
class Forecast:
    anchor: datetime                    # IST start of the newest 20-min bin the forecast is made from
    minutes: dict[str, np.ndarray]      # route -> [H] predicted durations, step k = anchor + 20k min
    usable: dict[str, str | None]       # route -> None if usable, else why not


class RouteForecaster:
    def __init__(self, model: CrossConnectedDAE, ckpt: dict):
        cfg = ckpt["config"]
        self.model = model
        self.L, self.m, self.H = cfg["history_steps"], cfg["neighbors"], cfg["horizon_steps"]
        self.routes: list[str] = ckpt["route_names"]
        self.ff = np.array(ckpt["free_flow_minutes"], dtype=np.float32)
        self.value_scale = float(ckpt["value_scale"])
        self.lo, self.hi = float(ckpt["norm_min"]), float(ckpt["norm_max"])
        self.step_minutes = int(ckpt["step_minutes"])
        self.steps_per_day = int(ckpt["steps_per_day"])
        self.meta = {k: ckpt[k] for k in ("created_utc", "split_ranges", "samples", "test_metrics_minutes") if k in ckpt}
        self.n_params = sum(p.numel() for p in model.parameters())

    @classmethod
    def load(cls, checkpoint_path: Path = CHECKPOINT_PATH) -> "RouteForecaster":
        if not checkpoint_path.exists():
            raise FileNotFoundError(f"{checkpoint_path} not found — run models/prediction/finetune_routes.py first")
        ckpt = torch.load(checkpoint_path, weights_only=True, map_location="cpu")
        cfg = ckpt["config"]
        model = CrossConnectedDAE(cfg["history_steps"], cfg["neighbors"], cfg["horizon_steps"])
        model.load_state_dict(ckpt["model_state"], strict=True)  # any missing/unexpected/misshapen tensor raises
        model.eval()

        trained = sum(ckpt["model_state"][name].numel() for name, _ in model.named_parameters())
        built = sum(p.numel() for p in model.parameters())
        if trained != built:
            raise RuntimeError(f"parameter count mismatch: checkpoint {trained:,} vs rebuilt model {built:,}")
        if ckpt.get("scaling") != "metr":
            raise RuntimeError(f"checkpoint uses scaling={ckpt.get('scaling')!r}; only 'metr' is supported here")
        print(f"[route_forecaster] loaded {checkpoint_path.name} (trained {ckpt.get('created_utc')}): "
              f"L={cfg['history_steps']} m={cfg['neighbors']} H={cfg['horizon_steps']}, {built:,} parameters")
        return cls(model, ckpt)

    # ------------------------------------------------------------------ inputs
    def _prepare(self, durations, routes):
        """Reorder the grid's columns to the checkpoint's route order, then scale as in training."""
        missing = [r for r in self.routes if r not in routes]
        if missing:
            raise RuntimeError(f"routes the model was trained on have no observations: {missing}")
        cols = [routes.index(r) for r in self.routes]
        durations = durations[:, cols]
        rel = self.ff[None, :] / durations
        series = np.clip(rel * self.value_scale, self.lo, self.hi)
        return durations, rel, torch.as_tensor((series - self.lo) / (self.hi - self.lo))

    def _to_minutes(self, out: np.ndarray, p: np.ndarray) -> np.ndarray:
        return self.ff[p][:, None] * self.value_scale / (out * (self.hi - self.lo) + self.lo)

    # ---------------------------------------------------------------- forecast
    def forecast(self, conn: sqlite3.Connection) -> Forecast:
        durations, observed, timestamps, routes = route_grid_from_conn(conn)
        cols = [routes.index(r) for r in self.routes if r in routes]
        durations, rel, norm = self._prepare(durations, routes)
        observed = observed[:, cols]
        t0 = len(timestamps) - 1
        anchor = timestamps[t0].to_pydatetime()

        need = max(DAY_OFFSETS) * self.steps_per_day + self.L // 2
        if t0 < need:
            raise RuntimeError(f"need {max(DAY_OFFSETS)} days of history before the anchor")

        n = len(self.routes)
        p = np.arange(n)
        neigh = np.concatenate([select_neighbors(rel, np.zeros((n, n)), i, np.array([t0]), self.m, math.inf, n, self.L)
                                for i in p])
        batcher = Batcher(norm, self.L, self.H, steps_per_day=self.steps_per_day)
        data = {"t0": torch.full((n,), t0, dtype=torch.long), "neigh": torch.as_tensor(neigh), "p": torch.as_tensor(p)}
        minutes = self._to_minutes(predict(self.model, batcher, data, n), p)

        in_hours = FIRST_HOUR <= anchor.hour < LAST_HOUR
        usable = {}
        for i, route in enumerate(self.routes):
            if not in_hours:
                usable[route] = f"The latest data ({anchor:%H:%M} IST) is outside the {FIRST_HOUR}:00-{LAST_HOUR}:00 window Model A was trained on."
            elif not observed[t0 - MAX_TARGET_STALENESS_BINS + 1:, i].any():
                usable[route] = "Model A needs a reading for this route in the last hour."
            else:
                usable[route] = None
        return Forecast(anchor, {r: minutes[i] for i, r in enumerate(self.routes)}, usable)

    def step_for(self, forecast: Forecast, target: datetime) -> int | None:
        """Forecast step (1..H) whose bin is nearest `target`, or None if Model A can't cover it.
        A target up to 1 h before the anchor (e.g. "this hour", HH:00) maps to step 1."""
        delta_min = (target - forecast.anchor).total_seconds() / 60
        if delta_min <= -60 or delta_min > self.H * self.step_minutes:
            return None
        return int(min(self.H, max(1, round(delta_min / self.step_minutes))))

    # ------------------------------------------------------------------ verify
    def verify(self, db_path: Path = DB_PATH) -> dict:
        """Rebuild finetune_routes.py's exact test split (data up to the saved test end) and
        recompute the test MAE per horizon, to compare with the metrics saved at training."""
        durations, observed, timestamps, routes = load_route_grid(db_path)
        test_end = datetime.fromisoformat(self.meta["split_ranges"]["test"][1])
        T = int((timestamps <= test_end.replace(tzinfo=timestamps.tz)).sum())
        durations, observed, timestamps = durations[:T], observed[:T], timestamps[:T]
        cols = [routes.index(r) for r in self.routes]
        durations, rel, norm = self._prepare(durations, routes)
        observed = observed[:, cols]

        first_t0 = max(DAY_OFFSETS) * self.steps_per_day + self.L // 2
        usable = T - first_t0
        b1, b2 = (first_t0 + int(f * usable) for f in SPLIT_FRACTIONS)
        bounds = {"train": (first_t0, b1), "val": (b1, b2), "test": (b2, T)}
        ranges = {k: [f"{timestamps[lo]:%Y-%m-%dT%H:%M}", f"{timestamps[hi - 1]:%Y-%m-%dT%H:%M}"] for k, (lo, hi) in bounds.items()}
        if ranges != self.meta["split_ranges"]:
            raise RuntimeError(f"rebuilt split ranges {ranges} differ from training's {self.meta['split_ranges']}")

        test = build_split_samples(rel, observed, timestamps, {"test": bounds["test"]}, self.L, self.H, self.m)["test"]
        batcher = Batcher(norm, self.L, self.H, steps_per_day=self.steps_per_day)
        pred = self._to_minutes(predict(self.model, batcher, {k: torch.as_tensor(v) for k, v in test.items()}, 1024), test["p"])
        actual = durations[test["t0"][:, None] + np.arange(1, self.H + 1)[None, :], test["p"][:, None]]
        saved = self.meta["test_metrics_minutes"]["finetuned"]
        out = {"samples": int(len(test["t0"])), "saved_samples": self.meta["samples"]["test"], "horizons": {}}
        for minutes in REPORT_HORIZONS_MIN:
            k = minutes // self.step_minutes
            m = metrics(actual[:, k - 1], pred[:, k - 1])
            out["horizons"][f"{minutes}min"] = {"mae": round(float(m["mae"]), 4), "saved_mae": round(saved[f"{minutes}min"]["mae"], 4)}
        return out


def main():
    ap = argparse.ArgumentParser(description="Model A (fine-tuned DAE) route forecasts.")
    ap.add_argument("--verify", action="store_true", help="reproduce the saved test-set MAE per horizon")
    args = ap.parse_args()
    fc = RouteForecaster.load()
    if args.verify:
        print(json.dumps(fc.verify(), indent=2))
        return
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    f = fc.forecast(conn)
    conn.close()
    print(f"anchor (newest 20-min bin): {f.anchor:%Y-%m-%d %H:%M} IST")
    print(f"  {'route':40s}" + "".join(f"{f'+{h}m':>8s}" for h in REPORT_HORIZONS_MIN))
    for route, mins in f.minutes.items():
        cells = "".join(f"{mins[h // fc.step_minutes - 1]:8.1f}" for h in REPORT_HORIZONS_MIN)
        print(f"  {route:40s}{cells}  {f.usable[route] or ''}")


if __name__ == "__main__":
    main()
