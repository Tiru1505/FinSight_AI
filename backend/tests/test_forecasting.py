"""Leakage, alignment and contract tests for Phase 4. Synthetic bars only."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finsight.forecasting.baselines import BASELINES, HistoricalMean, Persistence
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.features import FeatureConfig, build_features, drop_warmup, feature_columns
from finsight.forecasting.metrics import evaluate, pinball
from finsight.forecasting.base import Forecast
from finsight.forecasting.splits import SplitConfig, chronological_split, walk_forward
from finsight.forecasting.targets import forward_log_return, make_dataset


def synthetic_bars(n: int = 700, seed: int = 7) -> pd.DataFrame:
    """Clearly synthetic geometric random walk with plausible OHLCV. Not market data."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2020-01-01", periods=n).date
    logret = rng.normal(0.0003, 0.015, n)
    close = 100 * np.exp(np.cumsum(logret))
    open_ = close * np.exp(rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    return pd.DataFrame({"session_date": dates, "open": open_, "high": high, "low": low,
                         "close": close, "adj_close": close * 0.98,
                         "volume": rng.integers(1e5, 1e6, n).astype(float),
                         "snapshot_id": 1})


# ---- features: causality -----------------------------------------------------

def test_features_at_t_do_not_change_when_future_changes():
    bars = synthetic_bars()
    t = 400
    base = build_features(bars)
    future_changed = bars.copy()
    cols = ["open", "high", "low", "close", "adj_close", "volume"]
    future_changed.loc[t + 1:, cols] = future_changed.loc[t + 1:, cols] * 3.7  # wild future
    changed = build_features(future_changed)
    pd.testing.assert_frame_equal(base.loc[:t], changed.loc[:t])


def test_features_are_deterministic():
    bars = synthetic_bars()
    pd.testing.assert_frame_equal(build_features(bars), build_features(bars))


def test_warmup_is_explicit_not_filled():
    feats = build_features(synthetic_bars())
    assert feats.iloc[0][feature_columns(feats)].isna().any()  # first row has warm-up NaNs
    kept, dropped = drop_warmup(feats)
    assert dropped > 0 and len(kept) + dropped == len(feats)
    assert kept[feature_columns(kept)].notna().all().all()


def test_unsorted_bars_rejected():
    with pytest.raises(ValueError):
        build_features(synthetic_bars().iloc[::-1])


def test_rsi_and_returns_match_hand_calculation():
    bars = synthetic_bars(80)
    f = build_features(bars)
    i = 30
    expected = np.log(bars["adj_close"].iloc[i] / bars["adj_close"].iloc[i - 5])
    assert f["logret_5"].iloc[i] == pytest.approx(expected)
    assert 0 <= f["rsi_14"].dropna().min() and f["rsi_14"].dropna().max() <= 100


def test_index_config_omits_volume():
    f = build_features(synthetic_bars(), FeatureConfig(use_volume=False))
    assert not any(c.startswith("volume") for c in f.columns)


# ---- target alignment ----------------------------------------------------------

@pytest.mark.parametrize("h", [1, 3])
def test_target_is_forward_log_return_over_h_sessions(h):
    bars = synthetic_bars(50)
    tgt = forward_log_return(bars, h)
    i = 10
    assert tgt["y"].iloc[i] == pytest.approx(np.log(bars["adj_close"].iloc[i + h] / bars["adj_close"].iloc[i]))
    assert tgt["target_date"].iloc[i] == bars["session_date"].iloc[i + h]
    assert tgt["y"].iloc[-h:].isna().all()  # no label without a future bar


def test_dataset_label_always_after_cutoff():
    bars = synthetic_bars()
    data = make_dataset(bars, build_features(bars), horizon=2)
    assert (pd.to_datetime(data["target_date"]) > pd.to_datetime(data["session_date"])).all()
    assert data["y"].notna().all()


# ---- splits --------------------------------------------------------------------

@pytest.mark.parametrize("h", [1, 5])
def test_chronological_split_has_no_overlap_and_purges_crossing_labels(h):
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0], horizon=h)
    s = chronological_split(data, SplitConfig())
    assert s.train["session_date"].max() < s.validation["session_date"].min()
    assert s.validation["session_date"].max() < s.test["session_date"].min()
    # purge: no training label is realised inside validation, none of validation inside test
    assert (pd.to_datetime(s.train["target_date"]) < pd.to_datetime(s.validation["session_date"].min())).all()
    assert (pd.to_datetime(s.validation["target_date"]) < pd.to_datetime(s.test["session_date"].min())).all()
    assert s.purged == 2 * h  # exactly the last h rows before each boundary


