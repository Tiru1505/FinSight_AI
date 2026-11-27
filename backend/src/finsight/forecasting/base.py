"""Shared forecasting contract. Every model (baselines, XGBoost, LSTM, later Chronos-2)
implements `Forecaster`, so all are evaluated on identical rows.

`fit(train, history)`: `train` holds training rows (features + `y` + `target_date`).
`predict(rows, history)`: `rows` holds the cutoffs to forecast (features; `y` may be
present but MUST NOT be read).

`history` is a feature-only frame (session_date + feature columns, no labels) covering
every session with complete features, past and future. Sequence models may look up
*earlier* rows for a lookback window; using rows after a cutoff is a leakage bug and is
tested for. Point forecasts and quantiles are in target units (log return over
`horizon` sessions).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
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

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None) -> "Forecaster": ...

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast: ...

    def params(self) -> dict: ...


def save_artifacts(model, directory: Path) -> dict[str, str]:
    """Call model.save(directory) if the model supports it; return {file: sha256}."""
    import hashlib

    if not hasattr(model, "save"):
        return {}
    directory.mkdir(parents=True, exist_ok=True)
    model.save(directory)
    out = {}
    for p in sorted(directory.iterdir()):
        if p.is_file():
            out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def feature_cols(frame: pd.DataFrame) -> list[str]:
    return [c for c in frame.columns if c not in ("session_date", "target_date", "y", "symbol")]


def inner_split(train: pd.DataFrame, fraction: float = 0.15) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Chronological early-stopping split *inside* the training rows, purged so no
    inner-train label is realised in the inner-validation period. The outer
    validation segment stays untouched for model comparison."""
    n_val = max(1, int(len(train) * fraction))
    inner_val = train.iloc[-n_val:]
    boundary = inner_val["session_date"].iloc[0]
    inner_train = train.iloc[:-n_val]
    inner_train = inner_train[inner_train["target_date"] < boundary]
    return inner_train, inner_val
