"""Forecast metrics on the target's own scale (log return over the horizon).

- mae, rmse: on log returns; also reported in basis points for readability.
- directional_accuracy: share of rows where sign(pred) == sign(actual), counted only
  where the prediction is non-zero; `directional_n` says how many rows that covers.
  Persistence predicts exactly 0, so its directional accuracy is undefined (None).
- pinball: mean quantile (pinball) loss per quantile.
- coverage_80: share of actuals inside [q10, q90]; a calibrated model is near 0.80.

These are forecast-error metrics, not profitability. Small samples and non-stationary
markets make differences between models noisy; read them with that in mind.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from finsight.forecasting.base import Forecast


def pinball(y: np.ndarray, q_pred: np.ndarray, q: float) -> float:
    diff = y - q_pred
    return float(np.mean(np.maximum(q * diff, (q - 1) * diff)))


def evaluate(y: pd.Series, fc: Forecast) -> dict:
    y_arr = y.to_numpy(dtype=float)
    p = fc.point.to_numpy(dtype=float)
    err = p - y_arr
    out: dict = {
        "n": int(len(y_arr)),
        "mae": float(np.mean(np.abs(err))),
        "rmse": float(np.sqrt(np.mean(err**2))),
    }
    out["mae_bps"] = out["mae"] * 1e4
    out["rmse_bps"] = out["rmse"] * 1e4
    nz = p != 0
    out["directional_n"] = int(nz.sum())
    out["directional_accuracy"] = (float(np.mean(np.sign(p[nz]) == np.sign(y_arr[nz])))
                                   if nz.any() else None)
    out["actual_up_share"] = float(np.mean(y_arr > 0))  # base rate to compare direction against
    if fc.quantiles:
        out["pinball"] = {str(q): pinball(y_arr, s.to_numpy(dtype=float), q) for q, s in fc.quantiles.items()}
        lo, hi = fc.quantiles.get(0.1), fc.quantiles.get(0.9)
        if lo is not None and hi is not None:
            inside = (y_arr >= lo.to_numpy(dtype=float)) & (y_arr <= hi.to_numpy(dtype=float))
            out["coverage_80"] = float(np.mean(inside))
    return out
