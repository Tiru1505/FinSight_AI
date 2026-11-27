"""forecast jobs queue

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "forecast_jobs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request", postgresql.JSONB(), nullable=False),
        sa.Column("progress", sa.String(256), nullable=True),
        sa.Column("batch_id", sa.String(36), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.String(2000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')",
                           name=op.f("ck_forecast_jobs_status_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_jobs")),
    )
    op.create_index(op.f("ix_forecast_jobs_status"), "forecast_jobs", ["status"])


def downgrade() -> None:
    op.drop_index(op.f("ix_forecast_jobs_status"), table_name="forecast_jobs")
    op.drop_table("forecast_jobs")
