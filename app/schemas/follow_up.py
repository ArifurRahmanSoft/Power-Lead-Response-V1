import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.lead_task import LeadTaskContactMethod, LeadTaskPriority, LeadTaskStatus


class FollowUpListView(StrEnum):
    ALL_PENDING = "all_pending"
    TODAY = "today"
    OVERDUE = "overdue"
    UPCOMING = "upcoming"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class FollowUpOutcomeCode(StrEnum):
    CONNECTED = "connected"
    NOT_REACHED = "not_reached"
    BUSY = "busy"
    CALLBACK_REQUESTED = "callback_requested"
    INVALID_CONTACT = "invalid_contact"
    NOT_INTERESTED = "not_interested"
    OTHER = "other"


FOLLOW_UP_OUTCOME_LABELS: dict[FollowUpOutcomeCode, str] = {
    FollowUpOutcomeCode.CONNECTED: "Connected",
    FollowUpOutcomeCode.NOT_REACHED: "Not reached / No answer",
    FollowUpOutcomeCode.BUSY: "Busy",
    FollowUpOutcomeCode.CALLBACK_REQUESTED: "Callback requested",
    FollowUpOutcomeCode.INVALID_CONTACT: "Invalid contact",
    FollowUpOutcomeCode.NOT_INTERESTED: "Not interested",
    FollowUpOutcomeCode.OTHER: "Other",
}


def _clean_required(value: object) -> object:
    if isinstance(value, str):
        return " ".join(value.strip().split())
    return value


def _clean_optional(value: object) -> object:
    if isinstance(value, str):
        return value.strip() or None
    return value


class FollowUpCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: uuid.UUID
    due_at: datetime
    assigned_user_id: uuid.UUID
    contact_method: LeadTaskContactMethod
    purpose: str = Field(min_length=1, max_length=200)
    remarks: str | None = Field(default=None, max_length=10_000)
    priority: LeadTaskPriority = LeadTaskPriority.NORMAL

    _normalize_purpose = field_validator("purpose", mode="before")(_clean_required)
    _normalize_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("due_at")
    @classmethod
    def require_aware_due_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("due_at must include a timezone offset")
        return value


class FollowUpNoNextAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["none"] = "none"


class FollowUpNextFollowUpAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["follow_up"]
    due_at: datetime
    assigned_user_id: uuid.UUID
    contact_method: LeadTaskContactMethod
    purpose: str = Field(min_length=1, max_length=200)
    remarks: str | None = Field(default=None, max_length=10_000)
    priority: LeadTaskPriority = LeadTaskPriority.NORMAL

    _normalize_purpose = field_validator("purpose", mode="before")(_clean_required)
    _normalize_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("due_at")
    @classmethod
    def require_aware_due_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("next_action.due_at must include a timezone offset")
        return value


class FollowUpNextBookingAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["booking"]
    scheduled_at: datetime
    duration_minutes: int | None = Field(default=None, ge=5, le=1440)
    service_id: int = Field(ge=1)
    responsible_user_id: uuid.UUID
    remarks: str | None = Field(default=None, max_length=10_000)

    _normalize_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("scheduled_at")
    @classmethod
    def require_aware_scheduled_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("next_action.scheduled_at must include a timezone offset")
        return value


FollowUpNextAction = Annotated[
    FollowUpNoNextAction | FollowUpNextFollowUpAction | FollowUpNextBookingAction,
    Field(discriminator="type"),
]


class FollowUpOutcomeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1)
    occurred_at: datetime
    contact_method: LeadTaskContactMethod
    outcome_code: FollowUpOutcomeCode
    remarks: str | None = Field(default=None, max_length=10_000)
    service_interest_id: int | None = Field(default=None, ge=1)
    lead_row_version: int | None = Field(default=None, ge=1)
    next_action: FollowUpNextAction = Field(default_factory=FollowUpNoNextAction)

    _normalize_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_outcome_requirements(self) -> "FollowUpOutcomeRequest":
        if self.outcome_code in {
            FollowUpOutcomeCode.INVALID_CONTACT,
            FollowUpOutcomeCode.NOT_INTERESTED,
            FollowUpOutcomeCode.OTHER,
        } and not self.remarks:
            raise ValueError(f"remarks are required for outcome {self.outcome_code.value}")
        if self.service_interest_id is not None and self.lead_row_version is None:
            raise ValueError(
                "lead_row_version is required when service_interest_id is supplied"
            )
        if self.service_interest_id is None and self.lead_row_version is not None:
            raise ValueError(
                "lead_row_version can only be supplied with service_interest_id"
            )
        return self


