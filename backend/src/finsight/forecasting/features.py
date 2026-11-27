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


# ---- features-v2: market context (Phase 5b) ---------------------------------------------

FEATURE_VERSION_V2 = "features-v2"


@dataclass(frozen=True)
class MarketContext:
    """Index bars used as context for one instrument.

    own_index: the instrument's own-market index (None for an index itself), aligned on the
      same exchange session dates; a missing index session leaves NaN (that row is then
      dropped as incomplete, never filled).
    foreign_index: the other market's index. Each row gets the foreign session that had
      *closed strictly before* this row's session close (compared as UTC instants), so
      nothing from a later close can leak in.
    """
    own_index: pd.DataFrame | None
    foreign_index: pd.DataFrame | None
    own_tz: str
    own_close: str  # HH:MM exchange-local
    foreign_tz: str
    foreign_close: str


def session_close_utc(dates: pd.Series, tz: str, close: str) -> pd.Series:
    hh, mm = map(int, close.split(":"))
    local = pd.to_datetime(pd.Series(dates).astype(str)) + pd.Timedelta(hours=hh, minutes=mm)
    return local.dt.tz_localize(tz).dt.tz_convert("UTC")


def _index_returns(index_bars: pd.DataFrame) -> pd.DataFrame:
    adj = index_bars["adj_close"].astype(float)
    lp = np.log(adj)
    return pd.DataFrame({"session_date": index_bars["session_date"].to_numpy(),
                         "r1": (lp - lp.shift(1)).to_numpy(), "r5": (lp - lp.shift(5)).to_numpy()})


def add_market_context(features: pd.DataFrame, bars: pd.DataFrame, ctx: MarketContext) -> pd.DataFrame:
    out = features.copy()
    # Opening gap: today's open vs yesterday's close (both split-adjusted, so splits don't show
    # up as gaps; ex-dividend drops do, which is real price information).
    out["gap_1"] = np.log(bars["open"].astype(float) / bars["close"].astype(float).shift(1)).to_numpy()
    vol_col = next((c for c in features.columns if c.startswith("vol_")), None)
    if vol_col:
        out["logret_1_volscaled"] = features["logret_1"] / features[vol_col]

    if ctx.own_index is not None:
        idx = _index_returns(ctx.own_index).rename(columns={"r1": "mkt_logret_1", "r5": "mkt_logret_5"})
        merged = out[["session_date"]].merge(idx, on="session_date", how="left")
        out["mkt_logret_1"] = merged["mkt_logret_1"].to_numpy()
        out["mkt_logret_5"] = merged["mkt_logret_5"].to_numpy()
        out["excess_logret_1"] = out["logret_1"] - out["mkt_logret_1"]

    if ctx.foreign_index is not None:
        fx = _index_returns(ctx.foreign_index)
        fx["close_utc"] = session_close_utc(fx["session_date"], ctx.foreign_tz, ctx.foreign_close).to_numpy()
        own = pd.DataFrame({"row": np.arange(len(out)),
                            "close_utc": session_close_utc(out["session_date"], ctx.own_tz, ctx.own_close).to_numpy()})
        m = pd.merge_asof(own.sort_values("close_utc"), fx.sort_values("close_utc")[["close_utc", "r1"]],
                          on="close_utc", direction="backward", allow_exact_matches=False).sort_values("row")
        out["foreign_logret_1"] = m["r1"].to_numpy()
    return out


def build_features_v2(bars: pd.DataFrame, cfg: FeatureConfig, ctx: MarketContext | None) -> pd.DataFrame:
    base = build_features(bars, cfg)
    return base if ctx is None else add_market_context(base, bars, ctx)
