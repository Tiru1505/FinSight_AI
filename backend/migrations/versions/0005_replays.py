"""forecast replays

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "replay_runs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("model_name", sa.String(32), nullable=False),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("cutoff", sa.Date(), nullable=False),
        sa.Column("cutoff_price", sa.Double(), nullable=False),
        sa.Column("horizon_end", sa.Date(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("scores", postgresql.JSONB(), nullable=True),
        sa.Column("touches_test_period", sa.Boolean(), nullable=False),
        sa.Column("test_period_start", sa.Date(), nullable=True),
        sa.Column("code_version", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT",
                                name=op.f("fk_replay_runs_instrument_id_instruments")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_replay_runs")),
    )
    op.create_index(op.f("ix_replay_runs_instrument_id"), "replay_runs", ["instrument_id"])
    op.create_table(
        "replay_points",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("q10", sa.Double(), nullable=False),
        sa.Column("q50", sa.Double(), nullable=False),
        sa.Column("q90", sa.Double(), nullable=False),
        sa.Column("actual", sa.Double(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["replay_runs.id"], ondelete="CASCADE",
                                name=op.f("fk_replay_points_run_id_replay_runs")),
        sa.PrimaryKeyConstraint("run_id", "session_date", name=op.f("pk_replay_points")),
    )


def downgrade() -> None:
    op.drop_table("replay_points")
    op.drop_index(op.f("ix_replay_runs_instrument_id"), table_name="replay_runs")
    op.drop_table("replay_runs")
