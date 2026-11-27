"""Phase 8: trading environment invariants, no look-ahead, parity with the backtester, PPO seeding."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finsight.backtesting.engine import COSTS, BacktestConfig, run_backtest
from finsight.rl.data import build_periods
from finsight.rl.env import BUY, HOLD, SELL, EnvData, TradingEnv
from finsight.rl.train import PPOConfig, policy_weights, train_seed


def env_data(n=300, seed=0, divs=True):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2020-01-01", periods=n).date
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    open_ = close * np.exp(rng.normal(0, 0.004, n))
    div = np.where((rng.random(n) < 0.02) & divs, 0.4, 0.0)
    obs = rng.normal(size=(n, 4)).astype(np.float32)
    return EnvData(np.array(days), open_, close, div, obs)


def test_gymnasium_and_sb3_env_checks_pass():
    from stable_baselines3.common.env_checker import check_env
    check_env(TradingEnv(env_data(), COSTS["usa"]), warn=True)


def test_buy_fills_at_next_open_not_current_close():
    d = env_data(divs=False)
    env = TradingEnv(d, COSTS["usa"], BacktestConfig(initial_capital=1000), episode_length=None)
    env.reset(options={"start": 0})
    _, _, _, _, info = env.step(BUY)
    fill = d.open[1] * (1 + COSTS["usa"].slippage_bps / 1e4)
    assert env.shares == pytest.approx(1000 / (fill * (1 + COSTS["usa"].buy_fee_bps / 1e4)))
    assert info["date"] == str(d.dates[1])


def test_observation_never_contains_future_information():
    d = env_data()
    env = TradingEnv(d, COSTS["usa"], episode_length=None)
    o1, _ = env.reset(options={"start": 10})
    d2 = EnvData(d.dates, d.open.copy(), d.close.copy(), d.dividends, d.obs.copy())
    d2.open[11:] *= 5
    d2.close[11:] *= 5
    d2.obs[11:] += 100  # future features are wildly different
    o2, _ = TradingEnv(d2, COSTS["usa"], episode_length=None).reset(options={"start": 10})
    np.testing.assert_array_equal(o1, o2)


def test_parity_with_backtest_engine():
    """Same actions -> same equity path and costs as the backtester (shared execution code)."""
    d = env_data(seed=3)
    cfg = BacktestConfig(initial_capital=10_000)
    rng = np.random.default_rng(7)
    actions = rng.integers(0, 3, len(d.dates) - 1)
    env = TradingEnv(d, COSTS["india"], cfg, episode_length=None)
    env.reset(options={"start": 0})
    eq, costs = [], 0.0
    for a in actions:
        _, _, _, _, info = env.step(int(a))
        eq.append(info["equity"])
        costs += info["cost"]
    targets = [1.0 if a == BUY else 0.0 if a == SELL else np.nan for a in actions] + [np.nan]
    bars = pd.DataFrame({"session_date": d.dates, "open": d.open, "close": d.close, "dividends": d.dividends})
    res = run_backtest(bars, pd.Series(targets, index=pd.Index(d.dates, name="session_date")), COSTS["india"], cfg)
    np.testing.assert_allclose(eq, res.points["equity"].iloc[1:].to_numpy(), rtol=1e-12)
    assert costs == pytest.approx(res.costs_paid)


def test_rewards_sum_to_log_total_return():
    d = env_data(seed=5)
    env = TradingEnv(d, COSTS["usa"], episode_length=None)
    env.reset(options={"start": 0})
    total, done = 0.0, False
    rng = np.random.default_rng(1)
    while not done:
        _, r, done, _, info = env.step(int(rng.integers(0, 3)))
        total += r
    assert total == pytest.approx(100 * np.log(info["equity"] / 1_000_000))


def test_invariants_under_random_actions():
    d = env_data(seed=9)
    env = TradingEnv(d, COSTS["india"], episode_length=None)
    env.reset(options={"start": 0})
    rng = np.random.default_rng(2)
    done = False
    while not done:
        _, _, done, _, info = env.step(int(rng.integers(0, 3)))
        assert env.cash >= -1e-6 and -1e-9 <= info["weight"] <= 1 + 1e-9


def test_hold_never_trades():
    d = env_data()
    env = TradingEnv(d, COSTS["usa"], episode_length=None)
    env.reset(options={"start": 0})
    for _ in range(20):
        _, _, _, _, info = env.step(HOLD)
        assert info["trade_shares"] == 0 and env.shares == 0


def test_random_episode_starts_are_seeded():
    d = env_data()
    a = TradingEnv(d, COSTS["usa"], episode_length=50)
    b = TradingEnv(d, COSTS["usa"], episode_length=50)
    assert a.reset(seed=42)[1]["date"] == b.reset(seed=42)[1]["date"]
    a.reset(seed=42)
    assert a.end - a.t == 50


# ---- data periods --------------------------------------------------------------------------

def test_periods_split_and_scaler_use_train_only():
    rng = np.random.default_rng(0)
    days = pd.bdate_range("2015-01-01", periods=1500).date

    def bars(start):
        c = start * np.exp(np.cumsum(rng.normal(0, 0.01, len(days))))
        return pd.DataFrame({"session_date": days, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                             "adj_close": c, "volume": 1e6, "dividends": 0.0, "snapshot_id": 1})

    data = {"AAPL": bars(100), "^GSPC": bars(4000), "^NSEI": bars(20000)}
    vstart, tstart = date(2019, 1, 2), date(2020, 1, 2)
    p = build_periods("AAPL", data, vstart, tstart)
    assert max(p.train.dates) < vstart <= min(p.validation.dates) and max(p.validation.dates) < tstart
    col = p.feature_cols[0]
    assert abs(float(p.train.obs[:, 0].mean())) < 1e-6  # standardised on train only
    assert "foreign_logret_1" in p.feature_cols and "mkt_logret_1" in p.feature_cols
    assert np.isfinite(p.validation.obs).all() and col


# ---- PPO is reproducible by seed --------------------------------------------------------------

def test_ppo_same_seed_same_policy():
    from finsight.rl.data import SymbolPeriods
    from finsight.forecasting.preprocess import StandardScaler
    d = env_data(n=400, seed=4)
    val = env_data(n=120, seed=6)
    vb = pd.DataFrame({"session_date": val.dates, "open": val.open, "close": val.close, "adj_close": val.close,
                       "dividends": val.dividends})
    p = SymbolPeriods("X", "usa", ["a", "b", "c", "d"], StandardScaler(["a"], np.zeros(1), np.ones(1)), d, val, vb, {})
    cfg = PPOConfig(timesteps=256, n_steps=128, batch_size=64, n_epochs=2, episode_length=100)
    bt = BacktestConfig()
    m1, _ = train_seed(p, 7, cfg, bt)
    m2, _ = train_seed(p, 7, cfg, bt)
    w1, _ = policy_weights(m1, p, bt)
    w2, _ = policy_weights(m2, p, bt)
    pd.testing.assert_series_equal(w1, w2)
    assert np.isnan(w1.iloc[-1])  # the last session's decision is never executed
