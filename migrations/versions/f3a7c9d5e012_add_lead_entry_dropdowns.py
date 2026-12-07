"""add phase one lead entry dropdowns

Revision ID: f3a7c9d5e012
Revises: e2f6a8b4c901
Create Date: 2026-11-11
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "f3a7c9d5e012"
down_revision: str | Sequence[str] | None = "e2f6a8b4c901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


LOOKUP_DEFINITIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "t_d_best_contact_time": (
        ("eight_to_ten_am", "8:00–10:00 AM"),
        ("ten_am_to_noon", "10:00 AM–12:00 PM"),
        ("noon_to_two_pm", "12:00–2:00 PM"),
        ("two_to_five_pm", "2:00–5:00 PM"),
    ),
    "t_d_preferred_language": (
        ("english", "English"),
        ("spanish", "Spanish"),
        ("other_interpreter_requested", "Other — interpreter requested"),
    ),
    "t_d_lead_source": (
        ("walk_in", "Walk-in"),
        ("website_inquiry", "Website inquiry"),
        ("phone_call", "Phone call"),
        ("google_search", "Google search"),
        ("provider_referral", "Provider referral"),
        ("therapist_referral", "Therapist referral"),
        ("facility_hospital", "Facility / hospital"),
        ("friend_family", "Friend or family"),
        ("existing_patient", "Existing patient"),
        ("other", "Other"),
    ),
    "t_d_primary_concern": (
        ("depression_symptoms", "Depression symptoms"),
        ("anxiety_with_depression", "Anxiety with depression"),
        ("ocd_symptoms", "OCD symptoms"),
        ("late_life_mood_concerns", "Late-life mood concerns"),
        ("other_not_yet_known", "Other / not yet known"),
    ),
    "t_d_initial_lead_status": (
        ("new_not_contacted", "New — not contacted"),
        ("contact_attempted", "Contact attempted"),
        ("connected_needs_screening", "Connected — needs screening"),
        ("provider_referral_received", "Provider referral received"),
        ("not_fit_redirect_needed", "Not a fit / redirect needed"),
    ),
    "t_d_referrer_role": (
        ("psychiatrist", "Psychiatrist"),
        ("primary_care_provider", "Primary care provider"),
        ("therapist", "Therapist"),
        ("facility_coordinator", "Facility coordinator"),
        ("other", "Other"),
    ),
    "t_d_diagnosis_status": (
        ("unknown_not_discussed", "Unknown / not discussed"),
        ("previously_diagnosed", "Previously diagnosed"),
        ("evaluation_in_progress", "Evaluation in progress"),
        ("self_reported_symptoms_only", "Self-reported symptoms only"),
    ),
    "t_d_current_provider_status": (
        ("not_discussed", "Not discussed"),
        ("psychiatric_prescriber", "Psychiatric prescriber"),
        ("therapist_counselor", "Therapist / counselor"),
        ("both", "Both"),
        ("no_current_provider", "No current provider"),
    ),
    "t_d_medication_trial_status": (
        ("not_discussed", "Not discussed"),
        ("yes_details_needed", "Yes — details needed"),
        ("no", "No"),
        ("unsure", "Unsure"),
    ),
    "t_d_psychotherapy_status": (
        ("not_discussed", "Not discussed"),
        ("yes_details_needed", "Yes — details needed"),
        ("no", "No"),
        ("unsure", "Unsure"),
    ),
    "t_d_previous_tms": (
        ("not_discussed", "Not discussed"),
        ("no", "No"),
        ("yes_responded", "Yes — responded"),
        ("yes_did_not_respond", "Yes — did not respond"),
        ("yes_outcome_unknown", "Yes — outcome unknown"),
    ),
    "t_d_insurance_status": (
        ("not_collected_yet", "Not collected yet"),
        ("insured_verification_needed", "Insured — verification needed"),
        ("self_pay_question", "Self-pay question"),
        ("coverage_unknown", "Coverage unknown"),
    ),
    "t_d_implant_flag": (
        ("not_discussed", "Not discussed"),
        ("no_concern_reported", "No concern reported"),
        ("possible_concern_clinical_review", "Possible concern — clinical review"),
    ),
    "t_d_neurological_flag": (
        ("not_discussed", "Not discussed"),
        ("no_history_reported", "No history reported"),
        ("possible_history_clinical_review", "Possible history — clinical review"),
    ),
    "t_d_safety_flag": (
        ("no_concern_reported", "No concern reported"),
        (
            "yes_follow_escalation_protocol",
            "Yes — follow clinic escalation protocol now",
        ),
        (
            "unable_to_assess_caller_disconnected",
            "Unable to assess / caller disconnected",
        ),
    ),
    "t_d_next_action": (
        ("call_intake_screening", "Call for intake screening"),
        ("send_scheduling_message", "Send scheduling message"),
        ("request_referral_records_securely", "Request referral records securely"),
        ("route_clinical_review", "Route to clinical review"),
        ("benefits_verification", "Benefits verification"),
        ("provide_alternate_resource", "Provide alternate resource"),
    ),
}


def upgrade() -> None:
    for table_name, options in LOOKUP_DEFINITIONS.items():
        op.create_table(
            table_name,
            sa.Column(
                "id",
                sa.Integer(),
                sa.Identity(always=False),
                nullable=False,
            ),
            sa.Column("code", sa.String(length=100), nullable=False),
            sa.Column("label", sa.String(length=200), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False),
            sa.Column(
                "is_active",
                sa.Boolean(),
                server_default=sa.text("true"),
                nullable=False,
            ),
            sa.CheckConstraint(
                "sort_order >= 1",
                name=f"ck_{table_name}_sort_order_positive",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("code", name=f"uq_{table_name}_code"),
        )
        op.create_index(
            f"ix_{table_name}_active_sort",
            table_name,
            ["is_active", "sort_order", "id"],
            unique=False,
        )
        option_table = sa.table(
            table_name,
            sa.column("code", sa.String()),
            sa.column("label", sa.String()),
            sa.column("sort_order", sa.Integer()),
            sa.column("is_active", sa.Boolean()),
        )
        op.bulk_insert(
            option_table,
            [
                {
                    "code": code,
                    "label": label,
                    "sort_order": sort_order,
                    "is_active": True,
                }
                for sort_order, (code, label) in enumerate(options, start=1)
            ],
        )


def downgrade() -> None:
    for table_name in reversed(LOOKUP_DEFINITIONS):
        op.drop_index(f"ix_{table_name}_active_sort", table_name=table_name)
        op.drop_table(table_name)
