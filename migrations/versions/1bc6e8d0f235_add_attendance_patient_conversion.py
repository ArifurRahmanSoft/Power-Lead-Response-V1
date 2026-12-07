"""add attendance provenance to lead conversion

Revision ID: 1bc6e8d0f235
Revises: 0ab5d7c9e124
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "1bc6e8d0f235"
down_revision: str | None = "0ab5d7c9e124"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Direct Customer entry remains email-required in its request schema. This
    # nullable storage supports clinic Patients whose Lead legitimately has no email.
    op.alter_column(
        "t_customer",
        "email",
        existing_type=sa.String(length=255),
        nullable=True,
    )
    op.add_column(
        "t_lead_conversion", sa.Column("source_booking_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "t_lead_conversion", sa.Column("booking_service_id", sa.Integer(), nullable=True)
    )
    op.add_column(
        "t_lead_conversion",
        sa.Column("booking_service_label", sa.String(length=150), nullable=True),
    )
    op.add_column(
        "t_lead_conversion",
        sa.Column("attended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "t_lead_conversion", sa.Column("idempotency_key", sa.String(length=120), nullable=True)
    )
    op.add_column(
        "t_lead_conversion", sa.Column("request_hash", sa.String(length=64), nullable=True)
    )
    op.create_foreign_key(
        "fk_t_lead_conversion_source_booking",
        "t_lead_conversion",
        "t_lead_booking",
        ["source_booking_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_t_lead_conversion_booking_service",
        "t_lead_conversion",
        "t_service",
        ["booking_service_id"],
        ["oid"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_t_lead_conversion_source_booking",
        "t_lead_conversion",
        ["source_booking_id"],
    )
    op.create_unique_constraint(
        "uq_t_lead_conversion_tenant_idempotency",
        "t_lead_conversion",
        ["tenant_id", "idempotency_key"],
    )
    op.create_check_constraint(
        "ck_t_lead_conversion_idempotency_pair",
        "t_lead_conversion",
        "(idempotency_key IS NULL AND request_hash IS NULL) OR "
        "(idempotency_key IS NOT NULL AND request_hash IS NOT NULL)",
    )
    op.create_index(
        "ix_t_lead_conversion_tenant_booking",
        "t_lead_conversion",
        ["tenant_id", "source_booking_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_lead_conversion_tenant_booking", table_name="t_lead_conversion"
    )
    op.drop_constraint(
        "ck_t_lead_conversion_idempotency_pair",
        "t_lead_conversion",
        type_="check",
    )
    op.drop_constraint(
        "uq_t_lead_conversion_tenant_idempotency",
        "t_lead_conversion",
        type_="unique",
    )
    op.drop_constraint(
        "uq_t_lead_conversion_source_booking",
        "t_lead_conversion",
        type_="unique",
    )
    op.drop_constraint(
        "fk_t_lead_conversion_booking_service",
        "t_lead_conversion",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_t_lead_conversion_source_booking",
        "t_lead_conversion",
        type_="foreignkey",
    )
    for column in (
        "request_hash",
        "idempotency_key",
        "attended_at",
        "booking_service_label",
        "booking_service_id",
        "source_booking_id",
    ):
        op.drop_column("t_lead_conversion", column)
    op.alter_column(
        "t_customer",
        "email",
        existing_type=sa.String(length=255),
        nullable=False,
    )

