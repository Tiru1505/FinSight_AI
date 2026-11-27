"""Forecast replay ("hindcast"): stand on a past cutoff date, forecast the daily price path
through a target month using ONLY data up to the cutoff, then compare with what happened.

Price series: adj_close (split- and dividend-adjusted), modelled in logs. Each model
returns, for every future session, the 10/20/.../90% quantiles and a median of adj_close.

Future session dates are the exchange's actual sessions. Holiday calendars are published
in advance, so knowing which days will trade is not look-ahead; their prices are never used.

Models
- random_walk: log price drifts at the mean daily log return of the 5 years before the
  cutoff; spread = 60-session volatility * sqrt(k) for step k (normal assumption).
- chronos2: zero-shot Chronos-2 on the log adj_close history (up to 1,024 sessions),
  prediction_length = number of future sessions; marginal quantiles per step.

Scores (when actual prices exist)
- month_end_percentile: where the actual month-end price fell inside the forecast
  distribution (0.5 = exactly the median; near 0 or 1 = a surprise).
- month_end_in_80: whether it fell inside the 10–90% range.
- path_coverage_80: share of the month's sessions whose actual price was inside the range.
- median_error_pct: |forecast median - actual| / actual at month end.
- direction_correct: did the median month return have the right sign?
A single month is an anecdote; `replay_year` gives the distribution over many months.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

LEVELS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
Z = {0.1: -1.2815515655446004, 0.2: -0.8416212335729143, 0.3: -0.5244005127080407,
     0.4: -0.2533471031357997, 0.5: 0.0, 0.6: 0.2533471031357997, 0.7: 0.5244005127080407,
     0.8: 0.8416212335729143, 0.9: 1.2815515655446004}
REPLAY_MODELS = ("random_walk", "chronos2")


@dataclass
class ReplayPath:
    model: str
    dates: list  # future session dates (cutoff excluded)
    quantiles: dict[float, np.ndarray]  # level -> adj_close path
    params: dict = field(default_factory=dict)


def month_bounds(month: str) -> tuple[date, date]:
    y, m = map(int, month.split("-"))
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def plan(bars: pd.DataFrame, month: str, cutoff: date | None = None) -> tuple[date, list, list]:
    """Return (cutoff session, future sessions through month end, sessions inside the month).
    Default cutoff: the last session before the month starts."""
    start, end = month_bounds(month)
    sessions = pd.Index(bars["session_date"])
    if cutoff is not None and cutoff >= start:
        raise ValueError(f"cutoff {cutoff} must be before the target month {month}")
    past = sessions[sessions < start] if cutoff is None else sessions[sessions <= cutoff]
    if len(past) == 0:
        raise ValueError("no data on or before the cutoff")
    cut = past[-1]
    future = [d for d in sessions if cut < d <= end]
    in_month = [d for d in future if d >= start]
    if not in_month:
        raise ValueError(f"no stored sessions in {month}; the month may be in the future")
    return cut, future, in_month


def random_walk(history: pd.Series, horizon: int, drift_window: int = 1260, vol_window: int = 60) -> ReplayPath:
    lp = np.log(history.astype(float).to_numpy())
    r = np.diff(lp)
    mu = float(r[-drift_window:].mean())
    sigma = float(r[-vol_window:].std(ddof=1))
    k = np.arange(1, horizon + 1)
    q = {lv: np.exp(lp[-1] + mu * k + Z[lv] * sigma * np.sqrt(k)) for lv in LEVELS}
    return ReplayPath("random_walk", [], q, {"daily_drift": mu, "daily_vol": sigma, "drift_window": drift_window,
                                            "vol_window": vol_window, "distribution": "normal in log price"})


def chronos2_path(history: pd.Series, horizon: int, loader=None, context_length: int = 1024) -> ReplayPath:
    from finsight.forecasting.chronos2 import Chronos2Config, load_pipeline
    cfg = Chronos2Config(context_length=context_length)
    pipe, device = (loader or load_pipeline)(cfg)
    ctx = np.log(history.astype(float).to_numpy()[-context_length:]).astype(np.float32)
    q_list, _ = pipe.predict_quantiles([ctx], prediction_length=horizon, quantile_levels=list(LEVELS))
    qs = np.sort(np.asarray(q_list[0], dtype=np.float64).reshape(horizon, len(LEVELS)), axis=1)
    return ReplayPath("chronos2", [], {lv: np.exp(qs[:, i]) for i, lv in enumerate(LEVELS)},
                      {"context_sessions": int(len(ctx)), "device": device, "mode": "zero-shot, log adj_close",
                       "model": f"{cfg.model_id}@{cfg.revision[:7]}"})


def _percentile(actual: float, qvals: dict[float, float]) -> float:
    """Approximate PIT: interpolate the actual value between forecast quantiles
    (clamped to 0.05 / 0.95 outside the 10–90% range)."""
    lv = np.array(LEVELS)
    v = np.array([qvals[x] for x in LEVELS])
    if actual <= v[0]:
        return 0.05
    if actual >= v[-1]:
        return 0.95
    return float(np.interp(actual, v, lv))


def score(path: ReplayPath, actual: pd.Series, cutoff_price: float, in_month: list) -> dict | None:
    """`actual`: adj_close indexed by session_date for the future sessions (may be partial)."""
    idx = {d: i for i, d in enumerate(path.dates)}
    months = [d for d in in_month if d in actual.index]
    if not months:
        return None
    end = months[-1]
    i = idx[end]
    a_end = float(actual.loc[end])
    q_end = {lv: float(path.quantiles[lv][i]) for lv in LEVELS}
    inside = [path.quantiles[0.1][idx[d]] <= actual.loc[d] <= path.quantiles[0.9][idx[d]] for d in months]
    med_ret = q_end[0.5] / cutoff_price - 1
    act_ret = a_end / cutoff_price - 1
    return {
        "month_end_date": str(end),
        "actual_return": act_ret,
        "median_forecast_return": med_ret,
        "range_80": [q_end[0.1] / cutoff_price - 1, q_end[0.9] / cutoff_price - 1],
        "month_end_percentile": _percentile(a_end, q_end),
        "month_end_in_80": bool(q_end[0.1] <= a_end <= q_end[0.9]),
        "path_coverage_80": float(np.mean(inside)),
        "median_error_pct": abs(q_end[0.5] - a_end) / a_end,
        "direction_correct": bool(np.sign(med_ret) == np.sign(act_ret)) if med_ret != 0 else None,
        "sessions_scored": len(months),
    }


@dataclass
class ReplayResult:
    symbol: str
    month: str
    cutoff: date
    cutoff_price: float
    future_dates: list
    in_month: list
    history: pd.DataFrame  # last sessions before the cutoff, for context in charts
    actual: pd.Series
    paths: list[ReplayPath]
    scores: dict[str, dict | None]


def run_replay(bars: pd.DataFrame, symbol: str, month: str, cutoff: date | None = None,
               models: tuple[str, ...] = REPLAY_MODELS, chronos_loader=None) -> ReplayResult:
    """`bars`: one instrument's stored bars (session_date, adj_close). Only rows <= cutoff
    are passed to the models; later rows are used solely for scoring."""
    bars = bars.sort_values("session_date").reset_index(drop=True)
    cut, future, in_month = plan(bars, month, cutoff)
    known = bars[bars["session_date"] <= cut]  # the only data the models see
    history = known["adj_close"]
    h = len(future)
    paths = []
    for m in models:
        p = random_walk(history, h) if m == "random_walk" else chronos2_path(history, h, chronos_loader)
        p.dates = future
        paths.append(p)
    later = bars[bars["session_date"] > cut].set_index("session_date")["adj_close"]
    actual = later.loc[[d for d in future if d in later.index]]
    cutoff_price = float(history.iloc[-1])
    scores = {p.model: score(p, actual, cutoff_price, in_month) for p in paths}
    return ReplayResult(symbol, month, cut, cutoff_price, future, in_month,
                        known.tail(120)[["session_date", "adj_close"]], actual, paths, scores)


def replay_year(bars: pd.DataFrame, symbol: str, year: int, models=REPLAY_MODELS, chronos_loader=None,
                on_result=None) -> dict:
    """Replay every month of `year` (cutoff = last session before each month).
    `on_result(ReplayResult)` is called for each month, e.g. to store it."""
    rows = []
    for m in range(1, 13):
        month = f"{year}-{m:02d}"
        try:
            res = run_replay(bars, symbol, month, None, models, chronos_loader)
        except ValueError:
            continue
        if on_result is not None:
            on_result(res)
        for model, s in res.scores.items():
            if s:
                rows.append({"month": month, "model": model, **s})
    df = pd.DataFrame(rows)
    summary = {}
    for model, g in df.groupby("model") if len(df) else []:
        dirs = g["direction_correct"].dropna()
        summary[model] = {
            "months": int(len(g)),
            "month_end_in_80": int(g["month_end_in_80"].sum()),
            "avg_path_coverage_80": float(g["path_coverage_80"].mean()),
            "median_abs_error_pct": float(g["median_error_pct"].median()),
            "direction_correct": int(dirs.sum()), "direction_n": int(len(dirs)),
            "percentiles": [round(x, 2) for x in g["month_end_percentile"]],
        }
    return {"symbol": symbol, "year": year, "months": df.to_dict("records"), "summary": summary}
