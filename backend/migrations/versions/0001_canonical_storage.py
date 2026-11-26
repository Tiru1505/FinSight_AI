"""canonical storage: instruments, data_snapshots, daily_bars

Revision ID: 0001
Revises:
Create Date: 2026-11-26
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "instruments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("market", sa.String(16), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("market IN ('india', 'usa')", name=op.f("ck_instruments_market_valid")),
        sa.CheckConstraint("kind IN ('equity', 'index')", name=op.f("ck_instruments_kind_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_instruments")),
        sa.UniqueConstraint("symbol", name=op.f("uq_instruments_symbol")),
    )

    op.create_table(
        "data_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("raw_path", sa.String(512), nullable=False),
        sa.Column("raw_sha256", sa.String(64), nullable=False),
        sa.Column("processed_path", sa.String(512), nullable=False),
        sa.Column("processed_content_hash", sa.String(64), nullable=False),
        sa.Column("transform_version", sa.String(32), nullable=False),
        sa.Column("requested_start", sa.Date(), nullable=False),
        sa.Column("requested_end_exclusive", sa.Date(), nullable=False),
        sa.Column("first_session", sa.Date(), nullable=True),
        sa.Column("last_session", sa.Date(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("requested_start < requested_end_exclusive",
                           name=op.f("ck_data_snapshots_requested_range_valid")),
        sa.CheckConstraint("row_count >= 0", name=op.f("ck_data_snapshots_row_count_nonnegative")),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT",
                                name=op.f("fk_data_snapshots_instrument_id_instruments")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_snapshots")),
        sa.UniqueConstraint("instrument_id", "raw_sha256", name="uq_data_snapshots_instrument_raw_sha256"),
    )
    op.create_index(op.f("ix_data_snapshots_instrument_id"), "data_snapshots", ["instrument_id"])

    op.create_table(
        "daily_bars",
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("open", sa.Double(), nullable=True),
        sa.Column("high", sa.Double(), nullable=True),
        sa.Column("low", sa.Double(), nullable=True),
        sa.Column("close", sa.Double(), nullable=True),
        sa.Column("adj_close", sa.Double(), nullable=True),
        sa.Column("volume", sa.BigInteger(), nullable=True),
        sa.Column("dividends", sa.Double(), nullable=True),
        sa.Column("stock_splits", sa.Double(), nullable=True),
        sa.Column("snapshot_id", sa.Integer(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("open > 0 AND high > 0 AND low > 0 AND close > 0",
                           name=op.f("ck_daily_bars_prices_positive")),
        sa.CheckConstraint("high >= low", name=op.f("ck_daily_bars_high_gte_low")),
        sa.CheckConstraint("high >= open AND high >= close", name=op.f("ck_daily_bars_high_is_max")),
        sa.CheckConstraint("low <= open AND low <= close", name=op.f("ck_daily_bars_low_is_min")),
        sa.CheckConstraint("volume >= 0", name=op.f("ck_daily_bars_volume_nonnegative")),
        sa.CheckConstraint("adj_close > 0", name=op.f("ck_daily_bars_adj_close_positive")),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT",
                                name=op.f("fk_daily_bars_instrument_id_instruments")),
        sa.ForeignKeyConstraint(["snapshot_id"], ["data_snapshots.id"], ondelete="RESTRICT",
                                name=op.f("fk_daily_bars_snapshot_id_data_snapshots")),
        sa.PrimaryKeyConstraint("instrument_id", "session_date", name=op.f("pk_daily_bars")),
    )
    op.create_index(op.f("ix_daily_bars_snapshot_id"), "daily_bars", ["snapshot_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_daily_bars_snapshot_id"), table_name="daily_bars")
    op.drop_table("daily_bars")
    op.drop_index(op.f("ix_data_snapshots_instrument_id"), table_name="data_snapshots")
    op.drop_table("data_snapshots")
    op.drop_table("instruments")
