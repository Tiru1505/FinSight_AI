"""Process raw snapshots and import them into PostgreSQL.

    finsight-import                      # latest snapshot per configured symbol
    finsight-import --all-snapshots      # every snapshot, oldest download first
    finsight-import --symbols AAPL ^NSEI
    finsight-import --process-only       # raw -> processed files, no database

Run `alembic upgrade head` (from backend/) first. Safe to run repeatedly.
Exit status is non-zero if any snapshot is rejected or fails.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from finsight.core.config import data_root
from finsight.data.download_yfinance import SNAPSHOT_RE, latest_snapshot
from finsight.data.process import SnapshotIntegrityError, process_snapshot
from finsight.data.symbols import STARTER_UNIVERSE, get_instrument

log = logging.getLogger("finsight.import")


def find_snapshots(instruments, raw_root: Path, all_snapshots: bool) -> list[Path]:
    found: list[Path] = []
    for inst in instruments:
        if all_snapshots:
            found += list((raw_root / inst.market / inst.safe_name).glob(f"{inst.safe_name}_1d_*.csv"))
        elif (snap := latest_snapshot(inst, raw_root)) is not None:
            found.append(snap)
        else:
            log.warning("%s: no raw snapshot found under %s", inst.symbol, raw_root)
    return sorted(found, key=lambda p: SNAPSHOT_RE.search(p.name).group(3))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--all-snapshots", action="store_true")
    p.add_argument("--data-root", type=Path, default=None)
    p.add_argument("--database-url", default=None)
    p.add_argument("--process-only", action="store_true")
    p.add_argument("--force-reprocess", action="store_true",
                   help="rewrite processed files even if they exist (e.g. after a transform change)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    root = args.data_root or data_root()
    try:
        instruments = [get_instrument(s) for s in args.symbols] if args.symbols else list(STARTER_UNIVERSE)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    snapshots = find_snapshots(instruments, root / "raw", args.all_snapshots)
    if not snapshots:
        log.error("nothing to import; run finsight-download first")
        return 1

    session_factory = None
    if not args.process_only:
        from finsight.db.importer import import_snapshot
        from finsight.db.session import make_engine, make_session_factory
        session_factory = make_session_factory(make_engine(args.database_url))

    ok = True
    print(f"\n{'symbol':<12}{'snapshot':<52}{'status':<18}{'ins':>6}{'upd':>6}{'same':>6}")
    for raw in snapshots:
        try:
            processed = process_snapshot(raw, root, force=args.force_reprocess)
        except SnapshotIntegrityError as exc:
            ok = False
            print(f"{'?':<12}{raw.name:<52}{'integrity_error':<18}")
            print(f"  ERROR {exc}")
            continue
        sym = processed.instrument.symbol
        if session_factory is None:
            status = "processed" if processed.report.ok else "invalid"
            ok &= processed.report.ok
            print(f"{sym:<12}{raw.name:<52}{status:<18}")
            continue
        with session_factory.begin() as session:  # one transaction per snapshot
            res = import_snapshot(session, processed)
        ok &= res.status != "rejected"
        print(f"{sym:<12}{raw.name:<52}{res.status:<18}{res.inserted:>6}{res.updated:>6}{res.unchanged:>6}")
        if res.reason:
            print(f"  REJECTED {res.reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
