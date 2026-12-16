"""Arrival forecast: the model artefact, its features and its predictions.

This is the serving half of the forecast in ``forecast/`` (the backtest in
``docs/forecast-backtest.md``). It needs numpy only, so the backend does not
carry scikit-learn, pandas or the year of history:

* the trees of the three quantile models (10th, 50th, 90th percentile) are
  exported by ``forecast/serving.py`` into ``forecast_model/model.npz`` and
  evaluated here by a small vectorised tree walker;
* the features are computed from a handful of feed snapshots (now, the last
  two hours, yesterday, one and two weeks ago), the same way
  ``forecast/features.py`` computes them from the backfilled history.

``forecast/tests/test_serving.py`` checks that both halves agree with the
training code: the same features for the same readings, and the same
predictions as scikit-learn for the same trees.

Nothing here does I/O except ``load_model``. Fetching and caching snapshots is
``arrival_forecast.py``'s job.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

MODEL_DIR = Path(__file__).with_name("forecast_model")

# Model inputs, in the order the trees index them. The first fourteen are
# forecast/features.py's, in its order; the model adds the horizon so one model
# serves every arrival time. load_model refuses an artefact whose list differs.
FEATURES = (
    "share_now",
    "capacity",
    "chg_15m",
    "chg_30m",
    "chg_60m",
    "chg_120m",
    "lw_change",
    "lw2_change",
    "yday_change",
    "lw_share_at_target",
    "target_hour",
    "target_dow",
    "target_holiday",
    "lw_target_holiday",
    "horizon_min",
)
QUANTILES = (0.1, 0.5, 0.9)
RECENT_LAGS_MIN = (15, 30, 60, 120)
DAY = dt.timedelta(days=1)
WEEK = dt.timedelta(days=7)

# A reading is dropped, as the backtest's cleaning drops it, when the feed's
# snapshot is more than this much older than the slot it answers for...
MAX_SNAPSHOT_LAG_S = 300
# ...or when the carpark's own reading is older than this (a frozen sensor
# repeats an old count).
MAX_UPDATE_AGE_S = 3600


# ---------------------------------------------------------------------------
# Trees
# ---------------------------------------------------------------------------
@dataclass
class QuantileTrees:
    """One gradient-boosted model, its trees padded into (trees, nodes) arrays."""

    baseline: float
    feature: np.ndarray  # int16, the input a split node tests
    threshold: np.ndarray  # float64, go left when the input is <= this
    missing_left: np.ndarray  # bool, where a missing input goes
    left: np.ndarray  # int16, child node indices
    right: np.ndarray
    is_leaf: np.ndarray  # bool
    value: np.ndarray  # float64, a leaf's contribution (already shrunk)

    def predict(self, X: np.ndarray) -> np.ndarray:
        """Raw predictions for rows ``X`` (float64, NaN where an input is missing).

        Every row walks every tree at once: one numpy step per tree level.
        A node splits left when its input is ``<=`` the threshold, and a missing
        input goes where training sent it, as scikit-learn's own predictor does.
        """
        X = np.asarray(X, dtype=np.float64)
        n_trees = self.feature.shape[0]
        if X.shape[0] == 0:
            return np.zeros(0)
        tree = np.broadcast_to(np.arange(n_trees), (X.shape[0], n_trees))
        row = np.broadcast_to(np.arange(X.shape[0])[:, None], tree.shape)
        node = np.zeros(tree.shape, dtype=np.int64)
        for _ in range(self.feature.shape[1]):
            leaf = self.is_leaf[tree, node]
            if leaf.all():
                break
            x = X[row, self.feature[tree, node]]
            go_left = np.where(np.isnan(x), self.missing_left[tree, node], x <= self.threshold[tree, node])
            child = np.where(go_left, self.left[tree, node], self.right[tree, node])
            node = np.where(leaf, node, child)
        return self.baseline + self.value[tree, node].sum(axis=1)


@dataclass
class ForecastModel:
    trees: dict[float, QuantileTrees]
    carparks: tuple[str, ...]  # carparks the model was trained on and may forecast
    holidays: frozenset[dt.date]
    meta: dict

    def __post_init__(self) -> None:
        self.index = {cp: i for i, cp in enumerate(self.carparks)}
        self.max_horizon_min = int(self.meta.get("max_horizon_min", 120))
        self.horizons_trained = tuple(self.meta.get("horizons_min", ()))

    def predict_lots(self, X: np.ndarray, now: np.ndarray, cap: np.ndarray) -> dict[float, np.ndarray]:
        """Quantile forecasts in free lots, clipped to [0, capacity], never crossing.

        Each model predicts the change in free lots as a share of capacity, as
        in forecast/backtest.py's ``predict_lots``.
        """
        preds = np.vstack([np.clip(now + self.trees[q].predict(X) * cap, 0, cap) for q in QUANTILES])
        preds.sort(axis=0)
        return {q: preds[i] for i, q in enumerate(QUANTILES)}


def load_model(directory: Path = MODEL_DIR) -> ForecastModel:
    """Read ``model.npz`` and ``meta.json``. Raises if either is missing or wrong."""
    meta = json.loads((directory / "meta.json").read_text())
    if tuple(meta["features"]) != FEATURES:
        raise ValueError(f"model features {meta['features']} do not match {FEATURES}")
    if tuple(meta["quantiles"]) != QUANTILES:
        raise ValueError(f"model quantiles {meta['quantiles']} do not match {QUANTILES}")
    trees = {}
    with np.load(directory / "model.npz") as z:
        for q in QUANTILES:
            k = f"q{round(q * 100):02d}"
            trees[q] = QuantileTrees(
                baseline=float(z[f"{k}_baseline"]),
                feature=z[f"{k}_feature"],
                threshold=z[f"{k}_threshold"],
                missing_left=z[f"{k}_missing_left"],
                left=z[f"{k}_left"],
                right=z[f"{k}_right"],
                is_leaf=z[f"{k}_is_leaf"],
                value=z[f"{k}_value"],
            )
    holidays = frozenset(dt.date.fromisoformat(d) for d in meta["holidays"])
    return ForecastModel(trees, tuple(meta["carparks"]), holidays, meta)


# ---------------------------------------------------------------------------
# Readings and features
# ---------------------------------------------------------------------------
@dataclass
class Snapshot:
    """Free lots and capacity for the model's carparks at one slot (NaN if unknown)."""

    free: np.ndarray  # float32
    total: np.ndarray  # float32


