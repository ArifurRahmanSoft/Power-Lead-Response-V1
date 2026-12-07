import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.lead_catalogs import CompanySize, RevenuePeriod

GROQ_NULLABLE_LEAD_FIELDS = (
    "explicit_first_name",
    "explicit_last_name",
    "generic_full_name",
    "email",
    "phone",
    "whatsapp_number",
    "country",
    "designation",
    "company",
    "city",
    "state",
    "company_website",
    "industry",
    "company_size",
    "revenue_amount",
    "revenue_currency",
    "revenue_period",
    "linkedin_url",
    "facebook_url",
    "instagram_url",
    "x_url",
    "github_url",
    "service_requested",
    "notes",
)
GROQ_LEAD_EXTRACTION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        **{
            field: {"type": ["string", "null"]}
            for field in GROQ_NULLABLE_LEAD_FIELDS
        },
        "whatsapp_same_as_phone": {"type": "boolean"},
        "name_split_uncertain": {"type": "boolean"},
        "review_warnings": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": [
        *GROQ_NULLABLE_LEAD_FIELDS,
        "whatsapp_same_as_phone",
        "name_split_uncertain",
        "review_warnings",
    ],
    "additionalProperties": False,
}


class GroqLeadExtraction(BaseModel):
    """Strict provider-facing shape. Every key is required but may be null."""

    model_config = ConfigDict(extra="forbid")

    explicit_first_name: str | None
    explicit_last_name: str | None
    generic_full_name: str | None
    email: str | None
    phone: str | None
    whatsapp_number: str | None
    country: str | None
    designation: str | None
    company: str | None
    city: str | None
    state: str | None
    company_website: str | None
    industry: str | None
    company_size: str | None
    revenue_amount: str | None
    revenue_currency: str | None
    revenue_period: str | None
    linkedin_url: str | None
    facebook_url: str | None
    instagram_url: str | None
    x_url: str | None
    github_url: str | None
    service_requested: str | None
    notes: str | None
    whatsapp_same_as_phone: bool
    name_split_uncertain: bool
    review_warnings: list[str] = Field(max_length=20)


class LeadVoiceDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None
    whatsapp_number: str | None = None
    country: str | None = None
    designation: str | None = None
    company: str | None = None
    city: str | None = None
    state: str | None = None
    company_website: str | None = None
    industry: str | None = None
    company_size: CompanySize | None = None
    revenue_amount: Decimal | None = None
    revenue_currency: str | None = None
    revenue_period: RevenuePeriod | None = None
    linkedin_url: str | None = None
    facebook_url: str | None = None
    instagram_url: str | None = None
    x_url: str | None = None
    github_url: str | None = None
    service_requested: str | None = None
    notes: str | None = None


class LeadVoiceFieldError(BaseModel):
    field: str
    message: str


class LeadVoiceExtractResponse(BaseModel):
    transcript: str
    extracted_fields: LeadVoiceDraft
    field_errors: list[LeadVoiceFieldError]
    review_warnings: list[str]


CLINIC_TEXT_CANDIDATE_FIELDS = (
    "explicit_first_name",
    "explicit_last_name",
    "generic_full_name",
    "date_of_birth",
    "phone",
    "whatsapp_number",
    "email",
    "contact_method",
    "best_contact_time",
    "preferred_language",
    "lead_source",
    "received_at",
    "service_interest",
    "primary_concern",
    "inquiry_summary",
    "initial_lead_status",
    "assigned_owner",
    "referrer_name",
    "referrer_role",
    "referrer_organization",
    "referrer_phone",
    "diagnosis_status",
    "current_provider_status",
    "medication_trial_status",
    "psychotherapy_status",
    "previous_tms",
    "insurance_status",
    "implant_flag",
    "neurological_flag",
    "clinical_handoff_note",
    "internal_note",
)
CLINIC_BOOLEAN_CANDIDATE_FIELDS = (
    "whatsapp_same_as_phone",
    "scheduling_instruction_detected",
    "okay_voicemail",
    "okay_sms",
    "patient_referral_consent",
)
CLINIC_PROVIDER_FIELDS = (
    *CLINIC_TEXT_CANDIDATE_FIELDS,
    *CLINIC_BOOLEAN_CANDIDATE_FIELDS,
)
GROQ_CLINIC_EXTRACTION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        **{
            field: {"type": ["string", "null"]}
            for field in CLINIC_TEXT_CANDIDATE_FIELDS
        },
        **{
            field: {"type": ["boolean", "null"]}
            for field in CLINIC_BOOLEAN_CANDIDATE_FIELDS
        },
        "evidence": {
            "type": "object",
            "properties": {
                field: {"type": ["string", "null"]}
                for field in CLINIC_PROVIDER_FIELDS
            },
            "required": list(CLINIC_PROVIDER_FIELDS),
            "additionalProperties": False,
        },
        "name_split_uncertain": {"type": "boolean"},
        "review_warnings": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": [
        *CLINIC_PROVIDER_FIELDS,
        "evidence",
        "name_split_uncertain",
        "review_warnings",
    ],
    "additionalProperties": False,
}


