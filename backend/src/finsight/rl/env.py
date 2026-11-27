"""Gymnasium trading environment for one instrument (paper trading only).

Timing matches the backtester exactly (it calls the same execution functions):
- At step t the agent observes information known at the CLOSE of session t and acts.
- The order executes at the OPEN of session t+1 (slippage + fees + cash limit + rebalance
  band), dividends are credited at the t+1 close, and the portfolio is marked at the t+1 close.
- Reward = 100 x log(equity_{t+1} / equity_t), net of costs. No risk penalty by default
  (`risk_penalty` subtracts lambda x reward^2 if set). Nothing from t+1 is in the observation.

Actions (Discrete(3)):
  0 HOLD: no order; keep whatever is held
  1 BUY: target weight 1.0 (fully invested, no leverage)
  2 SELL: target weight 0.0 (all cash)
Observation: the instrument's features at t (standardised with a scaler fitted on
TRAINING dates only, clipped to +/-5) plus the current weight.
"""

from __future__ import annotations

from dataclasses import dataclass

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from finsight.backtesting.engine import BacktestConfig, CostModel, credit_dividend, execute_at_open

HOLD, BUY, SELL = 0, 1, 2
ACTION_TARGET = {BUY: 1.0, SELL: 0.0}


@dataclass
class EnvData:
    dates: np.ndarray  # session dates, ascending
    open: np.ndarray
    close: np.ndarray
    dividends: np.ndarray
    obs: np.ndarray  # (n, n_features) standardised features known at each close


class TradingEnv(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, data: EnvData, costs: CostModel, cfg: BacktestConfig = BacktestConfig(),
                 episode_length: int | None = 252, risk_penalty: float = 0.0):
        super().__init__()
        if len(data.dates) < 3:
            raise ValueError("need at least 3 sessions")
        self.d, self.costs, self.cfg = data, costs, cfg
        self.episode_length = episode_length
        self.risk_penalty = risk_penalty
        n_feat = data.obs.shape[1]
        self.action_space = spaces.Discrete(3)
        self.observation_space = spaces.Box(low=-6.0, high=6.0, shape=(n_feat + 1,), dtype=np.float32)
        self.t = self.end = 0
        self.cash = self.shares = 0.0

    # -- helpers ---------------------------------------------------------------------
    def _equity(self, i: int) -> float:
        return self.cash + self.shares * float(self.d.close[i])

    def _weight(self, i: int) -> float:
        eq = self._equity(i)
        return self.shares * float(self.d.close[i]) / eq if eq > 0 else 0.0

    def _obs(self) -> np.ndarray:
        feats = np.clip(self.d.obs[self.t], -5, 5)
        return np.append(feats, self._weight(self.t)).astype(np.float32)

    # -- gymnasium API ---------------------------------------------------------------------
    def reset(self, *, seed: int | None = None, options: dict | None = None):
        super().reset(seed=seed)
        n = len(self.d.dates)
        L = self.episode_length
        if options and "start" in options:
            start = int(options["start"])
        elif L is None or L >= n - 1:
            start = 0
        else:
            start = int(self.np_random.integers(0, n - L - 1))
        self.t = start
        self.end = n - 1 if L is None else min(n - 1, start + L)
        self.cash, self.shares = float(self.cfg.initial_capital), 0.0
        return self._obs(), {"date": str(self.d.dates[self.t])}

    def step(self, action):
        action = int(action)
        eq_before = self._equity(self.t)
        nxt = self.t + 1
        qty = cost = 0.0
        if action in ACTION_TARGET:
            self.cash, self.shares, qty, cost = execute_at_open(
                self.cash, self.shares, float(self.d.open[nxt]), ACTION_TARGET[action], self.costs, self.cfg)
        self.cash, _ = credit_dividend(self.cash, self.shares, float(self.d.dividends[nxt]))
        self.t = nxt
        eq_after = self._equity(self.t)
        r = 100.0 * float(np.log(eq_after / eq_before))
        reward = r - self.risk_penalty * r * r
        terminated = self.t >= self.end
        info = {"date": str(self.d.dates[self.t]), "equity": eq_after, "weight": self._weight(self.t),
                "trade_shares": qty, "cost": cost}
        return self._obs(), reward, terminated, False, info
