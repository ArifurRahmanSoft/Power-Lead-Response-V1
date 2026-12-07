import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.schemas.customer import AcquisitionTaskDisposition, CustomerDuplicateResolution


def _clean_optional(value: object) -> object:
    if isinstance(value, str):
        return " ".join(value.strip().split()) or None
    return value


class PatientOriginType(StrEnum):
    DIRECT = "direct"
    LEAD = "lead"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class BookingPatientConversionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_row_version: int = Field(ge=1)
    booking_row_version: int = Field(ge=1)
    duplicate_resolution: CustomerDuplicateResolution = CustomerDuplicateResolution.CREATE_NEW
    existing_patient_id: uuid.UUID | None = None
    pending_acquisition_task_disposition: AcquisitionTaskDisposition = (
        AcquisitionTaskDisposition.CANCEL
    )
    pending_task_reason: str | None = Field(default=None, max_length=1000)
    conversion_reason: str | None = Field(default=None, max_length=1000)

    _normalize_optional = field_validator(
        "pending_task_reason", "conversion_reason", mode="before"
    )(_clean_optional)

    @model_validator(mode="after")
    def validate_resolution(self) -> Self:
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


class PatientOriginSummary(BaseModel):
    type: PatientOriginType
    source_lead_count: int
    attendance_based_conversion_count: int
    latest_converted_at: datetime | None

    @field_validator("latest_converted_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class PatientListItem(BaseModel):
    id: uuid.UUID
    display_identifier: str
    first_name: str
    last_name: str
    name: str
    email: EmailStr | None
    phone: str | None
    whatsapp_number: str | None
    created_at: datetime
    origin: PatientOriginSummary

    @field_validator("created_at", mode="before")
    @classmethod
    def expose_created_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class PatientPage(BaseModel):
    items: list[PatientListItem]
    page: int
    size: int
    total: int


class PatientListResponse(BaseModel):
    success: bool = True
    data: PatientPage


class PatientConversionProvenance(BaseModel):
    conversion_id: uuid.UUID
    source_lead_id: uuid.UUID
    source_lead_tracking_id: str
    source_lead_label: str
    source_booking_id: uuid.UUID | None
    booking_service_id: int | None
    booking_service_label: str | None
    attended_at: datetime | None
    converted_at: datetime
    converted_by: uuid.UUID
    duplicate_resolution: CustomerDuplicateResolution

    @field_validator("attended_at", "converted_at", mode="before")
    @classmethod
    def expose_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class PatientDetailData(PatientListItem):
    row_version: int
    provenance: list[PatientConversionProvenance]


class PatientDetailResponse(BaseModel):
    success: bool = True
    data: PatientDetailData


class PatientCandidatePage(BaseModel):
    items: list[PatientListItem]
    page: int
    size: int
    total: int


class PatientCandidateResponse(BaseModel):
    success: bool = True
    data: PatientCandidatePage

