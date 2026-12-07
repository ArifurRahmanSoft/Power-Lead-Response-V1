"""add clinic immediate action persistence

Revision ID: c6f1a2b3d4e5
Revises: b5e9f7a3c214
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "c6f1a2b3d4e5"
down_revision: str | None = "b5e9f7a3c214"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_lead_task",
        sa.Column("contact_method", sa.String(length=30), nullable=True),
    )
    op.create_check_constraint(
        "ck_t_lead_task_contact_method",
        "t_lead_task",
        "contact_method IS NULL OR contact_method IN "
        "('phone_call', 'text_message', 'email', 'whatsapp', 'other')",
    )

    op.add_column(
        "t_lead_booking",
        sa.Column("service_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_t_lead_booking_service_id",
        "t_lead_booking",
        "t_service",
        ["service_id"],
        ["oid"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_t_lead_booking_tenant_service",
        "t_lead_booking",
        ["tenant_id", "service_id"],
        unique=False,
    )

    op.create_table(
        "t_clinic_lead_create_operation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("action_type", sa.String(length=20), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("booking_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_type IN ('none', 'follow_up', 'appointment')",
            name="ck_t_clinic_lead_create_operation_action_type",
        ),
        sa.CheckConstraint(
            "(action_type = 'none' AND task_id IS NULL AND booking_id IS NULL) OR "
            "(action_type = 'follow_up' AND task_id IS NOT NULL AND booking_id IS NULL) OR "
            "(action_type = 'appointment' AND task_id IS NULL AND booking_id IS NOT NULL)",
            name="ck_t_clinic_lead_create_operation_action_reference",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["t_user.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["lead_id"], ["t_lead.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["task_id"], ["t_lead_task.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"], ["t_lead_booking.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_t_clinic_lead_create_operation_tenant_key",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "lead_id",
            name="uq_t_clinic_lead_create_operation_tenant_lead",
        ),
    )
    op.create_index(
        "ix_t_clinic_lead_create_operation_tenant_created",
        "t_clinic_lead_create_operation",
        ["tenant_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_clinic_lead_create_operation_tenant_created",
        table_name="t_clinic_lead_create_operation",
    )
    op.drop_table("t_clinic_lead_create_operation")
    op.drop_index("ix_t_lead_booking_tenant_service", table_name="t_lead_booking")
    op.drop_constraint(
        "fk_t_lead_booking_service_id", "t_lead_booking", type_="foreignkey"
    )
    op.drop_column("t_lead_booking", "service_id")
    op.drop_constraint(
        "ck_t_lead_task_contact_method", "t_lead_task", type_="check"
    )
    op.drop_column("t_lead_task", "contact_method")
