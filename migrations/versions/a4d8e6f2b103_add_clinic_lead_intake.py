"""add clinic lead intake

Revision ID: a4d8e6f2b103
Revises: f3a7c9d5e012
Create Date: 2026-11-21
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "a4d8e6f2b103"
down_revision: str | Sequence[str] | None = "f3a7c9d5e012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_tenant",
        sa.Column(
            "clinic_intake_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.alter_column(
        "t_lead",
        "email",
        existing_type=sa.String(length=255),
        nullable=True,
    )
    op.create_table(
        "t_lead_clinic_intake",
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("preferred_name", sa.String(length=120), nullable=True),
        sa.Column("date_of_birth", sa.Date(), nullable=False),
        sa.Column("contact_method", sa.String(length=30), nullable=False),
        sa.Column("best_contact_time_id", sa.Integer(), nullable=True),
        sa.Column("preferred_language_id", sa.Integer(), nullable=True),
        sa.Column(
            "okay_voicemail",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "okay_sms",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("lead_source_id", sa.Integer(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service_interest_id", sa.Integer(), nullable=False),
        sa.Column("primary_concern_id", sa.Integer(), nullable=False),
        sa.Column("inquiry_summary", sa.Text(), nullable=True),
        sa.Column("initial_lead_status_id", sa.Integer(), nullable=False),
        sa.Column("referrer_name", sa.String(length=200), nullable=True),
        sa.Column("referrer_role_id", sa.Integer(), nullable=True),
        sa.Column("referrer_organization", sa.String(length=200), nullable=True),
        sa.Column("referrer_phone", sa.String(length=80), nullable=True),
        sa.Column(
            "patient_referral_consent",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("diagnosis_status_id", sa.Integer(), nullable=True),
        sa.Column("current_provider_status_id", sa.Integer(), nullable=True),
        sa.Column("medication_trial_status_id", sa.Integer(), nullable=True),
        sa.Column("psychotherapy_status_id", sa.Integer(), nullable=True),
        sa.Column("previous_tms_id", sa.Integer(), nullable=True),
        sa.Column("insurance_status_id", sa.Integer(), nullable=True),
        sa.Column("implant_flag_id", sa.Integer(), nullable=True),
        sa.Column("neurological_flag_id", sa.Integer(), nullable=True),
        sa.Column("clinical_handoff_note", sa.Text(), nullable=True),
        sa.Column("safety_flag_id", sa.Integer(), nullable=False),
        sa.Column("next_action_id", sa.Integer(), nullable=False),
        sa.Column("follow_up_due", sa.DateTime(timezone=True), nullable=False),
        sa.Column("internal_note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "contact_method IN ('phone_call', 'text_message', 'email')",
            name="ck_t_lead_clinic_intake_contact_method",
        ),
        sa.ForeignKeyConstraint(
            ["best_contact_time_id"],
            ["t_d_best_contact_time.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["t_user.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["current_provider_status_id"],
            ["t_d_current_provider_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["diagnosis_status_id"],
            ["t_d_diagnosis_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["implant_flag_id"],
            ["t_d_implant_flag.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["initial_lead_status_id"],
            ["t_d_initial_lead_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["insurance_status_id"],
            ["t_d_insurance_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"], ["t_lead.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["lead_source_id"],
            ["t_d_lead_source.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["medication_trial_status_id"],
            ["t_d_medication_trial_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["neurological_flag_id"],
            ["t_d_neurological_flag.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["next_action_id"],
            ["t_d_next_action.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["preferred_language_id"],
            ["t_d_preferred_language.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["previous_tms_id"],
            ["t_d_previous_tms.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["primary_concern_id"],
            ["t_d_primary_concern.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["psychotherapy_status_id"],
            ["t_d_psychotherapy_status.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["referrer_role_id"],
            ["t_d_referrer_role.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["safety_flag_id"],
            ["t_d_safety_flag.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["service_interest_id"], ["t_service.oid"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["t_user.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("lead_id"),
    )
    op.create_index(
        "ix_t_lead_clinic_intake_service",
        "t_lead_clinic_intake",
        ["service_interest_id"],
        unique=False,
    )
    op.create_index(
        "ix_t_lead_clinic_intake_tenant",
        "t_lead_clinic_intake",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_lead_clinic_intake_tenant",
        table_name="t_lead_clinic_intake",
    )
    op.drop_index(
        "ix_t_lead_clinic_intake_service",
        table_name="t_lead_clinic_intake",
    )
    op.drop_table("t_lead_clinic_intake")
    op.alter_column(
        "t_lead",
        "email",
        existing_type=sa.String(length=255),
        nullable=False,
    )
    op.drop_column("t_tenant", "clinic_intake_enabled")
