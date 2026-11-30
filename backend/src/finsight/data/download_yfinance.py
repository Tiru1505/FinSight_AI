"""Download, validate and snapshot daily OHLCV for the starter universe.

Examples (from the repo root, with the venv active):
    finsight-download                       # download all 8 symbols, ~5 years
    finsight-download --symbols AAPL ^NSEI  # a subset
    finsight-download --dry-run             # fetch + validate, write nothing
    finsight-download --validate-existing   # re-check saved snapshots, no network
    finsight-download --force               # replace today's snapshot on purpose

Exit status is 0 only when every requested symbol was fetched (or found) and
passed validation. Successful symbols are always saved even if others fail.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from finsight.data.manifest import build_manifest, sha256_file, write_manifest
from finsight.data.normalize import normalize_history
from finsight.data.provider import (FetchResult, MarketDataProvider, ProviderError,
                                    YFinanceProvider)
from finsight.data.symbols import STARTER_UNIVERSE, Instrument, get_instrument
from finsight.data.validate import validate_bars

log = logging.getLogger("finsight.download")
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_RAW_ROOT = REPO_ROOT / "data" / "raw"
SNAPSHOT_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})_(\d{8})\.csv$")


@dataclass
class SymbolResult:
    symbol: str
    market: str
    status: str  # saved | dry_run | validated | exists | invalid | failed
    rows: int = 0
    first_session: str | None = None
    last_session: str | None = None
    missing_ohlc_rows: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in {"saved", "dry_run", "validated", "exists"} and not self.errors


def snapshot_stem(inst: Instrument, start: date, end_exclusive: date, downloaded: datetime) -> str:
    return f"{inst.safe_name}_1d_{start}_{end_exclusive}_{downloaded:%Y%m%d}"


def live_session_warning(inst: Instrument, last_session: str | None, now_utc: datetime) -> str | None:
    """Warn when the last bar is today's session and the exchange has not closed yet
    (plus a 30-minute buffer): that bar may be a partial, still-changing session."""
    if not last_session:
        return None
    local_now = now_utc.astimezone(ZoneInfo(inst.timezone))
    hh, mm = map(int, inst.session_close.split(":"))
    closed_at = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(minutes=30)
    if last_session == local_now.date().isoformat() and local_now < closed_at:
        return (f"last bar {last_session} was downloaded before the {inst.session_close} "
                f"{inst.timezone} close; it may be an incomplete live session")
    return None


def _write_atomic_csv(frame: pd.DataFrame, path: Path) -> None:
    tmp = path.with_suffix(".csv.tmp")
    frame.to_csv(tmp)
    tmp.replace(path)


def _write_parquet(frame: pd.DataFrame, path: Path) -> str | None:
    """Return a warning string instead of raising: Parquet is optional, CSV is the record."""
    try:
        tmp = path.with_suffix(".parquet.tmp")
        frame.to_parquet(tmp)
        tmp.replace(path)
        return None
    except ImportError as exc:
        return f"Parquet not written (engine missing: {exc}); CSV snapshot is complete"
    except Exception as exc:  # surfaced in the manifest, CSV already safely on disk
        return f"Parquet not written ({type(exc).__name__}: {exc}); CSV snapshot is complete"


def _summarize(inst: Instrument, status: str, bars: pd.DataFrame | None, report) -> SymbolResult:
    res = SymbolResult(inst.symbol, inst.market, status)
    if bars is not None:
        res.rows = len(bars)
        res.missing_ohlc_rows = int(bars[["open", "high", "low", "close"]].isna().any(axis=1).sum()) \
            if {"open", "high", "low", "close"} <= set(bars.columns) else 0
    if report is not None:
        res.first_session = report.stats.get("first_session")
        res.last_session = report.stats.get("last_session")
        res.warnings = list(report.warnings)
        res.errors = list(report.errors)
        if report.errors and status in {"saved", "dry_run", "validated", "exists"}:
            res.status = "invalid"
    return res


def process_symbol(
    inst: Instrument,
    provider: MarketDataProvider,
    *,
    start: date,
    end_exclusive: date,
    raw_root: Path,
    dry_run: bool = False,
    force: bool = False,
    now: datetime | None = None,
) -> SymbolResult:
    downloaded = now or datetime.now(timezone.utc)
    out_dir = raw_root / inst.market / inst.safe_name
    stem = snapshot_stem(inst, start, end_exclusive, downloaded)
    csv_path = out_dir / f"{stem}.csv"

    if csv_path.exists() and not force and not dry_run:
        log.info("%s: snapshot %s already exists; validating it (use --force to replace)",
                 inst.symbol, csv_path.name)
        res = validate_snapshot(inst, csv_path, raw_root)
        res.status = "exists" if res.ok else res.status
        return res

    try:
        fetch: FetchResult = provider.fetch_daily(inst.symbol, start, end_exclusive)
    except ProviderError as exc:
        return SymbolResult(inst.symbol, inst.market, "failed", errors=[str(exc)])

    try:
        bars = normalize_history(fetch.frame, inst)
    except ValueError as exc:
        return SymbolResult(inst.symbol, inst.market, "failed", errors=[f"normalize: {exc}"])
    report = validate_bars(bars, start, end_exclusive)
    live = live_session_warning(inst, report.stats.get("last_session"), downloaded)
    if live:
        report.warnings.append(live)

    if dry_run:
        return _summarize(inst, "dry_run", bars, report)

    # Raw provider response is saved even when validation fails: raw files are the
    # immutable record, and the manifest marks them invalid.
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_atomic_csv(fetch.frame, csv_path)
    files = [csv_path]
    extra_warnings: list[str] = []
    pq_path = out_dir / f"{stem}.parquet"
    pq_warning = _write_parquet(fetch.frame, pq_path)
    if pq_warning:
        log.warning("%s: %s", inst.symbol, pq_warning)
        extra_warnings.append(pq_warning)
    else:
        files.append(pq_path)

    manifest = build_manifest(
        instrument=inst, fetch=fetch, bars=bars, report=report, start=start,
        end_exclusive=end_exclusive, downloaded_at=downloaded, files=files,
        root=raw_root.parent.parent if raw_root.name == "raw" else raw_root,
        warnings=extra_warnings,
    )
    manifest_path = out_dir / f"{stem}.manifest.json"
    write_manifest(manifest, manifest_path)

    res = _summarize(inst, "saved", bars, report)
    res.warnings += extra_warnings
    res.files = [p.name for p in files + [manifest_path]]
    return res


def read_raw_snapshot(csv_path: Path) -> pd.DataFrame:
    """Read a raw CSV back with the provider's timestamp index intact."""
    frame = pd.read_csv(csv_path, index_col=0)
    frame.index = pd.Index(frame.index.astype(str), name=frame.index.name)
    return frame


