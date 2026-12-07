from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.scheduling_timezone import (
    InvalidSchedulingTimezoneError,
    validate_iana_timezone,
)


class WorkspaceClinicTimezoneData(BaseModel):
    timezone: str | None
    configured: bool
    row_version: int


class WorkspaceClinicTimezoneResponse(BaseModel):
    success: bool = True
    message: str | None = None
    data: WorkspaceClinicTimezoneData


class WorkspaceClinicTimezoneUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str | None
    row_version: int = Field(ge=1)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_iana_timezone(value)
        except InvalidSchedulingTimezoneError as exception:
            raise ValueError(str(exception)) from exception


class WorkspaceTimezoneOption(BaseModel):
    value: str
    label: str


class WorkspaceTimezoneOptionsData(BaseModel):
    items: list[WorkspaceTimezoneOption]
    page: int
    size: int
    total: int


class WorkspaceTimezoneOptionsResponse(BaseModel):
    success: bool = True
    data: WorkspaceTimezoneOptionsData
