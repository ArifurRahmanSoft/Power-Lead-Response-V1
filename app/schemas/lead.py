import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.core.lead_catalogs import (
    CURRENCY_CODES,
    CompanySize,
    ConsentStatus,
    EmailStatus,
    LeadSource,
    LeadStatus,
    LeadPriority,
    RevenuePeriod,
)
from app.utils.lead_normalization import (
    normalize_country_name,
    normalize_optional_url,
    normalize_optional_whatsapp_number,
)
from app.schemas.lead_operational import LeadOperationalSummary, OperationalPositionCode
from app.schemas.reporting import ReportingScope

URL_FIELDS = (
    "linkedin_url",
    "facebook_url",
    "instagram_url",
    "x_url",
    "github_url",
    "company_website",
)
TEXT_FIELDS = (
    "designation",
    "company",
    "phone",
    "whatsapp_number",
    "city",
    "state",
    "industry",
    "service_requested",
    "notes",
    "consent_evidence",
    "consent_reference",
)


class LeadFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: EmailStr | None = None
    designation: str | None = Field(default=None, max_length=160)
    company: str | None = Field(default=None, max_length=200)
    country: str | None = None
    email_status: EmailStatus = EmailStatus.UNKNOWN
    linkedin_url: str | None = Field(default=None, max_length=2048)
    facebook_url: str | None = Field(default=None, max_length=2048)
    instagram_url: str | None = Field(default=None, max_length=2048)
    x_url: str | None = Field(default=None, max_length=2048)
    github_url: str | None = Field(default=None, max_length=2048)
    phone: str | None = Field(default=None, max_length=80)
    whatsapp_number: str | None = Field(default=None, max_length=32)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    company_website: str | None = Field(default=None, max_length=2048)
    industry: str | None = Field(default=None, max_length=160)
    service_requested: str | None = Field(default=None, max_length=200)
    company_size: CompanySize | None = None
    revenue_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    revenue_currency: str | None = None
    revenue_period: RevenuePeriod | None = None
    notes: str | None = Field(default=None, max_length=10000)
    consent_status: ConsentStatus = ConsentStatus.UNKNOWN
    consent_evidence: str | None = Field(default=None, max_length=4000)
    consent_reference: str | None = Field(default=None, max_length=255)
    priority: LeadPriority = LeadPriority.NORMAL

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_required_name(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("Field is required")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator(*TEXT_FIELDS, mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        return cleaned or None

    @field_validator(*URL_FIELDS, mode="before")
    @classmethod
    def validate_http_url(cls, value: object) -> object:
        return normalize_optional_url(value)

    @field_validator("country", mode="before")
    @classmethod
    def validate_country(cls, value: object) -> object:
        return normalize_country_name(value)

    @field_validator("whatsapp_number")
    @classmethod
    def normalize_whatsapp_number(
        cls,
        value: str | None,
        info: ValidationInfo,
    ) -> str | None:
        return normalize_optional_whatsapp_number(
            value,
            country=info.data.get("country"),
        )

    @field_validator("revenue_currency", mode="before")
    @classmethod
    def validate_currency(cls, value: object) -> object:
        if value in (None, ""):
            return None
        code = str(value).strip().upper()
        if code not in CURRENCY_CODES:
            raise ValueError("Revenue currency must be a valid ISO 4217 code")
        return code

    @model_validator(mode="after")
    def validate_revenue(self) -> Self:
        revenue_values = (self.revenue_amount, self.revenue_currency, self.revenue_period)
        if any(value is not None for value in revenue_values) and not all(
            value is not None for value in revenue_values
        ):
            raise ValueError(
                "Revenue amount, currency, and period must be provided together"
            )
        return self


class LeadCreateRequest(LeadFields):
    status: LeadStatus = LeadStatus.NEW
    assigned_user_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def require_email(self) -> Self:
        if self.email is None:
            raise ValueError("Email is required")
        return self


class LeadEngageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason", mode="before")
    @classmethod
    def clean_reason(cls, value: object) -> object:
        if isinstance(value, str):
            return " ".join(value.strip().split())
        return value


class LeadUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1)
    first_name: str | None = Field(default=None, min_length=1, max_length=120)
    last_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: EmailStr | None = None
    designation: str | None = Field(default=None, max_length=160)
    company: str | None = Field(default=None, max_length=200)
    country: str | None = None
    email_status: EmailStatus | None = None
    linkedin_url: str | None = Field(default=None, max_length=2048)
    facebook_url: str | None = Field(default=None, max_length=2048)
    instagram_url: str | None = Field(default=None, max_length=2048)
    x_url: str | None = Field(default=None, max_length=2048)
    github_url: str | None = Field(default=None, max_length=2048)
    phone: str | None = Field(default=None, max_length=80)
    whatsapp_number: str | None = Field(default=None, max_length=32)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    company_website: str | None = Field(default=None, max_length=2048)
    industry: str | None = Field(default=None, max_length=160)
    service_requested: str | None = Field(default=None, max_length=200)
    company_size: CompanySize | None = None
    revenue_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    revenue_currency: str | None = None
    revenue_period: RevenuePeriod | None = None
    notes: str | None = Field(default=None, max_length=10000)
    status: LeadStatus | None = None
    assigned_user_id: uuid.UUID | None = None
    consent_status: ConsentStatus | None = None
    consent_evidence: str | None = Field(default=None, max_length=4000)
    consent_reference: str | None = Field(default=None, max_length=255)
    priority: LeadPriority | None = None
    assignment_reason: str | None = Field(default=None, max_length=1000)
    pending_task_disposition: str | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator(*TEXT_FIELDS, mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip() or None

    @field_validator("assignment_reason", mode="before")
    @classmethod
    def clean_assignment_reason(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return " ".join(value.strip().split()) or None

    @field_validator("pending_task_disposition")
    @classmethod
    def validate_task_disposition(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in {"transfer", "retain", "cancel"}:
            raise ValueError("pending_task_disposition must be transfer, retain, or cancel")
        return normalized

    @field_validator(*URL_FIELDS, mode="before")
    @classmethod
    def validate_http_url(cls, value: object) -> object:
        return normalize_optional_url(value)

    @field_validator("country", mode="before")
    @classmethod
    def validate_country(cls, value: object) -> object:
        return normalize_country_name(value)

    @field_validator("revenue_currency", mode="before")
    @classmethod
    def validate_currency(cls, value: object) -> object:
        if value in (None, ""):
            return None
        code = str(value).strip().upper()
        if code not in CURRENCY_CODES:
            raise ValueError("Revenue currency must be a valid ISO 4217 code")
        return code

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not (self.model_fields_set - {"row_version"}):
            raise ValueError("Provide at least one field to update")
        return self


class LeadEmailSummary(BaseModel):
    state: str
    stage: str | None = None
    attempted_at: datetime | None = None
    sent_at: datetime | None = None
    last_successful_email_at: datetime | None = None
    attempt_count: int = 0


class LeadSmsSummary(BaseModel):
    contact_type: str | None = None
    provider_status: str = "not_contacted_by_sms"
    last_successful_at: datetime | None = None


class LeadData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tracking_id: str
    first_name: str
    last_name: str
    email: EmailStr | None
    designation: str | None
    company: str | None
    country: str | None
    email_status: EmailStatus
    linkedin_url: str | None
    facebook_url: str | None
    instagram_url: str | None
    x_url: str | None
    github_url: str | None
    phone: str | None
    whatsapp_number: str | None
    city: str | None
    state: str | None
    company_website: str | None
    industry: str | None
    service_requested: str | None
    company_size: CompanySize | None
    revenue_amount: Decimal | None
    revenue_currency: str | None
    revenue_period: RevenuePeriod | None
    notes: str | None
    source: LeadSource
    status: LeadStatus
    priority: LeadPriority
    assigned_user_id: uuid.UUID | None
    consent_status: ConsentStatus
    consent_evidence: str | None
    consent_reference: str | None
    import_batch_id: uuid.UUID | None
    created_at: datetime
    created_by: uuid.UUID
    updated_at: datetime
    updated_by: uuid.UUID
    row_version: int
    email_summary: LeadEmailSummary = Field(
        default_factory=lambda: LeadEmailSummary(state="not_contacted_by_email", attempt_count=0)
    )
    sms_summary: LeadSmsSummary = Field(default_factory=LeadSmsSummary)
    can_convert_to_customer: bool = False
    conversion_blocking_reason: str | None = None
    can_mark_engaged: bool = False
    engagement_blocking_reason: str | None = None
    operational_summary: LeadOperationalSummary | None = None

    @field_validator("country", mode="before")
    @classmethod
    def expose_country_name(cls, value: object) -> object:
        return normalize_country_name(value)


class LeadResponse(BaseModel):
    success: bool
    message: str | None = None
    data: LeadData


class LeadListData(BaseModel):
    items: list[LeadData]
    page: int
    size: int
    total: int


class LeadListResponse(BaseModel):
    success: bool
    data: LeadListData


class AllLeadConversionFilter(StrEnum):
    ALL = "all"
    CONVERTED = "converted"
    NOT_CONVERTED = "not_converted"


class AllLeadFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str | None = Field(default=None, max_length=255)
    service_id: int | None = Field(default=None, ge=1)
    status: LeadStatus | None = None
    operational_position: OperationalPositionCode | None = None
    assigned_user_id: uuid.UUID | None = None
    conversion: AllLeadConversionFilter = AllLeadConversionFilter.ALL

    @field_validator("search", mode="before")
    @classmethod
    def clean_search(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip() or None


class AllLeadServiceReference(BaseModel):
    id: int
    label: str | None


class AllLeadUserReference(BaseModel):
    id: uuid.UUID
    label: str | None


class AllLeadPatientReference(BaseModel):
    id: uuid.UUID


class AllLeadOperationalPosition(BaseModel):
    position_code: OperationalPositionCode
    position_label: str


class AllLeadListItem(BaseModel):
    id: uuid.UUID
    tracking_id: str
    name: str
    first_name: str
    last_name: str
    phone: str | None
    whatsapp_number: str | None
    email: str | None
    service_interest: AllLeadServiceReference | None
    lifecycle_status: LeadStatus
    operational_summary: AllLeadOperationalPosition
    assigned_user: AllLeadUserReference | None
    is_converted: bool
    patient_reference: AllLeadPatientReference | None
    can_view_lead: bool
    can_view_patient: bool


class AllLeadListData(BaseModel):
    items: list[AllLeadListItem]
    page: int
    size: int
    total: int
    scope: ReportingScope
    scope_description: str
    applied_filters: dict[str, Any]
    calculated_at: datetime


class AllLeadListResponse(BaseModel):
    success: bool = True
    data: AllLeadListData


class LeadServiceOption(BaseModel):
    label: str
    value: str


class LeadServiceOptionsData(BaseModel):
    items: list[LeadServiceOption]
    page: int
    size: int
    total: int


class LeadServiceOptionsResponse(BaseModel):
    success: bool
    data: LeadServiceOptionsData


class LeadDeleteResponse(BaseModel):
    success: bool
    message: str


class LeadImportRowError(BaseModel):
    field: str
    message: str


class LeadImportRowData(BaseModel):
    row_number: int
    status: str
    errors: list[LeadImportRowError]
    warnings: list[LeadImportRowError] = Field(default_factory=list)
    values: dict[str, Any] = Field(default_factory=dict)
    lead_id: uuid.UUID | None = None


class LeadImportBatchData(BaseModel):
    id: uuid.UUID
    status: str
    file_name: str
    mapping: dict[str, str]
    summary: dict[str, int]
    expires_at: datetime
    created_at: datetime
    committed_at: datetime | None


class LeadImportBatchResponse(BaseModel):
    success: bool
    message: str | None = None
    data: LeadImportBatchData


class LeadImportErrorsData(BaseModel):
    items: list[LeadImportRowData]
    page: int
    size: int
    total: int


class LeadImportErrorsResponse(BaseModel):
    success: bool
    data: LeadImportErrorsData


class LeadFilterParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str | None = None
    name: str | None = None
    email: str | None = None
    company: str | None = None
    country: str | None = None
    industry: str | None = None
    service_requested: str | None = Field(default=None, max_length=200)
    status: LeadStatus | None = None
    email_status: EmailStatus | None = None
    source: LeadSource | None = None
    assigned_user_id: uuid.UUID | None = None
    priority: LeadPriority | None = None
    email_state: str | None = Field(
        default=None,
        pattern="^(not_contacted_by_email|queued|processing|sent|failed|unknown|cancelled|skipped)$",
    )
    email_stage: str | None = Field(
        default=None,
        pattern="^(initial|follow_up|second_follow_up|final_follow_up)$",
    )
    operational_position: OperationalPositionCode | None = None
    has_overdue_follow_up: bool | None = None

    @field_validator("country", mode="before")
    @classmethod
    def normalize_country_filter(cls, value: object) -> object:
        return normalize_country_name(value)

    @field_validator("service_requested", mode="before")
    @classmethod
    def normalize_service_filter(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip() or None


def validation_errors(exception: Any) -> list[dict[str, str]]:
    return [
        {
            "field": ".".join(str(part) for part in error["loc"]) or "row",
            "message": error["msg"].removeprefix("Value error, "),
        }
        for error in exception.errors()
    ]