def validate_snapshot(inst: Instrument, csv_path: Path, raw_root: Path) -> SymbolResult:
    m = SNAPSHOT_RE.search(csv_path.name)
    if not m:
        return SymbolResult(inst.symbol, inst.market, "failed", errors=[f"unrecognized name {csv_path.name}"])
    start, end_exclusive = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
    bars = normalize_history(read_raw_snapshot(csv_path), inst)
    report = validate_bars(bars, start, end_exclusive)
    res = _summarize(inst, "validated", bars, report)
    res.files = [csv_path.name]

    manifest_path = csv_path.with_name(csv_path.name[:-4] + ".manifest.json")
    if not manifest_path.exists():
        res.errors.append("manifest missing")
    else:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        recorded = {Path(f["path"]).name: f["sha256"] for f in manifest.get("files", [])}
        if recorded.get(csv_path.name) != sha256_file(csv_path):
            res.errors.append("CSV hash does not match manifest (file changed after download)")
    if res.errors:
        res.status = "invalid"
    return res


def latest_snapshot(inst: Instrument, raw_root: Path) -> Path | None:
    candidates = sorted((raw_root / inst.market / inst.safe_name).glob(f"{inst.safe_name}_1d_*.csv"),
                        # Download date first; two downloads on one day differ by the last day they cover.
                        key=lambda p: (m[3], m[2]) if (m := SNAPSHOT_RE.search(p.name)) else ("", ""))
    return candidates[-1] if candidates else None


