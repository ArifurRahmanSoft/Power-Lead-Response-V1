"""add combined booking attendance and patient conversion operation

Revision ID: 2cd7e9f1a346
Revises: 1bc6e8d0f235
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "2cd7e9f1a346"
down_revision: str | None = "1bc6e8d0f235"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_t_lead_booking_operation_type",
        "t_lead_booking_operation",
        type_="check",
    )
    op.create_check_constraint(
        "ck_t_lead_booking_operation_type",
        "t_lead_booking_operation",
        "operation_type IN ('create', 'confirm', 'reschedule', 'cancel', "
        "'attend', 'no_show', 'rebook', 'attend_and_convert')",
    )
    op.add_column(
        "t_lead_booking_operation",
        sa.Column("conversion_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "t_lead_booking_operation",
        sa.Column("result_snapshot", sa.JSON(), nullable=True),
    )
    op.create_foreign_key(
        "fk_t_lead_booking_operation_conversion",
        "t_lead_booking_operation",
        "t_lead_conversion",
        ["conversion_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_t_lead_booking_operation_conversion",
        "t_lead_booking_operation",
        ["conversion_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_lead_booking_operation_conversion",
        table_name="t_lead_booking_operation",
    )
    op.drop_constraint(
        "fk_t_lead_booking_operation_conversion",
        "t_lead_booking_operation",
        type_="foreignkey",
    )
    op.drop_column("t_lead_booking_operation", "result_snapshot")
    op.drop_column("t_lead_booking_operation", "conversion_id")
    op.drop_constraint(
        "ck_t_lead_booking_operation_type",
        "t_lead_booking_operation",
        type_="check",
    )
    op.create_check_constraint(
        "ck_t_lead_booking_operation_type",
        "t_lead_booking_operation",
        "operation_type IN ('create', 'confirm', 'reschedule', 'cancel', "
        "'attend', 'no_show', 'rebook')",
    )
