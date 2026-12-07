import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext
from app.models.lead import Lead
from app.repositories.lead_operational_repository import (
    get_active_booking_candidates,
    get_attended_booking_candidates,
    get_booking_counts,
    get_conversions,
    get_follow_up_facts,
    get_last_communications,
    get_past_booking_candidates,
)
from app.schemas.lead_operational import (
    LeadOperationalSummary,
    OperationalAttention,
    OperationalBookingSummary,
    OperationalCapabilities,
    OperationalFollowUpSummary,
    OperationalLastCommunication,
    OperationalPositionCode,
    OperationalRecommendedAction,
    OperationalTargetReference,
    OperationalUserSummary,
)


POSITION_LABELS = {
    OperationalPositionCode.PATIENT: "Patient",
    OperationalPositionCode.ARCHIVED: "Archived",
    OperationalPositionCode.CLOSED: "Closed",
    OperationalPositionCode.ATTENDED_CONVERSION_PENDING: "Attended · conversion pending",
    OperationalPositionCode.ATTENDANCE_PENDING: "Attendance pending",
    OperationalPositionCode.BOOKED: "Booked",
    OperationalPositionCode.FOLLOW_UP_OVERDUE: "Follow-up overdue",
    OperationalPositionCode.FOLLOW_UP_SCHEDULED: "Follow-up scheduled",
    OperationalPositionCode.NEEDS_NEXT_ACTION: "Needs next action",
    OperationalPositionCode.NEW_CONTACT_PENDING: "New contact pending",
}
OUTCOME_LABELS = {
    "connected": "Connected",
    "not_reached": "Not reached / No answer",
    "busy": "Busy",
    "callback_requested": "Callback requested",
    "invalid_contact": "Invalid contact",
    "not_interested": "Not interested",
    "other": "Other / legacy text",
    "unspecified": "Outcome not recorded",
}


