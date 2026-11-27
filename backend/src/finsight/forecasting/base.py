"""Shared forecasting contract. Every model (baselines now; XGBoost, LSTM and
Chronos-2 later) implements `Forecaster`, so all are evaluated on identical rows.

Input to `fit`: training rows only (features + `y`). Input to `predict`: feature rows
whose cutoff is `session_date`. Output: a point forecast of the target and optional
quantiles, in the same units as the target (log return over `horizon` sessions).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import pandas as pd

QUANTILES = (0.1, 0.5, 0.9)


@dataclass
class Forecast:
    session_date: pd.Series  # cutoff: features known at this session's close
    point: pd.Series
    quantiles: dict[float, pd.Series] = field(default_factory=dict)


class Forecaster(Protocol):
    name: str
    version: str

    def fit(self, train: pd.DataFrame) -> "Forecaster": ...

    def predict(self, rows: pd.DataFrame) -> Forecast: ...

    def params(self) -> dict: ...
