"""Daily, long-only, single-instrument paper backtest with explicit execution rules.

Timing (no look-ahead):
- A strategy's target weight w_t is decided at the CLOSE of session t, using only data <= t.
- It is executed at the OPEN of session t+1, with slippage on the fill price plus fees.
- The last session's signal is never executed (there is no next open inside the period).

Price convention: Yahoo OHLC is split-adjusted (D13), so share counts are consistent across
splits with no split events to process. OHLC is NOT dividend-adjusted, so cash dividends
are credited on the ex-date close: shares x dividend (Yahoo reports split-adjusted amounts).

Accounting invariants (tested): cash never goes negative; 0 <= weight <= max_weight;
equity = cash + shares x close at every close; costs are recorded separately.
Paper trading only: no orders are ever sent anywhere.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CostModel:
    """Illustrative assumptions, NOT current legal or broker fee schedules."""
    buy_fee_bps: float
    sell_fee_bps: float
    slippage_bps: float
    note: str = "illustrative assumption; check your broker and exchange for actual charges"

    def to_dict(self) -> dict:
        return asdict(self)


# Illustrative defaults. India: delivery trades carry securities transaction tax, exchange and
# stamp charges, so round trips cost noticeably more than in the US, where commission-free
# brokers leave mainly regulatory sell-side fees. Values are round numbers for research.
COSTS = {
    "india": CostModel(buy_fee_bps=12.0, sell_fee_bps=12.0, slippage_bps=5.0),
    "usa": CostModel(buy_fee_bps=1.0, sell_fee_bps=1.0, slippage_bps=5.0),
}


@dataclass(frozen=True)
class BacktestConfig:
    initial_capital: float = 1_000_000.0  # in the instrument's currency
    max_weight: float = 1.0  # long-only, no leverage
    rebalance_band: float = 0.05  # only trade when |target - current weight| exceeds this
    fractional_shares: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BacktestResult:
    points: pd.DataFrame  # one row per session
    trades: int
    costs_paid: float
    dividends_received: float
    signals_missing: int
    config: dict
    costs: dict
    notes: list[str] = field(default_factory=list)


def run_backtest(bars: pd.DataFrame, target_weights: pd.Series, costs: CostModel,
                 cfg: BacktestConfig = BacktestConfig()) -> BacktestResult:
    """`bars`: one instrument, sorted, columns session_date, open, close, dividends.
    `target_weights`: indexed by session_date; value at t is the target decided at close t
    (NaN = no new signal, keep the previous target)."""
    bars = bars.sort_values("session_date").reset_index(drop=True)
    if bars["session_date"].duplicated().any():
        raise ValueError("duplicate sessions")
    targets = target_weights.reindex(bars["session_date"])
    missing = int(targets.isna().sum())

    cash, shares = float(cfg.initial_capital), 0.0
    pending: float | None = None  # target weight to execute at the next open
    trades, costs_paid, divs = 0, 0.0, 0.0
    rows = []
    for i, bar in bars.iterrows():
        o, c = float(bar["open"]), float(bar["close"])
        trade_shares, trade_cost = 0.0, 0.0

        # 1) execute yesterday's decision at today's open
        if pending is not None and i > 0:
            equity_open = cash + shares * o
            current_w = shares * o / equity_open if equity_open > 0 else 0.0
            if abs(pending - current_w) > cfg.rebalance_band or (pending == 0 and shares > 0):
                desired_value = pending * equity_open
                delta_value = desired_value - shares * o
                if delta_value > 0:  # buy
                    price = o * (1 + costs.slippage_bps / 1e4)
                    fee = costs.buy_fee_bps / 1e4
                    qty = min(delta_value / price, cash / (price * (1 + fee)))
                    if not cfg.fractional_shares:
                        qty = np.floor(qty)
                    spend = qty * price
                    cost = spend * fee + qty * (price - o)
                    cash -= spend + spend * fee
                    shares += qty
                else:  # sell
                    price = o * (1 - costs.slippage_bps / 1e4)
                    fee = costs.sell_fee_bps / 1e4
                    qty = min(-delta_value / o, shares)
                    if not cfg.fractional_shares and pending > 0:
                        qty = np.floor(qty)
                    proceeds = qty * price
                    cost = proceeds * fee + qty * (o - price)
                    cash += proceeds - proceeds * fee
                    shares -= qty
                    qty = -qty
                if abs(qty) > 0:
                    trades += 1
                    trade_shares, trade_cost = qty, cost
                    costs_paid += cost
            if cash < -1e-6:
                raise AssertionError("cash went negative")

        # 2) dividends on the ex-date (credited at the close)
        div = float(bar.get("dividends") or 0.0)
        if div > 0 and shares > 0:
            cash += shares * div
            divs += shares * div

        # 3) mark to market at the close
        equity = cash + shares * c
        weight = shares * c / equity if equity > 0 else 0.0

        # 4) decide tomorrow's target at today's close (only data <= today)
        t = targets.iloc[i]
        if not np.isnan(t):
            pending = float(np.clip(t, 0.0, cfg.max_weight))
        rows.append({"session_date": bar["session_date"], "open": o, "close": c, "cash": cash, "shares": shares,
                     "equity": equity, "weight": weight, "target_weight": pending, "trade_shares": trade_shares,
                     "trade_cost": trade_cost, "dividend_cash": shares * div if div > 0 else 0.0})

    points = pd.DataFrame(rows)
    points["drawdown"] = points["equity"] / points["equity"].cummax() - 1
    notes = ["fills at next session open with slippage; fees per CostModel (illustrative)",
             "signals decided at close t from data <= t; last signal not executed",
             "dividends credited as cash on ex-date; OHLC split-adjusted by provider"]
    return BacktestResult(points, trades, costs_paid, divs, missing, cfg.to_dict(), costs.to_dict(), notes)
