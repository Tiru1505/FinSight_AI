"""Build synthetic raw snapshots on disk via the real downloader code path."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from conftest import FakeProvider, make_yf_frame
from finsight.data import download_yfinance as dl
from finsight.data.symbols import get_instrument

START, END_EX = date(2024, 1, 2), date(2024, 2, 13)


def write_snapshot(data_root: Path, symbol: str = "AAPL", frame: pd.DataFrame | None = None,
                   day: int = 13) -> Path:
    inst = get_instrument(symbol)
    tz = inst.timezone
    frame = make_yf_frame(tz=tz) if frame is None else frame
    now = datetime(2024, 2, day, 23, 0, tzinfo=timezone.utc)
    res = dl.process_symbol(inst, FakeProvider({symbol: frame}), start=START, end_exclusive=END_EX,
                            raw_root=data_root / "raw", now=now)
    assert res.status in {"saved", "invalid"}, res
    return next(p for p in (data_root / "raw" / inst.market / inst.safe_name).glob("*.csv")
                if p.name.endswith(f"{now:%Y%m%d}.csv"))
