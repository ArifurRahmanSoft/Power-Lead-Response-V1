"""add durable follow-up create operations

Revision ID: e8d3f5a7b902
Revises: d7c2e4f6a801
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "e8d3f5a7b902"
down_revision: str | None = "d7c2e4f6a801"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_follow_up_create_operation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["lead_id"], ["t_lead.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["t_lead_task.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_t_follow_up_create_operation_tenant_key",
        ),
        sa.UniqueConstraint("task_id", name="uq_t_follow_up_create_operation_task"),
    )
    op.create_index(
        "ix_t_follow_up_create_operation_tenant_created",
        "t_follow_up_create_operation",
        ["tenant_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_t_lead_task_tenant_type_status_due",
        "t_lead_task",
        ["tenant_id", "task_type", "status", "due_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_t_lead_task_tenant_type_status_due", table_name="t_lead_task")
    op.drop_index(
        "ix_t_follow_up_create_operation_tenant_created",
        table_name="t_follow_up_create_operation",
    )
    op.drop_table("t_follow_up_create_operation")
