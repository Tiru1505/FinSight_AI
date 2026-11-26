"""Canonical storage schema (SQLAlchemy 2 typed ORM).

- `instruments`: one row per configured symbol.
- `data_snapshots`: one row per imported raw snapshot (provenance + manifest).
- `daily_bars`: canonical bars keyed by (instrument_id, session_date). Each row points
  at the snapshot that supplied its current values.

All timestamps are timezone-aware UTC. `session_date` is an exchange-local date.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, CheckConstraint, Date, DateTime, Double, ForeignKey,
                        Integer, MetaData, String, UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint("market IN ('india', 'usa')", name="market_valid"),
        CheckConstraint("kind IN ('equity', 'index')", name="kind_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True)
    market: Mapped[str] = mapped_column(String(16))
    exchange: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(3))
    timezone: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    snapshots: Mapped[list[DataSnapshot]] = relationship(back_populates="instrument")


class DataSnapshot(Base):
    __tablename__ = "data_snapshots"
    __table_args__ = (
        UniqueConstraint("instrument_id", "raw_sha256", name="uq_data_snapshots_instrument_raw_sha256"),
        CheckConstraint("requested_start < requested_end_exclusive", name="requested_range_valid"),
        CheckConstraint("row_count >= 0", name="row_count_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"), index=True)
    provider: Mapped[str] = mapped_column(String(64))
    raw_path: Mapped[str] = mapped_column(String(512))  # repo-relative
    raw_sha256: Mapped[str] = mapped_column(String(64))
    processed_path: Mapped[str] = mapped_column(String(512))
    processed_content_hash: Mapped[str] = mapped_column(String(64))
    transform_version: Mapped[str] = mapped_column(String(32))
    requested_start: Mapped[date] = mapped_column(Date)
    requested_end_exclusive: Mapped[date] = mapped_column(Date)
    first_session: Mapped[date | None] = mapped_column(Date)
    last_session: Mapped[date | None] = mapped_column(Date)
    row_count: Mapped[int] = mapped_column(Integer)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    manifest: Mapped[dict] = mapped_column(JSONB)

    instrument: Mapped[Instrument] = relationship(back_populates="snapshots")


class DailyBar(Base):
    __tablename__ = "daily_bars"
    __table_args__ = (
        # Missing provider values stay NULL; constraints apply to values that exist.
        CheckConstraint("open > 0 AND high > 0 AND low > 0 AND close > 0", name="prices_positive"),
        CheckConstraint("high >= low", name="high_gte_low"),
        CheckConstraint("high >= open AND high >= close", name="high_is_max"),
        CheckConstraint("low <= open AND low <= close", name="low_is_min"),
        CheckConstraint("volume >= 0", name="volume_nonnegative"),
        CheckConstraint("adj_close > 0", name="adj_close_positive"),
    )

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[float | None] = mapped_column(Double)
    high: Mapped[float | None] = mapped_column(Double)
    low: Mapped[float | None] = mapped_column(Double)
    close: Mapped[float | None] = mapped_column(Double)
    adj_close: Mapped[float | None] = mapped_column(Double)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    dividends: Mapped[float | None] = mapped_column(Double)
    stock_splits: Mapped[float | None] = mapped_column(Double)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
