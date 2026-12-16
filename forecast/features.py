"""Turn backfilled snapshots into a time-by-carpark panel and forecast features.

The panel is a regular grid: one row per time slot (15 minutes by default), one
column per carpark, holding free car lots (``free``) and capacity (``total``).
Missing readings are NaN.

Every feature for a forecast made at origin slot ``t`` for ``t + h`` reads only
slots at or before ``t``. ``FEATURE_SOURCES`` lists, for each feature, the slot
offsets it reads relative to ``t``; ``build_features`` checks that none is in the
future, and the tests check it again by changing future data and confirming no
feature moves.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from pathlib import Path
import numpy as np
import pandas as pd

from .holidays import is_holiday

MINUTES_PER_DAY = 24 * 60
MINUTES_PER_WEEK = 7 * MINUTES_PER_DAY

# Recent-change features, in minutes before the origin. Only lags that are a
# whole number of grid steps are used.
RECENT_LAGS_MIN = (15, 30, 60, 120)


@dataclass
class Panel:
    times: pd.DatetimeIndex  # regular grid, Singapore local time, naive
    carparks: np.ndarray  # carpark numbers, one per column
    free: np.ndarray  # float32 (T, C), NaN where missing
    total: np.ndarray  # float32 (T, C), NaN where missing
    step_minutes: int

    def steps(self, minutes: int) -> int:
        if minutes % self.step_minutes:
            raise ValueError(f"{minutes} min is not a whole number of {self.step_minutes}-min steps")
        return minutes // self.step_minutes

    def subset(self, cols: np.ndarray) -> "Panel":
        return Panel(self.times, self.carparks[cols], self.free[:, cols], self.total[:, cols],
                     self.step_minutes)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def clean_snapshots(df: pd.DataFrame, max_snapshot_lag_s: int = 300,
                    max_update_age_s: int = 3600) -> pd.DataFrame:
    """Drop readings that do not describe their slot.

    * The snapshot the feed returned is more than ``max_snapshot_lag_s`` older
      than the slot (the feed itself was stale at that time).
    * The carpark's own reading is more than ``max_update_age_s`` old (a frozen
      or lagging sensor repeats an old count).
    * Capacity is not positive, or free lots are negative.
    """
    lag = (df["slot"] - df["snapshot_ts"]).dt.total_seconds()
    keep = (lag <= max_snapshot_lag_s) & (df["total_lots"] > 0) & (df["lots_available"] >= 0)
    if "update_age_s" in df:
        keep &= df["update_age_s"] <= max_update_age_s
    return df.loc[keep]


def _on_grid(slots: pd.Series, step_minutes: int) -> pd.Series:
    return (slots.dt.minute % step_minutes == 0) & (slots.dt.second == 0)


def _empty_panel(first: pd.Timestamp, last: pd.Timestamp, carparks: np.ndarray,
                 step_minutes: int) -> Panel:
    times = pd.date_range(first, last, freq=f"{step_minutes}min")
    free = np.full((len(times), len(carparks)), np.nan, dtype=np.float32)
    return Panel(times, carparks, free, np.full_like(free, np.nan), step_minutes)


def _fill(panel: Panel, df: pd.DataFrame) -> None:
    """Write rows into the panel's arrays (rows off the grid are ignored)."""
    slots = pd.to_datetime(df["slot"])
    keep = _on_grid(slots, panel.step_minutes).to_numpy()
    ti = ((slots - panel.times[0]) // pd.Timedelta(minutes=panel.step_minutes)).to_numpy()
    names = df["carpark"].astype(str).to_numpy()
    ci = np.minimum(np.searchsorted(panel.carparks, names), len(panel.carparks) - 1)
    keep = keep & (ti >= 0) & (ti < len(panel.times)) & (panel.carparks[ci] == names)
    panel.free[ti[keep], ci[keep]] = df["lots_available"].to_numpy(dtype=np.float32)[keep]
    panel.total[ti[keep], ci[keep]] = df["total_lots"].to_numpy(dtype=np.float32)[keep]


def panel_from_frame(df: pd.DataFrame, step_minutes: int = 15) -> Panel:
    """Build a Panel from rows with ``slot, carpark, lots_available, total_lots``."""
    slots = pd.to_datetime(df["slot"])
    slots = slots[_on_grid(slots, step_minutes)]
    if slots.empty:
        raise ValueError("no rows on the time grid")
    carparks = np.unique(df["carpark"].astype(str).to_numpy())
    panel = _empty_panel(slots.min(), slots.max(), carparks, step_minutes)
    _fill(panel, df)
    return panel


def load_panel(path: Path, step_minutes: int = 15, batch_rows: int = 2_000_000,
               **clean_kwargs) -> Panel:
    """Stream a backfill Parquet file into a Panel, cleaning each batch.

    A year of 15-minute history is about 70 million rows. Reading it in
    batches keeps memory near the size of the panel itself.
    """
    import pyarrow.parquet as pq

    columns = ["slot", "snapshot_ts", "carpark", "lots_available", "total_lots", "update_age_s"]
    pf = pq.ParquetFile(path)
    first = last = None
    names: set[str] = set()
    for batch in pf.iter_batches(batch_size=batch_rows, columns=["slot", "carpark"]):
        df = batch.to_pandas()
        slots = pd.to_datetime(df["slot"])
        slots = slots[_on_grid(slots, step_minutes)]
        if not slots.empty:
            first = slots.min() if first is None else min(first, slots.min())
            last = slots.max() if last is None else max(last, slots.max())
        names.update(df["carpark"].astype(str).unique())
    if first is None:
        raise ValueError("no rows on the time grid")
    panel = _empty_panel(first, last, np.array(sorted(names)), step_minutes)
    for batch in pf.iter_batches(batch_size=batch_rows, columns=columns):
        _fill(panel, clean_snapshots(batch.to_pandas(), **clean_kwargs))
    return panel


def select_carparks(panel: Panel, min_total: int = 20, min_distinct: int = 4,
                    min_coverage: float = 0.5) -> Panel:
    """Keep carparks worth forecasting, as the scout did.

    * median capacity of at least ``min_total`` lots,
    * at least ``min_distinct`` different free-lot counts (drops frozen feeds),
    * readings in at least ``min_coverage`` of the slots that hold any data.
    """
    observed = ~np.isnan(panel.free)
    slots_with_data = max(int(observed.any(axis=1).sum()), 1)
    coverage = observed.sum(axis=0) / slots_with_data
    with warnings.catch_warnings():  # all-NaN columns are dropped below anyway
        warnings.simplefilter("ignore", RuntimeWarning)
        cap = np.nanmedian(np.where(observed, panel.total, np.nan), axis=0)
    distinct = np.array([len(np.unique(col[~np.isnan(col)])) for col in panel.free.T])
    keep = (coverage >= min_coverage) & (np.nan_to_num(cap) >= min_total) & (distinct >= min_distinct)
    return panel.subset(np.flatnonzero(keep))


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------
def _take(arr: np.ndarray, ti: np.ndarray, ci: np.ndarray) -> np.ndarray:
    """arr[ti, ci], with NaN where ti falls outside the grid."""
    ok = (ti >= 0) & (ti < arr.shape[0])
    out = np.full(ti.shape, np.nan, dtype=np.float32)
    out[ok] = arr[ti[ok], ci[ok]]
    return out


def feature_sources(panel: Panel, horizon_min: int) -> dict[str, list[int]]:
    """Slot offsets (relative to the origin) that each feature reads."""
    h = panel.steps(horizon_min)
    W, D = panel.steps(MINUTES_PER_WEEK), panel.steps(MINUTES_PER_DAY)
    src: dict[str, list[int]] = {"share_now": [0], "capacity": [0]}
    for lag in RECENT_LAGS_MIN:
        if lag % panel.step_minutes == 0:
            src[f"chg_{lag}m"] = [0, -panel.steps(lag)]
    src.update({
        "lw_change": [h - W, -W],
        "lw2_change": [h - 2 * W, -2 * W],
        "yday_change": [h - D, -D],
        "lw_share_at_target": [h - W],
        # calendar features read no lot data
        "target_hour": [], "target_dow": [], "target_holiday": [], "lw_target_holiday": [],
    })
    return src


def build_features(panel: Panel, ti: np.ndarray, ci: np.ndarray, horizon_min: int) -> pd.DataFrame:
    """Features, baseline forecasts and the truth for origins ``(ti, ci)``.

    Changes are expressed as a share of capacity, so one model serves carparks
    of every size. Columns starting with ``_`` are not model inputs: ``_now``,
    ``_cap``, ``_actual`` (free lots at the target), ``_lw_now`` and
    ``_lw_target`` (free lots one week before the origin and before the target),
    ``_target_ti`` (the target slot index) and ``_y`` (the target, change in
    share of capacity from now to the target).
    """
    sources = feature_sources(panel, horizon_min)
    if max((o for offs in sources.values() for o in offs), default=0) > 0:
        raise ValueError("a feature would read a slot after the forecast origin")
    ti = np.asarray(ti, dtype=np.int64)
    ci = np.asarray(ci, dtype=np.int64)
    h = panel.steps(horizon_min)
    W, D = panel.steps(MINUTES_PER_WEEK), panel.steps(MINUTES_PER_DAY)

    def free(off: int) -> np.ndarray:
        return _take(panel.free, ti + off, ci)

    now = free(0)
    cap = _take(panel.total, ti, ci)
    cap = np.where(cap > 0, cap, np.nan).astype(np.float32)
    out = {"share_now": now / cap, "capacity": cap}
    for lag in RECENT_LAGS_MIN:
        if lag % panel.step_minutes == 0:
            out[f"chg_{lag}m"] = (now - free(-panel.steps(lag))) / cap
    lw_now, lw_tgt = free(-W), free(h - W)
    out["lw_change"] = (lw_tgt - lw_now) / cap
    out["lw2_change"] = (free(h - 2 * W) - free(-2 * W)) / cap
    out["yday_change"] = (free(h - D) - free(-D)) / cap
    lw_cap = _take(panel.total, ti + h - W, ci)
    out["lw_share_at_target"] = lw_tgt / np.where(lw_cap > 0, lw_cap, np.nan)

    # Calendar of the target time. These are known in advance, not data.
    t0 = panel.times[0].to_datetime64()
    step = np.timedelta64(panel.step_minutes, "m")
    target_time = t0 + (ti + h) * step
    tt = pd.DatetimeIndex(target_time)
    out["target_hour"] = (tt.hour + tt.minute / 60).to_numpy(dtype=np.float32)
    out["target_dow"] = np.asarray(tt.day_of_week, dtype=np.float32)
    out["target_holiday"] = is_holiday(target_time).astype(np.float32)
    out["lw_target_holiday"] = is_holiday(target_time - np.timedelta64(7, "D")).astype(np.float32)

    actual = _take(panel.free, ti + h, ci)
    out.update({
        "_ti": ti, "_ci": ci, "_target_ti": ti + h,
        "_now": now, "_cap": cap, "_actual": actual,
        "_lw_now": lw_now, "_lw_target": lw_tgt,
        "_y": (actual - now) / cap,
    })
    return pd.DataFrame(out)


def model_columns(frame: pd.DataFrame) -> list[str]:
    return [c for c in frame.columns if not c.startswith("_")]


# ---------------------------------------------------------------------------
# Naive baselines, in free lots
# ---------------------------------------------------------------------------
def baselines(frame: pd.DataFrame) -> dict[str, np.ndarray]:
    """The three naive forecasts from the scout report, in free lots."""
    now, cap = frame["_now"].to_numpy(), frame["_cap"].to_numpy()
    lw_now, lw_tgt = frame["_lw_now"].to_numpy(), frame["_lw_target"].to_numpy()
    return {
        "same_as_now": now,
        "same_time_last_week": lw_tgt,
        "now_plus_last_week_change": np.clip(now + (lw_tgt - lw_now), 0, cap),
    }


def comparable(frame: pd.DataFrame) -> np.ndarray:
    """Rows every method can be scored on: now, truth and last week all known."""
    cols = ["_now", "_cap", "_actual", "_lw_now", "_lw_target"]
    return np.isfinite(frame[cols].to_numpy()).all(axis=1)
