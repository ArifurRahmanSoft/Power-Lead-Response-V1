import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.scheduling_timezone import InvalidSchedulingTimezoneError, validate_iana_timezone
from app.utils.lead_normalization import normalize_optional_whatsapp_number
from app.schemas.lead_task import LeadTaskPriority


class ClinicContactMethod(StrEnum):
    PHONE_CALL = "phone_call"
    TEXT_MESSAGE = "text_message"
    EMAIL = "email"


OPTIONAL_TEXT_FIELDS = (
    "preferred_name",
    "inquiry_summary",
    "referrer_name",
    "referrer_organization",
    "referrer_phone",
    "clinical_handoff_note",
    "internal_note",
)
REQUIRED_UPDATE_FIELDS = (
    "first_name",
    "last_name",
    "phone",
    "date_of_birth",
    "contact_method",
    "lead_source_id",
    "received_at",
    "service_interest_id",
    "primary_concern_id",
    "initial_lead_status_id",
    "assigned_owner_id",
)


def _clean_required(value: object, label: str) -> object:
    if not isinstance(value, str):
        return value
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise ValueError(f"{label} is required")
    return cleaned


def _aware(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone offset")
    return value


def _clean_optional(value: object) -> object:
    if isinstance(value, str):
        return value.strip() or None
    return value


class ClinicNoImmediateAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["none"] = "none"


class ClinicFollowUpImmediateAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["follow_up"]
    due_at: datetime
    assigned_user_id: uuid.UUID
    contact_method: ClinicContactMethod
    purpose: str = Field(min_length=1, max_length=200)
    remarks: str | None = Field(default=None, max_length=10_000)
    priority: LeadTaskPriority = LeadTaskPriority.NORMAL

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, value: datetime) -> datetime:
        return _aware(value, "immediate_action.due_at")

    @field_validator("purpose", mode="before")
    @classmethod
    def clean_purpose(cls, value: object) -> object:
        return _clean_required(value, "Immediate action purpose")

    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)


class ClinicAppointmentImmediateAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["appointment"]
    scheduled_at: datetime
    duration_minutes: int | None = Field(default=None, ge=5, le=1440)
    timezone: str | None = Field(default=None, min_length=1, max_length=100)
    service_id: int = Field(ge=1)
    responsible_user_id: uuid.UUID
    remarks: str | None = Field(default=None, max_length=10_000)

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at(cls, value: datetime) -> datetime:
        return _aware(value, "immediate_action.scheduled_at")

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception

    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)


ClinicImmediateAction = Annotated[
    ClinicNoImmediateAction | ClinicFollowUpImmediateAction | ClinicAppointmentImmediateAction,
    Field(discriminator="type"),
]


class ClinicLeadCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: EmailStr | None = None
    phone: str = Field(min_length=1, max_length=80)
    whatsapp_number: str | None = Field(default=None, max_length=32)
    preferred_name: str | None = Field(
        default=None,
        max_length=120,
        deprecated=True,
        description="Deprecated compatibility field; use whatsapp_number for clinic entry.",
    )
    date_of_birth: date
    contact_method: ClinicContactMethod
    best_contact_time_id: int | None = Field(default=None, ge=1)
    preferred_language_id: int | None = Field(default=None, ge=1)
    okay_voicemail: bool = False
    okay_sms: bool = False
    lead_source_id: int = Field(ge=1)
    received_at: datetime
    service_interest_id: int = Field(ge=1)
    primary_concern_id: int = Field(ge=1)
    inquiry_summary: str | None = Field(default=None, max_length=10000)
    initial_lead_status_id: int = Field(ge=1)
    assigned_owner_id: uuid.UUID
    referrer_name: str | None = Field(default=None, max_length=200)
    referrer_role_id: int | None = Field(default=None, ge=1)
    referrer_organization: str | None = Field(default=None, max_length=200)
    referrer_phone: str | None = Field(default=None, max_length=80)
    patient_referral_consent: bool = False
    diagnosis_status_id: int | None = Field(default=None, ge=1)
    current_provider_status_id: int | None = Field(default=None, ge=1)
    medication_trial_status_id: int | None = Field(default=None, ge=1)
    psychotherapy_status_id: int | None = Field(default=None, ge=1)
    previous_tms_id: int | None = Field(default=None, ge=1)
    insurance_status_id: int | None = Field(default=None, ge=1)
    implant_flag_id: int | None = Field(default=None, ge=1)
    neurological_flag_id: int | None = Field(default=None, ge=1)
    clinical_handoff_note: str | None = Field(default=None, max_length=10000)
    safety_flag_id: int | None = Field(
        default=None,
        ge=1,
        deprecated=True,
        description="Deprecated historical intake field; omit for new entry.",
    )
    next_action_id: int | None = Field(
        default=None,
        ge=1,
        deprecated=True,
        description="Deprecated routing field; use immediate_action for new entry.",
    )
    follow_up_due: datetime | None = Field(
        default=None,
        deprecated=True,
        description="Deprecated routing field; task due_at owns new follow-up scheduling.",
    )
    internal_note: str | None = Field(default=None, max_length=10000)
    immediate_action: ClinicImmediateAction = Field(default_factory=ClinicNoImmediateAction)

    @field_validator("first_name", "last_name", "phone", mode="before")
    @classmethod
    def clean_required_text(cls, value: object, info) -> object:
        return _clean_required(value, info.field_name.replace("_", " ").title())

    @field_validator(*OPTIONAL_TEXT_FIELDS, mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip() or None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower() or None
        return value

    @field_validator("whatsapp_number", mode="before")
    @classmethod
    def normalize_whatsapp_number(cls, value: object) -> str | None:
        return normalize_optional_whatsapp_number(value)

    @field_validator("received_at")
    @classmethod
    def validate_received_at(cls, value: datetime) -> datetime:
        return _aware(value, "received_at")

    @field_validator("follow_up_due")
    @classmethod
    def validate_follow_up_due(cls, value: datetime | None) -> datetime | None:
        return _aware(value, "follow_up_due") if value is not None else None

    @field_validator("date_of_birth")
    @classmethod
    def validate_date_of_birth(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("date_of_birth cannot be in the future")
        return value

    @model_validator(mode="after")
    def validate_email_contact(self) -> Self:
        if self.contact_method == ClinicContactMethod.EMAIL and self.email is None:
            raise ValueError("email is required when contact_method is email")
        if self.immediate_action.type != "none" and (
            self.__dict__.get("next_action_id") is not None
            or self.__dict__.get("follow_up_due") is not None
        ):
            raise ValueError(
                "Deprecated next_action_id/follow_up_due cannot be combined with immediate_action"
            )
        return self


class ClinicLeadUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1)
    first_name: str | None = Field(default=None, min_length=1, max_length=120)
    last_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, min_length=1, max_length=80)
    whatsapp_number: str | None = Field(default=None, max_length=32)
    preferred_name: str | None = Field(
        default=None,
        max_length=120,
        deprecated=True,
        description="Deprecated compatibility field; use whatsapp_number for clinic entry.",
    )
    date_of_birth: date | None = None
    contact_method: ClinicContactMethod | None = None
    best_contact_time_id: int | None = Field(default=None, ge=1)
    preferred_language_id: int | None = Field(default=None, ge=1)
    okay_voicemail: bool | None = None
    okay_sms: bool | None = None
    lead_source_id: int | None = Field(default=None, ge=1)
    received_at: datetime | None = None
    service_interest_id: int | None = Field(default=None, ge=1)
    primary_concern_id: int | None = Field(default=None, ge=1)
    inquiry_summary: str | None = Field(default=None, max_length=10000)
    initial_lead_status_id: int | None = Field(default=None, ge=1)
    assigned_owner_id: uuid.UUID | None = None
    assignment_reason: str | None = Field(default=None, max_length=1000)
    pending_task_disposition: str | None = None
    referrer_name: str | None = Field(default=None, max_length=200)
    referrer_role_id: int | None = Field(default=None, ge=1)
    referrer_organization: str | None = Field(default=None, max_length=200)
    referrer_phone: str | None = Field(default=None, max_length=80)
    patient_referral_consent: bool | None = None
    diagnosis_status_id: int | None = Field(default=None, ge=1)
    current_provider_status_id: int | None = Field(default=None, ge=1)
    medication_trial_status_id: int | None = Field(default=None, ge=1)
    psychotherapy_status_id: int | None = Field(default=None, ge=1)
    previous_tms_id: int | None = Field(default=None, ge=1)
    insurance_status_id: int | None = Field(default=None, ge=1)
    implant_flag_id: int | None = Field(default=None, ge=1)
    neurological_flag_id: int | None = Field(default=None, ge=1)
    clinical_handoff_note: str | None = Field(default=None, max_length=10000)
    safety_flag_id: int | None = Field(default=None, ge=1, deprecated=True)
    next_action_id: int | None = Field(default=None, ge=1, deprecated=True)
    follow_up_due: datetime | None = Field(default=None, deprecated=True)
    internal_note: str | None = Field(default=None, max_length=10000)

    @field_validator("first_name", "last_name", "phone", mode="before")
    @classmethod
    def clean_required_text(cls, value: object, info) -> object:
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null")
        return _clean_required(value, info.field_name.replace("_", " ").title())

    @field_validator(*OPTIONAL_TEXT_FIELDS, mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip() or None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower() or None
        return value

    @field_validator("whatsapp_number", mode="before")
    @classmethod
    def normalize_whatsapp_number(cls, value: object) -> str | None:
        return normalize_optional_whatsapp_number(value)

    @field_validator(*REQUIRED_UPDATE_FIELDS, mode="before")
    @classmethod
    def reject_null_required_fields(cls, value: object, info) -> object:
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null")
        return value

    @field_validator("received_at", "follow_up_due")
    @classmethod
    def validate_aware_datetimes(cls, value: datetime | None, info) -> datetime | None:
        return _aware(value, info.field_name) if value is not None else value

    @field_validator("date_of_birth")
    @classmethod
    def validate_date_of_birth(cls, value: date | None) -> date | None:
        if value is not None and value > date.today():
            raise ValueError("date_of_birth cannot be in the future")
        return value

    @field_validator("assignment_reason", mode="before")
    @classmethod
    def clean_assignment_reason(cls, value: object) -> object:
        if isinstance(value, str):
            return " ".join(value.strip().split()) or None
        return value

    @field_validator("pending_task_disposition")
    @classmethod
    def validate_task_disposition(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in {"transfer", "retain", "cancel"}:
            raise ValueError("pending_task_disposition must be transfer, retain, or cancel")
        return normalized

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not (self.model_fields_set - {"row_version"}):
            raise ValueError("Provide at least one field to update")
        return self


class ClinicLookupSelection(BaseModel):
    id: int
    code: str
    label: str
    is_active: bool


class ClinicServiceSelection(BaseModel):
    id: int
    label: str
    is_active: bool


class ClinicIntakeData(BaseModel):
    preferred_name: str | None = Field(
        deprecated=True,
        description="Deprecated historical compatibility value; not used by active clinic entry.",
    )
    date_of_birth: date
    contact_method: ClinicContactMethod
    best_contact_time: ClinicLookupSelection | None
    preferred_language: ClinicLookupSelection | None
    okay_voicemail: bool
    okay_sms: bool
    lead_source: ClinicLookupSelection
    received_at: datetime
    service_interest: ClinicServiceSelection
    primary_concern: ClinicLookupSelection
    inquiry_summary: str | None
    initial_lead_status: ClinicLookupSelection
    referrer_name: str | None
    referrer_role: ClinicLookupSelection | None
    referrer_organization: str | None
    referrer_phone: str | None
    patient_referral_consent: bool
    diagnosis_status: ClinicLookupSelection | None
    current_provider_status: ClinicLookupSelection | None
    medication_trial_status: ClinicLookupSelection | None
    psychotherapy_status: ClinicLookupSelection | None
    previous_tms: ClinicLookupSelection | None
    insurance_status: ClinicLookupSelection | None
    implant_flag: ClinicLookupSelection | None
    neurological_flag: ClinicLookupSelection | None
    clinical_handoff_note: str | None
    safety_flag: ClinicLookupSelection | None
    next_action: ClinicLookupSelection | None
    follow_up_due: datetime | None
    internal_note: str | None
    entered_by_user_id: uuid.UUID
    created_at: datetime
    updated_by_user_id: uuid.UUID
    updated_at: datetime


class ClinicLeadData(BaseModel):
    id: uuid.UUID
    tracking_id: str
    first_name: str
    last_name: str
    email: EmailStr | None
    phone: str
    whatsapp_number: str | None
    assigned_owner_id: uuid.UUID
    row_version: int
    intake: ClinicIntakeData


class ClinicActionUserData(BaseModel):
    id: uuid.UUID
    label: str


class ClinicActionServiceData(BaseModel):
    id: int
    label: str


class ClinicImmediateActionSummary(BaseModel):
    type: Literal["none", "follow_up", "appointment"]
    task_id: uuid.UUID | None = None
    booking_id: uuid.UUID | None = None
    status: str | None = None
    due_at: datetime | None = None
    scheduled_at: datetime | None = None
    timezone: str | None = None
    contact_method: ClinicContactMethod | None = None
    assignee: ClinicActionUserData | None = None
    service: ClinicActionServiceData | None = None


class ClinicLeadResponse(BaseModel):
    success: bool = True
    message: str | None = None
    data: ClinicLeadData
    immediate_action: ClinicImmediateActionSummary | None = None
    idempotent_replay: bool = False


class EligibleAssigneeData(BaseModel):
    id: uuid.UUID
    label: str


class EligibleAssigneeListResponse(BaseModel):
    success: bool = True
    data: list[EligibleAssigneeData]


class ClinicIntakeWorkspaceSettingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class ClinicIntakeWorkspaceSettingData(BaseModel):
    clinic_intake_enabled: bool = Field(
        description=(
            "Deprecated compatibility setting; it no longer gates clinic intake access"
        )
    )


class ClinicIntakeWorkspaceSettingResponse(BaseModel):
    success: bool = True
    message: str
    data: ClinicIntakeWorkspaceSettingData


class ClinicIntakeWorkspaceFeatureResponse(BaseModel):
    success: bool = True
    data: ClinicIntakeWorkspaceSettingData
