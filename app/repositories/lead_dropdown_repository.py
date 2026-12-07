import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.lead_dropdown import (
    BestContactTimeOption,
    CurrentProviderStatusOption,
    DiagnosisStatusOption,
    ImplantFlagOption,
    InitialLeadStatusOption,
    InsuranceStatusOption,
    LeadDropdownOption,
    LeadSourceOption,
    MedicationTrialStatusOption,
    NeurologicalFlagOption,
    NextActionOption,
    PreferredLanguageOption,
    PreviousTmsOption,
    PrimaryConcernOption,
    PsychotherapyStatusOption,
    ReferrerRoleOption,
    SafetyFlagOption,
)
from app.models.service import Service


LOOKUP_MODELS: dict[str, type[LeadDropdownOption]] = {
    "best_contact_time": BestContactTimeOption,
    "preferred_language": PreferredLanguageOption,
    "lead_source": LeadSourceOption,
    "primary_concern": PrimaryConcernOption,
    "initial_lead_status": InitialLeadStatusOption,
    "referrer_role": ReferrerRoleOption,
    "diagnosis_status": DiagnosisStatusOption,
    "current_provider_status": CurrentProviderStatusOption,
    "medication_trial_status": MedicationTrialStatusOption,
    "psychotherapy_status": PsychotherapyStatusOption,
    "previous_tms": PreviousTmsOption,
    "insurance_status": InsuranceStatusOption,
    "implant_flag": ImplantFlagOption,
    "neurological_flag": NeurologicalFlagOption,
    "safety_flag": SafetyFlagOption,
    "next_action": NextActionOption,
}


def list_active_lead_dropdowns(
    database_session: Session,
) -> dict[str, list[LeadDropdownOption]]:
    return {
        key: list(
            database_session.scalars(
                select(model)
                .where(model.is_active.is_(True))
                .order_by(model.sort_order.asc(), model.id.asc())
            ).all()
        )
        for key, model in LOOKUP_MODELS.items()
    }


def list_active_service_interests(
    database_session: Session,
    tenant_id: uuid.UUID,
) -> list[Service]:
    return list(
        database_session.scalars(
            select(Service)
            .where(
                Service.tenant_id == tenant_id,
                Service.status == "active",
                Service.deleted_at.is_(None),
            )
            .order_by(func.lower(Service.service_name).asc(), Service.oid.asc())
        ).all()
    )
