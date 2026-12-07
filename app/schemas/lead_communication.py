import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, field_validator


class CommunicationOption(BaseModel):
    value: str
    label: str


class CommunicationFilterOptionsData(BaseModel):
    methods: list[CommunicationOption]
    outcomes: list[CommunicationOption]


class CommunicationFilterOptionsResponse(BaseModel):
    success: bool = True
    data: CommunicationFilterOptionsData


class CommunicationUserSummary(BaseModel):
    id: uuid.UUID | None
    label: str
    kind: Literal["user", "unknown", "system"] = "user"


class CommunicationReference(BaseModel):
    id: uuid.UUID
    type: str


class PendingFollowUpSummary(BaseModel):
    id: uuid.UUID
    due_at: datetime
    status: str
    contact_method: str | None
    assigned_user: CommunicationUserSummary

    @field_validator("due_at", mode="before")
    @classmethod
    def utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class ActiveBookingSummary(BaseModel):
    id: uuid.UUID
    scheduled_at: datetime
    status: str
    responsible_user: CommunicationUserSummary

    @field_validator("scheduled_at", mode="before")
    @classmethod
    def utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class CommunicationCapabilities(BaseModel):
    can_view_lead: bool
    can_view_history: bool


class LeadCommunicationSummary(BaseModel):
    lead_id: uuid.UUID
    tracking_id: str
    name: str
    phone: str | None
    whatsapp_number: str | None
    email: str | None
    assigned_owner: CommunicationUserSummary | None
    lifecycle_status: str
    service_interest_label: str | None
    total_attempts: int
    connected_count: int
    first_communication_at: datetime
    latest_communication_at: datetime
    latest_method: str
    latest_outcome: str | None
    next_pending_follow_up: PendingFollowUpSummary | None = None
    next_active_booking: ActiveBookingSummary | None = None
    capabilities: CommunicationCapabilities

    @field_validator("first_communication_at", "latest_communication_at", mode="before")
    @classmethod
    def utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class LeadCommunicationPage(BaseModel):
    items: list[LeadCommunicationSummary]
    page: int
    size: int
    total: int


class LeadCommunicationListResponse(BaseModel):
    success: bool = True
    data: LeadCommunicationPage


class CommunicationHistoryItem(BaseModel):
    id: uuid.UUID
    source_type: Literal["manual_activity", "follow_up_outcome"]
    source_reference: CommunicationReference
    occurred_at: datetime
    recorded_at: datetime
    performer: CommunicationUserSummary
    method: str
    direction: str
    outcome: str | None
    outcome_code: str
    remarks: str | None
    linked_follow_up: CommunicationReference | None = None
    resulting_next_follow_up: CommunicationReference | None = None
    resulting_booking: CommunicationReference | None = None

    @field_validator("occurred_at", "recorded_at", mode="before")
    @classmethod
    def utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class CommunicationHistoryPage(BaseModel):
    lead_id: uuid.UUID
    items: list[CommunicationHistoryItem]
    page: int
    size: int
    total: int


class CommunicationHistoryResponse(BaseModel):
    success: bool = True
    data: CommunicationHistoryPage
