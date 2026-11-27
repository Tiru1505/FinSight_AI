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


# ---- comparing two forecasts on the same rows --------------------------------------------

def _normal_two_sided_p(z: float) -> float:
    import math
    return math.erfc(abs(z) / math.sqrt(2))


def diebold_mariano(y: np.ndarray, pred_model: np.ndarray, pred_ref: np.ndarray, horizon: int = 1,
                    loss: str = "abs") -> dict:
    """Diebold–Mariano test of equal predictive accuracy, with the Harvey–Leybourne–Newbold
    small-sample correction and a Newey–West variance using h-1 lags.

    d_t = L(model error) - L(reference error). Negative mean d means the model is better.
    p-value is two-sided (normal approximation; fine for the n of a few hundred+ used here).
    """
    y, a, b = (np.asarray(v, dtype=float) for v in (y, pred_model, pred_ref))
    ea, eb = a - y, b - y
    la, lb = (np.abs(ea), np.abs(eb)) if loss == "abs" else (ea**2, eb**2)
    d = la - lb
    n = len(d)
    if n < 10:
        return {"n": n, "dm_stat": None, "p_value": None, "mean_loss_diff": float(d.mean()) if n else None}
    dbar = d.mean()
    dc = d - dbar
    var = np.mean(dc * dc)
    for lag in range(1, horizon):
        var += 2 * np.mean(dc[lag:] * dc[:-lag])
    var /= n
    if var <= 0:
        return {"n": n, "dm_stat": 0.0, "p_value": 1.0, "mean_loss_diff": float(dbar)}
    stat = dbar / np.sqrt(var)
    hln = np.sqrt((n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n)
    stat *= hln
    return {"n": n, "dm_stat": float(stat), "p_value": _normal_two_sided_p(stat), "mean_loss_diff": float(dbar)}


def block_bootstrap_ci(y: np.ndarray, pred_model: np.ndarray, pred_ref: np.ndarray, block: int = 10,
                       n_boot: int = 2000, seed: int = 0, level: float = 0.95) -> dict:
    """Moving-block bootstrap CI for the relative MAE change (model vs reference).
    Blocks keep short-range dependence (volatility clustering) intact."""
    y, a, b = (np.asarray(v, dtype=float) for v in (y, pred_model, pred_ref))
    ea, eb = np.abs(a - y), np.abs(b - y)
    n = len(y)
    rng = np.random.default_rng(seed)
    starts_max = max(1, n - block + 1)
    k = int(np.ceil(n / block))
    rel = np.empty(n_boot)
    for i in range(n_boot):
        idx = (rng.integers(0, starts_max, k)[:, None] + np.arange(block)[None, :]).ravel()[:n]
        rel[i] = ea[idx].mean() / eb[idx].mean() - 1
    lo, hi = np.quantile(rel, [(1 - level) / 2, 1 - (1 - level) / 2])
    return {"rel_mae_change": float(ea.mean() / eb.mean() - 1), "ci_low": float(lo), "ci_high": float(hi),
            "level": level, "block": block, "n_boot": n_boot}


def compare_to_reference(y, pred_model, pred_ref, horizon: int = 1) -> dict:
    dm = diebold_mariano(y, pred_model, pred_ref, horizon)
    ci = block_bootstrap_ci(y, pred_model, pred_ref)
    significant = dm["p_value"] is not None and dm["p_value"] < 0.05
    verdict = ("better" if dm["mean_loss_diff"] < 0 else "worse") if significant else "no significant difference"
    return {"reference": "historical_mean", "loss": "absolute error", **dm, "bootstrap": ci, "verdict": verdict}


def conformalize(cal_y, cal_q_lo, cal_q_hi, target_coverage: float = 0.8) -> float:
    """Conformalized quantile regression (Romano et al., 2019): returns the amount to widen
    (positive) or narrow (negative) [q_lo, q_hi] so that, on exchangeable data, coverage of
    new points is at least `target_coverage`. Scores come from calibration rows only."""
    y, lo, hi = (np.asarray(v, dtype=float) for v in (cal_y, cal_q_lo, cal_q_hi))
    scores = np.maximum(lo - y, y - hi)
    n = len(scores)
    if n == 0:
        raise ValueError("no calibration rows")
    level = min(1.0, np.ceil((n + 1) * target_coverage) / n)
    return float(np.quantile(scores, level, method="higher"))


def interval_metrics(y, lo, hi) -> dict:
    y, lo, hi = (np.asarray(v, dtype=float) for v in (y, lo, hi))
    return {"coverage_80": float(np.mean((y >= lo) & (y <= hi))),
            "pinball": {"0.1": pinball(y, lo, 0.1), "0.9": pinball(y, hi, 0.9)},
            "mean_width_bps": float(np.mean(hi - lo) * 1e4)}


def adaptive_conformal_bands(cal_scores, y, q_lo, q_hi, target_coverage: float = 0.8,
                             gamma: float = 0.005) -> tuple[np.ndarray, np.ndarray, float]:
    """Adaptive conformal inference (Gibbs & Candès, 2021) for a sequence in time order.

    At step t the band is [q_lo - c_t, q_hi + c_t], where c_t is the (1 - alpha_t) quantile of
    all scores seen so far (calibration scores + scores of *already realised* steps). After the
    label for step t is realised, alpha moves toward the miss rate: alpha_{t+1} = alpha_t +
    gamma * (alpha - miss_t). For horizon 1 the label of step t is known at the next cutoff, so
    each band uses only past information. gamma = 0.005 is a standard choice, not tuned here.
    Returns (lower, upper, final alpha).
    """
    y, lo, hi = (np.asarray(v, dtype=float) for v in (y, q_lo, q_hi))
    alpha = 1 - target_coverage
    a_t = alpha
    scores = list(np.asarray(cal_scores, dtype=float))
    lo_adj, hi_adj = np.empty_like(y), np.empty_like(y)
    for t in range(len(y)):
        level = float(np.clip(1 - a_t, 0.0, 1.0))
        c = float(np.quantile(scores, level, method="higher")) if level < 1 else float(np.max(scores))
        lo_adj[t], hi_adj[t] = lo[t] - c, hi[t] + c
        miss = float(y[t] < lo_adj[t] or y[t] > hi_adj[t])
        a_t = a_t + gamma * (alpha - miss)
        scores.append(max(lo[t] - y[t], y[t] - hi[t]))  # realised now; usable from step t+1
    return lo_adj, hi_adj, a_t


def adaptive_conformal(cal_scores, y, q_lo, q_hi, target_coverage: float = 0.8, gamma: float = 0.005) -> dict:
    lo_adj, hi_adj, a_t = adaptive_conformal_bands(cal_scores, y, q_lo, q_hi, target_coverage, gamma)
    return interval_metrics(y, lo_adj, hi_adj) | {"gamma": gamma, "final_alpha": a_t,
                                                  "method": "adaptive conformal (Gibbs & Candes 2021)"}
