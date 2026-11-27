"""Deterministic, causal feature generation for daily bars of ONE instrument.

Causality rule: every feature on row t uses rows <= t only (trailing windows,
`shift` >= 0, no centred windows, no fill from the future). Warm-up rows keep NaN;
`drop_warmup` removes them explicitly and reports how many were removed.

Price convention: return-like features use `adj_close` (split- and dividend-adjusted,
continuous across corporate actions). Range uses split-adjusted OHLC divided by
close, which is scale-free. Raw prices are never mixed with adj_close in one ratio.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

FEATURE_VERSION = "features-v1"


@dataclass(frozen=True)
class FeatureConfig:
    return_windows: tuple[int, ...] = (1, 5, 20)
    vol_window: int = 20
    sma_windows: tuple[int, ...] = (20, 50)
    rsi_window: int = 14
    macd: tuple[int, int, int] = (12, 26, 9)
    volume_window: int = 20
    use_volume: bool = True  # set False for indices (Yahoo index volume is unreliable)
    version: str = field(default=FEATURE_VERSION)

    def to_dict(self) -> dict:
        return asdict(self)


def _rsi(adj: pd.Series, window: int) -> pd.Series:
    """Wilder's RSI using an exponential mean with alpha = 1/window (causal)."""
    delta = adj.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - 100 / (1 + rs)
    return rsi.where(avg_loss != 0, 100.0).where(avg_gain.notna())


def build_features(bars: pd.DataFrame, cfg: FeatureConfig = FeatureConfig()) -> pd.DataFrame:
    """`bars`: one instrument, columns session_date, open, high, low, close, adj_close,
    volume; sorted ascending by session_date with unique dates. Returns a frame indexed
    like `bars` with session_date plus feature columns."""
    if not bars["session_date"].is_monotonic_increasing or bars["session_date"].duplicated().any():
        raise ValueError("bars must be sorted by unique session_date")
    adj = bars["adj_close"].astype(float)
    logp = np.log(adj)
    out = pd.DataFrame({"session_date": bars["session_date"].to_numpy()}, index=bars.index)

    for w in cfg.return_windows:
        out[f"logret_{w}"] = logp - logp.shift(w)
    one = logp.diff()
    out[f"vol_{cfg.vol_window}"] = one.rolling(cfg.vol_window, min_periods=cfg.vol_window).std()
    for w in cfg.sma_windows:
        sma = adj.rolling(w, min_periods=w).mean()
        out[f"sma_gap_{w}"] = adj / sma - 1
    out[f"rsi_{cfg.rsi_window}"] = _rsi(adj, cfg.rsi_window)

    fast, slow, sig = cfg.macd
    ema_fast = adj.ewm(span=fast, adjust=False, min_periods=fast).mean()
    ema_slow = adj.ewm(span=slow, adjust=False, min_periods=slow).mean()
    macd = ema_fast - ema_slow
    signal = macd.ewm(span=sig, adjust=False, min_periods=sig).mean()
    out["macd_hist_norm"] = (macd - signal) / adj  # scale-free across symbols

    out["range_frac"] = (bars["high"] - bars["low"]) / bars["close"]
    if cfg.use_volume and "volume" in bars.columns:
        vol = bars["volume"].astype(float)
        lv = np.log1p(vol)
        mean = lv.rolling(cfg.volume_window, min_periods=cfg.volume_window).mean()
        std = lv.rolling(cfg.volume_window, min_periods=cfg.volume_window).std()
        out[f"volume_z_{cfg.volume_window}"] = (lv - mean) / std.replace(0, np.nan)
    return out


def feature_columns(features: pd.DataFrame) -> list[str]:
    return [c for c in features.columns if c != "session_date"]


def drop_warmup(features: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Remove rows where any feature is NaN (warm-up or missing inputs). Explicit, counted."""
    mask = features[feature_columns(features)].notna().all(axis=1)
    return features[mask], int((~mask).sum())
