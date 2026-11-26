from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import make_yf_frame
from finsight.data.normalize import flatten_columns, normalize_history, session_dates
from finsight.data.symbols import get_instrument
from finsight.data.validate import validate_bars

AAPL = get_instrument("AAPL")
RELI = get_instrument("RELIANCE.NS")
START, END = date(2024, 1, 2), date(2024, 2, 13)


def test_symbol_safe_names_and_markets():
    assert get_instrument("^NSEI").safe_name == "IDX_NSEI"
    assert get_instrument("^NSEI").market == "india"
    assert get_instrument("^GSPC").market == "usa"
    assert RELI.safe_name == "RELIANCE_NS"
    with pytest.raises(ValueError):
        get_instrument("DOGE")


def test_normalize_renames_and_keeps_all_fields(yf_frame):
    bars = normalize_history(yf_frame, AAPL)
    for col in ["session_date", "open", "high", "low", "close", "adj_close", "volume",
                "dividends", "stock_splits", "provider_timestamp", "symbol", "market", "currency"]:
        assert col in bars.columns
    assert len(bars) == len(yf_frame)
    assert bars["close"].tolist() == pytest.approx(yf_frame["Close"].tolist())


def test_unknown_provider_columns_are_preserved(yf_frame):
    yf_frame["Repaired?"] = False
    assert "repaired" in normalize_history(yf_frame, AAPL).columns


def test_missing_adj_close_is_a_warning_not_an_error():
    bars = normalize_history(make_yf_frame(adj=False), AAPL)
    report = validate_bars(bars, START, END)
    assert report.ok
    assert any("adj_close" in w for w in report.warnings)


@pytest.mark.parametrize("order", ["field_first", "ticker_first"])
def test_multiindex_columns_are_flattened(yf_frame, order):
    pairs = [(c, "AAPL") if order == "field_first" else ("AAPL", c) for c in yf_frame.columns]
    multi = yf_frame.copy()
    multi.columns = pd.MultiIndex.from_tuples(pairs)
    assert list(flatten_columns(multi, "AAPL").columns) == list(yf_frame.columns)


def test_session_date_is_exchange_local():
    # Kolkata midnight is the previous day in UTC; the session date must not shift.
    idx = pd.DatetimeIndex(["2024-06-03 00:00:00+05:30"]).tz_convert("Asia/Kolkata")
    assert session_dates(idx, "Asia/Kolkata").iloc[0] == date(2024, 6, 3)
    # Same when re-read from CSV strings, including mixed DST offsets in New York.
    text = pd.Index(["2024-03-08 00:00:00-05:00", "2024-03-11 00:00:00-04:00"])
    assert list(session_dates(text, "America/New_York")) == [date(2024, 3, 8), date(2024, 3, 11)]


def test_clean_frame_validates(yf_frame):
    report = validate_bars(normalize_history(yf_frame, AAPL), START, END)
    assert report.ok, report.errors
    assert report.stats["rows"] == 30


def test_ohlc_invariant_violation_is_an_error(yf_frame):
    yf_frame.iloc[3, yf_frame.columns.get_loc("High")] = yf_frame["Low"].iloc[3] - 5
    report = validate_bars(normalize_history(yf_frame, AAPL), START, END)
    assert any("High <" in e for e in report.errors)


def test_nonpositive_and_negative_volume_are_errors(yf_frame):
    yf_frame.iloc[0, yf_frame.columns.get_loc("Low")] = -1
    yf_frame.iloc[1, yf_frame.columns.get_loc("Volume")] = -10
    errors = validate_bars(normalize_history(yf_frame, AAPL), START, END).errors
    assert any("non-positive" in e for e in errors)
    assert any("negative volume" in e for e in errors)


def test_duplicates_and_unsorted_dates_are_errors(yf_frame):
    shuffled = pd.concat([yf_frame.iloc[[5]], yf_frame])
    errors = validate_bars(normalize_history(shuffled, AAPL), START, END).errors
    assert any("duplicate" in e for e in errors)
    assert any("not sorted" in e for e in errors)


def test_missing_values_are_kept_not_forward_filled(yf_frame):
    yf_frame.iloc[4, yf_frame.columns.get_loc("Close")] = np.nan
    bars = normalize_history(yf_frame, AAPL)
    report = validate_bars(bars, START, END)
    assert np.isnan(bars["close"].iloc[4])
    assert report.ok
    assert any("missing OHLC" in w for w in report.warnings)


def test_gaps_and_splits_are_reported_as_warnings(yf_frame):
    gapped = yf_frame.drop(yf_frame.index[10:18])
    gapped.iloc[2, gapped.columns.get_loc("Stock Splits")] = 4.0
    report = validate_bars(normalize_history(gapped, AAPL), START, END)
    assert report.ok
    assert any("gap of" in w for w in report.warnings)
    assert any("stock split 4.0" in w for w in report.warnings)
    assert report.stats["split_events"] == 1


def test_rows_outside_requested_range_are_errors(yf_frame):
    report = validate_bars(normalize_history(yf_frame, AAPL), date(2024, 1, 10), END)
    assert any("outside requested range" in e for e in report.errors)


def test_empty_frame_is_an_error():
    report = validate_bars(pd.DataFrame(), START, END)
    assert not report.ok


def _split_frame(post_split_divisor: float):
    frame = make_yf_frame()
    idx = 10
    frame.iloc[idx, frame.columns.get_loc("Stock Splits")] = 4.0
    for col in ["Open", "High", "Low", "Close", "Adj Close"]:
        frame.iloc[idx:, frame.columns.get_loc(col)] /= post_split_divisor
    return frame


def test_split_adjusted_ohlc_is_not_flagged():
    # Yahoo's normal behaviour: history rescaled, so no jump at the split date.
    report = validate_bars(normalize_history(_split_frame(1.0), AAPL), START, END)
    assert not any("NOT split-adjusted" in w for w in report.warnings)


def test_unadjusted_split_jump_is_flagged():
    report = validate_bars(normalize_history(_split_frame(4.0), AAPL), START, END)
    assert any("NOT split-adjusted" in w for w in report.warnings)
