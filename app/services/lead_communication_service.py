import uuid
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import resolve_scheduling_timezone
from app.core.security import WorkspaceContext
from app.repositories.lead_communication_repository import (
    list_communication_history,
    list_lead_communications,
    list_next_bookings,
    list_next_follow_ups,
)
from app.repositories.lead_repository import get_lead
from app.schemas.lead_communication import (
    ActiveBookingSummary,
    CommunicationCapabilities,
    CommunicationHistoryItem,
    CommunicationOption,
    CommunicationReference,
    CommunicationUserSummary,
    LeadCommunicationSummary,
    PendingFollowUpSummary,
)
from app.services.lead_service import LeadNotFoundError, LeadPermissionError, LeadScopeError


METHOD_OPTIONS = (
    CommunicationOption(value="email", label="Email"),
    CommunicationOption(value="phone", label="Phone"),
    CommunicationOption(value="sms", label="SMS"),
    CommunicationOption(value="whatsapp", label="WhatsApp"),
    CommunicationOption(value="other", label="Other"),
)
OUTCOME_OPTIONS = (
    CommunicationOption(value="connected", label="Connected"),
    CommunicationOption(value="not_reached", label="Not reached / No answer"),
    CommunicationOption(value="busy", label="Busy"),
    CommunicationOption(value="callback_requested", label="Callback requested"),
    CommunicationOption(value="invalid_contact", label="Invalid contact"),
    CommunicationOption(value="not_interested", label="Not interested"),
    CommunicationOption(value="other", label="Other / legacy text"),
    CommunicationOption(value="unspecified", label="Outcome not recorded"),
)
VALID_METHODS = {item.value for item in METHOD_OPTIONS}
VALID_OUTCOMES = {item.value for item in OUTCOME_OPTIONS}


