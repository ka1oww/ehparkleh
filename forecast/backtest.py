"""Walk-forward backtest of arrival forecasts against naive baselines.

Run from the repository root::

    python -m forecast.backtest --data <history.parquet> --out <dir>

Each calendar month is one test fold. The model for a fold is trained only on
forecasts whose truth was already known before the fold starts (origin plus
horizon before the fold's first slot), so nothing from the test month, or
after it, reaches training. Folds grow forward through the year.

Methods, all scored on the same rows:

* ``same_as_now``: the live count, which is what the app shows today.
* ``same_time_last_week``: the count at the arrival time one week earlier.
* ``now_plus_last_week_change``: the live count plus how much the count moved
  over the same stretch one week earlier.
* ``gbm``: gradient-boosted trees predicting the 10th, 50th and 90th
  percentiles of the change in free lots, from calendar, recent-level and
  last-week features (``forecast.features``). Its median is the point forecast.

Metrics: mean absolute error in lots; the "showed 10 or more free, then 2 or
fewer on arrival" cases and how many each method warned about (forecast 5 or
fewer); and, for the model, how often the truth fell inside its 80 % range.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from .features import (Panel, baselines, build_features, comparable, load_panel,
                       model_columns, select_carparks)
from .holidays import holiday_names

QUANTILES = (0.1, 0.5, 0.9)
HORIZONS_MIN = (30, 60)
BASELINES = ("same_as_now", "same_time_last_week", "now_plus_last_week_change")
METHODS = BASELINES + ("gbm",)

# A driver's bad surprise: the carpark showed plenty of lots when they set off
# and was (nearly) full when they arrived. A method "warns" when its forecast
# is at or below WARN_AT.
PLENTY_NOW, FULL_ON_ARRIVAL, WARN_AT = 10, 2, 5


# ---------------------------------------------------------------------------
# Folds
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Fold:
    name: str
    test_start: int  # first slot index of the test month
    test_end: int  # one past the last slot index of the test month
    train_origin_end: int  # training origins are [0, train_origin_end)

    def test_origins(self, horizon_steps: int) -> np.ndarray:
        """Origins whose target lands inside the test month."""
        return np.arange(self.test_start, max(self.test_start, self.test_end - horizon_steps))


def monthly_folds(times: pd.DatetimeIndex, horizon_steps: int, min_train_days: int = 42) -> list[Fold]:
    """One fold per calendar month, starting once ``min_train_days`` of history exist.

    Training origins stop ``horizon_steps`` before the test month, so every
    training target (origin + horizon) is strictly before the first test slot.
    """
    first_allowed = times[0] + pd.Timedelta(days=min_train_days)
    month_starts = pd.date_range(first_allowed.normalize().replace(day=1), times[-1], freq="MS")
    folds = []
    for start in month_starts:
        if start < first_allowed:
            continue
        end = start + pd.offsets.MonthBegin(1)
        s = int(times.searchsorted(start))
        e = int(times.searchsorted(end))
        if e - s <= horizon_steps:
            continue
        folds.append(Fold(start.strftime("%Y-%m"), s, e, max(0, s - horizon_steps)))
    return folds


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
@dataclass
class ModelConfig:
    train_rows: int = 600_000
    max_iter: int = 300
    learning_rate: float = 0.08
    max_leaf_nodes: int = 63
    min_samples_leaf: int = 200
    seed: int = 0


def sample_training(panel: Panel, fold: Fold, horizon_min: int, cfg: ModelConfig,
                    rng: np.random.Generator) -> pd.DataFrame:
    """Random (origin, carpark) pairs from before the fold, with known truth."""
    C = len(panel.carparks)
    n = fold.train_origin_end * C
    if n == 0:
        return pd.DataFrame()
    want = int(cfg.train_rows * 1.6)  # head room for rows without a known truth
    if n <= want:
        picks = np.arange(n)
    else:
        # Draw with replacement and drop repeats: cheap even for tens of
        # millions of (origin, carpark) pairs.
        picks = np.unique(rng.integers(0, n, size=want))
    rng.shuffle(picks)
    frame = build_features(panel, picks // C, picks % C, horizon_min)
    frame = frame[np.isfinite(frame["_y"]) & np.isfinite(frame["share_now"])]
    return frame.iloc[: cfg.train_rows]


def fit_quantile_models(train: pd.DataFrame, cfg: ModelConfig) -> dict[float, object]:
    from sklearn.ensemble import HistGradientBoostingRegressor

    X, y = train[model_columns(train)], train["_y"].to_numpy()
    models = {}
    for q in QUANTILES:
        m = HistGradientBoostingRegressor(
            loss="quantile", quantile=q, max_iter=cfg.max_iter, learning_rate=cfg.learning_rate,
            max_leaf_nodes=cfg.max_leaf_nodes, min_samples_leaf=cfg.min_samples_leaf,
            random_state=cfg.seed)
        models[q] = m.fit(X, y)
    return models


def predict_lots(models: dict[float, object], frame: pd.DataFrame) -> dict[float, np.ndarray]:
    """Quantile forecasts in free lots, clipped to [0, capacity], never crossing."""
    X = frame[model_columns(frame)]
    now, cap = frame["_now"].to_numpy(), frame["_cap"].to_numpy()
    preds = np.vstack([np.clip(now + models[q].predict(X) * cap, 0, cap) for q in QUANTILES])
    preds.sort(axis=0)
    return {q: preds[i] for i, q in enumerate(QUANTILES)}


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def score(actual: np.ndarray, now: np.ndarray, forecasts: dict[str, np.ndarray],
          interval: Optional[tuple[np.ndarray, np.ndarray]] = None) -> dict:
    """Sums and counts for one slice of rows; ``summarise`` turns them into rates."""
    out: dict = {"n": int(len(actual))}
    plenty = now >= PLENTY_NOW
    surprise = plenty & (actual <= FULL_ON_ARRIVAL)
    out["plenty_now"] = int(plenty.sum())
    out["surprises"] = int(surprise.sum())
    for name, f in forecasts.items():
        warn = plenty & (f <= WARN_AT)
        out[f"abs_err_sum:{name}"] = float(np.abs(f - actual).sum())
        out[f"caught:{name}"] = int((surprise & warn).sum())
        out[f"warnings:{name}"] = int(warn.sum())
        out[f"true_warnings:{name}"] = int((warn & (actual <= FULL_ON_ARRIVAL)).sum())
    if interval is not None:
        lo, hi = interval
        out["inside_80"] = int(((actual >= lo) & (actual <= hi)).sum())
        out["below_p10"] = int((actual < lo).sum())
        out["above_p90"] = int((actual > hi).sum())
        out["width_sum"] = float((hi - lo).sum())
        range_warn = plenty & (lo <= FULL_ON_ARRIVAL)
        out["caught:gbm_p10"] = int((surprise & range_warn).sum())
        out["warnings:gbm_p10"] = int(range_warn.sum())
        out["true_warnings:gbm_p10"] = int((range_warn & (actual <= FULL_ON_ARRIVAL)).sum())
    return out


def summarise(counts: dict, days: float) -> dict:
    """Rates from summed counts."""
    n = max(counts.get("n", 0), 1)
    s = {"n": counts.get("n", 0), "surprises": counts.get("surprises", 0),
         "surprises_per_day": counts.get("surprises", 0) / max(days, 1e-9)}
    for key, val in counts.items():
        if key.startswith("abs_err_sum:"):
            s[f"mae:{key.split(':', 1)[1]}"] = val / n
    for name in [k.split(":", 1)[1] for k in counts if k.startswith("warnings:")]:
        w, c = counts[f"warnings:{name}"], counts[f"caught:{name}"]
        s[f"catch_rate:{name}"] = c / max(counts.get("surprises", 0), 1)
        s[f"warnings_per_day:{name}"] = w / max(days, 1e-9)
        s[f"warning_precision:{name}"] = counts[f"true_warnings:{name}"] / w if w else float("nan")
    if "inside_80" in counts:
        s["coverage_80"] = counts["inside_80"] / n
        s["below_p10"] = counts["below_p10"] / n
        s["above_p90"] = counts["above_p90"] / n
        s["mean_width"] = counts["width_sum"] / n
    return s


def add_counts(total: dict, part: dict) -> None:
    for k, v in part.items():
        total[k] = total.get(k, 0) + v


# ---------------------------------------------------------------------------
# Walk-forward
# ---------------------------------------------------------------------------
HOLIDAY = "arrival on a public holiday"
AFTER_HOLIDAY = "a week after a public holiday"  # so "last week" was the holiday
ORDINARY = "ordinary days"
TIGHT = "tight (under 25% free on arrival)"
SLICES = {
    "all": lambda f: np.ones(len(f), dtype=bool),
    HOLIDAY: lambda f: f["target_holiday"].to_numpy() > 0,
    AFTER_HOLIDAY: lambda f: f["lw_target_holiday"].to_numpy() > 0,
    ORDINARY: lambda f: (f["target_holiday"].to_numpy() == 0) & (f["lw_target_holiday"].to_numpy() == 0),
    TIGHT: lambda f: f["_actual"].to_numpy() < 0.25 * f["_cap"].to_numpy(),
}


def run_backtest(panel: Panel, horizons=HORIZONS_MIN, cfg: Optional[ModelConfig] = None,
                 folds_limit: Optional[int] = None, min_train_days: int = 42,
                 log=print) -> dict:
    cfg = cfg or ModelConfig()
    names = holiday_names()
    C = len(panel.carparks)
    results: dict = {"carparks": C, "slots": len(panel.times),
                     "first_slot": str(panel.times[0]), "last_slot": str(panel.times[-1]),
                     "step_minutes": panel.step_minutes, "horizons": {}}
    for horizon in horizons:
        h = panel.steps(horizon)
        folds = monthly_folds(panel.times, h, min_train_days)
        if folds_limit:
            folds = folds[:folds_limit]
        totals: dict[str, dict] = {name: {} for name in SLICES}
        per_fold = []
        test_days = 0.0
        for k, fold in enumerate(folds):
            t0 = time.monotonic()
            rng = np.random.default_rng(cfg.seed + 1000 * k + horizon)
            train = sample_training(panel, fold, horizon, cfg, rng)
            if len(train) < 1000:
                log(f"  {horizon} min {fold.name}: only {len(train)} training rows, skipped")
                continue
            models = fit_quantile_models(train, cfg)
            origins = fold.test_origins(h)
            ti = np.repeat(origins, C)
            ci = np.tile(np.arange(C), len(origins))
            test = build_features(panel, ti, ci, horizon)
            test = test[comparable(test)].reset_index(drop=True)
            if test.empty:
                log(f"  {horizon} min {fold.name}: no comparable test rows, skipped")
                continue
            q = predict_lots(models, test)
            forecasts = {**baselines(test), "gbm": q[0.5]}
            days = len(origins) * panel.step_minutes / (24 * 60)
            test_days += days
            fold_counts = {}
            for name, pick in SLICES.items():
                m = pick(test)
                part = score(test["_actual"].to_numpy()[m], test["_now"].to_numpy()[m],
                             {k_: v[m] for k_, v in forecasts.items()}, (q[0.1][m], q[0.9][m]))
                add_counts(totals[name], part)
                if name == "all":
                    fold_counts = part
            target_days = pd.DatetimeIndex(panel.times[np.unique(test["_target_ti"])]).normalize().unique()
            fold_hols = [f"{names[d.date()]} ({d.day} {d.strftime('%b')})"
                         for d in sorted(target_days) if d.date() in names]
            per_fold.append({"fold": fold.name, "train_rows": len(train),
                             "train_until": str(panel.times[min(fold.train_origin_end + h, len(panel.times) - 1)]),
                             "holidays": fold_hols, **summarise(fold_counts, days)})
            log(f"  {horizon} min {fold.name}: {len(test):,} test rows, "
                f"MAE now {per_fold[-1]['mae:same_as_now']:.2f} "
                f"lw-change {per_fold[-1]['mae:now_plus_last_week_change']:.2f} "
                f"gbm {per_fold[-1]['mae:gbm']:.2f}, cover {per_fold[-1]['coverage_80']:.3f} "
                f"({time.monotonic() - t0:.0f}s)")
        # "Per day" rates divide by all test days, so they are only meaningful
        # for the "all" slice.
        results["horizons"][str(horizon)] = {
            "test_days": test_days,
            "slices": {name: summarise(totals[name], test_days) for name in SLICES},
            "folds": per_fold,
        }
    return results


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
LABELS = {"same_as_now": "Same as now", "same_time_last_week": "Same time last week",
          "now_plus_last_week_change": "Now plus last week's change", "gbm": "Model (median)"}


def _pct(x: float, digits: int = 0) -> str:
    return "-" if x is None or not np.isfinite(x) else f"{100 * x:.{digits}f} %"


def _num(x: float, digits: int = 2) -> str:
    return "-" if x is None or not np.isfinite(x) else f"{x:.{digits}f}"


def markdown_report(results: dict) -> str:
    """Results as Markdown tables, one section per horizon."""
    lines = [f"Carparks: {results['carparks']}. Slots: {results['first_slot']} to "
             f"{results['last_slot']}, every {results['step_minutes']} min.", ""]
    slice_cols = [("All", "all"), ("Tight", TIGHT), ("Holiday arrival", HOLIDAY),
                  ("Week after holiday", AFTER_HOLIDAY), ("Ordinary days", ORDINARY)]
    for horizon, r in results["horizons"].items():
        s = r["slices"]
        a = s["all"]
        base = a["mae:same_as_now"]
        lines += [f"### {horizon} minutes ahead ({r['test_days']:.0f} test days, "
                  f"{a['n']:,} forecasts per method)", "",
                  "Mean absolute error, free lots:", "",
                  "| Method | " + " | ".join(c for c, _ in slice_cols) + " | Change vs same as now |",
                  "|---" * (len(slice_cols) + 2) + "|"]
        for m in METHODS:
            cells = [_num(s[k].get(f"mae:{m}", float("nan"))) for _, k in slice_cols]
            change = a[f"mae:{m}"] / base - 1 if base else float("nan")
            signed = "-" if not np.isfinite(change) else f"{100 * change:+.0f} %"
            lines.append(f"| {LABELS[m]} | " + " | ".join(cells) + f" | {signed} |")
        lines += ["", f"Surprises (10+ free now, 2 or fewer on arrival): {a['surprises']:,}, "
                  f"about {a['surprises_per_day']:.0f} a day.", "",
                  "| Warning rule | Catch rate | Warnings a day | Warnings that came true |",
                  "|---|---|---|---|"]
        rules = [(f"{LABELS[m]} is 5 or fewer", m) for m in METHODS]
        rules.append(("Model 10th percentile is 2 or fewer", "gbm_p10"))
        for label, m in rules:
            lines.append(f"| {label} | {_pct(a[f'catch_rate:{m}'])} | "
                         f"{_num(a[f'warnings_per_day:{m}'], 0)} | {_pct(a[f'warning_precision:{m}'])} |")
        lines += ["", "Model 80 % range (10th to 90th percentile):", "",
                  "| | " + " | ".join(c for c, _ in slice_cols) + " |",
                  "|---" * (len(slice_cols) + 1) + "|"]
        for label, key, fmt in [("Truth inside", "coverage_80", lambda x: _pct(x, 1)),
                                ("Below 10th percentile", "below_p10", lambda x: _pct(x, 1)),
                                ("Above 90th percentile", "above_p90", lambda x: _pct(x, 1)),
                                ("Mean width, lots", "mean_width", lambda x: _num(x, 1))]:
            lines.append(f"| {label} | " + " | ".join(
                fmt(s[k].get(key, float("nan"))) for _, k in slice_cols) + " |")
        lines += ["", "By test month (mean absolute error):", "",
                  "| Month | Public holidays | Same as now | Same time last week "
                  "| Now plus last week's change | Model | 80 % range holds truth |",
                  "|---|---|---|---|---|---|---|"]
        for f in r["folds"]:
            lines.append(f"| {f['fold']} | {', '.join(f['holidays']) or '-'} | {_num(f['mae:same_as_now'])} "
                         f"| {_num(f['mae:same_time_last_week'])} | {_num(f['mae:now_plus_last_week_change'])} "
                         f"| {_num(f['mae:gbm'])} | {_pct(f['coverage_80'], 1)} |")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Walk-forward arrival-forecast backtest.")
    p.add_argument("--data", required=True, type=Path, help="consolidated history Parquet")
    p.add_argument("--out", required=True, type=Path, help="directory for results.json and results.md")
    p.add_argument("--step", type=int, default=15, help="grid step in minutes (default 15)")
    p.add_argument("--horizons", default="30,60", help="minutes ahead, comma separated")
    p.add_argument("--train-rows", type=int, default=ModelConfig.train_rows)
    p.add_argument("--max-iter", type=int, default=ModelConfig.max_iter)
    p.add_argument("--folds", type=int, default=None, help="only the first N monthly folds")
    p.add_argument("--min-train-days", type=int, default=42)
    a = p.parse_args(argv)
    t0 = time.monotonic()
    panel = select_carparks(load_panel(a.data, a.step))
    print(f"panel: {len(panel.times)} slots x {len(panel.carparks)} carparks")
    cfg = ModelConfig(train_rows=a.train_rows, max_iter=a.max_iter)
    results = run_backtest(panel, [int(x) for x in a.horizons.split(",")], cfg, a.folds, a.min_train_days)
    if not any(r["folds"] for r in results["horizons"].values()):
        print(f"not enough history: no test folds with --min-train-days {a.min_train_days}; "
              "load more history or lower --min-train-days", file=sys.stderr)
        return 1
    results["config"] = vars(cfg)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "results.json").write_text(json.dumps(results, indent=2, default=float))
    (a.out / "results.md").write_text(markdown_report(results))
    print(markdown_report(results))
    print(f"done in {time.monotonic() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
