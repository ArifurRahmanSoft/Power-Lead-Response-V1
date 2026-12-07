"""extend lead bookings for clinic booking menu

Revision ID: 0ab5d7c9e124
Revises: f9a4c6b8d013
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "0ab5d7c9e124"
down_revision: str | None = "f9a4c6b8d013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("t_lead_booking", sa.Column("duration_minutes", sa.Integer(), nullable=True))
    op.add_column(
        "t_lead_booking", sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("t_lead_booking", sa.Column("origin_type", sa.String(length=30), nullable=True))
    op.add_column("t_lead_booking", sa.Column("rebooked_from_booking_id", sa.Uuid(), nullable=True))
    op.add_column(
        "t_lead_booking", sa.Column("attended_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("t_lead_booking", sa.Column("attended_by", sa.Uuid(), nullable=True))
    op.add_column(
        "t_lead_booking",
        sa.Column("attendance_recorded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("t_lead_booking", sa.Column("attendance_remarks", sa.Text(), nullable=True))
    op.add_column(
        "t_lead_booking",
        sa.Column("no_show_recorded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("t_lead_booking", sa.Column("no_show_recorded_by", sa.Uuid(), nullable=True))
    op.add_column("t_lead_booking", sa.Column("no_show_reason", sa.Text(), nullable=True))
    op.add_column(
        "t_lead_booking", sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("t_lead_booking", sa.Column("cancelled_by", sa.Uuid(), nullable=True))
    op.add_column("t_lead_booking", sa.Column("cancellation_reason", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_t_lead_booking_rebooked_from",
        "t_lead_booking",
        "t_lead_booking",
        ["rebooked_from_booking_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_t_lead_booking_attended_by",
        "t_lead_booking",
        "t_user",
        ["attended_by"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_t_lead_booking_no_show_by",
        "t_lead_booking",
        "t_user",
        ["no_show_recorded_by"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_t_lead_booking_cancelled_by",
        "t_lead_booking",
        "t_user",
        ["cancelled_by"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint("ck_t_lead_booking_status", "t_lead_booking", type_="check")
    op.create_check_constraint(
        "ck_t_lead_booking_status",
        "t_lead_booking",
        "status IN ('scheduled', 'confirmed', 'attended', 'no_show', 'cancelled', 'completed')",
    )
    op.create_check_constraint(
        "ck_t_lead_booking_duration",
        "t_lead_booking",
        "duration_minutes IS NULL OR (duration_minutes >= 5 AND duration_minutes <= 1440)",
    )
    op.create_check_constraint(
        "ck_t_lead_booking_origin_type",
        "t_lead_booking",
        "origin_type IS NULL OR origin_type IN "
        "('lead_entry', 'follow_up_outcome', 'lead_detail', 'booking_menu', 'rebook')",
    )
    op.create_index(
        "ix_t_lead_booking_tenant_status_scheduled",
        "t_lead_booking",
        ["tenant_id", "status", "scheduled_at"],
        unique=False,
    )

    op.add_column(
        "t_lead_booking_event", sa.Column("previous_duration_minutes", sa.Integer(), nullable=True)
    )
    op.add_column(
        "t_lead_booking_event", sa.Column("new_duration_minutes", sa.Integer(), nullable=True)
    )
    op.add_column(
        "t_lead_booking_event",
        sa.Column("previous_ends_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "t_lead_booking_event",
        sa.Column("new_ends_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "t_lead_booking_event", sa.Column("actual_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("t_lead_booking_event", sa.Column("reason", sa.Text(), nullable=True))
    op.add_column("t_lead_booking_event", sa.Column("related_booking_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_t_lead_booking_event_related_booking",
        "t_lead_booking_event",
        "t_lead_booking",
        ["related_booking_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint("ck_t_lead_booking_event_type", "t_lead_booking_event", type_="check")
    op.create_check_constraint(
        "ck_t_lead_booking_event_type",
        "t_lead_booking_event",
        "event_type IN ('created', 'confirmed', 'cancelled', 'rescheduled', "
        "'attended', 'no_show', 'rebooked')",
    )

    op.create_table(
        "t_lead_booking_operation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("operation_type", sa.String(length=20), nullable=False),
        sa.Column("booking_id", sa.Uuid(), nullable=False),
        sa.Column("source_booking_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "operation_type IN ('create', 'confirm', 'reschedule', 'cancel', "
            "'attend', 'no_show', 'rebook')",
            name="ck_t_lead_booking_operation_type",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["booking_id"], ["t_lead_booking.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["source_booking_id"], ["t_lead_booking.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_t_lead_booking_operation_tenant_key"
        ),
    )
    op.create_index(
        "ix_t_lead_booking_operation_tenant_booking",
        "t_lead_booking_operation",
        ["tenant_id", "booking_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_lead_booking_operation_tenant_booking", table_name="t_lead_booking_operation"
    )
    op.drop_table("t_lead_booking_operation")

    op.drop_constraint("ck_t_lead_booking_event_type", "t_lead_booking_event", type_="check")
    op.create_check_constraint(
        "ck_t_lead_booking_event_type",
        "t_lead_booking_event",
        "event_type IN ('created', 'confirmed', 'cancelled', 'rescheduled')",
    )
    op.drop_constraint(
        "fk_t_lead_booking_event_related_booking", "t_lead_booking_event", type_="foreignkey"
    )
    for column in (
        "related_booking_id",
        "reason",
        "actual_at",
        "new_ends_at",
        "previous_ends_at",
        "new_duration_minutes",
        "previous_duration_minutes",
    ):
        op.drop_column("t_lead_booking_event", column)

    op.drop_index("ix_t_lead_booking_tenant_status_scheduled", table_name="t_lead_booking")
    op.drop_constraint("ck_t_lead_booking_origin_type", "t_lead_booking", type_="check")
    op.drop_constraint("ck_t_lead_booking_duration", "t_lead_booking", type_="check")
    op.drop_constraint("ck_t_lead_booking_status", "t_lead_booking", type_="check")
    op.create_check_constraint(
        "ck_t_lead_booking_status",
        "t_lead_booking",
        "status IN ('scheduled', 'confirmed', 'cancelled', 'completed')",
    )
    op.drop_constraint("fk_t_lead_booking_cancelled_by", "t_lead_booking", type_="foreignkey")
    op.drop_constraint("fk_t_lead_booking_no_show_by", "t_lead_booking", type_="foreignkey")
    op.drop_constraint("fk_t_lead_booking_attended_by", "t_lead_booking", type_="foreignkey")
    op.drop_constraint("fk_t_lead_booking_rebooked_from", "t_lead_booking", type_="foreignkey")
    for column in (
        "cancellation_reason",
        "cancelled_by",
        "cancelled_at",
        "no_show_reason",
        "no_show_recorded_by",
        "no_show_recorded_at",
        "attendance_remarks",
        "attendance_recorded_at",
        "attended_by",
        "attended_at",
        "rebooked_from_booking_id",
        "origin_type",
        "ends_at",
        "duration_minutes",
    ):
        op.drop_column("t_lead_booking", column)

