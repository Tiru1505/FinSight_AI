"""forecast runs and predictions

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "forecast_runs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False),
        sa.Column("target", sa.String(64), nullable=False),
        sa.Column("horizon", sa.Integer(), nullable=False),
        sa.Column("feature_version", sa.String(32), nullable=False),
        sa.Column("feature_config", postgresql.JSONB(), nullable=False),
        sa.Column("split_config", postgresql.JSONB(), nullable=False),
        sa.Column("boundaries", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot_ids", postgresql.JSONB(), nullable=False),
        sa.Column("data_first_session", sa.Date(), nullable=False),
        sa.Column("data_last_session", sa.Date(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("warmup_dropped", sa.Integer(), nullable=False),
        sa.Column("purged", sa.Integer(), nullable=False),
        sa.Column("test_evaluated", sa.Boolean(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(), nullable=False),
        sa.Column("runtime_ms", sa.Double(), nullable=False),
        sa.Column("hardware", postgresql.JSONB(), nullable=False),
        sa.Column("code_version", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("horizon >= 1", name=op.f("ck_forecast_runs_horizon_positive")),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT",
                                name=op.f("fk_forecast_runs_instrument_id_instruments")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_runs")),
    )
    op.create_index(op.f("ix_forecast_runs_batch_id"), "forecast_runs", ["batch_id"])
    op.create_index(op.f("ix_forecast_runs_instrument_id"), "forecast_runs", ["instrument_id"])

    op.create_table(
        "forecast_predictions",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("segment", sa.String(16), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("fold", sa.Integer(), nullable=True),
        sa.Column("target_date", sa.Date(), nullable=False),
        sa.Column("y_true", sa.Double(), nullable=False),
        sa.Column("y_pred", sa.Double(), nullable=False),
        sa.Column("q10", sa.Double(), nullable=True),
        sa.Column("q50", sa.Double(), nullable=True),
        sa.Column("q90", sa.Double(), nullable=True),
        sa.CheckConstraint("segment IN ('walk_forward', 'validation', 'test')",
                           name=op.f("ck_forecast_predictions_segment_valid")),
        sa.CheckConstraint("target_date > session_date", name=op.f("ck_forecast_predictions_label_after_cutoff")),
        sa.ForeignKeyConstraint(["run_id"], ["forecast_runs.id"], ondelete="CASCADE",
                                name=op.f("fk_forecast_predictions_run_id_forecast_runs")),
        sa.PrimaryKeyConstraint("run_id", "segment", "session_date", name=op.f("pk_forecast_predictions")),
    )


def downgrade() -> None:
    op.drop_table("forecast_predictions")
    op.drop_index(op.f("ix_forecast_runs_instrument_id"), table_name="forecast_runs")
    op.drop_index(op.f("ix_forecast_runs_batch_id"), table_name="forecast_runs")
    op.drop_table("forecast_runs")
