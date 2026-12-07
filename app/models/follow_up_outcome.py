import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class FollowUpOutcome(Base):
    __tablename__ = "t_follow_up_outcome"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_t_follow_up_outcome_task"),
        UniqueConstraint("activity_id", name="uq_t_follow_up_outcome_activity"),
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_t_follow_up_outcome_tenant_key",
        ),
        Index(
            "ix_t_follow_up_outcome_tenant_lead_recorded",
            "tenant_id",
            "lead_id",
            "recorded_at",
        ),
        CheckConstraint(
            "outcome_code IN ('connected', 'not_reached', 'busy', "
            "'callback_requested', 'invalid_contact', 'not_interested', 'other')",
            name="ck_t_follow_up_outcome_code",
        ),
        CheckConstraint(
            "contact_method IN ('phone_call', 'text_message', 'email', 'whatsapp', 'other')",
            name="ck_t_follow_up_outcome_contact_method",
        ),
        CheckConstraint(
            "next_action_type IN ('none', 'follow_up', 'booking')",
            name="ck_t_follow_up_outcome_next_action",
        ),
        CheckConstraint(
            "(next_action_type = 'none' AND next_task_id IS NULL AND booking_id IS NULL) OR "
            "(next_action_type = 'follow_up' AND next_task_id IS NOT NULL AND booking_id IS NULL) OR "
            "(next_action_type = 'booking' AND next_task_id IS NULL AND booking_id IS NOT NULL)",
            name="ck_t_follow_up_outcome_next_reference",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_tenant.id", ondelete="CASCADE"),
        nullable=False,
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_lead.id", ondelete="RESTRICT"), nullable=False
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_lead_task.id", ondelete="RESTRICT"),
        nullable=False,
    )
    activity_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_lead_activity.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outcome_code: Mapped[str] = mapped_column(String(40), nullable=False)
    contact_method: Mapped[str] = mapped_column(String(30), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False
    )
    next_action_type: Mapped[str] = mapped_column(String(20), nullable=False)
    next_task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_lead_task.id", ondelete="RESTRICT"),
        nullable=True,
    )
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_lead_booking.id", ondelete="RESTRICT"),
        nullable=True,
    )
    updated_service_interest_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("t_service.oid", ondelete="RESTRICT"), nullable=True
    )
    updated_lead_row_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
