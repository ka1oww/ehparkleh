"""Feature building: the panel, feature values, baselines and no look-ahead."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from forecast import features as ft
from forecast.holidays import is_holiday

from .conftest import synthetic_rows


def test_panel_places_rows_on_a_regular_grid(rows):
    rows = rows.drop(index=rows.index[5])  # one missing reading
    p = ft.panel_from_frame(rows)
    assert len(p.times) == 21 * 96 and list(p.carparks) == ["A1", "B2", "C3"]
    assert (p.times[1] - p.times[0]) == pd.Timedelta(minutes=15)
    assert np.isnan(p.free[5, 0]) and np.isfinite(p.free[6, 0])
    r = rows.iloc[100]
    t = int((r["slot"] - p.times[0]) / pd.Timedelta(minutes=15))
    c = list(p.carparks).index(r["carpark"])
    assert p.free[t, c] == r["lots_available"] and p.total[t, c] == r["total_lots"]


def test_streamed_load_matches_in_memory_build(rows, tmp_path):
    rows = rows.copy()
    rows.loc[3, "update_age_s"] = 7200  # cleaning applies while streaming too
    path = tmp_path / "history.parquet"
    rows.to_parquet(path)
    streamed = ft.load_panel(path, batch_rows=1000)
    direct = ft.panel_from_frame(ft.clean_snapshots(rows))
    assert (streamed.times == direct.times).all()
    assert list(streamed.carparks) == list(direct.carparks)
    np.testing.assert_array_equal(streamed.free, direct.free)
    np.testing.assert_array_equal(streamed.total, direct.total)
    assert np.isnan(streamed.free[3, 0])


def test_clean_drops_stale_snapshots_and_frozen_readings(rows):
    rows = rows.copy()
    rows.loc[0, "snapshot_ts"] = rows.loc[0, "slot"] - pd.Timedelta(hours=2)  # feed was stale
    rows.loc[1, "update_age_s"] = 7200  # carpark reading two hours old
    rows.loc[2, "total_lots"] = 0
    kept = ft.clean_snapshots(rows)
    assert len(kept) == len(rows) - 3 and not kept.index.isin([0, 1, 2]).any()


def test_select_carparks_drops_frozen_small_and_sparse(rows):
    frozen = rows[rows.carpark == "A1"].assign(carpark="FROZEN", lots_available=np.int16(30))
    small = rows[rows.carpark == "A1"].assign(carpark="SMALL", total_lots=np.int16(12),
                                              lots_available=lambda d: (d.lots_available % 12).astype(np.int16))
    sparse = rows[rows.carpark == "A1"].iloc[::4].assign(carpark="SPARSE")
    p = ft.select_carparks(ft.panel_from_frame(pd.concat([rows, frozen, small, sparse])))
    assert list(p.carparks) == ["A1", "B2", "C3"]


def test_feature_values_match_hand_computation(rows):
    p = ft.panel_from_frame(rows)
    W, D, h = 7 * 96, 96, 4  # 60 minutes ahead on a 15-minute grid
    t, c = 2 * W + 37, 1
    f = ft.build_features(p, np.array([t]), np.array([c]), 60).iloc[0]
    free, cap = p.free[:, c], p.total[t, c]
    assert f["_now"] == free[t] and f["_actual"] == free[t + h]
    assert f["share_now"] == pytest.approx(free[t] / cap)
    assert f["chg_30m"] == pytest.approx((free[t] - free[t - 2]) / cap)
    assert f["lw_change"] == pytest.approx((free[t + h - W] - free[t - W]) / cap)
    assert f["lw2_change"] == pytest.approx((free[t + h - 2 * W] - free[t - 2 * W]) / cap)
    assert f["yday_change"] == pytest.approx((free[t + h - D] - free[t - D]) / cap)
    assert f["_y"] == pytest.approx((free[t + h] - free[t]) / cap)
    target = p.times[t + h]
    assert f["target_hour"] == pytest.approx(target.hour + target.minute / 60)
    assert f["target_dow"] == target.day_of_week


def test_features_before_enough_history_are_missing_not_wrong(rows):
    p = ft.panel_from_frame(rows)
    f = ft.build_features(p, np.array([10]), np.array([0]), 30).iloc[0]
    assert np.isnan(f["lw_change"]) and np.isnan(f["yday_change"])
    assert np.isfinite(f["share_now"])
    # The last origin has no truth yet.
    last = ft.build_features(p, np.array([len(p.times) - 1]), np.array([0]), 30).iloc[0]
    assert np.isnan(last["_actual"]) and np.isnan(last["_y"])


@pytest.mark.parametrize("horizon", [30, 60])
def test_no_feature_reads_after_the_origin(rows, horizon):
    """Scramble every reading after each origin: no model input may change."""
    p = ft.panel_from_frame(rows)
    rng = np.random.default_rng(1)
    for t in rng.integers(2 * 7 * 96, len(p.times) - 10, size=25):
        ti = np.full(len(p.carparks), t)
        ci = np.arange(len(p.carparks))
        before = ft.build_features(p, ti, ci, horizon)
        future = ft.Panel(p.times, p.carparks, p.free.copy(), p.total.copy(), p.step_minutes)
        future.free[t + 1:] = rng.integers(0, 50, size=future.free[t + 1:].shape)
        future.total[t + 1:] = 999
        after = ft.build_features(future, ti, ci, horizon)
        cols = ft.model_columns(before) + ["_now", "_cap", "_lw_now", "_lw_target"]
        pd.testing.assert_frame_equal(before[cols], after[cols])
        assert not np.array_equal(before["_actual"], after["_actual"])


def test_feature_sources_never_point_forward(rows):
    p = ft.panel_from_frame(rows)
    for horizon in (15, 30, 60, 120):
        offsets = [o for offs in ft.feature_sources(p, horizon).values() for o in offs]
        assert max(offsets) <= 0
    with pytest.raises(ValueError):
        ft.build_features(p, np.array([2000]), np.array([0]), 25 * 60)  # "yesterday" would be the future


def test_hourly_grid_skips_sub_hour_lags_and_rejects_30_minute_horizon():
    hourly = ft.panel_from_frame(synthetic_rows(step=60), step_minutes=60)
    f = ft.build_features(hourly, np.array([400]), np.array([0]), 60)
    assert "chg_15m" not in f and "chg_60m" in f
    with pytest.raises(ValueError):
        ft.build_features(hourly, np.array([400]), np.array([0]), 30)


def test_baselines():
    frame = pd.DataFrame({"_now": [20.0, 3.0], "_cap": [50.0, 50.0], "_actual": [5.0, 0.0],
                          "_lw_now": [30.0, 10.0], "_lw_target": [12.0, 0.0]})
    b = ft.baselines(frame)
    np.testing.assert_array_equal(b["same_as_now"], [20, 3])
    np.testing.assert_array_equal(b["same_time_last_week"], [12, 0])
    np.testing.assert_array_equal(b["now_plus_last_week_change"], [2, 0])  # 3 - 10 clipped at 0
    assert ft.comparable(frame).all()
    frame.loc[0, "_lw_now"] = np.nan
    assert list(ft.comparable(frame)) == [False, True]


def test_holiday_flags_include_observed_days():
    days = pd.to_datetime(["2026-08-09 12:00", "2026-08-10 08:00", "2026-08-11 08:00", "2025-12-25 18:00"])
    assert list(is_holiday(days)) == [True, True, False, True]
    assert is_holiday(np.array([dt.datetime(2026, 2, 17, 9)], dtype="datetime64[m]"))[0]
