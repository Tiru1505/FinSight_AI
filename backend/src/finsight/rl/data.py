"""Build environment data for the train and validation periods of one instrument.

Periods come from the latest forecast run's shared boundaries:
  train      = first session with complete features .. day before validation_start
  validation = validation_start .. day before test_start   (test stays sealed)
Features: features-v2 (market context) where available, computed from data <= each
session. A session whose feature row is incomplete reuses the previous session's features
(known in the past, never filled from the future). The scaler is fitted on train dates only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from finsight.data.symbols import get_instrument
from finsight.forecasting.cli import _context
from finsight.forecasting.features import FeatureConfig, build_features_v2, feature_columns
from finsight.forecasting.preprocess import StandardScaler
from finsight.rl.env import EnvData


@dataclass
class SymbolPeriods:
    symbol: str
    market: str
    feature_cols: list[str]
    scaler: StandardScaler
    train: EnvData
    validation: EnvData
    validation_bars: pd.DataFrame  # for the backtest engine (session_date, open, close, adj_close, dividends)
    boundaries: dict


def _slice(df: pd.DataFrame, cols: list[str], scaler: StandardScaler) -> EnvData:
    obs = scaler.transform(df) if len(df) else np.zeros((0, len(cols)), dtype=np.float32)
    return EnvData(dates=df["session_date"].to_numpy(), open=df["open"].to_numpy(dtype=float),
                   close=df["close"].to_numpy(dtype=float), dividends=df["dividends"].fillna(0).to_numpy(dtype=float),
                   obs=obs)


def build_periods(symbol: str, bars_by_symbol: dict[str, pd.DataFrame], validation_start: date,
                  test_start: date) -> SymbolPeriods:
    spec = get_instrument(symbol)
    bars = bars_by_symbol[symbol].sort_values("session_date").reset_index(drop=True).copy()
    ctx = _context(spec, bars_by_symbol)
    feats = build_features_v2(bars, FeatureConfig(use_volume=spec.kind == "equity"), ctx)
    # A feature with no values at all (e.g. a volume z-score on constant volume) can't be used.
    cols = [c for c in feature_columns(feats) if feats[c].notna().any()]
    df = pd.concat([bars[["session_date", "open", "close", "adj_close", "dividends"]], feats[cols]], axis=1)
    complete = df[cols].notna().all(axis=1)
    if not complete.any():
        raise ValueError(f"{symbol}: no session has a complete feature row")
    first_complete = complete.idxmax()
    df = df.loc[first_complete:].copy()
    df[cols] = df[cols].ffill()  # past values only
    train = df[df["session_date"] < validation_start]
    val = df[(df["session_date"] >= validation_start) & (df["session_date"] < test_start)]
    scaler = StandardScaler.fit(train, cols)  # train dates only
    return SymbolPeriods(symbol, spec.market, cols, scaler, _slice(train, cols, scaler), _slice(val, cols, scaler),
                         val[["session_date", "open", "close", "adj_close", "dividends"]].reset_index(drop=True),
                         {"validation_start": str(validation_start), "test_start": str(test_start)})
