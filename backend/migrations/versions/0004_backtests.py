"""backtest runs and equity points

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("strategy", sa.String(64), nullable=False),
        sa.Column("forecast_run_id", sa.String(36), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("period_label", sa.String(32), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("costs", postgresql.JSONB(), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(), nullable=False),
        sa.Column("notes", postgresql.JSONB(), nullable=False),
        sa.Column("code_version", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT",
                                name=op.f("fk_backtest_runs_instrument_id_instruments")),
        sa.ForeignKeyConstraint(["forecast_run_id"], ["forecast_runs.id"], ondelete="SET NULL",
                                name=op.f("fk_backtest_runs_forecast_run_id_forecast_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_backtest_runs")),
    )
    op.create_index(op.f("ix_backtest_runs_batch_id"), "backtest_runs", ["batch_id"])
    op.create_index(op.f("ix_backtest_runs_instrument_id"), "backtest_runs", ["instrument_id"])
    op.create_table(
        "backtest_points",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("equity", sa.Double(), nullable=False),
        sa.Column("cash", sa.Double(), nullable=False),
        sa.Column("shares", sa.Double(), nullable=False),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("close", sa.Double(), nullable=False),
        sa.Column("drawdown", sa.Double(), nullable=False),
        sa.Column("trade_shares", sa.Double(), nullable=False),
        sa.Column("trade_cost", sa.Double(), nullable=False),
        sa.Column("dividend_cash", sa.Double(), nullable=False),
        sa.CheckConstraint("cash >= -0.000001", name=op.f("ck_backtest_points_cash_nonnegative")),
        sa.CheckConstraint("weight >= -0.000001 AND weight <= 1.000001", name=op.f("ck_backtest_points_weight_bounds")),
        sa.ForeignKeyConstraint(["run_id"], ["backtest_runs.id"], ondelete="CASCADE",
                                name=op.f("fk_backtest_points_run_id_backtest_runs")),
        sa.PrimaryKeyConstraint("run_id", "session_date", name=op.f("pk_backtest_points")),
    )


def downgrade() -> None:
    op.drop_table("backtest_points")
    op.drop_index(op.f("ix_backtest_runs_instrument_id"), table_name="backtest_runs")
    op.drop_index(op.f("ix_backtest_runs_batch_id"), table_name="backtest_runs")
    op.drop_table("backtest_runs")
