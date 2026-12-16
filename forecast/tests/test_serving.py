"""The served model: training it, exporting it, and the backend reading it back.

The backend (``backend/forecast_core.py``) recomputes the features from feed
snapshots and walks the exported trees with numpy alone. These tests hold it
to the training code: the same cleaning, the same features, and the same
predictions as scikit-learn.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from forecast import backfill as bf
from forecast import backtest as bt
from forecast import features as ft
from forecast import serving as sv
from forecast.holidays import holiday_dates

from .conftest import FIXTURES, synthetic_rows

BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
import forecast_core as fc  # noqa: E402

T = dt.datetime


@pytest.fixture(scope="module")
def panel():
    """Six weeks of the real sample: enough for two-week-old features."""
    df = ft.clean_snapshots(pd.read_parquet(FIXTURES / "sample_history.parquet"))
    return ft.select_carparks(ft.panel_from_frame(df), min_coverage=0.3)


@pytest.fixture(scope="module")
def exported(panel, tmp_path_factory):
    cfg = bt.ModelConfig(max_iter=40, min_samples_leaf=50)
    train = sv.sample_training(panel, len(panel.times), sv.HORIZONS_MIN, rows_per_horizon=2_000)
    models = bt.fit_quantile_models(train, cfg)
    out = tmp_path_factory.mktemp("model")
    names = [c for c in train.columns if not c.startswith("_")]
    sv.export(models, names, panel, out, {"settings": {"max_iter": cfg.max_iter}})
    return models, out


def snap_from_panel(panel: ft.Panel):
    """A snapshot lookup backed by the panel, as the backend's cache is backed by the feed."""
    start = panel.times[0].to_pydatetime()

    def snap(slot: dt.datetime):
        steps, rem = divmod((slot - start).total_seconds(), panel.step_minutes * 60)
        if rem or not 0 <= steps < len(panel.times):
            return None
        i = int(steps)
        return fc.Snapshot(panel.free[i].copy(), panel.total[i].copy())

    return snap


def test_training_sample_carries_every_horizon_with_known_truth(panel):
    train = sv.sample_training(panel, len(panel.times) - 200, (15, 60), rows_per_horizon=500)
    assert sorted(train["horizon_min"].unique()) == [15.0, 60.0]
    assert (train["_target_ti"] < len(panel.times) - 200).all()
    assert np.isfinite(train["_y"]).all()
    assert [c for c in train.columns if not c.startswith("_")] == list(fc.FEATURES)


@pytest.mark.parametrize("horizon", [15, 45, 120])
def test_backend_features_match_training_features(panel, horizon):
    # Origins late enough that every feature, two weeks back included, has data.
    origins = np.arange(len(panel.times) - 400, len(panel.times) - 400 + 30, 7)
    C = len(panel.carparks)
    snap = snap_from_panel(panel)
    for ti in origins:
        want = sv.with_horizon(ft.build_features(panel, np.full(C, ti), np.arange(C), horizon), horizon)
        origin = panel.times[ti].to_pydatetime()
        target = origin + dt.timedelta(minutes=horizon)
        X, now, cap = fc.build_features(snap, np.arange(C), origin, target, holiday_dates())
        expected = want[list(fc.FEATURES)].to_numpy(dtype=np.float64)
        np.testing.assert_array_equal(X, expected)
        np.testing.assert_array_equal(now, want["_now"].to_numpy(dtype=np.float64))
        assert np.isfinite(X[:, 0]).sum() > 0


def test_backend_features_never_read_after_the_origin():
    origin, target = T(2026, 1, 20, 17, 5), T(2026, 1, 20, 17, 50)
    assert max(fc.slots_needed(origin, target)) == origin
    with pytest.raises(ValueError):
        fc.build_features(lambda s: None, np.arange(1), origin, origin, frozenset())


def test_exported_trees_predict_exactly_what_scikit_learn_predicts(panel, exported):
    models, out = exported
    served = fc.load_model(out)
    test = sv.with_horizon(ft.build_features(panel, np.arange(1000, 1400).repeat(len(panel.carparks)),
                                             np.tile(np.arange(len(panel.carparks)), 400), 45), 45)
    X = test[list(fc.FEATURES)].to_numpy(dtype=np.float64)
    assert np.isnan(X).any(), "the check must cover missing inputs too"
    for q in fc.QUANTILES:
        np.testing.assert_allclose(served.trees[q].predict(X), models[q].predict(test[list(fc.FEATURES)]),
                                   rtol=0, atol=1e-12)
    lots = served.predict_lots(X, test["_now"].to_numpy(), test["_cap"].to_numpy())
    want = bt.predict_lots(models, test)
    ok = np.isfinite(test["_now"].to_numpy())
    for q in fc.QUANTILES:
        np.testing.assert_allclose(lots[q][ok], want[q][ok], rtol=0, atol=1e-9)


