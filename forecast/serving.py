"""Train the arrival-forecast model the backend serves, and check it first.

Run from the repository root::

    python -m forecast.serving --data <history.parquet> --out backend/forecast_model

The backtest (``forecast/backtest.py``) trains one model per horizon, 30 and 60
minutes. A driver's arrival time is whatever the trip takes, so the served
model is the same model with one more input, the horizon in minutes, trained
on horizons from 15 to 120 minutes. Everything else is the backtest's: the
features (``forecast/features.py``), the quantile loss, the settings.

The command does two things:

1. **Holdout check.** It trains on every forecast whose truth was known before
   ``--holdout-from`` and scores the last weeks of history, at 30 and 60
   minutes, against the naive baselines, with the backtest's own scoring. The
   numbers go into ``meta.json``, so the artefact carries its own evidence.
2. **Export.** It retrains on the whole history and writes the trees as plain
   numpy arrays (``model.npz``) plus ``meta.json`` (inputs, carparks, holidays,
   settings). The backend evaluates them with numpy alone
   (``backend/forecast_core.py``); it never loads scikit-learn.

The year of history stays out of the repository: only the trees ship.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import (HOLIDAY, ORDINARY, QUANTILES, SLICES, TIGHT, ModelConfig,
                       add_counts, fit_quantile_models, predict_lots, score, summarise)
from .features import Panel, baselines, build_features, comparable, load_panel, select_carparks
from .holidays import holiday_dates

HORIZONS_MIN = (15, 30, 45, 60, 75, 90, 105, 120)
HOLDOUT_HORIZONS_MIN = (30, 60)
# Rows per horizon. Eight horizons at this size train on 1.6 million rows, a
# little under the 2 x 600,000 the backtest's two per-horizon models used for
# two horizons each, spread over every horizon the driver may need.
ROWS_PER_HORIZON = 200_000
MODEL_VERSION = 1


def with_horizon(frame: pd.DataFrame, horizon_min: int) -> pd.DataFrame:
    """Add the horizon input, as the last model column."""
    frame = frame.copy()
    frame["horizon_min"] = np.float32(horizon_min)
    return frame


def sample_training(panel: Panel, train_target_end: int, horizons=HORIZONS_MIN,
                    rows_per_horizon: int = ROWS_PER_HORIZON, seed: int = 0) -> pd.DataFrame:
    """Random (origin, carpark) pairs for each horizon, all with truth before ``train_target_end``.

    ``train_target_end`` is a slot index: every training target (origin plus
    horizon) is strictly before it, as in the backtest's folds.
    """
    rng = np.random.default_rng(seed)
    C = len(panel.carparks)
    parts = []
    for horizon in horizons:
        h = panel.steps(horizon)
        n = max(0, train_target_end - h) * C
        if n == 0:
            continue
        want = int(rows_per_horizon * 1.6)  # head room for rows without a known truth
        picks = np.arange(n) if n <= want else np.unique(rng.integers(0, n, size=want))
        rng.shuffle(picks)
        frame = build_features(panel, picks // C, picks % C, horizon)
        frame = frame[np.isfinite(frame["_y"]) & np.isfinite(frame["share_now"])]
        parts.append(with_horizon(frame.iloc[:rows_per_horizon], horizon))
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True).sample(frac=1.0, random_state=seed).reset_index(drop=True)


def holdout(panel: Panel, start: int, cfg: ModelConfig, horizons=HOLDOUT_HORIZONS_MIN,
            rows_per_horizon: int = ROWS_PER_HORIZON, log=print) -> dict:
    """Train on truth known before slot ``start``; score every forecast whose target is after it."""
    train = sample_training(panel, start, HORIZONS_MIN, rows_per_horizon, cfg.seed)
    models = fit_quantile_models(train, cfg)
    C = len(panel.carparks)
    out = {"from": str(panel.times[start]), "to": str(panel.times[-1]), "train_rows": len(train),
           "horizons": {}}
    for horizon in horizons:
        h = panel.steps(horizon)
        origins = np.arange(start, len(panel.times) - h)
        test = build_features(panel, np.repeat(origins, C), np.tile(np.arange(C), len(origins)), horizon)
        test = with_horizon(test[comparable(test)].reset_index(drop=True), horizon)
        q = predict_lots(models, test)
        forecasts = {**baselines(test), "gbm": q[0.5]}
        days = len(origins) * panel.step_minutes / (24 * 60)
        res = {}
        for name in ("all", TIGHT, HOLIDAY, ORDINARY):
            m = SLICES[name](test)
            counts: dict = {}
            add_counts(counts, score(test["_actual"].to_numpy()[m], test["_now"].to_numpy()[m],
                                     {k: v[m] for k, v in forecasts.items()}, (q[0.1][m], q[0.9][m])))
            res[name] = summarise(counts, days)
        out["horizons"][str(horizon)] = res
        a = res["all"]
        log(f"  holdout {horizon} min: {a['n']:,} forecasts, MAE now {a['mae:same_as_now']:.2f} "
            f"lw-change {a['mae:now_plus_last_week_change']:.2f} model {a['mae:gbm']:.2f}, "
            f"80% range holds {a['coverage_80']:.3f}")
    return out


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def tree_arrays(model) -> dict[str, np.ndarray]:
    """A fitted HistGradientBoostingRegressor's trees, padded into (trees, nodes) arrays.

    Reads scikit-learn's per-tree node arrays (``_predictors``). The format is
    pinned by forecast/requirements.txt; the parity test in
    forecast/tests/test_serving.py fails if a scikit-learn upgrade changes it.
    """
    trees = [p[0].nodes for p in model._predictors]
    if any(len(p) != 1 for p in model._predictors):
        raise ValueError("expected one tree per iteration (a regressor)")
    if any(t["is_categorical"].any() for t in trees):
        raise ValueError("categorical splits are not supported")
    width = max(len(t) for t in trees)
    if width > np.iinfo(np.int16).max:
        raise ValueError("tree too large for int16 node indices")

    def pad(field: str, dtype, fill) -> np.ndarray:
        out = np.full((len(trees), width), fill, dtype=dtype)
        for i, t in enumerate(trees):
            out[i, : len(t)] = t[field]
        return out

    return {
        "baseline": np.asarray(float(np.ravel(model._baseline_prediction)[0])),
        "feature": pad("feature_idx", np.int16, 0),
        "threshold": pad("num_threshold", np.float64, 0.0),
        "missing_left": pad("missing_go_to_left", bool, False),
        "left": pad("left", np.int16, 0),
        "right": pad("right", np.int16, 0),
        "is_leaf": pad("is_leaf", bool, True),
        "value": pad("value", np.float64, 0.0),
    }


def export(models: dict, feature_names: list[str], panel: Panel, out: Path, meta_extra: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    arrays = {}
    for q in QUANTILES:
        k = f"q{round(q * 100):02d}"
        for name, arr in tree_arrays(models[q]).items():
            arrays[f"{k}_{name}"] = arr
    np.savez_compressed(out / "model.npz", **arrays)
    meta = {
        "version": MODEL_VERSION,
        "features": feature_names,
        "quantiles": list(QUANTILES),
        "horizons_min": list(HORIZONS_MIN),
        "max_horizon_min": max(HORIZONS_MIN),
        "step_minutes": panel.step_minutes,
        "history_from": str(panel.times[0]),
        "history_to": str(panel.times[-1]),
        "carparks": [str(c) for c in panel.carparks],
        "holidays": sorted(d.isoformat() for d in holiday_dates()),
        **meta_extra,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=1, default=float) + "\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Train and export the served arrival-forecast model.")
    p.add_argument("--data", required=True, type=Path, help="consolidated history Parquet")
    p.add_argument("--out", required=True, type=Path, help="artefact directory (backend/forecast_model)")
    p.add_argument("--step", type=int, default=15)
    p.add_argument("--holdout-from", default=None,
                   help="first day of the holdout check (default: 14 days before the history ends); "
                        "'none' skips the check")
    p.add_argument("--rows-per-horizon", type=int, default=ROWS_PER_HORIZON)
    a = p.parse_args(argv)
    t0 = time.monotonic()
    cfg = ModelConfig()
    panel = select_carparks(load_panel(a.data, a.step))
    print(f"panel: {len(panel.times)} slots x {len(panel.carparks)} carparks")
    meta_extra: dict = {"settings": {k: v for k, v in vars(cfg).items() if k != "train_rows"},
                        "rows_per_horizon": a.rows_per_horizon,
                        "trained_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    if a.holdout_from != "none":
        start_day = (pd.Timestamp(a.holdout_from) if a.holdout_from
                     else (panel.times[-1] - pd.Timedelta(days=14)).normalize())
        start = int(panel.times.searchsorted(start_day))
        meta_extra["holdout"] = holdout(panel, start, cfg, rows_per_horizon=a.rows_per_horizon)
    train = sample_training(panel, len(panel.times), HORIZONS_MIN, a.rows_per_horizon, cfg.seed)
    print(f"final model: {len(train):,} training rows")
    models = fit_quantile_models(train, cfg)
    feature_names = [c for c in train.columns if not c.startswith("_")]
    meta_extra["train_rows"] = len(train)
    export(models, feature_names, panel, a.out, meta_extra)
    size = (a.out / "model.npz").stat().st_size
    print(f"wrote {a.out} (model.npz {size / 1e6:.1f} MB) in {time.monotonic() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
