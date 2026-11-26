import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from conftest import FakeProvider, make_yf_frame
from finsight.data import download_yfinance as dl
from finsight.data import provider as prov
from finsight.data.provider import (PermanentProviderError, TransientProviderError,
                                    YFinanceProvider, with_retries)
from finsight.data.symbols import get_instrument

START, END_EX = date(2024, 1, 2), date(2024, 2, 13)
NOW = datetime(2024, 2, 13, 12, 0, tzinfo=timezone.utc)
ARGS = ["--start", "2024-01-02", "--end", "2024-02-12"]


def _frames():
    return {"AAPL": make_yf_frame(seed=1), "^NSEI": make_yf_frame(tz="Asia/Kolkata", seed=2)}


# ---- retries ---------------------------------------------------------------

def test_transient_errors_are_retried_with_backoff():
    sleeps, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("reset by peer")
        return "ok"

    out, attempts, errors = with_retries(flaky, max_attempts=3, base_delay=1, sleep=sleeps.append)
    assert out == "ok" and attempts == 3
    assert sleeps == [1, 2]
    assert len(errors) == 2


def test_transient_errors_exhaust_and_raise():
    def always():
        raise TimeoutError("slow")

    with pytest.raises(TransientProviderError):
        with_retries(always, max_attempts=2, base_delay=0, sleep=lambda s: None)


def test_permanent_errors_are_not_retried():
    calls = []

    def gone():
        calls.append(1)
        raise PermanentProviderError("delisted")

    with pytest.raises(PermanentProviderError):
        with_retries(gone, max_attempts=5, base_delay=0, sleep=lambda s: None)
    assert len(calls) == 1


def test_yfinance_provider_uses_documented_parameters(monkeypatch):
    """Mock the yfinance module itself: no network."""
    seen = {}

    class FakeTicker:
        def __init__(self, symbol):
            seen["symbol"] = symbol

        def history(self, **kwargs):
            seen.update(kwargs)
            return make_yf_frame()

    fake_yf = SimpleNamespace(Ticker=FakeTicker, __version__="test",
                              config=SimpleNamespace(debug=SimpleNamespace(hide_exceptions=True)))
    monkeypatch.setitem(__import__("sys").modules, "yfinance", fake_yf)
    result = YFinanceProvider(sleep=lambda s: None).fetch_daily("AAPL", START, END_EX)
    assert fake_yf.config.debug.hide_exceptions is False
    assert seen["start"] == "2024-01-02" and seen["end"] == "2024-02-13"
    assert seen["auto_adjust"] is False and seen["actions"] is True and seen["repair"] is False
    assert seen["interval"] == "1d"
    assert result.library_versions["yfinance"] == "test"


def test_yfinance_empty_response_is_permanent(monkeypatch):
    class EmptyTicker:
        def __init__(self, s): ...
        def history(self, **kw):
            return pd.DataFrame()

    fake_yf = SimpleNamespace(Ticker=EmptyTicker, __version__="t",
                              config=SimpleNamespace(debug=SimpleNamespace(hide_exceptions=True)))
    monkeypatch.setitem(__import__("sys").modules, "yfinance", fake_yf)
    with pytest.raises(PermanentProviderError):
        YFinanceProvider(sleep=lambda s: None).fetch_daily("AAPL", START, END_EX)


def test_error_classification():
    assert isinstance(prov._classify(ValueError("x")), PermanentProviderError)
    assert isinstance(prov._classify(type("YFRateLimitError", (Exception,), {})("429")),
                      TransientProviderError)


# ---- CLI / snapshots ------------------------------------------------------

def test_end_date_is_inclusive_for_user_and_exclusive_for_provider(tmp_path):
    fake = FakeProvider({"AAPL": make_yf_frame()})
    dl.main([*ARGS, "--symbols", "AAPL", "--out", str(tmp_path)], provider=fake, sleep=lambda s: None)
    assert fake.calls == [("AAPL", date(2024, 1, 2), date(2024, 2, 13))]


def test_download_writes_partitioned_snapshots_and_manifest(tmp_path):
    fake = FakeProvider(_frames())
    code = dl.main([*ARGS, "--symbols", "AAPL", "^NSEI", "--out", str(tmp_path)],
                   provider=fake, sleep=lambda s: None)
    assert code == 0
    usa = list((tmp_path / "usa" / "AAPL").glob("*.csv"))
    india = list((tmp_path / "india" / "IDX_NSEI").glob("*.csv"))
    assert len(usa) == 1 and len(india) == 1
    assert list((tmp_path / "usa" / "AAPL").glob("*.parquet"))

    manifest = json.loads(next((tmp_path / "usa" / "AAPL").glob("*.manifest.json")).read_text())
    for key in ["requested", "returned", "downloaded_at_utc", "parameters", "versions", "row_count",
                "raw_columns", "null_counts", "files", "validation", "index_treatment", "caveats"]:
        assert key in manifest
    assert manifest["row_count"] == 30
    assert manifest["validation"]["ok"] is True
    assert all(len(f["sha256"]) == 64 for f in manifest["files"])
    assert list((tmp_path / "_summaries").glob("download_summary_*.json"))


