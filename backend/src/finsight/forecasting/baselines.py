"""Mandatory comparators. Anything fancier has to beat these on the same rows.

- Persistence ("random walk"): predicts no change in price, i.e. a log return of 0.
- HistoricalMean ("drift"): predicts the mean training log return.

Both get quantiles from the empirical distribution of *training* returns (or residuals),
so interval metrics compare like for like. Nothing is fitted on validation/test rows.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from finsight.forecasting.base import QUANTILES, Forecast


class _EmpiricalBaseline:
    name = "base"
    version = "1"

    def __init__(self):
        self._center: float | None = None
        self._resid_q: dict[float, float] = {}
        self._n_train = 0

    def _center_from(self, y: pd.Series) -> float:
        raise NotImplementedError

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None):
        y = train["y"].astype(float)
        if y.empty or y.isna().any():
            raise ValueError("training targets must be non-empty and complete")
        self._center = self._center_from(y)
        resid = y - self._center
        self._resid_q = {q: float(np.quantile(resid, q)) for q in QUANTILES}
        self._n_train = len(y)
        return self

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast:
        if self._center is None:
            raise RuntimeError("fit() first")
        idx = rows.index
        point = pd.Series(self._center, index=idx)
        quantiles = {q: pd.Series(self._center + r, index=idx) for q, r in self._resid_q.items()}
        return Forecast(session_date=rows["session_date"], point=point, quantiles=quantiles)

    def params(self) -> dict:
        return {"center": self._center, "residual_quantiles": {str(k): v for k, v in self._resid_q.items()},
                "n_train": self._n_train}


class Persistence(_EmpiricalBaseline):
    name = "persistence"
    version = "1"

    def _center_from(self, y: pd.Series) -> float:
        return 0.0


class HistoricalMean(_EmpiricalBaseline):
    name = "historical_mean"
    version = "1"

    def _center_from(self, y: pd.Series) -> float:
        return float(y.mean())


BASELINES = {cls.name: cls for cls in (Persistence, HistoricalMean)}
