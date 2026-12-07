import uuid
from datetime import date, datetime, timezone
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.scheduling_timezone import InvalidSchedulingTimezoneError, validate_iana_timezone
from app.schemas.lead_engagement import BookingSource, BookingStatus
from app.schemas.customer import AcquisitionTaskDisposition, CustomerDuplicateResolution


def _clean_required(value: object) -> object:
    if isinstance(value, str):
        return " ".join(value.strip().split())
    return value


def _clean_optional(value: object) -> object:
    if isinstance(value, str):
        return value.strip() or None
    return value


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return value


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class BookingListView(StrEnum):
    TODAY = "today"
    UPCOMING = "upcoming"
    PAST_UNRESOLVED = "past_unresolved"
    ATTENDED = "attended"
    NO_SHOW = "no_show"
    CANCELLED = "cancelled"
    ALL = "all"


class BookingMenuCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: uuid.UUID
    scheduled_at: datetime
    duration_minutes: int = Field(ge=5, le=1440)
    responsible_user_id: uuid.UUID
    service_id: int = Field(ge=1)
    timezone: str | None = Field(default=None, max_length=100)
    remarks: str | None = Field(default=None, max_length=10_000)

    _validate_scheduled_at = field_validator("scheduled_at")(_aware)
    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception


class BookingActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    remarks: str | None = Field(default=None, max_length=10_000)

    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)


class BookingReasonActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=10_000)

    _clean_reason = field_validator("reason", mode="before")(_clean_required)


class BookingAttendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    attended_at: datetime
    remarks: str | None = Field(default=None, max_length=10_000)

    _validate_attended_at = field_validator("attended_at")(_aware)
    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)


class BookingAttendAndConvertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_row_version: int = Field(ge=1)
    booking_row_version: int = Field(ge=1)
    attended_at: datetime | None = None
    attendance_remarks: str | None = Field(default=None, max_length=10_000)
    duplicate_resolution: CustomerDuplicateResolution = CustomerDuplicateResolution.CREATE_NEW
    existing_patient_id: uuid.UUID | None = None
    pending_acquisition_task_disposition: AcquisitionTaskDisposition = (
        AcquisitionTaskDisposition.CANCEL
    )
    pending_task_reason: str | None = Field(default=None, max_length=1000)
    conversion_reason: str | None = Field(default=None, max_length=1000)

    _clean_optional = field_validator(
        "attendance_remarks", "pending_task_reason", "conversion_reason", mode="before"
    )(_clean_optional)

    @field_validator("attended_at")
    @classmethod
    def validate_attended_at(cls, value: datetime | None) -> datetime | None:
        return _aware(value) if value is not None else None

    @model_validator(mode="after")
    def validate_resolution(self) -> "BookingAttendAndConvertRequest":
        if (
            self.duplicate_resolution == CustomerDuplicateResolution.LINK_EXISTING
            and self.existing_patient_id is None
        ):
            raise ValueError(
                "existing_patient_id is required when duplicate_resolution is link_existing"
            )
        if (
            self.duplicate_resolution == CustomerDuplicateResolution.CREATE_NEW
            and self.existing_patient_id is not None
        ):
            raise ValueError(
                "existing_patient_id is only allowed when duplicate_resolution is link_existing"
            )
        return self


class BookingRescheduleActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    scheduled_at: datetime
    duration_minutes: int = Field(ge=5, le=1440)
    reason: str = Field(min_length=1, max_length=10_000)
    timezone: str | None = Field(default=None, max_length=100)

    _validate_scheduled_at = field_validator("scheduled_at")(_aware)
    _clean_reason = field_validator("reason", mode="before")(_clean_required)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception


class BookingRebookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_version: int = Field(ge=1)
    scheduled_at: datetime
    duration_minutes: int = Field(ge=5, le=1440)
    responsible_user_id: uuid.UUID
    service_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=10_000)
    timezone: str | None = Field(default=None, max_length=100)
    remarks: str | None = Field(default=None, max_length=10_000)

    _validate_scheduled_at = field_validator("scheduled_at")(_aware)
    _clean_reason = field_validator("reason", mode="before")(_clean_required)
    _clean_remarks = field_validator("remarks", mode="before")(_clean_optional)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception


