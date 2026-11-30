"""whole-market daily data: companies, bars, fetch runs, reviews, company stock lists

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "listed_companies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("market", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("name", sa.String(256), nullable=True),
        sa.Column("segment", sa.String(16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("first_seen", sa.Date(), nullable=False),
        sa.Column("last_seen", sa.Date(), nullable=False),
        sa.Column("history_loaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actions", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.CheckConstraint("market IN ('india', 'usa')", name=op.f("ck_listed_companies_market_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listed_companies")),
        sa.UniqueConstraint("market", "symbol", name="uq_listed_companies_market_symbol"),
    )
    op.create_table(
        "market_bars",
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("open", sa.Double(), nullable=True),
        sa.Column("high", sa.Double(), nullable=True),
        sa.Column("low", sa.Double(), nullable=True),
        sa.Column("close", sa.Double(), nullable=False),
        sa.Column("prev_close", sa.Double(), nullable=True),
        sa.Column("volume", sa.BigInteger(), nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("close > 0", name=op.f("ck_market_bars_close_positive")),
        sa.CheckConstraint("volume >= 0", name=op.f("ck_market_bars_volume_nonnegative")),
        sa.ForeignKeyConstraint(["company_id"], ["listed_companies.id"], ondelete="CASCADE",
                                name=op.f("fk_market_bars_company_id_listed_companies")),
        sa.PrimaryKeyConstraint("company_id", "session_date", name=op.f("pk_market_bars")),
    )
    op.create_index(op.f("ix_market_bars_session_date"), "market_bars", ["session_date"])
    op.create_table(
        "market_fetches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("market", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested_by", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("session_date", sa.Date(), nullable=True),
        sa.Column("listed", sa.Integer(), nullable=True),
        sa.Column("received", sa.Integer(), nullable=True),
        sa.Column("inserted", sa.Integer(), nullable=True),
        sa.Column("updated", sa.Integer(), nullable=True),
        sa.Column("message", sa.String(1000), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'no_new_data', 'failed')",
                           name=op.f("ck_market_fetches_status_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_fetches")),
    )
    op.create_index(op.f("ix_market_fetches_market"), "market_fetches", ["market"])
    op.create_table(
        "market_reviews",
        sa.Column("market", sa.String(16), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("verdict", sa.String(8), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("market", "session_date", name=op.f("pk_market_reviews")),
    )
    op.create_table(
        "watchlist_companies",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE",
                                name=op.f("fk_watchlist_companies_user_id_users")),
        sa.ForeignKeyConstraint(["company_id"], ["listed_companies.id"], ondelete="CASCADE",
                                name=op.f("fk_watchlist_companies_company_id_listed_companies")),
        sa.PrimaryKeyConstraint("user_id", "company_id", name=op.f("pk_watchlist_companies")),
    )


def downgrade() -> None:
    for table in ("watchlist_companies", "market_reviews", "market_fetches", "market_bars", "listed_companies"):
        op.drop_table(table)
