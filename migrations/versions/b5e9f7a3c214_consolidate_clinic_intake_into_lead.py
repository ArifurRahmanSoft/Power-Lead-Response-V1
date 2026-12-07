"""consolidate clinic intake into lead

Revision ID: b5e9f7a3c214
Revises: a4d8e6f2b103
Create Date: 2026-11-22

The legacy t_lead_clinic_intake table is intentionally retained as a
rollback/reference source. Runtime code no longer reads or writes it after
this revision.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "b5e9f7a3c214"
down_revision: str | Sequence[str] | None = "a4d8e6f2b103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


COLUMN_MAPPING: tuple[tuple[str, str], ...] = (
    ("preferred_name", "preferred_name"),
    ("date_of_birth", "date_of_birth"),
    ("contact_method", "contact_method"),
    ("best_contact_time_id", "best_contact_time_id"),
    ("preferred_language_id", "preferred_language_id"),
    ("okay_voicemail", "okay_voicemail"),
    ("okay_sms", "okay_sms"),
    ("lead_source_id", "lead_source_id"),
    ("received_at", "received_at"),
    ("service_interest_id", "service_interest_id"),
    ("primary_concern_id", "primary_concern_id"),
    ("inquiry_summary", "inquiry_summary"),
    ("initial_lead_status_id", "initial_lead_status_id"),
    ("referrer_name", "referrer_name"),
    ("referrer_role_id", "referrer_role_id"),
    ("referrer_organization", "referrer_organization"),
    ("referrer_phone", "referrer_phone"),
    ("patient_referral_consent", "patient_referral_consent"),
    ("diagnosis_status_id", "diagnosis_status_id"),
    ("current_provider_status_id", "current_provider_status_id"),
    ("medication_trial_status_id", "medication_trial_status_id"),
    ("psychotherapy_status_id", "psychotherapy_status_id"),
    ("previous_tms_id", "previous_tms_id"),
    ("insurance_status_id", "insurance_status_id"),
    ("implant_flag_id", "implant_flag_id"),
    ("neurological_flag_id", "neurological_flag_id"),
    ("clinical_handoff_note", "clinical_handoff_note"),
    ("safety_flag_id", "safety_flag_id"),
    ("next_action_id", "next_action_id"),
    ("follow_up_due", "follow_up_due"),
    ("internal_note", "internal_note"),
    ("created_by", "clinic_intake_created_by"),
    ("updated_by", "clinic_intake_updated_by"),
    ("created_at", "clinic_intake_created_at"),
    ("updated_at", "clinic_intake_updated_at"),
)


LOOKUP_FOREIGN_KEYS: dict[str, str] = {
    "best_contact_time_id": "t_d_best_contact_time.id",
    "preferred_language_id": "t_d_preferred_language.id",
    "lead_source_id": "t_d_lead_source.id",
    "service_interest_id": "t_service.oid",
    "primary_concern_id": "t_d_primary_concern.id",
    "initial_lead_status_id": "t_d_initial_lead_status.id",
    "referrer_role_id": "t_d_referrer_role.id",
    "diagnosis_status_id": "t_d_diagnosis_status.id",
    "current_provider_status_id": "t_d_current_provider_status.id",
    "medication_trial_status_id": "t_d_medication_trial_status.id",
    "psychotherapy_status_id": "t_d_psychotherapy_status.id",
    "previous_tms_id": "t_d_previous_tms.id",
    "insurance_status_id": "t_d_insurance_status.id",
    "implant_flag_id": "t_d_implant_flag.id",
    "neurological_flag_id": "t_d_neurological_flag.id",
    "safety_flag_id": "t_d_safety_flag.id",
    "next_action_id": "t_d_next_action.id",
    "clinic_intake_created_by": "t_user.id",
    "clinic_intake_updated_by": "t_user.id",
}


NEW_COLUMNS: tuple[sa.Column, ...] = (
    sa.Column("preferred_name", sa.String(120), nullable=True),
    sa.Column("date_of_birth", sa.Date(), nullable=True),
    sa.Column("contact_method", sa.String(30), nullable=True),
    sa.Column("best_contact_time_id", sa.Integer(), nullable=True),
    sa.Column("preferred_language_id", sa.Integer(), nullable=True),
    sa.Column("okay_voicemail", sa.Boolean(), nullable=True),
    sa.Column("okay_sms", sa.Boolean(), nullable=True),
    sa.Column("lead_source_id", sa.Integer(), nullable=True),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("service_interest_id", sa.Integer(), nullable=True),
    sa.Column("primary_concern_id", sa.Integer(), nullable=True),
    sa.Column("inquiry_summary", sa.Text(), nullable=True),
    sa.Column("initial_lead_status_id", sa.Integer(), nullable=True),
    sa.Column("referrer_name", sa.String(200), nullable=True),
    sa.Column("referrer_role_id", sa.Integer(), nullable=True),
    sa.Column("referrer_organization", sa.String(200), nullable=True),
    sa.Column("referrer_phone", sa.String(80), nullable=True),
    sa.Column("patient_referral_consent", sa.Boolean(), nullable=True),
    sa.Column("diagnosis_status_id", sa.Integer(), nullable=True),
    sa.Column("current_provider_status_id", sa.Integer(), nullable=True),
    sa.Column("medication_trial_status_id", sa.Integer(), nullable=True),
    sa.Column("psychotherapy_status_id", sa.Integer(), nullable=True),
    sa.Column("previous_tms_id", sa.Integer(), nullable=True),
    sa.Column("insurance_status_id", sa.Integer(), nullable=True),
    sa.Column("implant_flag_id", sa.Integer(), nullable=True),
    sa.Column("neurological_flag_id", sa.Integer(), nullable=True),
    sa.Column("clinical_handoff_note", sa.Text(), nullable=True),
    sa.Column("safety_flag_id", sa.Integer(), nullable=True),
    sa.Column("next_action_id", sa.Integer(), nullable=True),
    sa.Column("follow_up_due", sa.DateTime(timezone=True), nullable=True),
    sa.Column("internal_note", sa.Text(), nullable=True),
    sa.Column("clinic_intake_created_by", sa.Uuid(), nullable=True),
    sa.Column("clinic_intake_updated_by", sa.Uuid(), nullable=True),
    sa.Column("clinic_intake_created_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("clinic_intake_updated_at", sa.DateTime(timezone=True), nullable=True),
)


def _value_mismatch_condition() -> str:
    return " OR ".join(
        f"l.{target} IS DISTINCT FROM i.{source}" for source, target in COLUMN_MAPPING
    )


def _validate_and_copy(connection: sa.Connection) -> dict[str, int]:
    """Validate and copy legacy rows without exposing patient values."""
    legacy_count = int(
        connection.execute(sa.text("SELECT COUNT(*) FROM t_lead_clinic_intake")).scalar_one()
    )
    orphan_or_tenant_mismatch_count = int(
        connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                "LEFT JOIN t_lead AS l ON l.id = i.lead_id "
                "WHERE l.id IS NULL OR l.tenant_id IS DISTINCT FROM i.tenant_id"
            )
        ).scalar_one()
    )
    if orphan_or_tenant_mismatch_count:
        raise RuntimeError(
            "Clinic intake consolidation refused: orphan or tenant-mismatched legacy rows exist"
        )

    conflict_condition = " OR ".join(
        f"(l.{target} IS NOT NULL AND l.{target} IS DISTINCT FROM i.{source})"
        for source, target in COLUMN_MAPPING
    )
    conflict_count = int(
        connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                "JOIN t_lead AS l ON l.id = i.lead_id AND l.tenant_id = i.tenant_id "
                f"WHERE {conflict_condition}"
            )
        ).scalar_one()
    )
    if conflict_count:
        raise RuntimeError(
            "Clinic intake consolidation refused: conflicting target values exist"
        )

    assignments = ", ".join(
        f"{target} = i.{source}" for source, target in COLUMN_MAPPING
    )
    connection.execute(
        sa.text(
            f"UPDATE t_lead AS l SET {assignments} "
            "FROM t_lead_clinic_intake AS i "
            "WHERE l.id = i.lead_id AND l.tenant_id = i.tenant_id"
        )
    )

    mismatch_count = int(
        connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                "JOIN t_lead AS l ON l.id = i.lead_id AND l.tenant_id = i.tenant_id "
                f"WHERE {_value_mismatch_condition()}"
            )
        ).scalar_one()
    )
    copied_count = int(
        connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                "JOIN t_lead AS l ON l.id = i.lead_id AND l.tenant_id = i.tenant_id "
                "WHERE l.clinic_intake_created_at IS NOT NULL"
            )
        ).scalar_one()
    )
    if mismatch_count or copied_count != legacy_count:
        raise RuntimeError(
            "Clinic intake consolidation verification failed; transaction will be rolled back"
        )
    return {
        "legacy_count": legacy_count,
        "copied_count": copied_count,
        "orphan_or_tenant_mismatch_count": orphan_or_tenant_mismatch_count,
        "conflict_count": conflict_count,
        "value_mismatch_count": mismatch_count,
    }


def upgrade() -> None:
    for column in NEW_COLUMNS:
        op.add_column("t_lead", column)
    for column, target in LOOKUP_FOREIGN_KEYS.items():
        target_table, target_column = target.split(".")
        op.create_foreign_key(
            f"fk_t_lead_{column}",
            "t_lead",
            target_table,
            [column],
            [target_column],
            ondelete="RESTRICT",
        )
    op.create_check_constraint(
        "ck_t_lead_contact_method",
        "t_lead",
        "contact_method IS NULL OR contact_method IN ('phone_call', 'text_message', 'email')",
    )
    op.create_index("ix_t_lead_tenant_service_interest", "t_lead", ["tenant_id", "service_interest_id"])
    op.create_index("ix_t_lead_tenant_follow_up_due", "t_lead", ["tenant_id", "follow_up_due"])
    _validate_and_copy(op.get_bind())


def downgrade() -> None:
    # New-runtime writes are not dual-written to the retained legacy table.
    # Reconcile those rows manually before downgrading or rolling application
    # code back, otherwise clinic updates made after upgrade will be lost.
    op.drop_index("ix_t_lead_tenant_follow_up_due", table_name="t_lead")
    op.drop_index("ix_t_lead_tenant_service_interest", table_name="t_lead")
    op.drop_constraint("ck_t_lead_contact_method", "t_lead", type_="check")
    for column in reversed(tuple(LOOKUP_FOREIGN_KEYS)):
        op.drop_constraint(f"fk_t_lead_{column}", "t_lead", type_="foreignkey")
    for column in reversed(NEW_COLUMNS):
        op.drop_column("t_lead", column.name)