class BookingLeadSummary(BaseModel):
    id: uuid.UUID
    tracking_id: str
    name: str
    email: str | None
    phone: str | None
    whatsapp_number: str | None
    lifecycle_status: str


class BookingReferenceSummary(BaseModel):
    id: uuid.UUID | int
    label: str


class BookingCapabilities(BaseModel):
    can_confirm: bool
    can_reschedule: bool
    can_cancel: bool
    can_mark_attended: bool
    can_mark_no_show: bool
    can_rebook: bool
    can_view_lead: bool
    can_convert_to_patient: bool
    patient_conversion_blocking_reason: str | None
    existing_patient_id: uuid.UUID | None
    conversion_id: uuid.UUID | None
    can_view_patient: bool
    can_mark_attended_and_convert: bool
    can_convert_attended_booking: bool
    attend_and_convert_blocking_reason: str | None
    blocking_reasons: list[str]


class BookingMenuData(BaseModel):
    id: uuid.UUID
    row_version: int
    lead: BookingLeadSummary
    service: BookingReferenceSummary | None
    responsible_user: BookingReferenceSummary
    scheduled_at: datetime
    duration_minutes: int | None
    ends_at: datetime | None
    timezone: str
    status: BookingStatus
    remarks: str | None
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
    source: BookingSource
    origin_type: str | None
    rebooked_from_booking_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    patient_conversion_completed: bool
    patient_converted_at: datetime | None
    patient_display_state: str
    patient_display_label: str
    capabilities: BookingCapabilities

    _utc_fields = field_validator(
        "scheduled_at",
        "ends_at",
        "attended_at",
        "attendance_recorded_at",
        "no_show_recorded_at",
        "cancelled_at",
        "created_at",
        "updated_at",
        "patient_converted_at",
        mode="before",
    )(_utc)


class BookingMenuPage(BaseModel):
    items: list[BookingMenuData]
    page: int
    size: int
    total: int
    view: BookingListView
    timezone: str


class BookingMenuListResponse(BaseModel):
    success: bool = True
    data: BookingMenuPage


class BookingMenuResult(BaseModel):
    booking: BookingMenuData
    idempotent_replay: bool


class BookingMenuResponse(BaseModel):
    success: bool = True
    message: str
    data: BookingMenuResult


class BookingPatientConversionSummary(BaseModel):
    completed: bool = True
    conversion_id: uuid.UUID
    patient_id: uuid.UUID | None
    source_booking_id: uuid.UUID | None
    booking_service_id: int | None
    booking_service_label: str | None
    source_attended_at: datetime | None
    converted_at: datetime
    converted_by: uuid.UUID
    duplicate_resolution: CustomerDuplicateResolution
    lead_status: str
    lead_row_version: int

    _utc_fields = field_validator("source_attended_at", "converted_at", mode="before")(_utc)


class BookingAttendAndConvertResult(BaseModel):
    booking: BookingMenuData
    patient_conversion: BookingPatientConversionSummary
    idempotent_replay: bool


class BookingAttendAndConvertResponse(BaseModel):
    success: bool = True
    message: str
    data: BookingAttendAndConvertResult


class BookingEventMenuData(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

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
    remarks: str | None = Field(validation_alias="notes")
    related_booking_id: uuid.UUID | None
    recorded_by: uuid.UUID
    recorded_at: datetime

    _utc_fields = field_validator(
        "previous_scheduled_at",
        "new_scheduled_at",
        "previous_ends_at",
        "new_ends_at",
        "actual_at",
        "recorded_at",
        mode="before",
    )(_utc)


class BookingHistoryPage(BaseModel):
    items: list[BookingEventMenuData]
    page: int
    size: int
    total: int


class BookingHistoryMenuResponse(BaseModel):
    success: bool = True
    data: BookingHistoryPage


class BookingEligibleLead(BaseModel):
    id: uuid.UUID
    tracking_id: str
    name: str
    email: str | None
    phone: str | None
    whatsapp_number: str | None
    lifecycle_status: str
    service_interest_id: int | None
    service_interest_label: str | None


class BookingEligibleLeadPage(BaseModel):
    items: list[BookingEligibleLead]
    page: int
    size: int
    total: int


class BookingEligibleLeadResponse(BaseModel):
    success: bool = True
    data: BookingEligibleLeadPage


class BookingAssigneeListResponse(BaseModel):
    success: bool = True
    data: list[BookingReferenceSummary]