class CommunicationFilterError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _team_scope(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_ASSIGN.value in context.permissions


def resolve_communication_range(
    context: WorkspaceContext,
    *,
    date_from: date | None,
    date_to: date | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    if (date_from is not None or date_to is not None) and (
        occurred_from is not None or occurred_to is not None
    ):
        raise CommunicationFilterError(
            "mixed_communication_date_range",
            "Use either date_from/date_to or occurred_from/occurred_to, not both",
        )
    if date_from is not None or date_to is not None:
        timezone_name = resolve_scheduling_timezone(context.tenant.clinic_timezone)
        zone = ZoneInfo(timezone_name)
        start = (
            datetime.combine(date_from, time.min, zone).astimezone(timezone.utc)
            if date_from is not None
            else None
        )
        end = (
            datetime.combine(date.fromordinal(date_to.toordinal() + 1), time.min, zone).astimezone(
                timezone.utc
            )
            if date_to is not None
            else None
        )
        if start is not None and end is not None and start >= end:
            raise CommunicationFilterError("invalid_communication_date_range", "date_from must not be after date_to")
        return start, end

    for field_name, value in (("occurred_from", occurred_from), ("occurred_to", occurred_to)):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise CommunicationFilterError(
                "timezone_required", f"{field_name} must include a timezone offset"
            )
    start = occurred_from.astimezone(timezone.utc) if occurred_from else None
    end = occurred_to.astimezone(timezone.utc) if occurred_to else None
    if start is not None and end is not None and start >= end:
        raise CommunicationFilterError(
            "invalid_communication_date_range", "occurred_from must be earlier than occurred_to"
        )
    return start, end


def get_lead_communication_list(
    database_session: Session,
    context: WorkspaceContext,
    *,
    search: str | None,
    assigned_user_id: uuid.UUID | None,
    method: str | None,
    outcome: str | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
    page: int,
    size: int,
) -> tuple[list[LeadCommunicationSummary], int]:
    if method is not None and method not in VALID_METHODS:
        raise CommunicationFilterError("invalid_communication_method", "Unknown communication method")
    if outcome is not None and outcome not in VALID_OUTCOMES:
        raise CommunicationFilterError("invalid_communication_outcome", "Unknown communication outcome")
    result = list_lead_communications(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        search=search,
        assigned_user_id=assigned_user_id,
        method=method,
        outcome=outcome,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        page=page,
        size=size,
    )
    lead_ids = [row["lead_id"] for row in result.items]
    follow_ups = list_next_follow_ups(
        database_session, tenant_id=context.tenant.id, lead_ids=lead_ids
    )
    bookings = list_next_bookings(
        database_session,
        tenant_id=context.tenant.id,
        lead_ids=lead_ids,
        now_utc=datetime.now(timezone.utc),
    )
    items: list[LeadCommunicationSummary] = []
    for row in result.items:
        follow_up = follow_ups.get(row["lead_id"])
        booking = bookings.get(row["lead_id"])
        items.append(
            LeadCommunicationSummary(
                **row,
                name=" ".join(part for part in (row["first_name"], row["last_name"]) if part),
                assigned_owner=(
                    CommunicationUserSummary(
                        id=row["assigned_user_id"], label=row["owner_label"], kind="user"
                    )
                    if row["assigned_user_id"] is not None
                    else None
                ),
                next_pending_follow_up=(
                    PendingFollowUpSummary(
                        id=follow_up["id"],
                        due_at=follow_up["due_at"],
                        status=follow_up["status"],
                        contact_method=follow_up["contact_method"],
                        assigned_user=CommunicationUserSummary(
                            id=follow_up["assigned_user_id"],
                            label=follow_up["assigned_user_label"],
                        ),
                    )
                    if follow_up
                    else None
                ),
                next_active_booking=(
                    ActiveBookingSummary(
                        id=booking["id"],
                        scheduled_at=booking["scheduled_at"],
                        status=booking["status"],
                        responsible_user=CommunicationUserSummary(
                            id=booking["responsible_user_id"],
                            label=booking["responsible_user_label"],
                        ),
                    )
                    if booking
                    else None
                ),
                capabilities=CommunicationCapabilities(
                    can_view_lead=True, can_view_history=True
                ),
            )
        )
    return items, result.total


def get_communication_history(
    database_session: Session,
    context: WorkspaceContext,
    lead_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> tuple[list[CommunicationHistoryItem], int]:
    lead = get_lead(
        database_session, context.tenant.id, lead_id, include_archived=True
    )
    if lead is None:
        raise LeadNotFoundError
    if lead.tenant_id != context.tenant.id:
        raise LeadNotFoundError
    if PermissionKey.LEADS_VIEW.value not in context.permissions:
        raise LeadPermissionError
    if not _team_scope(context) and lead.assigned_user_id != context.user.id:
        raise LeadScopeError
    result = list_communication_history(
        database_session,
        tenant_id=context.tenant.id,
        lead_id=lead_id,
        page=page,
        size=size,
    )
    items: list[CommunicationHistoryItem] = []
    for row in result.items:
        activity = row["LeadActivity"]
        outcome_id = row["follow_up_outcome_id"]
        source_type = "follow_up_outcome" if outcome_id else "manual_activity"
        items.append(
            CommunicationHistoryItem(
                id=activity.id,
                source_type=source_type,
                source_reference=CommunicationReference(
                    id=outcome_id or activity.id, type=source_type
                ),
                occurred_at=activity.occurred_at,
                recorded_at=activity.recorded_at,
                performer=CommunicationUserSummary(
                    id=activity.performed_by,
                    label=row["performer_label"] or "Unknown performer",
                    kind="user" if activity.performed_by else "unknown",
                ),
                method=activity.channel,
                direction=activity.direction,
                outcome=activity.outcome,
                outcome_code=row["outcome_code"],
                remarks=activity.notes,
                linked_follow_up=(
                    CommunicationReference(id=row["follow_up_task_id"], type="follow_up")
                    if row["follow_up_task_id"]
                    else None
                ),
                resulting_next_follow_up=(
                    CommunicationReference(id=row["next_task_id"], type="follow_up")
                    if row["next_task_id"]
                    else None
                ),
                resulting_booking=(
                    CommunicationReference(id=row["booking_id"], type="booking")
                    if row["booking_id"]
                    else None
                ),
            )
        )
    return items, result.total
