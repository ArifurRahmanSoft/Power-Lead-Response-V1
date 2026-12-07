from datetime import datetime
from enum import StrEnum
from typing import Self
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ServiceStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


def _clean_required_text(value: object, field_label: str) -> object:
    if not isinstance(value, str):
        return value
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise ValueError(f"{field_label} is required")
    return cleaned


class ServiceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str = Field(min_length=1, max_length=150)
    service_short_name: str = Field(min_length=1, max_length=50)
    status: ServiceStatus = ServiceStatus.ACTIVE

    @field_validator("service_name", mode="before")
    @classmethod
    def clean_service_name(cls, value: object) -> object:
        return _clean_required_text(value, "Service name")

    @field_validator("service_short_name", mode="before")
    @classmethod
    def clean_service_short_name(cls, value: object) -> object:
        return _clean_required_text(value, "Service short name")


class ServiceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1)
    service_name: str | None = Field(default=None, min_length=1, max_length=150)
    service_short_name: str | None = Field(default=None, min_length=1, max_length=50)
    status: ServiceStatus | None = None

    @field_validator("service_name", mode="before")
    @classmethod
    def clean_service_name(cls, value: object) -> object:
        if value is None:
            raise ValueError("Service name cannot be null")
        return _clean_required_text(value, "Service name")

    @field_validator("service_short_name", mode="before")
    @classmethod
    def clean_service_short_name(cls, value: object) -> object:
        if value is None:
            raise ValueError("Service short name cannot be null")
        return _clean_required_text(value, "Service short name")

    @field_validator("status", mode="before")
    @classmethod
    def reject_null_status(cls, value: object) -> object:
        if value is None:
            raise ValueError("Status cannot be null")
        return value

    @model_validator(mode="after")
    def require_edit(self) -> Self:
        if not (self.model_fields_set - {"row_version"}):
            raise ValueError("Provide at least one field to update")
        return self


class ServiceData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    oid: int
    service_name: str
    service_short_name: str
    status: ServiceStatus
    created_by: uuid.UUID
    created_at: datetime
    updated_by: uuid.UUID
    updated_at: datetime
    row_version: int


class ServiceListData(BaseModel):
    items: list[ServiceData]
    page: int
    size: int
    total: int


class ServiceResponse(BaseModel):
    success: bool = True
    message: str
    data: ServiceData


class ServiceListResponse(BaseModel):
    success: bool = True
    data: ServiceListData


class ServiceDeleteResponse(BaseModel):
    success: bool = True
    message: str
