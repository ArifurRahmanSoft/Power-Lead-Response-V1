import uuid
from datetime import date, datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class ReportingScope(StrEnum):
    OWN = "own"
    TEAM = "team"


class ReportType(StrEnum):
    LEAD_ACQUISITION = "lead-acquisition"
    FOLLOW_UP_PERFORMANCE = "follow-up-performance"
    BOOKING_ATTENDANCE = "booking-attendance"
    LEAD_CONVERSION = "lead-conversion"
    SOURCE_PERFORMANCE = "source-performance"


class AppliedDateRange(BaseModel):
    date_from: date
    date_to: date
    start_utc: datetime
    end_utc: datetime


class ReportingContextData(BaseModel):
    scope: ReportingScope
    scope_description: str
    timezone: str
    calculated_at: datetime
    date_range: AppliedDateRange

    @field_validator("calculated_at", mode="before")
    @classmethod
    def utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class MetricData(BaseModel):
    code: str
    label: str
    value: int | float | None
    unit: str
    availability: str = "available"
    unavailable_reason: str | None = None
    definition: str
    drill_down: dict[str, Any] | None = None


class DashboardListData(BaseModel):
    code: str
    label: str
    availability: str = "available"
    unavailable_reason: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    drill_down: dict[str, Any] | None = None


class DashboardChartData(BaseModel):
    code: str
    label: str
    bucket_granularity: str | None = None
    items: list[dict[str, Any]]
    definition: str


class DashboardHeadlineData(BaseModel):
    period: Literal["all_time"] = "all_time"
    total_leads: MetricData
    total_patients: MetricData
    converted_leads: MetricData
    lead_to_patient_percentage: MetricData


class DashboardData(BaseModel):
    context: ReportingContextData
    headline_metrics: DashboardHeadlineData
    current_snapshot_metrics: list[MetricData]
    selected_period_metrics: list[MetricData]
    lists: list[DashboardListData]
    charts: list[DashboardChartData]
    data_quality: list[dict[str, Any]] = Field(default_factory=list)


class DashboardResponse(BaseModel):
    success: bool = True
    data: DashboardData


class ReportData(BaseModel):
    report: ReportType
    context: ReportingContextData
    applied_filters: dict[str, Any]
    definitions: dict[str, str]
    summary: dict[str, Any]
    items: list[dict[str, Any]]
    page: int
    size: int
    total: int
    data_quality: list[dict[str, Any]] = Field(default_factory=list)


class ReportResponse(BaseModel):
    success: bool = True
    data: ReportData


class ReportSourceSelectorData(BaseModel):
    id: int
    code: str
    label: str


class ReportSelectorData(BaseModel):
    id: int | uuid.UUID
    label: str


class ReportSelectorsData(BaseModel):
    sources: list[ReportSourceSelectorData]
    services: list[ReportSelectorData]
    owners: list[ReportSelectorData]
    scopes: list[ReportingScope]


class ReportSelectorsResponse(BaseModel):
    success: bool = True
    data: ReportSelectorsData
