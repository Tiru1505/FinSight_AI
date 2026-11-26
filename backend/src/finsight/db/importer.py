"""Idempotent import of processed snapshots into PostgreSQL.

- Instruments are upserted from the configured starter universe.
- A snapshot is identified by (instrument, raw file SHA-256): importing the same file
  twice is a no-op.
- Bars are keyed by (instrument_id, session_date); duplicates are impossible.
- When a newer snapshot covers a date that already exists, the row is updated only if
  its values actually changed (Yahoo revises history). An older snapshot never
  overwrites values from a newer one. Unchanged rows keep the snapshot that first
  supplied them.
- Snapshots that fail validation are rejected, not imported.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from finsight.core.config import REPO_ROOT
from finsight.data.process import TRANSFORM_VERSION, ProcessedSnapshot
from finsight.data.symbols import STARTER_UNIVERSE
from finsight.db.models import DailyBar, DataSnapshot, Instrument

VALUE_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume", "dividends", "stock_splits"]


@dataclass
class ImportResult:
    symbol: str
    status: str  # imported | already_imported | rejected
    snapshot_id: int | None = None
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    reason: str | None = None


def ensure_instruments(session: Session) -> dict[str, int]:
    rows = [dict(symbol=i.symbol, market=i.market, exchange=i.exchange, currency=i.currency,
                 timezone=i.timezone, kind=i.kind) for i in STARTER_UNIVERSE]
    stmt = insert(Instrument).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Instrument.symbol],
        set_={c: stmt.excluded[c] for c in ("market", "exchange", "currency", "timezone", "kind")},
    )
    session.execute(stmt)
    return dict(session.execute(select(Instrument.symbol, Instrument.id)).all())


def _rows(processed: ProcessedSnapshot, instrument_id: int, snapshot_id: int) -> list[dict]:
    rows = []
    for rec in processed.bars.astype(object).where(processed.bars.notna(), None).to_dict("records"):
        row = {"instrument_id": instrument_id, "snapshot_id": snapshot_id,
               "session_date": rec["session_date"]}
        for col in VALUE_COLUMNS:
            v = rec[col]
            row[col] = None if v is None else (int(v) if col == "volume" else float(v))
        rows.append(row)
    return rows


def _rel(path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def import_snapshot(session: Session, processed: ProcessedSnapshot, *, batch_size: int = 1000) -> ImportResult:
    symbol = processed.instrument.symbol
    if not processed.report.ok:
        return ImportResult(symbol, "rejected", reason="; ".join(processed.report.errors))
    if not processed.manifest.get("validation", {}).get("ok", False):
        return ImportResult(symbol, "rejected", reason="manifest marks the download invalid")

    ids = ensure_instruments(session)
    instrument_id = ids[symbol]
    existing = session.scalar(select(DataSnapshot.id).where(
        DataSnapshot.instrument_id == instrument_id, DataSnapshot.raw_sha256 == processed.raw_sha256))
    if existing is not None:
        return ImportResult(symbol, "already_imported", snapshot_id=existing,
                            unchanged=len(processed.bars))

    stats = processed.report.stats
    snap = DataSnapshot(
        instrument_id=instrument_id,
        provider=processed.manifest["provider"],
        raw_path=_rel(processed.raw_csv),
        raw_sha256=processed.raw_sha256,
        processed_path=_rel(processed.processed_path),
        processed_content_hash=processed.content_hash,
        transform_version=TRANSFORM_VERSION,
        requested_start=processed.requested_start,
        requested_end_exclusive=processed.requested_end_exclusive,
        first_session=stats.get("first_session"),
        last_session=stats.get("last_session"),
        row_count=len(processed.bars),
        downloaded_at=processed.downloaded_at,
        manifest=processed.manifest,
    )
    session.add(snap)
    session.flush()

    count = lambda: session.scalar(select(func.count()).select_from(DailyBar)
                                   .where(DailyBar.instrument_id == instrument_id))
    before = count()
    rows = _rows(processed, instrument_id, snap.id)

    # Snapshots of this instrument downloaded at or after this one: rows they supplied
    # must not be overwritten by this (older or same-time) download.
    newer_ids = session.scalars(select(DataSnapshot.id).where(
        DataSnapshot.instrument_id == instrument_id,
        DataSnapshot.id != snap.id,
        DataSnapshot.downloaded_at >= processed.downloaded_at)).all()
    affected = 0
    for i in range(0, len(rows), batch_size):
        stmt = insert(DailyBar).values(rows[i:i + batch_size])
        ex = stmt.excluded
        changed = (tuple_(*[getattr(DailyBar, c) for c in VALUE_COLUMNS])
                   .is_distinct_from(tuple_(*[ex[c] for c in VALUE_COLUMNS])))
        stmt = stmt.on_conflict_do_update(
            index_elements=[DailyBar.instrument_id, DailyBar.session_date],
            set_={**{c: ex[c] for c in VALUE_COLUMNS}, "snapshot_id": ex.snapshot_id,
                  "ingested_at": func.now()},
            where=changed & DailyBar.snapshot_id.not_in(newer_ids) if newer_ids else changed,
        ).returning(DailyBar.session_date)
        affected += len(session.execute(stmt).all())

    inserted = count() - before
    updated = affected - inserted
    return ImportResult(symbol, "imported", snapshot_id=snap.id, inserted=inserted,
                        updated=updated, unchanged=len(rows) - affected)
