import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LeadClinicIntake(Base):
    __tablename__ = "t_lead_clinic_intake"
    __table_args__ = (
        CheckConstraint(
            "contact_method IN ('phone_call', 'text_message', 'email')",
            name="ck_t_lead_clinic_intake_contact_method",
        ),
        Index("ix_t_lead_clinic_intake_tenant", "tenant_id"),
        Index("ix_t_lead_clinic_intake_service", "service_interest_id"),
    )

    lead_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_lead.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_tenant.id", ondelete="CASCADE"),
        nullable=False,
    )
    preferred_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    date_of_birth: Mapped[date] = mapped_column(Date, nullable=False)
    contact_method: Mapped[str] = mapped_column(String(30), nullable=False)
    best_contact_time_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_best_contact_time.id", ondelete="RESTRICT"),
        nullable=True,
    )
    preferred_language_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_preferred_language.id", ondelete="RESTRICT"),
        nullable=True,
    )
    okay_voicemail: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    okay_sms: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    lead_source_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_d_lead_source.id", ondelete="RESTRICT"),
        nullable=False,
    )
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    service_interest_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_service.oid", ondelete="RESTRICT"),
        nullable=False,
    )
    primary_concern_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_d_primary_concern.id", ondelete="RESTRICT"),
        nullable=False,
    )
    inquiry_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    initial_lead_status_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_d_initial_lead_status.id", ondelete="RESTRICT"),
        nullable=False,
    )
    referrer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    referrer_role_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_referrer_role.id", ondelete="RESTRICT"),
        nullable=True,
    )
    referrer_organization: Mapped[str | None] = mapped_column(String(200), nullable=True)
    referrer_phone: Mapped[str | None] = mapped_column(String(80), nullable=True)
    patient_referral_consent: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    diagnosis_status_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_diagnosis_status.id", ondelete="RESTRICT"),
        nullable=True,
    )
    current_provider_status_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_current_provider_status.id", ondelete="RESTRICT"),
        nullable=True,
    )
    medication_trial_status_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_medication_trial_status.id", ondelete="RESTRICT"),
        nullable=True,
    )
    psychotherapy_status_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_psychotherapy_status.id", ondelete="RESTRICT"),
        nullable=True,
    )
    previous_tms_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_previous_tms.id", ondelete="RESTRICT"),
        nullable=True,
    )
    insurance_status_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_insurance_status.id", ondelete="RESTRICT"),
        nullable=True,
    )
    implant_flag_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_implant_flag.id", ondelete="RESTRICT"),
        nullable=True,
    )
    neurological_flag_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("t_d_neurological_flag.id", ondelete="RESTRICT"),
        nullable=True,
    )
    clinical_handoff_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    safety_flag_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_d_safety_flag.id", ondelete="RESTRICT"),
        nullable=False,
    )
    next_action_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("t_d_next_action.id", ondelete="RESTRICT"),
        nullable=False,
    )
    follow_up_due: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    internal_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_user.id", ondelete="RESTRICT"),
        nullable=False,
    )
    updated_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("t_user.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
