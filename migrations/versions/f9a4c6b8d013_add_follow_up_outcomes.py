"""add follow-up outcomes and next-action linkage

Revision ID: f9a4c6b8d013
Revises: e8d3f5a7b902
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "f9a4c6b8d013"
down_revision: str | None = "e8d3f5a7b902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_follow_up_outcome",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("outcome_code", sa.String(length=40), nullable=False),
        sa.Column("contact_method", sa.String(length=30), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("remarks", sa.Text(), nullable=True),
        sa.Column("performed_by", sa.Uuid(), nullable=False),
        sa.Column("next_action_type", sa.String(length=20), nullable=False),
        sa.Column("next_task_id", sa.Uuid(), nullable=True),
        sa.Column("booking_id", sa.Uuid(), nullable=True),
        sa.Column("updated_service_interest_id", sa.Integer(), nullable=True),
        sa.Column("updated_lead_row_version", sa.Integer(), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "outcome_code IN ('connected', 'not_reached', 'busy', "
            "'callback_requested', 'invalid_contact', 'not_interested', 'other')",
            name="ck_t_follow_up_outcome_code",
        ),
        sa.CheckConstraint(
            "contact_method IN ('phone_call', 'text_message', 'email', 'whatsapp', 'other')",
            name="ck_t_follow_up_outcome_contact_method",
        ),
        sa.CheckConstraint(
            "next_action_type IN ('none', 'follow_up', 'booking')",
            name="ck_t_follow_up_outcome_next_action",
        ),
        sa.CheckConstraint(
            "(next_action_type = 'none' AND next_task_id IS NULL AND booking_id IS NULL) OR "
            "(next_action_type = 'follow_up' AND next_task_id IS NOT NULL AND booking_id IS NULL) OR "
            "(next_action_type = 'booking' AND next_task_id IS NULL AND booking_id IS NOT NULL)",
            name="ck_t_follow_up_outcome_next_reference",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["lead_id"], ["t_lead.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["t_lead_task.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["activity_id"], ["t_lead_activity.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["performed_by"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["next_task_id"], ["t_lead_task.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["booking_id"], ["t_lead_booking.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["updated_service_interest_id"], ["t_service.oid"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["requested_by"], ["t_user.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", name="uq_t_follow_up_outcome_task"),
        sa.UniqueConstraint("activity_id", name="uq_t_follow_up_outcome_activity"),
        sa.UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_t_follow_up_outcome_tenant_key",
        ),
    )
    op.create_index(
        "ix_t_follow_up_outcome_tenant_lead_recorded",
        "t_follow_up_outcome",
        ["tenant_id", "lead_id", "recorded_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_follow_up_outcome_tenant_lead_recorded",
        table_name="t_follow_up_outcome",
    )
    op.drop_table("t_follow_up_outcome")
