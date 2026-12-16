"""Walk-forward split (no look-ahead), scoring, and an end-to-end run."""

import numpy as np
import pandas as pd
import pytest

from forecast import backtest as bt
from forecast import features as ft

from .conftest import FIXTURES, synthetic_rows


@pytest.fixture(scope="module")
def long_panel():
    # Ten weeks from mid-January, so several monthly folds exist.
    return ft.panel_from_frame(synthetic_rows(start="2026-01-12", days=70, seed=3))


@pytest.mark.parametrize("horizon", [30, 60])
def test_folds_train_only_on_truth_known_before_the_test_month(long_panel, horizon):
    h = long_panel.steps(horizon)
    folds = bt.monthly_folds(long_panel.times, h, min_train_days=14)
    assert [f.name for f in folds] == ["2026-02", "2026-03"]
    for f in folds:
        assert long_panel.times[f.test_start] == pd.Timestamp(f.name + "-01")
        # Latest training target (origin + horizon) is strictly before the test month.
        assert (f.train_origin_end - 1) + h < f.test_start
        test = f.test_origins(h)
        assert test.min() == f.test_start and test.max() + h < f.test_end
    # Folds walk forward: each later fold trains on more, never on its own month.
    assert folds[1].train_origin_end > folds[0].test_start


def test_training_sample_never_reaches_into_the_test_month(long_panel):
    h = long_panel.steps(60)
    fold = bt.monthly_folds(long_panel.times, h, min_train_days=14)[0]
    cfg = bt.ModelConfig(train_rows=5000)
    train = bt.sample_training(long_panel, fold, 60, cfg, np.random.default_rng(0))
    assert len(train) == 5000
    assert train["_ti"].max() < fold.train_origin_end
    assert train["_target_ti"].max() < fold.test_start
    assert np.isfinite(train["_y"]).all()


def test_first_fold_waits_for_enough_history(long_panel):
    folds = bt.monthly_folds(long_panel.times, 4, min_train_days=42)
    assert [f.name for f in folds] == ["2026-03"]


def test_score_counts_surprises_warnings_and_coverage():
    actual = np.array([1.0, 2.0, 30.0, 0.0, 8.0])
    now = np.array([20.0, 15.0, 40.0, 5.0, 12.0])
    forecasts = {"a": np.array([4.0, 9.0, 3.0, 0.0, 12.0])}
    lo, hi = np.array([0.0, 3.0, 25.0, 0.0, 0.0]), np.array([5.0, 9.0, 35.0, 1.0, 7.0])
    s = bt.score(actual, now, forecasts, (lo, hi))
    # Surprises: rows 0 and 1 (10+ now, 2 or fewer on arrival). Row 3 started low.
    assert s["surprises"] == 2 and s["plenty_now"] == 4
    assert s["caught:a"] == 1 and s["warnings:a"] == 2 and s["true_warnings:a"] == 1
    assert s["inside_80"] == 3 and s["below_p10"] == 1 and s["above_p90"] == 1
    assert s["caught:gbm_p10"] == 1 and s["warnings:gbm_p10"] == 2
    r = bt.summarise(s, days=1)
    assert r["mae:a"] == pytest.approx((3 + 7 + 27 + 0 + 4) / 5)
    assert r["catch_rate:a"] == 0.5 and r["warning_precision:a"] == 0.5
    assert r["coverage_80"] == pytest.approx(0.6)


def test_predicted_quantiles_never_cross_and_stay_within_capacity():
    class Const:
        def __init__(self, v):
            self.v = v

        def predict(self, X):
            return np.full(len(X), self.v)

    frame = pd.DataFrame({"x": [0.0, 0.0], "_now": [10.0, 95.0], "_cap": [100.0, 100.0]})
    q = bt.predict_lots({0.1: Const(0.2), 0.5: Const(-0.5), 0.9: Const(0.1)}, frame)
    assert (q[0.1] <= q[0.5]).all() and (q[0.5] <= q[0.9]).all()
    assert q[0.1].min() >= 0 and q[0.9].max() <= 100


def test_end_to_end_on_synthetic_history(long_panel):
    cfg = bt.ModelConfig(train_rows=20_000, max_iter=30)
    res = bt.run_backtest(long_panel, (30, 60), cfg, min_train_days=14, log=lambda *_: None)
    for horizon in ("30", "60"):
        r = res["horizons"][horizon]
        assert [f["fold"] for f in r["folds"]] == ["2026-02", "2026-03"]
        s = r["slices"]["all"]
        assert s["n"] > 0 and 0 <= s["coverage_80"] <= 1
        # The synthetic series has a strong daily rhythm: the model must beat "same as now".
        assert s["mae:gbm"] < s["mae:same_as_now"]
        # Chinese New Year (17 and 18 Feb) falls in the February fold.
        assert any("Chinese New Year" in h for h in r["folds"][0]["holidays"])
    assert "| Model (median) |" in bt.markdown_report(res)


def test_end_to_end_on_real_sample():
    """Six weeks of real 15-minute history for 12 carparks (see docs/forecast-backtest.md)."""
    panel = ft.select_carparks(ft.load_panel(FIXTURES / "sample_history.parquet"))
    assert len(panel.carparks) == 12 and panel.step_minutes == 15
    cfg = bt.ModelConfig(train_rows=20_000, max_iter=30)
    res = bt.run_backtest(panel, (30, 60), cfg, min_train_days=14, log=lambda *_: None)
    for horizon in ("30", "60"):
        s = res["horizons"][horizon]["slices"]["all"]
        assert s["n"] > 0 and np.isfinite(s["mae:gbm"])