def snapshot_from_feed(payload: dict, slot: dt.datetime, carpark_index: dict[str, int]) -> Optional[Snapshot]:
    """One feed response, cleaned the way the backtest cleaned its history.

    ``slot`` is naive Singapore time. Car lots only. A carpark listed twice
    keeps its most recently updated car-lot entry (as ``forecast/backfill.py``
    does). Readings the backtest would drop are left missing. Returns None when
    the feed holds no snapshot for the slot.
    """
    items = payload.get("items") or []
    if not items or not items[0].get("carpark_data"):
        return None
    snapshot_ts = _local(items[0].get("timestamp"))
    if snapshot_ts is None:
        return None
    n = len(carpark_index)
    free = np.full(n, np.nan, dtype=np.float32)
    total = np.full(n, np.nan, dtype=np.float32)
    if (slot - snapshot_ts).total_seconds() > MAX_SNAPSHOT_LAG_S:
        return Snapshot(free, total)  # the feed itself was stale for this slot
    best_age: dict[int, int] = {}
    for entry in items[0]["carpark_data"]:
        i = carpark_index.get(entry.get("carpark_number"))
        if i is None:
            continue
        updated = _local(entry.get("update_datetime"))
        age = int((snapshot_ts - updated).total_seconds()) if updated else -1
        for lot in entry.get("carpark_info") or []:
            if lot.get("lot_type") != "C":
                continue
            try:
                f, t = int(lot["lots_available"]), int(lot["total_lots"])
            except (KeyError, TypeError, ValueError):
                continue
            prev = best_age.get(i)
            if prev is not None and not (age >= 0 and (prev < 0 or age < prev)):
                continue
            best_age[i] = age
            ok = t > 0 and f >= 0 and age <= MAX_UPDATE_AGE_S
            free[i] = f if ok else np.nan
            total[i] = t if ok else np.nan
    return Snapshot(free, total)


