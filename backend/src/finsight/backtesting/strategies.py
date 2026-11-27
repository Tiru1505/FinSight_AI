"""Strategies return a target weight per session, decided at that session's close from data <= t.

Each function gets the instrument's full stored bars (so trailing windows have history
before the period starts) and returns weights only for `period` dates.

- cash, buy_and_hold: reference points.
- sma_trend: long when adj_close > its 200-session SMA, else flat. A simple non-model rule.
- vol_target_realized: weight = min(1, target_vol / trailing 20-session realised vol).
- vol_target_model: same sizing, but volatility comes from a forecast model's 80% band,
  after adaptive conformal calibration (which only uses already-realised outcomes):
  sigma_t = (upper - lower) / (2 * 1.2816), annualised with sqrt(252).
- model_direction: long when the model's point forecast for t+1 is > 0, else flat.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from finsight.forecasting.metrics import adaptive_conformal_bands

Z80 = 1.2815515655446004  # standard normal 90th percentile: half-width of an 80% band in sigmas
ANNUALISE = np.sqrt(252)


@dataclass(frozen=True)
class StrategyParams:
    target_vol: float = 0.15  # annualised
    sma_window: int = 200
    vol_window: int = 20


def _on(period, values: pd.Series) -> pd.Series:
    return values.reindex(pd.Index(period, name="session_date"))


def cash(bars, period, **_) -> pd.Series:
    return pd.Series(0.0, index=pd.Index(period, name="session_date"))


def buy_and_hold(bars, period, **_) -> pd.Series:
    return pd.Series(1.0, index=pd.Index(period, name="session_date"))


def sma_trend(bars, period, params: StrategyParams = StrategyParams(), **_) -> pd.Series:
    adj = bars.set_index("session_date")["adj_close"].astype(float)
    sma = adj.rolling(params.sma_window, min_periods=params.sma_window).mean()
    w = (adj > sma).astype(float).where(sma.notna())
    return _on(period, w)


def realized_vol(bars, window: int) -> pd.Series:
    adj = bars.set_index("session_date")["adj_close"].astype(float)
    return np.log(adj).diff().rolling(window, min_periods=window).std() * ANNUALISE


def vol_target_realized(bars, period, params: StrategyParams = StrategyParams(), **_) -> pd.Series:
    sigma = realized_vol(bars, params.vol_window)
    return _on(period, np.minimum(1.0, params.target_vol / sigma))


def model_bands(predictions: pd.DataFrame, calibration: pd.DataFrame) -> pd.DataFrame:
    """Adaptive-conformal 80% bands for the validation predictions of one forecast run.
    `predictions`: validation rows (session_date, y_true, q10, q90), time ordered.
    `calibration`: walk-forward rows realised before the validation start."""
    pred = predictions.sort_values("session_date").dropna(subset=["q10", "q90"])
    scores = np.maximum(calibration["q10"] - calibration["y_true"], calibration["y_true"] - calibration["q90"])
    lo, hi, _ = adaptive_conformal_bands(scores.to_numpy(), pred["y_true"], pred["q10"], pred["q90"], 0.8)
    return pd.DataFrame({"session_date": pred["session_date"].to_numpy(), "lo": lo, "hi": hi,
                         "y_pred": pred["y_pred"].to_numpy()})


def vol_target_model(bars, period, bands: pd.DataFrame | None = None,
                     params: StrategyParams = StrategyParams(), **_) -> pd.Series:
    if bands is None:
        raise ValueError("vol_target_model needs forecast bands")
    sigma = ((bands["hi"] - bands["lo"]) / (2 * Z80) * ANNUALISE).to_numpy()
    w = pd.Series(np.minimum(1.0, params.target_vol / np.maximum(sigma, 1e-9)),
                  index=pd.Index(bands["session_date"], name="session_date"))
    return _on(period, w)


def model_direction(bars, period, bands: pd.DataFrame | None = None, **_) -> pd.Series:
    if bands is None:
        raise ValueError("model_direction needs forecasts")
    w = pd.Series((bands["y_pred"].to_numpy() > 0).astype(float),
                  index=pd.Index(bands["session_date"], name="session_date"))
    return _on(period, w)


STRATEGIES = {
    "cash": cash,
    "buy_and_hold": buy_and_hold,
    "sma_trend": sma_trend,
    "vol_target_realized": vol_target_realized,
    "vol_target_model": vol_target_model,
    "model_direction": model_direction,
}
NEEDS_FORECAST = {"vol_target_model", "model_direction"}
