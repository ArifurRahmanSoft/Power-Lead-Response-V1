import uuid
from datetime import datetime, timezone
from enum import StrEnum

from pydantic import BaseModel, field_validator


class OperationalPositionCode(StrEnum):
    ALL = "all"
    PATIENT = "patient"
    ARCHIVED = "archived"
    CLOSED = "closed"
    ATTENDED_CONVERSION_PENDING = "attended_conversion_pending"
    ATTENDANCE_PENDING = "attendance_pending"
    BOOKED = "booked"
    FOLLOW_UP_OVERDUE = "follow_up_overdue"
    FOLLOW_UP_SCHEDULED = "follow_up_scheduled"
    NEEDS_NEXT_ACTION = "needs_next_action"
    NEW_CONTACT_PENDING = "new_contact_pending"


class OperationalUserSummary(BaseModel):
    id: uuid.UUID
    label: str


class OperationalTargetReference(BaseModel):
    type: str
    id: uuid.UUID


class OperationalFollowUpSummary(BaseModel):
    id: uuid.UUID
    due_at: datetime
    timezone: str | None
    status: str
    contact_method: str | None
    assigned_staff: OperationalUserSummary
    is_overdue: bool

    @field_validator("due_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class OperationalBookingSummary(BaseModel):
    id: uuid.UUID
    scheduled_at: datetime
    expected_end_at: datetime
    timezone: str
    status: str
    responsible_staff: OperationalUserSummary
    attention_state: str

    @field_validator("scheduled_at", "expected_end_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class OperationalAttention(BaseModel):
    indicators: list[str]
    pending_follow_up_count: int
    overdue_follow_up_count: int
    unresolved_past_booking_count: int


class OperationalRecommendedAction(BaseModel):
    code: str
    label: str
    can_perform: bool
    blocking_reasons: list[str]
    target: OperationalTargetReference | None = None
    due_at: datetime | None = None
    scheduled_at: datetime | None = None
    timezone: str | None = None
    assigned_staff: OperationalUserSummary | None = None

    @field_validator("due_at", "scheduled_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class OperationalLastCommunication(BaseModel):
    activity_id: uuid.UUID
    method: str
    outcome_code: str
    outcome_label: str
    occurred_at: datetime
    performer: OperationalUserSummary | None

    @field_validator("occurred_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class OperationalCapabilities(BaseModel):
    can_create_follow_up: bool
    can_log_contact: bool
    can_view_patient: bool


class LeadOperationalSummary(BaseModel):
    position_code: OperationalPositionCode
    position_label: str
    attention: OperationalAttention
    next_follow_up: OperationalFollowUpSummary | None
    next_booking: OperationalBookingSummary | None
    recommended_action: OperationalRecommendedAction
    last_communication: OperationalLastCommunication | None
    capabilities: OperationalCapabilities
    calculated_at: datetime

    @field_validator("calculated_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