class GroqClinicLeadExtraction(BaseModel):
    """Strict provider candidates; database identifiers are never provider output."""

    model_config = ConfigDict(extra="forbid")

    explicit_first_name: str | None
    explicit_last_name: str | None
    generic_full_name: str | None
    date_of_birth: str | None
    phone: str | None
    whatsapp_number: str | None
    whatsapp_same_as_phone: bool | None
    scheduling_instruction_detected: bool | None
    email: str | None
    contact_method: str | None
    best_contact_time: str | None
    preferred_language: str | None
    okay_voicemail: bool | None
    okay_sms: bool | None
    lead_source: str | None
    received_at: str | None
    service_interest: str | None
    primary_concern: str | None
    inquiry_summary: str | None
    initial_lead_status: str | None
    assigned_owner: str | None
    referrer_name: str | None
    referrer_role: str | None
    referrer_organization: str | None
    referrer_phone: str | None
    patient_referral_consent: bool | None
    diagnosis_status: str | None
    current_provider_status: str | None
    medication_trial_status: str | None
    psychotherapy_status: str | None
    previous_tms: str | None
    insurance_status: str | None
    implant_flag: str | None
    neurological_flag: str | None
    clinical_handoff_note: str | None
    internal_note: str | None
    evidence: dict[str, str | None]
    name_split_uncertain: bool
    review_warnings: list[str] = Field(max_length=20)


class ClinicLeadVoiceDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str | None = None
    last_name: str | None = None
    date_of_birth: date | None = None
    phone: str | None = None
    whatsapp_number: str | None = None
    email: str | None = None
    contact_method: Literal["phone_call", "text_message", "email"] | None = None
    best_contact_time_id: int | None = None
    preferred_language_id: int | None = None
    okay_voicemail: bool | None = None
    okay_sms: bool | None = None
    lead_source_id: int | None = None
    received_at: datetime | None = None
    service_interest_id: int | None = None
    primary_concern_id: int | None = None
    inquiry_summary: str | None = None
    initial_lead_status_id: int | None = None
    assigned_owner_id: uuid.UUID | None = None
    referrer_name: str | None = None
    referrer_role_id: int | None = None
    referrer_organization: str | None = None
    referrer_phone: str | None = None
    patient_referral_consent: bool | None = None
    diagnosis_status_id: int | None = None
    current_provider_status_id: int | None = None
    medication_trial_status_id: int | None = None
    psychotherapy_status_id: int | None = None
    previous_tms_id: int | None = None
    insurance_status_id: int | None = None
    implant_flag_id: int | None = None
    neurological_flag_id: int | None = None
    clinical_handoff_note: str | None = None
    internal_note: str | None = None


class ClinicVoiceIssue(BaseModel):
    field: str
    code: str
    message: str
    candidate: str | bool | None = None


class ClinicVoiceFieldProvenance(BaseModel):
    field: str
    candidate: str | bool
    evidence: str | None = None


class ClinicVoiceConfirmationRequired(BaseModel):
    field: str
    proposed_value: str | int | bool
    candidate: str | bool
    evidence: str | None = None
    reason: str


class ClinicLeadVoiceExtractResponse(BaseModel):
    mode: Literal["clinic"] = "clinic"
    transcript: str
    extracted_fields: ClinicLeadVoiceDraft
    unresolved_issues: list[ClinicVoiceIssue]
    field_provenance: list[ClinicVoiceFieldProvenance]
    confirmation_required: list[ClinicVoiceConfirmationRequired]
    review_warnings: list[str]
