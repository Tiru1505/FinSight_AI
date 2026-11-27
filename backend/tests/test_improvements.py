"""Phase 5b: significance tests, conformal calibration, market context, shared boundaries,
pooled model. Synthetic data only."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finsight.forecasting.base import Forecast
from finsight.forecasting.evaluate import SymbolInput, evaluate_universe
from finsight.forecasting.features import (FEATURE_VERSION_V2, FeatureConfig, MarketContext, build_features_v2,
                                           drop_warmup)
from finsight.forecasting.metrics import (block_bootstrap_ci, compare_to_reference, conformalize,
                                          diebold_mariano, interval_metrics)
from finsight.forecasting.registry import model_factories
from finsight.forecasting.xgb import PooledXGBoost
from test_forecasting import synthetic_bars

RNG = np.random.default_rng(11)


# ---- significance -----------------------------------------------------------------------

def test_dm_identical_forecasts_have_no_difference():
    y = RNG.normal(0, 0.01, 300)
    p = np.zeros(300)
    r = diebold_mariano(y, p, p)
    assert r["dm_stat"] == 0.0 and r["p_value"] == 1.0


def test_dm_detects_a_clearly_better_model():
    y = RNG.normal(0, 0.01, 500)
    good = y + RNG.normal(0, 0.002, 500)
    bad = np.zeros(500)
    r = diebold_mariano(y, good, bad)
    assert r["mean_loss_diff"] < 0 and r["p_value"] < 0.001
    assert compare_to_reference(y, good, bad)["verdict"] == "better"


def test_dm_noise_is_not_significant():
    y = RNG.normal(0, 0.01, 400)
    a = np.full(400, 0.0001)
    b = np.full(400, -0.0001)
    assert compare_to_reference(y, a, b)["verdict"] == "no significant difference"


def test_bootstrap_ci_brackets_the_estimate_and_is_seeded():
    y = RNG.normal(0, 0.01, 300)
    a, b = y * 0.5, np.zeros(300)
    c1, c2 = block_bootstrap_ci(y, a, b), block_bootstrap_ci(y, a, b)
    assert c1 == c2
    assert c1["ci_low"] <= c1["rel_mae_change"] <= c1["ci_high"] < 0


# ---- conformal -----------------------------------------------------------------------------

def test_conformal_fixes_too_narrow_intervals_on_new_data():
    y_cal, y_new = RNG.normal(0, 1, 2000), RNG.normal(0, 1, 5000)
    lo, hi = -0.5, 0.5  # covers ~38%, far below 80%
    c = conformalize(y_cal, np.full(2000, lo), np.full(2000, hi), 0.8)
    assert c > 0
    cov = interval_metrics(y_new, np.full(5000, lo - c), np.full(5000, hi + c))["coverage_80"]
    assert 0.77 < cov < 0.84


def test_conformal_narrows_too_wide_intervals():
    y = RNG.normal(0, 1, 2000)
    c = conformalize(y, np.full(2000, -4.0), np.full(2000, 4.0), 0.8)
    assert c < 0  # negative correction shrinks the band


def test_calibration_never_uses_validation_rows():
    """Poisoning validation labels must not change the conformal correction."""
    bars = synthetic_bars(900)
    a = evaluate_universe({"X": SymbolInput(bars)}, model_factories(["historical_mean"]))["X"]
    poisoned = bars.copy()
    vstart = pd.Timestamp(a.boundaries["validation_start"]).date()
    mask = poisoned["session_date"] > vstart
    poisoned.loc[mask, ["open", "high", "low", "close", "adj_close"]] *= 1.5
    b = evaluate_universe({"X": SymbolInput(poisoned)}, model_factories(["historical_mean"]))["X"]
    ca = a.runs[0].metrics["validation"]["conformal"]["correction_bps"]
    cb = b.runs[0].metrics["validation"]["conformal"]["correction_bps"]
    assert ca == pytest.approx(cb)


# ---- market context (features-v2) ----------------------------------------------------------

def _bars(dates, start=100.0, seed=0):
    rng = np.random.default_rng(seed)
    close = start * np.exp(np.cumsum(rng.normal(0, 0.01, len(dates))))
    return pd.DataFrame({"session_date": dates, "open": close * 0.999, "high": close * 1.01,
                         "low": close * 0.99, "close": close, "adj_close": close,
                         "volume": 1e6, "snapshot_id": 1})


def test_foreign_session_must_close_before_own_close():
    days = list(pd.bdate_range("2024-01-01", periods=120).date)
    india = _bars(days, seed=1)
    us_index = _bars(days, start=5000, seed=2)
    ctx_in = MarketContext(own_index=_bars(days, start=20000, seed=3), foreign_index=us_index,
                           own_tz="Asia/Kolkata", own_close="15:30", foreign_tz="America/New_York",
                           foreign_close="16:00")
    f = build_features_v2(india, FeatureConfig(), ctx_in)
    us_r1 = np.log(us_index["adj_close"]).diff()
    i = 60
    # US session of the SAME date closes after India's close, so India sees the previous US session.
    assert f["foreign_logret_1"].iloc[i] == pytest.approx(us_r1.iloc[i - 1])

    ctx_us = MarketContext(own_index=us_index, foreign_index=india, own_tz="America/New_York",
                           own_close="16:00", foreign_tz="Asia/Kolkata", foreign_close="15:30")
    g = build_features_v2(us_index, FeatureConfig(), ctx_us)
    in_r1 = np.log(india["adj_close"]).diff()
    # India's same-date session closed (10:00 UTC) before the US close (21:00 UTC): usable.
    assert g["foreign_logret_1"].iloc[i] == pytest.approx(in_r1.iloc[i])


def test_context_features_ignore_future_bars():
    days = list(pd.bdate_range("2024-01-01", periods=150).date)
    own, idx, foreign = _bars(days, seed=4), _bars(days, 900, seed=5), _bars(days, 4000, seed=6)
    mk = lambda o, i, fo: build_features_v2(o, FeatureConfig(), MarketContext(i, fo, "Asia/Kolkata", "15:30",
                                                                              "America/New_York", "16:00"))
    base = mk(own, idx, foreign)
    t = 100
    idx2, foreign2 = idx.copy(), foreign.copy()
    idx2.loc[t + 1:, ["close", "adj_close"]] *= 3
    foreign2.loc[t:, ["close", "adj_close"]] *= 3  # US session t closes after India close t
    changed = mk(own, idx2, foreign2)
    pd.testing.assert_frame_equal(base.loc[:t], changed.loc[:t])


def test_missing_index_session_leaves_nan_and_row_is_dropped():
    days = list(pd.bdate_range("2024-01-01", periods=120).date)
    idx = _bars(days, 900, seed=7).drop(index=90)  # the index has no bar that day
    f = build_features_v2(_bars(days, seed=8), FeatureConfig(),
                          MarketContext(idx, None, "Asia/Kolkata", "15:30", "America/New_York", "16:00"))
    assert np.isnan(f["mkt_logret_1"].iloc[90])
    kept, _ = drop_warmup(f)
    assert days[90] not in set(kept["session_date"])


def test_gap_feature_definition():
    bars = _bars(list(pd.bdate_range("2024-01-01", periods=80).date), seed=9)
    f = build_features_v2(bars, FeatureConfig(), MarketContext(None, None, "UTC", "16:00", "UTC", "16:00"))
    assert f["gap_1"].iloc[30] == pytest.approx(np.log(bars["open"].iloc[30] / bars["close"].iloc[29]))


# ---- shared boundaries and pooled model ----------------------------------------------------

def _universe():
    return {"A": SymbolInput(synthetic_bars(800, seed=1)),
            "B": SymbolInput(synthetic_bars(780, seed=2), is_india=True),
            "I": SymbolInput(synthetic_bars(800, seed=3), FeatureConfig(use_volume=False), is_index=True)}


def test_boundaries_are_shared_and_subset_reruns_match():
    full = evaluate_universe(_universe(), model_factories(["historical_mean"]))
    import json
    assert len({json.dumps(r.boundaries, sort_keys=True) for r in full.values()}) == 1
    one = evaluate_universe(_universe(), model_factories(["historical_mean"]), only={"B"})
    assert set(one) == {"B"}
    assert one["B"].boundaries == full["B"].boundaries
    assert one["B"].runs[0].metrics["validation"] == full["B"].runs[0].metrics["validation"]


def test_pooled_training_never_sees_rows_at_or_after_any_eval_start():
    seen = []

    class Spy:
        name, version, pooled = "spy", "1", True

        def fit(self, train, history=None):
            seen.append((train["session_date"].max(), train["target_date"].max(), set(train.columns)))
            self.m = float(train["y"].mean())
            return self

        def predict(self, rows, history=None):
            return Forecast(rows["session_date"], pd.Series(self.m, index=rows.index))

        def params(self):
            return {}

    res = evaluate_universe(_universe(), {"spy": Spy})
    b = res["A"].boundaries
    starts = [pd.Timestamp(d).date() for d in b["fold_starts"]] + [pd.Timestamp(b["validation_start"]).date()]
    for (max_date, max_target, cols), start in zip(seen, starts):
        assert max_date < start and max_target < start  # purged across every symbol
        assert {"is_index", "is_india", "symbol"} <= cols
    # common feature set: the index has no volume feature, so nobody gets it in the pooled model
    assert not any(c.startswith("volume") for c in seen[0][2])
    assert {r.runs[0].model_name for r in res.values()} == {"spy"}


def test_pooled_xgboost_scales_by_volatility_and_runs_end_to_end():
    res = evaluate_universe(_universe(), model_factories(["historical_mean", "xgboost_pooled"]))
    for r in res.values():
        run = next(x for x in r.runs if x.model_name == "xgboost_pooled")
        v = run.metrics["validation"]
        assert v["n"] > 0 and "vs_reference" in v and "conformal" in v
        assert run.params["pooled_symbols"] == ["A", "B", "I"]
        assert "target_scaling" in run.params
        pr = run.predictions
        assert (pr["q10"] <= pr["q90"]).all()


def test_pooled_xgb_prediction_inverse_scaling():
    days = list(pd.bdate_range("2020-01-01", periods=400).date)
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"session_date": days, "target_date": days[1:] + [date(2030, 1, 1)],
                       "y": rng.normal(0, 0.01, 400), "vol_20": rng.uniform(0.005, 0.03, 400),
                       "f1": rng.normal(size=400)})
    m = PooledXGBoost().fit(df)
    fc = m.predict(df.iloc[-50:])
    raw = super(PooledXGBoost, m).predict(df.iloc[-50:])
    np.testing.assert_allclose(fc.point.to_numpy(), raw.point.to_numpy() * df["vol_20"].iloc[-50:].to_numpy())


def test_reference_comparison_present_for_non_reference_models():
    res = evaluate_universe({"A": SymbolInput(synthetic_bars(800))}, model_factories(["historical_mean", "persistence"]))
    runs = {r.model_name: r for r in res["A"].runs}
    assert "vs_reference" not in runs["historical_mean"].metrics["validation"]
    assert runs["persistence"].metrics["validation"]["vs_reference"]["reference"] == "historical_mean"
    assert FEATURE_VERSION_V2 == "features-v2"


def test_adaptive_conformal_recovers_coverage_after_a_regime_shift():
    from finsight.forecasting.metrics import adaptive_conformal
    cal_y = RNG.normal(0, 1, 1000)
    cal_scores = np.maximum(-1.28 - cal_y, cal_y - 1.28)  # well-calibrated in the calm regime
    y = RNG.normal(0, 2.5, 3000)  # volatility jumps: static band now covers far less than 80%
    lo, hi = np.full(3000, -1.28), np.full(3000, 1.28)
    static_c = conformalize(cal_y, np.full(1000, -1.28), np.full(1000, 1.28))
    static = interval_metrics(y, lo - static_c, hi + static_c)["coverage_80"]
    adaptive = adaptive_conformal(cal_scores, y, lo, hi, 0.8)["coverage_80"]
    assert static < 0.5 and adaptive > 0.75


def test_adaptive_conformal_uses_only_past_labels():
    from finsight.forecasting.metrics import adaptive_conformal
    y = RNG.normal(0, 1, 200)
    lo, hi = np.full(200, -1.0), np.full(200, 1.0)
    cal = np.abs(RNG.normal(0, 1, 100))
    base = adaptive_conformal(cal, y, lo, hi)
    y2 = y.copy()
    y2[-1] = 50.0  # changing the last label can only change the last step's hit, not earlier bands
    alt = adaptive_conformal(cal, y2, lo, hi)
    assert abs(base["coverage_80"] - alt["coverage_80"]) <= 1 / 200 + 1e-12
