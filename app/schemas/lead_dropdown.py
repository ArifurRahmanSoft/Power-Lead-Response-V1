from pydantic import BaseModel


class LeadDropdownOptionData(BaseModel):
    id: int
    code: str
    label: str


class ServiceInterestOptionData(BaseModel):
    id: int
    label: str


class LeadDropdownOptionsData(BaseModel):
    best_contact_time: list[LeadDropdownOptionData]
    preferred_language: list[LeadDropdownOptionData]
    lead_source: list[LeadDropdownOptionData]
    primary_concern: list[LeadDropdownOptionData]
    initial_lead_status: list[LeadDropdownOptionData]
    referrer_role: list[LeadDropdownOptionData]
    diagnosis_status: list[LeadDropdownOptionData]
    current_provider_status: list[LeadDropdownOptionData]
    medication_trial_status: list[LeadDropdownOptionData]
    psychotherapy_status: list[LeadDropdownOptionData]
    previous_tms: list[LeadDropdownOptionData]
    insurance_status: list[LeadDropdownOptionData]
    implant_flag: list[LeadDropdownOptionData]
    neurological_flag: list[LeadDropdownOptionData]
    safety_flag: list[LeadDropdownOptionData]
    next_action: list[LeadDropdownOptionData]
    service_interest: list[ServiceInterestOptionData]


class LeadDropdownOptionsResponse(BaseModel):
    success: bool = True
    data: LeadDropdownOptionsData
