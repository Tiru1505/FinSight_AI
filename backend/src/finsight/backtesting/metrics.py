"""Risk and return metrics for a backtest equity curve. Assumptions are returned with the
numbers: 252 sessions per year for annualising, a 0% risk-free rate for Sharpe and Sortino.
A backtest on past data cannot establish future profitability."""

from __future__ import annotations

import numpy as np
import pandas as pd

PERIODS_PER_YEAR = 252


def performance(points: pd.DataFrame, costs_paid: float, trades: int, dividends: float,
                initial_capital: float) -> dict:
    eq = points["equity"].astype(float)
    rets = eq.pct_change().dropna()
    n = len(rets)
    years = n / PERIODS_PER_YEAR if n else 0.0
    total = float(eq.iloc[-1] / eq.iloc[0] - 1) if len(eq) > 1 else 0.0
    cagr = float((1 + total) ** (1 / years) - 1) if years > 0 and total > -1 else None
    vol = float(rets.std() * np.sqrt(PERIODS_PER_YEAR)) if n > 1 else None
    sharpe = float(rets.mean() / rets.std() * np.sqrt(PERIODS_PER_YEAR)) if n > 1 and rets.std() > 0 else None
    downside = rets[rets < 0]
    sortino = (float(rets.mean() / downside.std() * np.sqrt(PERIODS_PER_YEAR))
               if len(downside) > 1 and downside.std() > 0 else None)
    w = points["weight"].astype(float)
    turnover = float(points["trade_shares"].abs().mul(points["open"]).sum() / eq.mean()) / years if years else 0.0
    return {
        "sessions": int(len(eq)),
        "start": str(points["session_date"].iloc[0]),
        "end": str(points["session_date"].iloc[-1]),
        "total_return": total,
        "cagr": cagr,
        "annual_volatility": vol,
        "sharpe": sharpe,
        # Lo (2002) iid approximation: SE(SR) ~ sqrt((1 + SR^2 / 2) / years). With ~3 years this is
        # about 0.6, so Sharpe differences smaller than that are not evidence of a real edge.
        "sharpe_se": float(np.sqrt((1 + sharpe**2 / 2) / years)) if sharpe is not None and years > 0 else None,
        "sortino": sortino,
        "max_drawdown": float(points["drawdown"].min()),
        "avg_exposure": float(w.mean()),
        "trades": trades,
        "annual_turnover": turnover,
        "costs_paid": float(costs_paid),
        "costs_pct_of_capital": float(costs_paid / initial_capital),
        "dividends_received": float(dividends),
        "final_equity": float(eq.iloc[-1]),
        "assumptions": {"periods_per_year": PERIODS_PER_YEAR, "risk_free_rate": 0.0,
                        "returns": "net of fees and slippage, including dividends"},
    }
