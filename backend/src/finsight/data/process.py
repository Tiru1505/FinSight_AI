"""Reproducible raw -> processed transform for daily bars.

Input: one immutable raw snapshot (CSV + manifest) under data/raw/.
Output: data/processed/bars/<market>/<SAFE>/<stem>.parquet plus a .json sidecar.

The transform is deterministic: the same raw file and TRANSFORM_VERSION always give
the same content hash. If an existing processed file has a different hash, that's a
reproducibility failure and it raises instead of silently overwriting.

Policy (recorded in the sidecar): no rows are dropped, nothing is imputed or
forward-filled, and values are not repaired. OHLC is kept as the provider gives it
(split-adjusted, not dividend-adjusted); adj_close is split- and dividend-adjusted.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from finsight.data.download_yfinance import SNAPSHOT_RE, read_raw_snapshot
from finsight.data.manifest import sha256_file
from finsight.data.normalize import normalize_history
from finsight.data.symbols import Instrument, get_instrument
from finsight.data.validate import ValidationReport, validate_bars

TRANSFORM_VERSION = "bars-v1"
BAR_COLUMNS = ["session_date", "open", "high", "low", "close", "adj_close", "volume",
               "dividends", "stock_splits"]


class SnapshotIntegrityError(Exception):
    """Raw file is missing its manifest, was modified, or processing is not reproducible."""


@dataclass
class ProcessedSnapshot:
    instrument: Instrument
    raw_csv: Path
    raw_sha256: str
    manifest: dict
    bars: pd.DataFrame
    report: ValidationReport
    processed_path: Path
    content_hash: str
    requested_start: date
    requested_end_exclusive: date
    downloaded_at: datetime
    wrote_file: bool


def canonical_bars(raw_frame: pd.DataFrame, inst: Instrument) -> pd.DataFrame:
    norm = normalize_history(raw_frame, inst)
    for col in BAR_COLUMNS:
        if col not in norm.columns:
            norm[col] = pd.NA  # e.g. a provider without adj_close: stays missing
    bars = norm[BAR_COLUMNS].copy()
    bars["session_date"] = pd.to_datetime(bars["session_date"]).dt.date
    for col in ["open", "high", "low", "close", "adj_close", "dividends", "stock_splits"]:
        bars[col] = pd.to_numeric(bars[col], errors="coerce").astype("float64")
    bars["volume"] = pd.to_numeric(bars["volume"], errors="coerce").round().astype("Int64")
    return bars.reset_index(drop=True)


def content_hash(bars: pd.DataFrame) -> str:
    h = hashlib.sha256(TRANSFORM_VERSION.encode())
    h.update("|".join(bars.columns).encode())
    h.update(pd.util.hash_pandas_object(bars, index=False).to_numpy().tobytes())
    return h.hexdigest()


def process_snapshot(raw_csv: Path, data_root: Path, *, force: bool = False) -> ProcessedSnapshot:
    m = SNAPSHOT_RE.search(raw_csv.name)
    if not m:
        raise SnapshotIntegrityError(f"not a snapshot file name: {raw_csv.name}")
    manifest_path = raw_csv.with_name(raw_csv.name[:-4] + ".manifest.json")
    if not manifest_path.exists():
        raise SnapshotIntegrityError(f"manifest missing for {raw_csv.name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_sha = sha256_file(raw_csv)
    recorded = {Path(f["path"]).name: f["sha256"] for f in manifest.get("files", [])}
    if recorded.get(raw_csv.name) != raw_sha:
        raise SnapshotIntegrityError(f"{raw_csv.name} hash does not match its manifest")

    inst = get_instrument(manifest["symbol"])
    start, end_ex = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
    bars = canonical_bars(read_raw_snapshot(raw_csv), inst)
    report = validate_bars(bars, start, end_ex)
    digest = content_hash(bars)

    out_dir = data_root / "processed" / "bars" / inst.market / inst.safe_name
    out = out_dir / (raw_csv.stem + ".parquet")
    sidecar = out.with_suffix(".json")
    wrote = False
    if sidecar.exists() and not force:
        previous = json.loads(sidecar.read_text(encoding="utf-8"))
        if previous.get("content_hash") != digest:
            raise SnapshotIntegrityError(
                f"processing {raw_csv.name} is not reproducible: existing hash "
                f"{previous.get('content_hash', '?')[:12]} != new {digest[:12]} "
                f"(transform {previous.get('transform_version')} vs {TRANSFORM_VERSION})")
    if not out.exists() or force:
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".parquet.tmp")
        bars.to_parquet(tmp, index=False)
        tmp.replace(out)
        sidecar.write_text(json.dumps({
            "transform_version": TRANSFORM_VERSION,
            "content_hash": digest,
            "source_raw": raw_csv.relative_to(data_root.parent).as_posix()
            if raw_csv.is_relative_to(data_root.parent) else str(raw_csv),
            "source_raw_sha256": raw_sha,
            "symbol": inst.symbol,
            "rows": len(bars),
            "columns": BAR_COLUMNS,
            "rows_excluded": 0,
            "imputation": "none; missing provider values stay null",
            "repairs": "none",
            "price_views": "open/high/low/close split-adjusted, not dividend-adjusted; "
                           "adj_close split- and dividend-adjusted",
            "session_date": "exchange-local trading date",
            "validation": report.to_dict(),
        }, indent=2, default=str) + "\n", encoding="utf-8")
        wrote = True

    return ProcessedSnapshot(
        instrument=inst, raw_csv=raw_csv, raw_sha256=raw_sha, manifest=manifest, bars=bars,
        report=report, processed_path=out, content_hash=digest, requested_start=start,
        requested_end_exclusive=end_ex,
        downloaded_at=datetime.fromisoformat(manifest["downloaded_at_utc"]), wrote_file=wrote,
    )
