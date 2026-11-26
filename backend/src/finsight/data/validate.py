"""Validation checks for normalized daily bars.

Errors mean the data must not be trusted for research. Warnings flag things a
human should look at (gaps, coverage, split dates) but are not proof of bad data:
exchange holidays and suspensions legitimately create gaps, and we never invent
missing sessions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from finsight.data.normalize import PRICE_COLUMNS

MAX_EXPECTED_GAP_DAYS = 5  # calendar days between sessions before we warn
COVERAGE_SLACK_DAYS = 10  # how far first/last session may sit from requested bounds


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return asdict(self) | {"ok": self.ok}


def validate_bars(bars: pd.DataFrame, start: date, end_exclusive: date) -> ValidationReport:
    r = ValidationReport()
    if bars.empty:
        r.errors.append("no rows returned")
        return r

    missing = [c for c in PRICE_COLUMNS if c not in bars.columns]
    if missing:
        r.errors.append(f"missing required columns: {missing}")
        return r

    dates = pd.to_datetime(bars["session_date"], errors="coerce")
    if dates.isna().any():
        r.errors.append(f"{int(dates.isna().sum())} unparseable session dates")
    if not dates.is_monotonic_increasing:
        r.errors.append("session dates are not sorted ascending")
    dupes = int(dates.duplicated().sum())
    if dupes:
        r.errors.append(f"{dupes} duplicate session dates")

    prices = bars[list(PRICE_COLUMNS)]
    null_rows = prices.isna().any(axis=1)
    if null_rows.any():
        r.warnings.append(f"{int(null_rows.sum())} rows with missing OHLC values (kept, not filled)")
    present = prices[~null_rows]
    arr = present.to_numpy(dtype=float)
    if not np.isfinite(arr).all():
        r.errors.append("non-finite OHLC values")
    nonpos = int((present <= 0).any(axis=1).sum())
    if nonpos:
        r.errors.append(f"{nonpos} rows with non-positive OHLC prices")

    o, h, lo, c = (present[k] for k in PRICE_COLUMNS)
    tol = 1e-9 * present.abs().max(axis=1)  # float noise from provider rounding
    bad_high = int((h + tol < pd.concat([o, c, lo], axis=1).max(axis=1)).sum())
    bad_low = int((lo - tol > pd.concat([o, c, h], axis=1).min(axis=1)).sum())
    if bad_high:
        r.errors.append(f"{bad_high} rows where High < max(Open, Close, Low)")
    if bad_low:
        r.errors.append(f"{bad_low} rows where Low > min(Open, Close, High)")

    if "volume" in bars.columns:
        vol = bars["volume"]
        neg = int((vol < 0).sum())
        if neg:
            r.errors.append(f"{neg} rows with negative volume")
        zero_share = float((vol == 0).mean())
        if zero_share > 0.5:
            r.warnings.append(f"{zero_share:.0%} of rows have zero volume (normal for some indices)")
    if "adj_close" not in bars.columns:
        r.warnings.append("provider returned no adj_close column")

    valid_dates = dates.dropna().sort_values()
    if not valid_dates.empty:
        first, last = valid_dates.iloc[0].date(), valid_dates.iloc[-1].date()
        if first < start or last >= end_exclusive:
            r.errors.append(f"rows outside requested range [{start}, {end_exclusive})")
        if (first - start).days > COVERAGE_SLACK_DAYS:
            r.warnings.append(f"first session {first} is {(first - start).days} days after requested start")
        if (end_exclusive - last).days > COVERAGE_SLACK_DAYS:
            r.warnings.append(f"last session {last} is {(end_exclusive - last).days} days before requested end")
        gaps = valid_dates.diff().dt.days
        big = valid_dates[gaps > MAX_EXPECTED_GAP_DAYS]
        for d, g in zip(big, gaps[gaps > MAX_EXPECTED_GAP_DAYS]):
            r.warnings.append(f"gap of {int(g)} calendar days ending {d.date()}")
        r.stats.update(first_session=str(first), last_session=str(last),
                       max_gap_days=int(gaps.max()) if len(gaps) > 1 else 0)

    if "stock_splits" in bars.columns:
        splits = bars.loc[bars["stock_splits"].fillna(0) != 0, ["session_date", "stock_splits"]]
        for _, row in splits.iterrows():
            r.warnings.append(f"stock split {row['stock_splits']} on {row['session_date']}")
        r.warnings += split_adjustment_warnings(bars)
        r.stats["split_events"] = len(splits)
    if "dividends" in bars.columns:
        r.stats["dividend_events"] = int((bars["dividends"].fillna(0) != 0).sum())

    r.stats["rows"] = len(bars)
    r.stats["null_counts"] = {k: int(v) for k, v in bars.isna().sum().items()}
    return r


def split_adjustment_warnings(bars: pd.DataFrame, tolerance: float = 0.15) -> list[str]:
    """Yahoo's OHLC (auto_adjust=False) is split-adjusted retroactively. If the close
    drops by roughly the split ratio on a split date, the provider has stopped doing
    that and downstream code must handle splits itself, so we warn."""
    if "stock_splits" not in bars.columns or "close" not in bars.columns:
        return []
    out = []
    closes = bars["close"].reset_index(drop=True)
    for i in bars.index[bars["stock_splits"].fillna(0) > 0]:
        pos = bars.index.get_loc(i)
        if pos == 0:
            continue
        ratio = float(bars["stock_splits"].iloc[pos])
        prev, cur = closes.iloc[pos - 1], closes.iloc[pos]
        if pd.notna(prev) and pd.notna(cur) and cur > 0 and ratio > 1:
            if abs((prev / cur) / ratio - 1) < tolerance:
                out.append(f"close falls by ~{ratio:g}x on split date {bars['session_date'].iloc[pos]}: "
                           "OHLC is NOT split-adjusted in this snapshot")
    return out
