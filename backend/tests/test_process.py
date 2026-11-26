import json

import numpy as np
import pandas as pd
import pytest

from conftest import make_yf_frame
from finsight.data.process import (BAR_COLUMNS, SnapshotIntegrityError, canonical_bars,
                                   content_hash, process_snapshot)
from finsight.data.symbols import get_instrument
from snapshot_helpers import write_snapshot


def test_processing_is_deterministic(tmp_path):
    raw = write_snapshot(tmp_path)
    first = process_snapshot(raw, tmp_path)
    assert first.wrote_file
    second = process_snapshot(raw, tmp_path)
    assert not second.wrote_file  # existing output reused, hash re-verified
    assert first.content_hash == second.content_hash
    reread = pd.read_parquet(first.processed_path)
    reread["session_date"] = pd.to_datetime(reread["session_date"]).dt.date
    assert content_hash(canonical_bars_from(reread)) == first.content_hash


def canonical_bars_from(frame):
    frame = frame[BAR_COLUMNS].copy()
    frame["volume"] = frame["volume"].astype("Int64")
    return frame


def test_processed_sidecar_records_provenance_and_policy(tmp_path):
    raw = write_snapshot(tmp_path)
    out = process_snapshot(raw, tmp_path)
    meta = json.loads(out.processed_path.with_suffix(".json").read_text())
    assert meta["source_raw_sha256"] == out.raw_sha256
    assert meta["rows_excluded"] == 0 and meta["repairs"] == "none"
    assert meta["transform_version"] == "bars-v1"
    assert out.processed_path.is_relative_to(tmp_path / "processed" / "bars" / "usa" / "AAPL")


def test_tampered_raw_file_is_refused(tmp_path):
    raw = write_snapshot(tmp_path)
    raw.write_text(raw.read_text().replace("2024-01-03", "2024-01-04", 1), encoding="utf-8")
    with pytest.raises(SnapshotIntegrityError, match="hash"):
        process_snapshot(raw, tmp_path)


def test_missing_manifest_is_refused(tmp_path):
    raw = write_snapshot(tmp_path)
    raw.with_name(raw.name[:-4] + ".manifest.json").unlink()
    with pytest.raises(SnapshotIntegrityError, match="manifest"):
        process_snapshot(raw, tmp_path)


def test_non_reproducible_output_is_detected(tmp_path):
    raw = write_snapshot(tmp_path)
    out = process_snapshot(raw, tmp_path)
    sidecar = out.processed_path.with_suffix(".json")
    meta = json.loads(sidecar.read_text())
    meta["content_hash"] = "0" * 64
    sidecar.write_text(json.dumps(meta))
    with pytest.raises(SnapshotIntegrityError, match="not reproducible"):
        process_snapshot(raw, tmp_path)
    assert process_snapshot(raw, tmp_path, force=True).wrote_file


def test_missing_values_stay_missing_and_no_rows_are_dropped():
    frame = make_yf_frame()
    frame.iloc[5, frame.columns.get_loc("Close")] = np.nan
    frame.iloc[6, frame.columns.get_loc("Volume")] = np.nan
    bars = canonical_bars(frame, get_instrument("AAPL"))
    assert len(bars) == len(frame)
    assert np.isnan(bars["close"].iloc[5])
    assert pd.isna(bars["volume"].iloc[6])
    assert bars["close"].iloc[6] == pytest.approx(frame["Close"].iloc[6])  # no forward fill


def test_missing_adj_close_column_becomes_null_column():
    bars = canonical_bars(make_yf_frame(adj=False), get_instrument("AAPL"))
    assert list(bars.columns) == BAR_COLUMNS
    assert bars["adj_close"].isna().all()