def _local(ts: object) -> Optional[dt.datetime]:
    """A feed timestamp as naive Singapore time, or None."""
    if not isinstance(ts, str):
        return None
    try:
        t = dt.datetime.fromisoformat(ts)
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
    return t


def slots_needed(origin: dt.datetime, target: dt.datetime) -> list[dt.datetime]:
    """Every slot the features for ``origin -> target`` read, all at or before ``origin``."""
    recent = [origin - dt.timedelta(minutes=m) for m in RECENT_LAGS_MIN]
    past = [origin - WEEK, origin - 2 * WEEK, origin - DAY, target - WEEK, target - 2 * WEEK, target - DAY]
    return [origin, *recent, *past]


def build_features(
    snap: Callable[[dt.datetime], Optional[Snapshot]],
    ci: np.ndarray,
    origin: dt.datetime,
    target: dt.datetime,
    holidays: frozenset[dt.date],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Model inputs for carparks ``ci`` (indices into the model's carpark list).

    ``snap(slot)`` returns the snapshot for a slot, or None when it is unknown;
    an unknown slot leaves the features that read it missing, as a gap in the
    history does in training. Returns ``(X, now, cap)``: X in FEATURES order,
    and the free lots and capacity now (NaN where unknown).

    Arithmetic is float32, as in forecast/features.py, so the inputs match the
    training rows bit for bit.
    """
    if target <= origin:
        raise ValueError("the target must be after the origin")
    if any(s > origin for s in slots_needed(origin, target)):
        raise ValueError("a feature would read a slot after the forecast origin")
    ci = np.asarray(ci, dtype=np.int64)
    nan = np.full(len(ci), np.nan, dtype=np.float32)

    def free(slot: dt.datetime) -> np.ndarray:
        s = snap(slot)
        return nan if s is None else s.free[ci]

    def total(slot: dt.datetime) -> np.ndarray:
        s = snap(slot)
        return nan if s is None else s.total[ci]

    now = free(origin)
    cap = total(origin)
    cap = np.where(cap > 0, cap, np.nan).astype(np.float32)
    cols: dict[str, np.ndarray] = {"share_now": now / cap, "capacity": cap}
    for lag in RECENT_LAGS_MIN:
        cols[f"chg_{lag}m"] = (now - free(origin - dt.timedelta(minutes=lag))) / cap
    lw_tgt = free(target - WEEK)
    cols["lw_change"] = (lw_tgt - free(origin - WEEK)) / cap
    cols["lw2_change"] = (free(target - 2 * WEEK) - free(origin - 2 * WEEK)) / cap
    cols["yday_change"] = (free(target - DAY) - free(origin - DAY)) / cap
    lw_cap = total(target - WEEK)
    cols["lw_share_at_target"] = lw_tgt / np.where(lw_cap > 0, lw_cap, np.nan)

    def const(v: float) -> np.ndarray:
        return np.full(len(ci), v, dtype=np.float32)

    cols["target_hour"] = const(np.float32(target.hour + target.minute / 60))
    cols["target_dow"] = const(target.weekday())
    cols["target_holiday"] = const(target.date() in holidays)
    cols["lw_target_holiday"] = const((target - WEEK).date() in holidays)
    cols["horizon_min"] = const((target - origin).total_seconds() / 60)
    X = np.column_stack([cols[f].astype(np.float32) for f in FEATURES]).astype(np.float64)
    return X, now.astype(np.float64), cap.astype(np.float64)
