"""Phase 7: deterministic backtest accounting, execution timing and no-look-ahead tests."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finsight.backtesting.engine import COSTS, BacktestConfig, CostModel, run_backtest
from finsight.backtesting.metrics import performance
from finsight.backtesting.strategies import (STRATEGIES, StrategyParams, model_bands, sma_trend,
                                             vol_target_model, vol_target_realized)

FREE = CostModel(0.0, 0.0, 0.0)
D = [date(2024, 1, d) for d in (1, 2, 3, 4, 5)]


def bars(opens, closes, divs=None):
    n = len(opens)
    return pd.DataFrame({"session_date": D[:n], "open": opens, "close": closes, "adj_close": closes,
                         "dividends": divs or [0.0] * n})


def w(*vals):
    return pd.Series(vals, index=pd.Index(D[:len(vals)], name="session_date"), dtype=float)


# ---- execution timing ---------------------------------------------------------------------

def test_signal_at_close_fills_at_next_open():
    b = bars([10, 20, 30], [11, 21, 31])
    res = run_backtest(b, w(1.0, np.nan, np.nan), FREE, BacktestConfig(initial_capital=1000))
    p = res.points
    assert p["shares"].iloc[0] == 0  # nothing happens on the signal day
    assert p["shares"].iloc[1] == pytest.approx(1000 / 20)  # bought at day 2 OPEN, not day 1 close
    assert p["equity"].iloc[1] == pytest.approx(50 * 21)
    assert res.trades == 1


def test_last_signal_is_never_executed():
    b = bars([10, 10, 10], [10, 10, 10])
    res = run_backtest(b, w(0.0, 0.0, 1.0), FREE, BacktestConfig(initial_capital=1000))
    assert res.trades == 0 and (res.points["shares"] == 0).all()


def test_fees_and_slippage_exact():
    costs = CostModel(buy_fee_bps=10, sell_fee_bps=20, slippage_bps=50)
    b = bars([100, 100, 100, 100], [100, 100, 100, 100])
    res = run_backtest(b, w(1.0, np.nan, 0.0, np.nan), costs, BacktestConfig(initial_capital=10_000))
    buy_px = 100 * 1.005
    qty = 10_000 / (buy_px * 1.001)  # cash-limited: price plus fee must fit in cash
    p = res.points
    assert p["shares"].iloc[1] == pytest.approx(qty)
    assert p["cash"].iloc[1] == pytest.approx(0, abs=1e-6)
    sell_px = 100 * 0.995
    expected_cash = qty * sell_px * (1 - 0.002)
    assert p["cash"].iloc[3] == pytest.approx(expected_cash)
    assert p["shares"].iloc[3] == pytest.approx(0)
    lost = 10_000 - expected_cash
    assert res.costs_paid == pytest.approx(lost)  # every rupee/dollar lost is accounted for as cost


def test_dividend_credited_as_cash_on_ex_date():
    b = bars([10, 10, 10, 10], [10, 10, 10, 10], divs=[0, 0, 0.5, 0])
    res = run_backtest(b, w(1.0, np.nan, np.nan, np.nan), FREE, BacktestConfig(initial_capital=1000))
    p = res.points
    assert p["dividend_cash"].iloc[2] == pytest.approx(100 * 0.5)
    assert p["equity"].iloc[2] == pytest.approx(1050)
    assert res.dividends_received == pytest.approx(50)


def test_rebalance_band_skips_small_changes():
    b = bars([10] * 5, [10] * 5)
    res = run_backtest(b, w(0.5, 0.52, 0.53, 0.40, np.nan), FREE,
                       BacktestConfig(initial_capital=1000, rebalance_band=0.05))
    assert res.trades == 2  # 0 -> 0.5, then 0.5 -> 0.40; the +0.02/+0.03 nudges are skipped


def test_integer_shares():
    b = bars([30, 30, 30], [30, 30, 30])
    res = run_backtest(b, w(1.0, np.nan, np.nan), FREE, BacktestConfig(initial_capital=1000, fractional_shares=False))
    assert res.points["shares"].iloc[1] == 33


# ---- invariants under random signals -----------------------------------------------------------

def test_invariants_hold_for_random_signals():
    rng = np.random.default_rng(5)
    n = 300
    days = pd.bdate_range("2020-01-01", periods=n).date
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    b = pd.DataFrame({"session_date": days, "open": close * np.exp(rng.normal(0, 0.005, n)), "close": close,
                      "adj_close": close, "dividends": np.where(rng.random(n) < 0.02, 0.5, 0.0)})
    weights = pd.Series(rng.uniform(-0.5, 1.5, n), index=pd.Index(days, name="session_date"))  # out of range on purpose
    res = run_backtest(b, weights, COSTS["india"], BacktestConfig(initial_capital=1e6, rebalance_band=0.0))
    p = res.points
    assert (p["cash"] >= -1e-6).all()
    assert (p["weight"] <= 1 + 1e-9).all() and (p["weight"] >= -1e-9).all()
    np.testing.assert_allclose(p["equity"], p["cash"] + p["shares"] * p["close"])
    assert res.costs_paid > 0


def test_buy_and_hold_equals_price_return_minus_entry_cost():
    b = bars([100, 100, 110, 121], [100, 105, 115, 125])
    res = run_backtest(b, w(1.0, np.nan, np.nan, np.nan), FREE, BacktestConfig(initial_capital=1000))
    assert res.points["equity"].iloc[-1] == pytest.approx(1000 / 100 * 125)


# ---- strategies never look ahead -------------------------------------------------------------

def _long_bars(n=400, seed=1):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2019-01-01", periods=n).date
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    return pd.DataFrame({"session_date": days, "open": close, "close": close, "adj_close": close, "dividends": 0.0})


@pytest.mark.parametrize("fn", [sma_trend, vol_target_realized])
def test_rule_strategies_ignore_future_prices(fn):
    b = _long_bars()
    period = b["session_date"].iloc[250:].tolist()
    t = 320
    altered = b.copy()
    altered.loc[t + 1:, ["close", "adj_close", "open"]] *= 4
    a1 = fn(b, period).loc[:b["session_date"].iloc[t]]
    a2 = fn(altered, period).loc[:b["session_date"].iloc[t]]
    pd.testing.assert_series_equal(a1, a2)


def test_model_bands_use_only_realised_outcomes():
    rng = np.random.default_rng(2)
    n = 200
    days = pd.bdate_range("2023-01-02", periods=n).date
    val = pd.DataFrame({"session_date": days, "y_true": rng.normal(0, 0.01, n), "y_pred": 0.0,
                        "q10": -0.012, "q90": 0.012})
    cal = pd.DataFrame({"y_true": rng.normal(0, 0.01, 300), "q10": -0.012, "q90": 0.012})
    a = model_bands(val, cal)
    val2 = val.copy()
    val2.loc[150:, "y_true"] = 0.5  # huge future outcomes
    b2 = model_bands(val2, cal)
    # band for cutoff t depends on outcomes up to t-1 only, so rows <= 150 are identical
    pd.testing.assert_frame_equal(a.iloc[:151], b2.iloc[:151])


def test_vol_target_scales_down_when_band_is_wide():
    days = pd.bdate_range("2023-01-02", periods=3).date
    bands = pd.DataFrame({"session_date": days, "lo": [-0.005, -0.02, -0.05], "hi": [0.005, 0.02, 0.05],
                          "y_pred": 0.0})
    wts = vol_target_model(None, list(days), bands=bands, params=StrategyParams(target_vol=0.15))
    assert wts.iloc[0] == 1.0 and wts.iloc[1] > wts.iloc[2] > 0  # capped at 1, then decreasing


def test_all_strategies_registered():
    assert set(STRATEGIES) == {"cash", "buy_and_hold", "sma_trend", "vol_target_realized", "vol_target_model",
                               "model_direction"}


# ---- metrics ------------------------------------------------------------------------------

def test_performance_metrics_known_curve():
    pts = pd.DataFrame({"session_date": D[:4], "equity": [100.0, 110.0, 99.0, 121.0], "open": 1.0,
                        "weight": [0, 1, 1, 1], "trade_shares": [0, 1, 0, 0]})
    pts["drawdown"] = pts["equity"] / pts["equity"].cummax() - 1
    m = performance(pts, costs_paid=1.0, trades=1, dividends=0.0, initial_capital=100.0)
    assert m["total_return"] == pytest.approx(0.21)
    assert m["max_drawdown"] == pytest.approx(99 / 110 - 1)
    assert m["avg_exposure"] == pytest.approx(0.75)
    assert m["assumptions"]["risk_free_rate"] == 0.0


def test_india_costs_exceed_us_costs():
    assert COSTS["india"].buy_fee_bps > COSTS["usa"].buy_fee_bps
    assert "illustrative" in COSTS["india"].note


def test_sharpe_standard_error_reported():
    rng = np.random.default_rng(0)
    eq = 100 * np.cumprod(1 + rng.normal(0.0005, 0.01, 756))
    pts = pd.DataFrame({"session_date": pd.bdate_range("2021-01-01", periods=756).date, "equity": eq,
                        "open": 1.0, "weight": 1.0, "trade_shares": 0.0})
    pts["drawdown"] = pts["equity"] / pts["equity"].cummax() - 1
    m = performance(pts, 0.0, 0, 0.0, 100.0)
    assert 0.5 < m["sharpe_se"] < 0.8  # ~3 years of daily data
