"""google sign-in, account approval and personal stock lists

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("users", "password_hash", existing_type=sa.String(256), nullable=True)
    op.add_column("users", sa.Column("google_sub", sa.String(255), nullable=True))
    op.add_column("users", sa.Column("display_name", sa.String(128), nullable=True))
    op.add_column("users", sa.Column("approved", sa.Boolean(), server_default=sa.true(), nullable=False))
    op.create_unique_constraint(op.f("uq_users_google_sub"), "users", ["google_sub"])
    op.create_table(
        "watchlist_items",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE",
                                name=op.f("fk_watchlist_items_user_id_users")),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE",
                                name=op.f("fk_watchlist_items_instrument_id_instruments")),
        sa.PrimaryKeyConstraint("user_id", "instrument_id", name=op.f("pk_watchlist_items")),
    )


def downgrade() -> None:
    op.drop_table("watchlist_items")
    op.drop_constraint(op.f("uq_users_google_sub"), "users", type_="unique")
    op.drop_column("users", "approved")
    op.drop_column("users", "display_name")
    op.drop_column("users", "google_sub")
    # Google-only accounts have no password and can't exist in the old schema.
    op.execute("DELETE FROM users WHERE password_hash IS NULL")
    op.alter_column("users", "password_hash", existing_type=sa.String(256), nullable=False)
