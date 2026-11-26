"""Read-side queries used by the API. Parameterized only; no raw SQL from callers."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finsight.db.models import DailyBar, DataSnapshot, Instrument


def instruments_with_coverage(session: Session, market: str | None = None):
    """(Instrument, bar_count, first, last, newest_downloaded_at, provider) per instrument."""
    cov = (select(DailyBar.instrument_id,
                  func.count().label("n"),
                  func.min(DailyBar.session_date).label("first"),
                  func.max(DailyBar.session_date).label("last"))
           .group_by(DailyBar.instrument_id).subquery())
    newest = (select(DataSnapshot.instrument_id,
                     func.max(DataSnapshot.downloaded_at).label("downloaded_at"))
              .where(DataSnapshot.id.in_(select(DailyBar.snapshot_id).distinct()))
              .group_by(DataSnapshot.instrument_id).subquery())
    provider = (select(DataSnapshot.instrument_id, DataSnapshot.provider, DataSnapshot.downloaded_at)
                .subquery())
    stmt = (select(Instrument, func.coalesce(cov.c.n, 0), cov.c.first, cov.c.last,
                   newest.c.downloaded_at, provider.c.provider)
            .outerjoin(cov, cov.c.instrument_id == Instrument.id)
            .outerjoin(newest, newest.c.instrument_id == Instrument.id)
            .outerjoin(provider, (provider.c.instrument_id == Instrument.id)
                       & (provider.c.downloaded_at == newest.c.downloaded_at))
            .order_by(Instrument.market, Instrument.kind, Instrument.symbol))
    if market:
        stmt = stmt.where(Instrument.market == market)
    return session.execute(stmt).all()


def get_instrument(session: Session, symbol: str) -> Instrument | None:
    return session.scalar(select(Instrument).where(func.upper(Instrument.symbol) == symbol.upper()))


def bars_page(session: Session, instrument_id: int, start: date | None, end: date | None,
              limit: int) -> tuple[list[DailyBar], bool]:
    stmt = select(DailyBar).where(DailyBar.instrument_id == instrument_id)
    if start:
        stmt = stmt.where(DailyBar.session_date >= start)
    if end:
        stmt = stmt.where(DailyBar.session_date <= end)
    rows = list(session.scalars(stmt.order_by(DailyBar.session_date).limit(limit + 1)))
    return rows[:limit], len(rows) > limit


def snapshots_by_id(session: Session, ids: set[int]) -> list[DataSnapshot]:
    if not ids:
        return []
    return list(session.scalars(select(DataSnapshot).where(DataSnapshot.id.in_(ids))
                                .order_by(DataSnapshot.downloaded_at)))
