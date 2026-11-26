"""Per-snapshot JSON manifests recording provenance and validation results."""

from __future__ import annotations

import hashlib
import json
import platform
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from finsight.data.provider import FetchResult
from finsight.data.symbols import Instrument
from finsight.data.validate import ValidationReport

MANIFEST_VERSION = 2  # v2: corrected price_views wording (v1 said OHLC was unadjusted)
INDEX_TREATMENT = (
    "Provider index is tz-aware midnight in the exchange zone. session_date = that "
    "timestamp converted to the instrument timezone, then its calendar date. "
    "Session dates are exchange-local and are not aligned across markets."
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(
    *,
    instrument: Instrument,
    fetch: FetchResult,
    bars: pd.DataFrame,
    report: ValidationReport,
    start: date,
    end_exclusive: date,
    downloaded_at: datetime,
    files: list[Path],
    root: Path,
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "manifest_version": MANIFEST_VERSION,
        "symbol": instrument.symbol,
        "market": instrument.market,
        "exchange": instrument.exchange,
        "currency": instrument.currency,
        "timezone": instrument.timezone,
        "kind": instrument.kind,
        "provider": fetch.provider,
        "downloaded_at_utc": downloaded_at.isoformat(),
        "requested": {"start": start.isoformat(), "end_exclusive": end_exclusive.isoformat()},
        "returned": {"first_session": report.stats.get("first_session"),
                     "last_session": report.stats.get("last_session")},
        "parameters": fetch.parameters,
        "versions": fetch.library_versions | {"python": platform.python_version()},
        "attempts": fetch.attempts,
        "attempt_errors": fetch.attempt_errors,
        "row_count": len(bars),
        "raw_columns": [str(c) for c in fetch.frame.columns],
        "normalized_columns": list(bars.columns),
        "index_treatment": INDEX_TREATMENT,
        "price_views": {
            "raw": "open/high/low/close with auto_adjust=False: Yahoo applies SPLIT adjustment "
                   "retroactively but NOT dividend adjustment; not as-traded prices",
            "adjusted": "adj_close is the provider's split+dividend adjusted close; "
                        "use it (not raw close) for return targets",
        },
        "null_counts": report.stats.get("null_counts", {}),
        "validation": report.to_dict(),
        "warnings": warnings,
        "files": [
            {"path": p.relative_to(root).as_posix(), "sha256": sha256_file(p), "bytes": p.stat().st_size}
            for p in files
        ],
        "caveats": [
            "yfinance is an unofficial library for Yahoo Finance data; personal/research/educational use only.",
            "Yahoo history can be revised; this is not point-in-time and excludes delisted constituents.",
        ],
    }


def write_manifest(manifest: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
