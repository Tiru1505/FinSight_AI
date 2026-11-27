"""Prediction targets.

`fwd_logret_h` on row t = log(adj_close[t+h] / adj_close[t]) measured in *sessions*
(rows), not calendar days. Features for row t are known at the close of session t;
the label becomes known at the close of session t+h. `target_date` records that
session so splits can purge labels that cross a boundary.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TARGET_NAME = "fwd_logret"


def forward_log_return(bars: pd.DataFrame, horizon: int = 1) -> pd.DataFrame:
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    logp = np.log(bars["adj_close"].astype(float))
    return pd.DataFrame({
        "session_date": bars["session_date"].to_numpy(),
        "target_date": bars["session_date"].shift(-horizon).to_numpy(),
        "y": (logp.shift(-horizon) - logp).to_numpy(),
    }, index=bars.index)


def make_dataset(bars: pd.DataFrame, features: pd.DataFrame, horizon: int = 1) -> pd.DataFrame:
    """Join features and target on the same row; drop rows without a complete label
    (the last `horizon` rows) or without complete features. Nothing is imputed."""
    tgt = forward_log_return(bars, horizon)
    data = features.join(tgt[["target_date", "y"]])
    feat_cols = [c for c in features.columns if c != "session_date"]
    ok = data[feat_cols].notna().all(axis=1) & data["y"].notna() & data["target_date"].notna()
    return data[ok].reset_index(drop=True)