def test_artefact_records_what_the_backend_needs(panel, exported):
    _, out = exported
    meta = json.loads((out / "meta.json").read_text())
    assert meta["features"] == list(fc.FEATURES)
    assert meta["carparks"] == [str(c) for c in panel.carparks]
    assert "2026-02-17" in meta["holidays"]  # Chinese New Year
    assert meta["max_horizon_min"] == 120
    served = fc.load_model(out)
    assert served.carparks == tuple(meta["carparks"])
    assert dt.date(2026, 8, 9) in served.holidays


def test_backend_refuses_an_artefact_with_other_inputs(exported, tmp_path):
    _, out = exported
    meta = json.loads((out / "meta.json").read_text())
    meta["features"] = meta["features"][:-1]
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    (tmp_path / "model.npz").write_bytes((out / "model.npz").read_bytes())
    with pytest.raises(ValueError):
        fc.load_model(tmp_path)


def payload(ts="2026-01-05T10:00:36+08:00", carparks=None):
    return {"items": [{"timestamp": ts, "carpark_data": carparks}]}


def test_backend_cleans_a_snapshot_the_way_the_backtest_cleaned_its_history():
    slot = T(2026, 1, 5, 10, 0)
    cps = [
        {"carpark_number": "A", "update_datetime": "2026-01-05T09:59:36",
         "carpark_info": [{"lot_type": "C", "lots_available": "40", "total_lots": "100"},
                          {"lot_type": "Y", "lots_available": "5", "total_lots": "10"}]},
        # Frozen sensor: last updated more than an hour ago.
        {"carpark_number": "B", "update_datetime": "2026-01-05T08:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "12", "total_lots": "50"}]},
        # Listed twice: the fresher entry wins.
        {"carpark_number": "D", "update_datetime": "2026-01-05T09:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "1", "total_lots": "50"}]},
        {"carpark_number": "D", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "7", "total_lots": "50"}]},
        {"carpark_number": "E", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "NA", "total_lots": "50"}]},
        {"carpark_number": "Z", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "3", "total_lots": "0"}]},
        {"carpark_number": "NOT-MODELLED", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "3", "total_lots": "9"}]},
    ]
    index = {cp: i for i, cp in enumerate(["A", "B", "D", "E", "Z", "Q"])}
    got = fc.snapshot_from_feed(payload(carparks=cps), slot, index)

    rows = pd.DataFrame(bf.parse_snapshot(payload(carparks=cps), slot), columns=bf.COLUMNS)
    kept = ft.clean_snapshots(rows)
    want_free = np.full(len(index), np.nan, dtype=np.float32)
    want_total = want_free.copy()
    for r in kept.itertuples():
        if r.carpark in index:
            want_free[index[r.carpark]] = r.lots_available
            want_total[index[r.carpark]] = r.total_lots
    np.testing.assert_array_equal(got.free, want_free)
    np.testing.assert_array_equal(got.total, want_total)
    assert got.free[index["A"]] == 40 and got.free[index["D"]] == 7
    assert np.isnan(got.free[index["B"]]) and np.isnan(got.free[index["Q"]])


def test_backend_drops_a_snapshot_the_feed_served_late():
    late = payload(ts="2026-01-05T09:50:00+08:00", carparks=[
        {"carpark_number": "A", "update_datetime": "2026-01-05T09:49:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "40", "total_lots": "100"}]}])
    got = fc.snapshot_from_feed(late, T(2026, 1, 5, 10, 0), {"A": 0})
    assert np.isnan(got.free).all()
    assert fc.snapshot_from_feed({"items": []}, T(2026, 1, 5, 10, 0), {"A": 0}) is None


def test_synthetic_panel_trains_and_exports_end_to_end(tmp_path):
    panel = ft.panel_from_frame(synthetic_rows(days=21))
    train = sv.sample_training(panel, len(panel.times), (15, 30), rows_per_horizon=1_000)
    models = bt.fit_quantile_models(train, bt.ModelConfig(max_iter=20, min_samples_leaf=20))
    sv.export(models, list(fc.FEATURES), panel, tmp_path, {})
    served = fc.load_model(tmp_path)
    assert served.carparks == ("A1", "B2", "C3")
    assert (tmp_path / "model.npz").stat().st_size < 1_000_000