def test_split_never_shuffles():
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    s = chronological_split(data)
    for part in (s.train, s.validation, s.test):
        assert part["session_date"].is_monotonic_increasing


def test_embargo_drops_rows_after_boundary():
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    plain = chronological_split(data, SplitConfig())
    emb = chronological_split(data, SplitConfig(embargo=5))
    assert len(emb.validation) == len(plain.validation) - 5
    assert len(emb.test) == len(plain.test) - 5


def test_walk_forward_is_expanding_and_eval_follows_train():
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    prev_train, seen = 0, set()
    for _, tr, ev in walk_forward(data, n_folds=4, min_train=200):
        assert len(tr) > prev_train
        prev_train = len(tr)
        assert tr["session_date"].max() < ev["session_date"].min()
        assert (pd.to_datetime(tr["target_date"]) < pd.to_datetime(ev["session_date"].min())).all()
        dates = set(ev["session_date"])
        assert not dates & seen  # eval blocks don't overlap
        seen |= dates


# ---- baselines: fitted on train only -----------------------------------------------

def test_baselines_ignore_rows_they_are_not_fitted_on():
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    s = chronological_split(data)
    a = HistoricalMean().fit(s.train)
    poisoned = s.validation.copy()
    poisoned["y"] = 9.9  # a model peeking at validation labels would move
    b = HistoricalMean().fit(s.train)
    pa, pb = a.predict(s.validation), b.predict(poisoned)
    pd.testing.assert_series_equal(pa.point, pb.point)
    assert a.params()["center"] == pytest.approx(s.train["y"].mean())


def test_persistence_predicts_zero_return_with_train_quantiles():
    bars = synthetic_bars()
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    s = chronological_split(data)
    fc = Persistence().fit(s.train).predict(s.validation)
    assert (fc.point == 0).all()
    assert fc.quantiles[0.1].iloc[0] == pytest.approx(np.quantile(s.train["y"], 0.1))
    assert fc.quantiles[0.1].iloc[0] < fc.quantiles[0.9].iloc[0]


# ---- metrics -------------------------------------------------------------------------

def test_metrics_on_known_values():
    y = pd.Series([0.01, -0.02, 0.03, 0.0])
    fc = Forecast(session_date=pd.Series(range(4)), point=pd.Series([0.02, -0.01, -0.01, 0.0]),
                  quantiles={0.1: pd.Series([-0.05] * 4), 0.9: pd.Series([0.02] * 4)})
    m = evaluate(y, fc)
    assert m["mae"] == pytest.approx((0.01 + 0.01 + 0.04 + 0) / 4)
    assert m["rmse"] == pytest.approx(np.sqrt((1e-4 + 1e-4 + 16e-4 + 0) / 4))
    assert m["directional_n"] == 3 and m["directional_accuracy"] == pytest.approx(2 / 3)
    assert m["coverage_80"] == pytest.approx(3 / 4)  # 0.03 is above q90


def test_persistence_direction_is_undefined_not_zero():
    y = pd.Series([0.01, -0.01])
    fc = Forecast(session_date=pd.Series(range(2)), point=pd.Series([0.0, 0.0]))
    assert evaluate(y, fc)["directional_accuracy"] is None


def test_pinball_loss():
    assert pinball(np.array([1.0]), np.array([0.0]), 0.9) == pytest.approx(0.9)
    assert pinball(np.array([0.0]), np.array([1.0]), 0.9) == pytest.approx(0.1)


# ---- end-to-end protocol ----------------------------------------------------------

def test_test_segment_sealed_by_default():
    res = evaluate_models(synthetic_bars(), BASELINES)
    assert not res.test_evaluated
    for run in res.runs:
        assert run.metrics["test"] is None
        assert "test" not in set(run.predictions["segment"])


def test_all_models_scored_on_identical_rows():
    res = evaluate_models(synthetic_bars(), BASELINES, evaluate_test=True)
    keys = [set(zip(r.predictions["segment"], r.predictions["session_date"])) for r in res.runs]
    assert all(k == keys[0] for k in keys)
    for run in res.runs:
        assert run.metrics["test"]["n"] > 0
        assert len(run.metrics["walk_forward"]["folds"]) == 5


def test_evaluation_is_reproducible():
    a = evaluate_models(synthetic_bars(), BASELINES)
    b = evaluate_models(synthetic_bars(), BASELINES)
    for ra, rb in zip(a.runs, b.runs):
        assert ra.metrics == rb.metrics
        pd.testing.assert_frame_equal(ra.predictions, rb.predictions)
