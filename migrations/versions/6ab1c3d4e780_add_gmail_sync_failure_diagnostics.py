"""add durable Gmail sync failure diagnostics

Revision ID: 6ab1c3d4e780
Revises: 5fa0b2c3d679
Create Date: 2026-12-12
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "6ab1c3d4e780"
down_revision: str | None = "5fa0b2c3d679"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_failure_code", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_failure_stage", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_failure_trigger", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_provider_http_status", sa.Integer(), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_provider_reason_code", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_provider_classification", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_receiver_account",
        sa.Column("last_sync_failed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("t_gmail_receiver_account", "last_sync_failed_at")
    op.drop_column("t_gmail_receiver_account", "last_sync_provider_classification")
    op.drop_column("t_gmail_receiver_account", "last_sync_provider_reason_code")
    op.drop_column("t_gmail_receiver_account", "last_sync_provider_http_status")
    op.drop_column("t_gmail_receiver_account", "last_sync_failure_trigger")
    op.drop_column("t_gmail_receiver_account", "last_sync_failure_stage")
    op.drop_column("t_gmail_receiver_account", "last_sync_failure_code")
