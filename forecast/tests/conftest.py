import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# Make the `forecast` package importable however pytest is invoked.
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FIXTURES = Path(__file__).with_name("fixtures")


def synthetic_rows(start="2026-03-02", days=21, step=15, carparks=("A1", "B2", "C3"),
                   capacities=(120, 60, 300), seed=0) -> pd.DataFrame:
    """Snapshot rows with a daily and weekly rhythm plus noise, like the backfill writes."""
    rng = np.random.default_rng(seed)
    slots = pd.date_range(start, periods=days * 24 * 60 // step, freq=f"{step}min")
    hours = (slots.hour + slots.minute / 60).to_numpy()
    weekend = np.asarray(slots.day_of_week >= 5)
    rows = []
    for k, (cp, cap) in enumerate(zip(carparks, capacities)):
        share = 0.55 + 0.35 * np.sin(2 * np.pi * (hours - 6 - k) / 24) - 0.15 * weekend
        free = np.clip(np.round(cap * share + rng.normal(0, 2, len(slots))), 0, cap)
        rows.append(pd.DataFrame({
            "slot": slots, "snapshot_ts": slots + pd.Timedelta(seconds=36), "carpark": cp,
            "lots_available": free.astype(np.int16), "total_lots": np.int16(cap),
            "update_age_s": np.int32(60)}))
    return pd.concat(rows, ignore_index=True)


@pytest.fixture
def rows():
    return synthetic_rows()
