import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ClinicLeadCreateOperation(Base):
    __tablename__ = "t_clinic_lead_create_operation"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_t_clinic_lead_create_operation_tenant_key",
        ),
        UniqueConstraint(
            "tenant_id",
            "lead_id",
            name="uq_t_clinic_lead_create_operation_tenant_lead",
        ),
        Index(
            "ix_t_clinic_lead_create_operation_tenant_created",
            "tenant_id",
            "created_at",
        ),
        CheckConstraint(
            "action_type IN ('none', 'follow_up', 'appointment')",
            name="ck_t_clinic_lead_create_operation_action_type",
        ),
        CheckConstraint(
            "(action_type = 'none' AND task_id IS NULL AND booking_id IS NULL) OR "
            "(action_type = 'follow_up' AND task_id IS NOT NULL AND booking_id IS NULL) OR "
            "(action_type = 'appointment' AND task_id IS NULL AND booking_id IS NOT NULL)",
            name="ck_t_clinic_lead_create_operation_action_reference",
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
    requested_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    action_type: Mapped[str] = mapped_column(String(20), nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_lead.id", ondelete="RESTRICT"), nullable=False
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_lead_task.id", ondelete="RESTRICT"), nullable=True
    )
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("t_lead_booking.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