def _team_scope(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_ASSIGN.value in context.permissions


def _lead_write_scope(context: WorkspaceContext, lead: Lead) -> bool:
    return (
        PermissionKey.LEADS_UPDATE.value in context.permissions
        and (_team_scope(context) or lead.assigned_user_id == context.user.id)
    )


def _position(
    lead: Lead,
    *,
    conversion: dict | None,
    attended_booking: dict | None,
    past_booking: dict | None,
    active_booking: dict | None,
    follow_up: dict | None,
    last_communication: dict | None,
) -> OperationalPositionCode:
    if conversion is not None:
        return OperationalPositionCode.PATIENT
    if lead.deleted_at is not None:
        return OperationalPositionCode.ARCHIVED
    if lead.status == "disqualified":
        return OperationalPositionCode.CLOSED
    if attended_booking is not None:
        return OperationalPositionCode.ATTENDED_CONVERSION_PENDING
    if past_booking is not None:
        return OperationalPositionCode.ATTENDANCE_PENDING
    if active_booking is not None:
        return OperationalPositionCode.BOOKED
    if follow_up is not None and int(follow_up["overdue_count"] or 0) > 0:
        return OperationalPositionCode.FOLLOW_UP_OVERDUE
    if follow_up is not None and int(follow_up["pending_count"] or 0) > 0:
        return OperationalPositionCode.FOLLOW_UP_SCHEDULED
    if last_communication is not None:
        return OperationalPositionCode.NEEDS_NEXT_ACTION
    return OperationalPositionCode.NEW_CONTACT_PENDING


def _task_visible(context: WorkspaceContext, lead: Lead, task: dict | None) -> bool:
    return bool(
        task
        and (
            _team_scope(context)
            or task["assigned_user_id"] == context.user.id
            or lead.assigned_user_id == context.user.id
        )
    )


def _booking_visible(context: WorkspaceContext, lead: Lead, booking: dict | None) -> bool:
    return bool(
        booking
        and (
            _team_scope(context)
            or booking["responsible_user_id"] == context.user.id
            or lead.assigned_user_id == context.user.id
        )
    )


def _follow_up_summary(
    context: WorkspaceContext,
    lead: Lead,
    task: dict | None,
    *,
    now_utc: datetime,
) -> OperationalFollowUpSummary | None:
    if not _task_visible(context, lead, task):
        return None
    assert task is not None
    due_at = task["due_at"]
    if due_at.tzinfo is None or due_at.utcoffset() is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    return OperationalFollowUpSummary(
        id=task["id"],
        due_at=due_at,
        timezone=task["timezone"],
        status=task["status"],
        contact_method=task["contact_method"],
        assigned_staff=OperationalUserSummary(
            id=task["assigned_user_id"], label=task["assigned_user_label"]
        ),
        is_overdue=due_at < now_utc,
    )


def _booking_summary(
    context: WorkspaceContext,
    lead: Lead,
    booking: dict | None,
    *,
    attention_state: str,
) -> OperationalBookingSummary | None:
    if not _booking_visible(context, lead, booking):
        return None
    assert booking is not None
    return OperationalBookingSummary(
        id=booking["id"],
        scheduled_at=booking["scheduled_at"],
        expected_end_at=booking["ends_at"] or booking["scheduled_at"],
        timezone=booking["timezone"],
        status=booking["status"],
        responsible_staff=OperationalUserSummary(
            id=booking["responsible_user_id"],
            label=booking["responsible_user_label"],
        ),
        attention_state=attention_state,
    )


def _recommended_action(
    context: WorkspaceContext,
    lead: Lead,
    position: OperationalPositionCode,
    *,
    conversion: dict | None,
    task: dict | None,
    task_summary: OperationalFollowUpSummary | None,
    booking: dict | None,
    booking_summary: OperationalBookingSummary | None,
) -> OperationalRecommendedAction:
    lead_write = _lead_write_scope(context, lead)
    if position == OperationalPositionCode.PATIENT:
        can_view = bool(
            conversion
            and PermissionKey.CUSTOMERS_VIEW.value in context.permissions
            and (_team_scope(context) or lead.assigned_user_id == context.user.id)
        )
        return OperationalRecommendedAction(
            code="view_patient",
            label="View Patient",
            can_perform=can_view,
            blocking_reasons=[] if can_view else ["patient_view_not_authorized"],
            target=(
                OperationalTargetReference(
                    type="patient", id=conversion["customer_id"]
                )
                if can_view and conversion
                else None
            ),
        )
    if position == OperationalPositionCode.ARCHIVED:
        return OperationalRecommendedAction(
            code="none",
            label="No active action",
            can_perform=False,
            blocking_reasons=["lead_archived"],
        )
    if position == OperationalPositionCode.CLOSED:
        return OperationalRecommendedAction(
            code="none",
            label="No active action",
            can_perform=False,
            blocking_reasons=["lead_closed"],
        )
    if position == OperationalPositionCode.ATTENDED_CONVERSION_PENDING:
        visible = _booking_visible(context, lead, booking)
        can_write_booking = bool(
            visible and PermissionKey.LEADS_UPDATE.value in context.permissions
        )
        can_convert = bool(
            PermissionKey.CUSTOMERS_CONVERT.value in context.permissions
            or (
                lead.assigned_user_id == context.user.id
                and PermissionKey.LEADS_UPDATE.value in context.permissions
            )
        )
        reasons: list[str] = []
        if not visible:
            reasons.append("booking_not_authorized")
        if visible and not can_write_booking:
            reasons.append("booking_update_not_authorized")
        if not can_convert:
            reasons.append("conversion_not_authorized")
        return OperationalRecommendedAction(
            code="convert_attended_booking",
            label="Convert attended booking to Patient",
            can_perform=not reasons,
            blocking_reasons=reasons,
            target=(
                OperationalTargetReference(type="booking", id=booking["id"])
                if visible and booking
                else None
            ),
            scheduled_at=booking_summary.scheduled_at if booking_summary else None,
            timezone=booking_summary.timezone if booking_summary else None,
            assigned_staff=(
                booking_summary.responsible_staff if booking_summary else None
            ),
        )
    if position == OperationalPositionCode.ATTENDANCE_PENDING:
        visible = _booking_visible(context, lead, booking)
        can_write = bool(
            visible and PermissionKey.LEADS_UPDATE.value in context.permissions
        )
        reasons = [] if can_write else [
            "booking_update_not_authorized" if visible else "booking_not_authorized"
        ]
        return OperationalRecommendedAction(
            code="record_attendance",
            label="Record attendance",
            can_perform=can_write,
            blocking_reasons=reasons,
            target=(
                OperationalTargetReference(type="booking", id=booking["id"])
                if visible and booking
                else None
            ),
            scheduled_at=booking_summary.scheduled_at if booking_summary else None,
            timezone=booking_summary.timezone if booking_summary else None,
            assigned_staff=(
                booking_summary.responsible_staff if booking_summary else None
            ),
        )
    if position == OperationalPositionCode.BOOKED:
        visible = _booking_visible(context, lead, booking)
        return OperationalRecommendedAction(
            code="view_scheduled_booking",
            label="View scheduled booking",
            can_perform=visible,
            blocking_reasons=[] if visible else ["booking_not_authorized"],
            target=(
                OperationalTargetReference(type="booking", id=booking["id"])
                if visible and booking
                else None
            ),
            scheduled_at=booking_summary.scheduled_at if booking_summary else None,
            timezone=booking_summary.timezone if booking_summary else None,
            assigned_staff=(
                booking_summary.responsible_staff if booking_summary else None
            ),
        )
    if position in {
        OperationalPositionCode.FOLLOW_UP_OVERDUE,
        OperationalPositionCode.FOLLOW_UP_SCHEDULED,
    }:
        visible = _task_visible(context, lead, task)
        can_write = bool(
            visible and PermissionKey.LEADS_UPDATE.value in context.permissions
        )
        reasons = [] if can_write else [
            "follow_up_update_not_authorized" if visible else "follow_up_not_authorized"
        ]
        return OperationalRecommendedAction(
            code="record_follow_up_outcome",
            label="Record Follow-up outcome",
            can_perform=can_write,
            blocking_reasons=reasons,
            target=(
                OperationalTargetReference(type="follow_up", id=task["id"])
                if visible and task
                else None
            ),
            due_at=task_summary.due_at if task_summary else None,
            timezone=task_summary.timezone if task_summary else None,
            assigned_staff=task_summary.assigned_staff if task_summary else None,
        )
    if position == OperationalPositionCode.NEEDS_NEXT_ACTION:
        return OperationalRecommendedAction(
            code="decide_next_action",
            label="Decide next action",
            can_perform=lead_write,
            blocking_reasons=[] if lead_write else ["lead_update_not_authorized"],
            target=OperationalTargetReference(type="lead", id=lead.id),
        )
    return OperationalRecommendedAction(
        code="create_first_follow_up_or_log_contact",
        label="Create first Follow-up or log contact",
        can_perform=lead_write,
        blocking_reasons=[] if lead_write else ["lead_update_not_authorized"],
        target=OperationalTargetReference(type="lead", id=lead.id),
    )


def attach_lead_operational_summaries(
    database_session: Session,
    context: WorkspaceContext,
    leads: list[Lead],
    *,
    now_utc: datetime | None = None,
) -> None:
    if not leads:
        return
    now = now_utc or datetime.now(timezone.utc)
    lead_ids = [lead.id for lead in leads]
    tenant_id = context.tenant.id
    conversions = get_conversions(
        database_session, tenant_id=tenant_id, lead_ids=lead_ids
    )
    follow_ups = get_follow_up_facts(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        now_utc=now,
    )
    booking_counts = get_booking_counts(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        now_utc=now,
    )
    attended = get_attended_booking_candidates(
        database_session, tenant_id=tenant_id, lead_ids=lead_ids
    )
    past = get_past_booking_candidates(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        now_utc=now,
    )
    active = get_active_booking_candidates(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        now_utc=now,
    )
    last_communications = get_last_communications(
        database_session, tenant_id=tenant_id, lead_ids=lead_ids
    )

    for lead in leads:
        conversion = conversions.get(lead.id)
        follow_up = follow_ups.get(lead.id)
        attended_booking = attended.get(lead.id)
        past_booking = past.get(lead.id)
        active_booking = active.get(lead.id)
        last_communication = last_communications.get(lead.id)
        position = _position(
            lead,
            conversion=conversion,
            attended_booking=attended_booking,
            past_booking=past_booking,
            active_booking=active_booking,
            follow_up=follow_up,
            last_communication=last_communication,
        )
        selected_booking: dict | None = None
        booking_state = "scheduled"
        if position == OperationalPositionCode.ATTENDED_CONVERSION_PENDING:
            selected_booking = attended_booking
            booking_state = "attended_conversion_pending"
        elif position == OperationalPositionCode.ATTENDANCE_PENDING:
            selected_booking = past_booking
            booking_state = "attendance_pending"
        elif position == OperationalPositionCode.BOOKED:
            selected_booking = active_booking
            booking_state = "scheduled"
        task_summary = _follow_up_summary(
            context, lead, follow_up, now_utc=now
        )
        booking_summary = _booking_summary(
            context, lead, selected_booking, attention_state=booking_state
        )
        pending_count = int(follow_up["pending_count"] or 0) if follow_up else 0
        overdue_count = int(follow_up["overdue_count"] or 0) if follow_up else 0
        unresolved_count = int(booking_counts.get(lead.id, 0))
        indicators: list[str] = []
        if overdue_count:
            indicators.append("overdue_follow_up")
        if unresolved_count:
            indicators.append("attendance_pending")
        if attended_booking is not None and conversion is None:
            indicators.append("attended_conversion_pending")

        last_summary = None
        if last_communication is not None:
            performer = None
            if last_communication["performed_by"] is not None:
                performer = OperationalUserSummary(
                    id=last_communication["performed_by"],
                    label=last_communication["performer_label"] or "Unknown user",
                )
            outcome_code = last_communication["outcome_code"]
            last_summary = OperationalLastCommunication(
                activity_id=last_communication["activity_id"],
                method=last_communication["channel"],
                outcome_code=outcome_code,
                outcome_label=OUTCOME_LABELS.get(outcome_code, "Other / legacy text"),
                occurred_at=last_communication["occurred_at"],
                performer=performer,
            )

        can_view_patient = bool(
            conversion
            and PermissionKey.CUSTOMERS_VIEW.value in context.permissions
            and (_team_scope(context) or lead.assigned_user_id == context.user.id)
        )
        summary = LeadOperationalSummary(
            position_code=position,
            position_label=POSITION_LABELS[position],
            attention=OperationalAttention(
                indicators=indicators,
                pending_follow_up_count=pending_count,
                overdue_follow_up_count=overdue_count,
                unresolved_past_booking_count=unresolved_count,
            ),
            next_follow_up=task_summary,
            next_booking=booking_summary,
            recommended_action=_recommended_action(
                context,
                lead,
                position,
                conversion=conversion,
                task=follow_up,
                task_summary=task_summary,
                booking=selected_booking,
                booking_summary=booking_summary,
            ),
            last_communication=last_summary,
            capabilities=OperationalCapabilities(
                can_create_follow_up=_lead_write_scope(context, lead),
                can_log_contact=_lead_write_scope(context, lead),
                can_view_patient=can_view_patient,
            ),
            calculated_at=now,
        )
        lead.operational_summary = summary
