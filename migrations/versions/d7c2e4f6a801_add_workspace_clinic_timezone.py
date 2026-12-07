"""add workspace clinic scheduling timezone

Revision ID: d7c2e4f6a801
Revises: c6f1a2b3d4e5
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "d7c2e4f6a801"
down_revision: str | None = "c6f1a2b3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_tenant",
        sa.Column("clinic_timezone", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "t_tenant",
        sa.Column(
            "settings_row_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )
    op.add_column(
        "t_lead_task",
        sa.Column("timezone", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("t_lead_task", "timezone")
    op.drop_column("t_tenant", "settings_row_version")
    op.drop_column("t_tenant", "clinic_timezone")