def print_summary(results: list[SymbolResult]) -> None:
    head = f"{'symbol':<12}{'market':<7}{'status':<10}{'rows':>6}  {'first':<11}{'last':<11}{'NaN':>4}{'warn':>5}"
    print("\n" + head + "\n" + "-" * len(head))
    for r in results:
        print(f"{r.symbol:<12}{r.market:<7}{r.status:<10}{r.rows:>6}  {r.first_session or '-':<11}"
              f"{r.last_session or '-':<11}{r.missing_ohlc_rows:>4}{len(r.warnings):>5}")
    for r in results:
        for e in r.errors:
            print(f"  ERROR   {r.symbol}: {e}")
        for w in r.warnings[:5]:
            print(f"  warning {r.symbol}: {w}")
        if len(r.warnings) > 5:
            print(f"  warning {r.symbol}: ... {len(r.warnings) - 5} more in the manifest")
    failed = [r.symbol for r in results if not r.ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} symbols OK"
          + (f"; failed: {', '.join(failed)}" if failed else ""))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    today = date.today()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+", help="subset of configured symbols (default: all)")
    p.add_argument("--start", type=date.fromisoformat, help="inclusive start, default end-5y")
    p.add_argument("--end", type=date.fromisoformat,
                   help="inclusive last calendar day to request (default today); "
                        "the provider's exclusive bound is end+1 day")
    p.add_argument("--out", type=Path, default=DEFAULT_RAW_ROOT, help="raw output root")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="fetch and validate, write nothing")
    mode.add_argument("--validate-existing", action="store_true", help="validate latest saved snapshots, no network")
    p.add_argument("--force", action="store_true", help="replace an existing same-day snapshot")
    p.add_argument("--max-attempts", type=int, default=3)
    p.add_argument("--pause", type=float, default=1.0, help="seconds between symbols (be polite)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    args.end = args.end or today
    if args.start is None:
        try:
            args.start = args.end.replace(year=args.end.year - 5)
        except ValueError:  # Feb 29 -> Feb 28
            args.start = args.end.replace(year=args.end.year - 5, day=28)
    if args.start > args.end:
        p.error("--start must be on or before --end")
    return args


def main(argv: list[str] | None = None, provider: MarketDataProvider | None = None,
         sleep=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        instruments = [get_instrument(s) for s in args.symbols] if args.symbols else list(STARTER_UNIVERSE)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    end_exclusive = args.end + timedelta(days=1)
    raw_root: Path = args.out

    results: list[SymbolResult] = []
    if args.validate_existing:
        for inst in instruments:
            snap = latest_snapshot(inst, raw_root)
            results.append(validate_snapshot(inst, snap, raw_root) if snap else
                           SymbolResult(inst.symbol, inst.market, "failed", errors=["no saved snapshot"]))
    else:
        import time
        provider = provider or YFinanceProvider(max_attempts=args.max_attempts)
        pause = sleep or time.sleep
        for i, inst in enumerate(instruments):
            if i:
                pause(args.pause)  # sequential and spaced: no aggressive parallel requests
            log.info("%s: requesting %s .. %s (exclusive)", inst.symbol, args.start, end_exclusive)
            results.append(process_symbol(inst, provider, start=args.start, end_exclusive=end_exclusive,
                                          raw_root=raw_root, dry_run=args.dry_run, force=args.force))

    print_summary(results)
    if not args.dry_run and not args.validate_existing:
        summary_dir = raw_root / "_summaries"
        summary_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        (summary_dir / f"download_summary_{stamp}.json").write_text(
            json.dumps({"start": str(args.start), "end_exclusive": str(end_exclusive),
                        "results": [r.__dict__ for r in results]}, indent=2, default=str),
            encoding="utf-8")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
