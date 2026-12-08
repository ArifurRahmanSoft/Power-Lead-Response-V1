"""add durable Gmail OAuth failure diagnostics

Revision ID: 5fa0b2c3d679
Revises: 4ef9a1b2c568
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "5fa0b2c3d679"
down_revision: str | None = "4ef9a1b2c568"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("failure_stage", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("provider_http_status", sa.Integer(), nullable=True),
    )
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("provider_reason_code", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("provider_classification", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("gmail_readonly_scope_granted", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "t_gmail_oauth_operation",
        sa.Column("gmail_send_scope_granted", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("t_gmail_oauth_operation", "gmail_send_scope_granted")
    op.drop_column("t_gmail_oauth_operation", "gmail_readonly_scope_granted")
    op.drop_column("t_gmail_oauth_operation", "provider_classification")
    op.drop_column("t_gmail_oauth_operation", "provider_reason_code")
    op.drop_column("t_gmail_oauth_operation", "provider_http_status")
    op.drop_column("t_gmail_oauth_operation", "failure_stage")
