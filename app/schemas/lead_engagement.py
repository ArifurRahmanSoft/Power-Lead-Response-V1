import uuid
from datetime import datetime, timezone
from enum import StrEnum
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.scheduling_timezone import InvalidSchedulingTimezoneError, validate_iana_timezone
from app.schemas.lead_activity import LeadActivityChannel


def _utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return value.astimezone(timezone.utc)


def _aware_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return value


def _optional_text(value: object) -> object:
    if isinstance(value, str):
        return value.strip() or None
    return value


class ManualReplyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: LeadActivityChannel
    occurred_at: datetime
    summary: str = Field(min_length=1, max_length=10_000)
    related_outbound_activity_id: uuid.UUID

    _normalize_occurred_at = field_validator("occurred_at")(_utc_timestamp)

    @field_validator("summary", mode="before")
    @classmethod
    def clean_summary(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class ManualReplyData(BaseModel):
    id: uuid.UUID
    lead_id: uuid.UUID
    channel: LeadActivityChannel
    occurred_at: datetime
    summary: str
    related_outbound_activity_id: uuid.UUID
    recorded_by: uuid.UUID
    recorded_at: datetime
    provider_verified: bool

    @field_validator("occurred_at", "recorded_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class ManualReplyResponse(BaseModel):
    success: bool
    message: str
    data: ManualReplyData


class BookingSource(StrEnum):
    MANUAL = "manual"
    EMAIL = "email"
    PHONE = "phone"
    SMS = "sms"
    WHATSAPP = "whatsapp"
    OTHER = "other"


class BookingStatus(StrEnum):
    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    ATTENDED = "attended"
    NO_SHOW = "no_show"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class BookingCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scheduled_at: datetime
    duration_minutes: int | None = Field(default=None, ge=5, le=1440)
    timezone: str | None = None
    responsible_user_id: uuid.UUID
    service_id: int | None = Field(default=None, ge=1)
    source: BookingSource = BookingSource.MANUAL
    status: BookingStatus = BookingStatus.SCHEDULED
    notes: str | None = Field(default=None, max_length=10_000)

    _normalize_scheduled_at = field_validator("scheduled_at")(_aware_timestamp)
    _normalize_notes = field_validator("notes", mode="before")(_optional_text)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception

    @field_validator("status")
    @classmethod
    def initial_status(cls, value: BookingStatus) -> BookingStatus:
        if value not in {BookingStatus.SCHEDULED, BookingStatus.CONFIRMED}:
            raise ValueError("New bookings must be scheduled or confirmed")
        return value


class BookingTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    notes: str | None = Field(default=None, max_length=10_000)

    _normalize_notes = field_validator("notes", mode="before")(_optional_text)


class BookingRescheduleRequest(BookingTransitionRequest):
    scheduled_at: datetime
    timezone: str | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=1440)

    _normalize_scheduled_at = field_validator("scheduled_at")(_aware_timestamp)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception


class BookingData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    lead_id: uuid.UUID
    scheduled_at: datetime
    duration_minutes: int | None
    ends_at: datetime | None
    timezone: str
    responsible_user_id: uuid.UUID
    service_id: int | None
    source: BookingSource
    status: BookingStatus
    notes: str | None
    origin_type: str | None
    rebooked_from_booking_id: uuid.UUID | None
    attended_at: datetime | None
    attended_by: uuid.UUID | None
    attendance_recorded_at: datetime | None
    attendance_remarks: str | None
    no_show_recorded_at: datetime | None
    no_show_recorded_by: uuid.UUID | None
    no_show_reason: str | None
    cancelled_at: datetime | None
    cancelled_by: uuid.UUID | None
    cancellation_reason: str | None
    provider_verified: bool
    created_by: uuid.UUID
    created_at: datetime
    updated_by: uuid.UUID
    updated_at: datetime
    row_version: int

    @field_validator(
        "scheduled_at",
        "ends_at",
        "attended_at",
        "attendance_recorded_at",
        "no_show_recorded_at",
        "cancelled_at",
        "created_at",
        "updated_at",
        mode="before",
    )
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class BookingResponse(BaseModel):
    success: bool
    message: str | None = None
    data: BookingData


class BookingListData(BaseModel):
    items: list[BookingData]
    page: int
    size: int
    total: int


class BookingListResponse(BaseModel):
    success: bool
    data: BookingListData


class BookingEventData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_type: str
    previous_status: BookingStatus | None
    new_status: BookingStatus
    previous_scheduled_at: datetime | None
    new_scheduled_at: datetime
    previous_ends_at: datetime | None
    new_ends_at: datetime | None
    previous_timezone: str | None
    new_timezone: str
    previous_duration_minutes: int | None
    new_duration_minutes: int | None
    actual_at: datetime | None
    reason: str | None
    related_booking_id: uuid.UUID | None
    notes: str | None
    recorded_by: uuid.UUID
    recorded_at: datetime

    @field_validator(
        "previous_scheduled_at",
        "new_scheduled_at",
        "previous_ends_at",
        "new_ends_at",
        "actual_at",
        "recorded_at",
        mode="before",
    )
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class BookingHistoryData(BaseModel):
    items: list[BookingEventData]
    page: int
    size: int
    total: int


class BookingHistoryResponse(BaseModel):
    success: bool
    data: BookingHistoryData
