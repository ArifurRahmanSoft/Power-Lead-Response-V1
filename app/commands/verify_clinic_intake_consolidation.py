"""Read-only count verification for clinic intake consolidation."""

import json

from sqlalchemy import text

from app.core.database import engine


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


def collect_counts() -> dict[str, int]:
    mismatch_condition = " OR ".join(
        f"l.{target} IS DISTINCT FROM i.{source}"
        for source, target in COLUMN_MAPPING
    )
    with engine.connect() as connection:
        legacy_count = int(
            connection.execute(text("SELECT COUNT(*) FROM t_lead_clinic_intake")).scalar_one()
        )
        matched_count = int(
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                    "JOIN t_lead AS l ON l.id = i.lead_id AND l.tenant_id = i.tenant_id"
                )
            ).scalar_one()
        )
        orphan_or_tenant_mismatch_count = int(
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                    "LEFT JOIN t_lead AS l ON l.id = i.lead_id "
                    "WHERE l.id IS NULL OR l.tenant_id IS DISTINCT FROM i.tenant_id"
                )
            ).scalar_one()
        )
        value_mismatch_count = int(
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM t_lead_clinic_intake AS i "
                    "JOIN t_lead AS l ON l.id = i.lead_id AND l.tenant_id = i.tenant_id "
                    f"WHERE {mismatch_condition}"
                )
            ).scalar_one()
        )
        consolidated_count = int(
            connection.execute(
                text("SELECT COUNT(*) FROM t_lead WHERE clinic_intake_created_at IS NOT NULL")
            ).scalar_one()
        )
        new_runtime_only_count = int(
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM t_lead AS l "
                    "LEFT JOIN t_lead_clinic_intake AS i "
                    "ON i.lead_id = l.id AND i.tenant_id = l.tenant_id "
                    "WHERE l.clinic_intake_created_at IS NOT NULL AND i.lead_id IS NULL"
                )
            ).scalar_one()
        )
    return {
        "legacy_count": legacy_count,
        "matched_count": matched_count,
        "consolidated_count": consolidated_count,
        "new_runtime_only_count": new_runtime_only_count,
        "orphan_or_tenant_mismatch_count": orphan_or_tenant_mismatch_count,
        "value_mismatch_count": value_mismatch_count,
    }


def main() -> None:
    counts = collect_counts()
    print(json.dumps(counts, sort_keys=True))
    if counts["orphan_or_tenant_mismatch_count"] or counts["value_mismatch_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