class FollowUpUserSummary(BaseModel):
    id: uuid.UUID
    label: str


class FollowUpLeadSummary(BaseModel):
    id: uuid.UUID
    tracking_id: str
    name: str
    phone: str | None
    whatsapp_number: str | None
    email: str | None
    lifecycle_status: str
    service_interest_id: int | None
    service_interest_label: str | None


class FollowUpOutcomeSummary(BaseModel):
    id: uuid.UUID
    code: FollowUpOutcomeCode
    label: str
    contact_method: LeadTaskContactMethod
    occurred_at: datetime
    activity_id: uuid.UUID
    remarks: str | None
    performed_by: FollowUpUserSummary
    recorded_at: datetime
    next_action: Literal["none", "follow_up", "booking"]
    next_task_id: uuid.UUID | None
    booking_id: uuid.UUID | None
    updated_service_interest_id: int | None
    updated_lead_row_version: int | None

    @field_validator("occurred_at", "recorded_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class FollowUpCapabilities(BaseModel):
    can_update: bool
    can_complete: bool
    can_cancel: bool
    can_reassign: bool
    can_record_outcome: bool
    can_create_next_follow_up: bool
    can_create_booking: bool
    can_update_service_interest: bool
    blocking_reasons: list[str]


class FollowUpData(BaseModel):
    id: uuid.UUID
    row_version: int
    status: LeadTaskStatus
    purpose: str
    remarks: str | None
    due_at: datetime
    timezone: str | None
    is_overdue: bool
    contact_method: LeadTaskContactMethod | None
    priority: LeadTaskPriority
    assigned_user: FollowUpUserSummary
    created_by: FollowUpUserSummary
    lead: FollowUpLeadSummary
    completed_at: datetime | None
    cancelled_at: datetime | None
    created_at: datetime
    outcome: FollowUpOutcomeSummary | None = None
    capabilities: FollowUpCapabilities

    @field_validator("due_at", "completed_at", "cancelled_at", "created_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class FollowUpPageData(BaseModel):
    items: list[FollowUpData]
    page: int
    size: int
    total: int


class FollowUpListResponse(BaseModel):
    success: bool = True
    data: FollowUpPageData


class FollowUpDetailResponse(BaseModel):
    success: bool = True
    data: FollowUpData


class FollowUpCreateData(BaseModel):
    task: FollowUpData
    idempotent_replay: bool
    pending_follow_up_count: int
    warnings: list[str]


class FollowUpCreateResponse(BaseModel):
    success: bool = True
    message: str = "Follow-up created"
    data: FollowUpCreateData


class EligibleFollowUpLead(BaseModel):
    id: uuid.UUID
    tracking_id: str
    name: str
    phone: str | None
    whatsapp_number: str | None
    email: str | None
    lifecycle_status: str
    service_interest_label: str | None
    pending_follow_up_count: int
    next_pending_due_at: datetime | None

    @field_validator("next_pending_due_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class EligibleFollowUpLeadPage(BaseModel):
    items: list[EligibleFollowUpLead]
    page: int
    size: int
    total: int


class EligibleFollowUpLeadResponse(BaseModel):
    success: bool = True
    data: EligibleFollowUpLeadPage


class FollowUpAssigneeListResponse(BaseModel):
    success: bool = True
    data: list[FollowUpUserSummary]


class FollowUpBookingSummary(BaseModel):
    id: uuid.UUID
    lead_id: uuid.UUID
    scheduled_at: datetime
    duration_minutes: int | None
    ends_at: datetime | None
    timezone: str
    responsible_user_id: uuid.UUID
    service_id: int | None
    status: str
    row_version: int

    @field_validator("scheduled_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class FollowUpOutcomeResultData(BaseModel):
    follow_up: FollowUpData
    outcome: FollowUpOutcomeSummary
    activity_id: uuid.UUID
    next_follow_up: FollowUpData | None = None
    booking: FollowUpBookingSummary | None = None
    idempotent_replay: bool
    updated_lead_row_version: int | None = None


class FollowUpOutcomeResponse(BaseModel):
    success: bool = True
    message: str = "Follow-up outcome recorded"
    data: FollowUpOutcomeResultData