def test_one_failed_symbol_does_not_block_others_and_exits_nonzero(tmp_path, capsys):
    responses = _frames() | {"AAPL": PermanentProviderError("AAPL: delisted?")}
    code = dl.main([*ARGS, "--symbols", "AAPL", "^NSEI", "--out", str(tmp_path)],
                   provider=FakeProvider(responses), sleep=lambda s: None)
    assert code == 1
    assert list((tmp_path / "india" / "IDX_NSEI").glob("*.csv"))
    assert not (tmp_path / "usa" / "AAPL").exists()
    assert "failed: AAPL" in capsys.readouterr().out


def test_invalid_data_is_saved_but_marked_and_exits_nonzero(tmp_path):
    bad = make_yf_frame()
    bad.iloc[0, bad.columns.get_loc("High")] = 1.0
    code = dl.main([*ARGS, "--symbols", "AAPL", "--out", str(tmp_path)],
                   provider=FakeProvider({"AAPL": bad}), sleep=lambda s: None)
    assert code == 1
    manifest = json.loads(next((tmp_path / "usa" / "AAPL").glob("*.manifest.json")).read_text())
    assert manifest["validation"]["ok"] is False


def test_dry_run_writes_nothing(tmp_path):
    code = dl.main([*ARGS, "--symbols", "AAPL", "--out", str(tmp_path), "--dry-run"],
                   provider=FakeProvider(_frames()), sleep=lambda s: None)
    assert code == 0
    assert not any(tmp_path.rglob("*.csv"))


def test_existing_snapshot_is_not_overwritten_without_force(tmp_path):
    inst = get_instrument("AAPL")
    first = FakeProvider({"AAPL": make_yf_frame(seed=1)})
    dl.process_symbol(inst, first, start=START, end_exclusive=END_EX, raw_root=tmp_path, now=NOW)
    csv = next((tmp_path / "usa" / "AAPL").glob("*.csv"))
    before = csv.read_bytes()

    second = FakeProvider({"AAPL": make_yf_frame(seed=99)})
    res = dl.process_symbol(inst, second, start=START, end_exclusive=END_EX, raw_root=tmp_path, now=NOW)
    assert res.status == "exists" and second.calls == []
    assert csv.read_bytes() == before

    res = dl.process_symbol(inst, second, start=START, end_exclusive=END_EX, raw_root=tmp_path,
                            now=NOW, force=True)
    assert res.status == "saved"
    assert csv.read_bytes() != before


def test_validate_existing_round_trips_and_detects_tampering(tmp_path):
    dl.main([*ARGS, "--symbols", "AAPL", "^NSEI", "--out", str(tmp_path)],
            provider=FakeProvider(_frames()), sleep=lambda s: None)
    assert dl.main(["--validate-existing", "--symbols", "AAPL", "^NSEI", "--out", str(tmp_path)]) == 0

    csv = next((tmp_path / "usa" / "AAPL").glob("*.csv"))
    csv.write_text(csv.read_text() + "\n", encoding="utf-8")
    assert dl.main(["--validate-existing", "--symbols", "AAPL", "--out", str(tmp_path)]) == 1


def test_parquet_failure_is_a_warning_not_data_loss(tmp_path, monkeypatch):
    def boom(self, *a, **k):
        raise ImportError("no pyarrow")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", boom)
    res = dl.process_symbol(get_instrument("AAPL"), FakeProvider({"AAPL": make_yf_frame()}),
                            start=START, end_exclusive=END_EX, raw_root=tmp_path, now=NOW)
    assert res.ok
    assert any("Parquet not written" in w for w in res.warnings)
    assert list((tmp_path / "usa" / "AAPL").glob("*.csv"))


def test_unknown_symbol_exits_with_usage_error(tmp_path):
    assert dl.main(["--symbols", "DOGE", "--out", str(tmp_path)], provider=FakeProvider({})) == 2


def test_partial_live_session_is_flagged():
    inst = get_instrument("RELIANCE.NS")
    during = datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc)  # 11:30 IST, market open
    after = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)  # 17:30 IST, closed
    assert dl.live_session_warning(inst, "2026-11-26", during)
    assert dl.live_session_warning(inst, "2026-11-26", after) is None
    assert dl.live_session_warning(inst, "2026-11-25", during) is None
