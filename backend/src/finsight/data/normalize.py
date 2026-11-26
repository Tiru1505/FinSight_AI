"""Normalize a provider frame into the canonical daily-bar shape.

Rules:
- Never forward-fill or invent rows. Missing values stay missing.
- Keep every provider field: known ones get canonical snake_case names, unknown
  ones are kept under a snake_case version of their original name.
- `session_date` is the exchange-local trading date (not a UTC instant).
"""

from __future__ import annotations

import re

import pandas as pd

from finsight.data.symbols import Instrument

CANONICAL = {
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "adj close": "adj_close",
    "adjclose": "adj_close",
    "adj_close": "adj_close",
    "volume": "volume",
    "dividends": "dividends",
    "stock splits": "stock_splits",
    "stock_splits": "stock_splits",
    "capital gains": "capital_gains",
}
PRICE_COLUMNS = ("open", "high", "low", "close")


def _snake(name: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def flatten_columns(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Collapse yfinance MultiIndex columns (('Close','AAPL') or ('AAPL','Close'))."""
    if not isinstance(frame.columns, pd.MultiIndex):
        return frame
    out = frame.copy()
    for level in range(out.columns.nlevels):
        values = {str(v).upper() for v in out.columns.get_level_values(level)}
        if values == {symbol.upper()}:
            out.columns = out.columns.droplevel(level)
            return out
    if out.columns.nlevels == 2:
        # Fallback: keep whichever level holds the price-field names.
        for level in range(2):
            names = {str(v).lower() for v in out.columns.get_level_values(level)}
            if "close" in names:
                out.columns = out.columns.get_level_values(level)
                return out
    raise ValueError(f"Cannot interpret MultiIndex columns for {symbol}: {list(frame.columns)[:6]}")


def session_dates(index: pd.Index, tz: str) -> pd.Series:
    """Exchange-local session dates from a provider index.

    yfinance returns tz-aware midnight timestamps in the exchange zone. Converting
    to the instrument zone first and then taking the calendar date keeps the
    exchange's session date. Naive timestamps are taken as already local.
    """
    if pd.api.types.is_datetime64_any_dtype(index):
        ts = pd.DatetimeIndex(index)
    else:
        text = pd.Index(index).astype(str)
        has_offset = text.str.contains(r"[+-]\d{2}:\d{2}$", regex=True).all()
        # Offsets differ across DST, so parse via UTC and convert back below.
        ts = pd.DatetimeIndex(pd.to_datetime(text, utc=bool(has_offset)))
    if ts.tz is not None:
        ts = ts.tz_convert(tz)
    return pd.Series(ts.date, index=range(len(ts)), name="session_date")


def normalize_history(frame: pd.DataFrame, instrument: Instrument) -> pd.DataFrame:
    flat = flatten_columns(frame, instrument.symbol)
    rename: dict[str, str] = {}
    for col in flat.columns:
        key = str(col).strip().lower()
        rename[col] = CANONICAL.get(key, _snake(str(col)))
    data = flat.rename(columns=rename).reset_index(drop=True)
    if data.columns.duplicated().any():
        dupes = list(data.columns[data.columns.duplicated()])
        raise ValueError(f"Duplicate columns after normalization for {instrument.symbol}: {dupes}")

    out = pd.DataFrame({"session_date": session_dates(flat.index, instrument.timezone)})
    out["provider_timestamp"] = [str(t) for t in flat.index]
    for col in data.columns:
        out[col] = pd.to_numeric(data[col], errors="coerce") if col in CANONICAL.values() else data[col]
    out.insert(1, "symbol", instrument.symbol)
    out.insert(2, "market", instrument.market)
    out.insert(3, "currency", instrument.currency)
    return out
