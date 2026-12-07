import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import clinic_local_day_bounds, resolve_scheduling_timezone
from app.core.security import WorkspaceContext
from app.models.follow_up_create_operation import FollowUpCreateOperation
from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead_booking import LeadBooking
from app.repositories.follow_up_repository import (
    FollowUpPage,
    count_pending_follow_ups,
    get_follow_up_operation,
    get_follow_up_outcome_by_key,
    get_follow_up_outcome_by_task,
    get_follow_up_projection,
    list_eligible_follow_up_leads,
    list_follow_up_assignees,
    list_follow_ups,
)
from app.repositories.clinic_intake_repository import get_service_interest
from app.repositories.lead_repository import (
    add_lead_event,
    get_lead,
    update_lead_versioned,
)
from app.repositories.lead_task_repository import get_task
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.lead_activity import (
    LeadActivityChannel,
    LeadActivityCreateRequest,
    LeadActivityDirection,
    LeadActivityType,
)
from app.schemas.lead_engagement import BookingCreateRequest, BookingSource, BookingStatus
from app.schemas.follow_up import (
    FOLLOW_UP_OUTCOME_LABELS,
    EligibleFollowUpLead,
    FollowUpCapabilities,
    FollowUpCreateRequest,
    FollowUpData,
    FollowUpBookingSummary,
    FollowUpLeadSummary,
    FollowUpListView,
    FollowUpNextBookingAction,
    FollowUpNextFollowUpAction,
    FollowUpOutcomeCode,
    FollowUpOutcomeRequest,
    FollowUpOutcomeResultData,
    FollowUpOutcomeSummary,
    FollowUpUserSummary,
)
from app.schemas.lead_task import (
    LeadTaskCompleteRequest,
    LeadTaskCreateRequest,
    LeadTaskStatus,
    LeadTaskType,
)
from app.services.lead_activity_service import create_manual_lead_activity
from app.services.lead_engagement_service import add_booking
from app.services.lead_service import enforce_lead_scope
from app.services.lead_task_service import add_lead_task, complete_lead_task


class FollowUpNotFoundError(Exception):
    pass


class FollowUpPermissionError(Exception):
    pass


class FollowUpLeadIneligibleError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class FollowUpIdempotencyConflictError(Exception):
    pass


class FollowUpOutcomeConflictError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class FollowUpOutcomeValidationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class FollowUpCreateResult:
    task: FollowUpData
    idempotent_replay: bool
    pending_follow_up_count: int


def _team_scope(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_ASSIGN.value in context.permissions


def _task_capabilities(
    context: WorkspaceContext, record: dict, *, open_status: bool
) -> FollowUpCapabilities:
    has_update = PermissionKey.LEADS_UPDATE.value in context.permissions
    can_write = has_update and (
        _team_scope(context)
        or record["task"].assigned_user_id == context.user.id
        or record["lead_assigned_user_id"] == context.user.id
    )
    controls_lead = has_update and (
        _team_scope(context) or record["lead_assigned_user_id"] == context.user.id
    )
    archived = record["lead_deleted_at"] is not None
    acquisition_eligible = (
        not archived
        and record["lead_status"] in {"new", "qualified", "contacted", "engaged"}
    )
    can_record = can_write and open_status and not archived
    blocking_reasons: list[str] = []
    if not open_status:
        blocking_reasons.append("task_not_open")
    if archived:
        blocking_reasons.append("lead_archived")
    if not can_write:
        blocking_reasons.append("outcome_not_authorized")
    if not acquisition_eligible:
        blocking_reasons.append("lead_ineligible_for_acquisition_scheduling")
    if not controls_lead:
        blocking_reasons.append("lead_update_scope_required_for_next_action")
    return FollowUpCapabilities(
        can_update=can_write and open_status,
        can_complete=can_write and open_status,
        can_cancel=can_write and open_status,
        can_reassign=can_write and open_status and _team_scope(context),
        can_record_outcome=can_record,
        can_create_next_follow_up=can_record and controls_lead and acquisition_eligible,
        can_create_booking=can_record and controls_lead and acquisition_eligible,
        can_update_service_interest=can_record and controls_lead,
        blocking_reasons=blocking_reasons,
    )


def _outcome_summary(record: dict) -> FollowUpOutcomeSummary | None:
    outcome = record["outcome"]
    if outcome is None:
        return None
    return FollowUpOutcomeSummary(
        id=outcome.id,
        code=outcome.outcome_code,
        label=FOLLOW_UP_OUTCOME_LABELS[outcome.outcome_code],
        contact_method=outcome.contact_method,
        occurred_at=outcome.occurred_at,
        activity_id=outcome.activity_id,
        remarks=outcome.remarks,
        performed_by=FollowUpUserSummary(
            id=outcome.performed_by,
            label=record["outcome_performer_label"],
        ),
        recorded_at=outcome.recorded_at,
        next_action=outcome.next_action_type,
        next_task_id=outcome.next_task_id,
        booking_id=outcome.booking_id,
        updated_service_interest_id=outcome.updated_service_interest_id,
        updated_lead_row_version=outcome.updated_lead_row_version,
    )


def _follow_up_data(
    context: WorkspaceContext, record: dict, *, now_utc: datetime
) -> FollowUpData:
    task = record["task"]
    due_at = task.due_at
    if due_at.tzinfo is None or due_at.utcoffset() is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    open_status = task.status in {
        LeadTaskStatus.PENDING.value,
        LeadTaskStatus.IN_PROGRESS.value,
    }
    return FollowUpData(
        id=task.id,
        row_version=task.row_version,
        status=task.status,
        purpose=task.title,
        remarks=task.notes,
        due_at=due_at,
        timezone=task.timezone,
        is_overdue=open_status and due_at < now_utc,
        contact_method=task.contact_method,
        priority=task.priority,
        assigned_user=FollowUpUserSummary(
            id=task.assigned_user_id, label=record["assigned_user_label"]
        ),
        created_by=FollowUpUserSummary(
            id=task.created_by, label=record["created_by_label"]
        ),
        lead=FollowUpLeadSummary(
            id=task.lead_id,
            tracking_id=record["tracking_id"],
            name=" ".join(
                part for part in (record["first_name"], record["last_name"]) if part
            ),
            phone=record["phone"],
            whatsapp_number=record["whatsapp_number"],
            email=record["email"],
            lifecycle_status=record["lead_status"],
            service_interest_id=record["service_interest_id"],
            service_interest_label=record["service_interest_label"],
        ),
        completed_at=task.completed_at,
        cancelled_at=task.cancelled_at,
        created_at=task.created_at,
        outcome=_outcome_summary(record),
        capabilities=_task_capabilities(context, record, open_status=open_status),
    )


def get_follow_up_list(
    database_session: Session,
    context: WorkspaceContext,
    *,
    view: FollowUpListView,
    assignee_id: uuid.UUID | None,
    contact_method: str | None,
    priority: str | None,
    search: str | None,
    page: int,
    size: int,
    now_utc: datetime | None = None,
) -> tuple[list[FollowUpData], int]:
    team_scope = _team_scope(context)
    if assignee_id is not None and not team_scope and assignee_id != context.user.id:
        raise FollowUpPermissionError
    now = now_utc or datetime.now(timezone.utc)
    today_start = tomorrow_start = None
    if view in {FollowUpListView.TODAY, FollowUpListView.UPCOMING}:
        effective_timezone = resolve_scheduling_timezone(context.tenant.clinic_timezone)
        today_start, tomorrow_start = clinic_local_day_bounds(now, effective_timezone)
    page_result = list_follow_ups(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=team_scope,
        view=view,
        assignee_id=assignee_id,
        contact_method=contact_method,
        priority=priority,
        search=search,
        today_start_utc=today_start,
        tomorrow_start_utc=tomorrow_start,
        now_utc=now,
        page=page,
        size=size,
    )
    return ([_follow_up_data(context, item, now_utc=now) for item in page_result.items], page_result.total)


def get_follow_up_detail(
    database_session: Session,
    context: WorkspaceContext,
    task_id: uuid.UUID,
) -> FollowUpData:
    now = datetime.now(timezone.utc)
    record = get_follow_up_projection(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        task_id=task_id,
    )
    if record is None:
        raise FollowUpNotFoundError
    return _follow_up_data(context, record, now_utc=now)


def get_eligible_leads(
    database_session: Session,
    context: WorkspaceContext,
    *,
    search: str | None,
    page: int,
    size: int,
) -> tuple[list[EligibleFollowUpLead], int]:
    result = list_eligible_follow_up_leads(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        search=search,
        page=page,
        size=size,
    )
    items = [
        EligibleFollowUpLead(
            id=row["id"],
            tracking_id=row["tracking_id"],
            name=" ".join(
                part for part in (row["first_name"], row["last_name"]) if part
            ),
            phone=row["phone"],
            whatsapp_number=row["whatsapp_number"],
            email=row["email"],
            lifecycle_status=row["lead_status"],
            service_interest_label=row["service_interest_label"],
            pending_follow_up_count=row["pending_follow_up_count"],
            next_pending_due_at=row["next_pending_due_at"],
        )
        for row in result.items
    ]
    return items, result.total


def get_eligible_assignees(
    database_session: Session, context: WorkspaceContext
) -> list[FollowUpUserSummary]:
    return [
        FollowUpUserSummary(**row)
        for row in list_follow_up_assignees(
            database_session,
            tenant_id=context.tenant.id,
            current_user_id=context.user.id,
            can_assign_others=_team_scope(context),
        )
    ]


def _normalize_idempotency_key(value: str) -> str:
    cleaned = value.strip()
    if not 8 <= len(cleaned) <= 120:
        raise ValueError("Idempotency-Key must contain 8 to 120 characters")
    if any(ord(character) < 33 or ord(character) > 126 for character in cleaned):
        raise ValueError("Idempotency-Key must contain visible ASCII characters only")
    return cleaned


def _request_hash(payload: FollowUpCreateRequest) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _result_from_operation(
    database_session: Session,
    context: WorkspaceContext,
    operation: FollowUpCreateOperation,
    *,
    request_hash: str,
) -> FollowUpCreateResult:
    if operation.request_hash != request_hash or operation.requested_by != context.user.id:
        raise FollowUpIdempotencyConflictError
    task = get_follow_up_detail(database_session, context, operation.task_id)
    return FollowUpCreateResult(
        task=task,
        idempotent_replay=True,
        pending_follow_up_count=count_pending_follow_ups(
            database_session,
            tenant_id=context.tenant.id,
            lead_id=operation.lead_id,
        ),
    )


def _validate_creation_lead(lead: object | None) -> None:
    if lead is None:
        raise FollowUpNotFoundError
    if lead.deleted_at is not None:
        raise FollowUpLeadIneligibleError(
            "lead_archived", "Archived leads cannot receive acquisition Follow-ups"
        )
    if lead.status == "converted":
        raise FollowUpLeadIneligibleError(
            "lead_converted", "Converted leads cannot receive acquisition Follow-ups"
        )
    if lead.status == "disqualified":
        raise FollowUpLeadIneligibleError(
            "lead_disqualified", "Disqualified leads cannot receive acquisition Follow-ups"
        )


def create_follow_up(
    database_session: Session,
    context: WorkspaceContext,
    payload: FollowUpCreateRequest,
    *,
    idempotency_key: str,
) -> FollowUpCreateResult:
    key = _normalize_idempotency_key(idempotency_key)
    request_hash = _request_hash(payload)
    existing = get_follow_up_operation(
        database_session, tenant_id=context.tenant.id, idempotency_key=key
    )
    if existing is not None:
        return _result_from_operation(
            database_session, context, existing, request_hash=request_hash
        )

    lead = get_lead(
        database_session,
        context.tenant.id,
        payload.lead_id,
        include_archived=True,
        for_update=True,
    )
    _validate_creation_lead(lead)
    enforce_lead_scope(context, lead, write=False)
    try:
        task = add_lead_task(
            database_session,
            context,
            payload.lead_id,
            LeadTaskCreateRequest(
                assigned_user_id=payload.assigned_user_id,
                task_type=LeadTaskType.FOLLOW_UP,
                title=payload.purpose,
                notes=payload.remarks,
                due_at=payload.due_at,
                priority=payload.priority,
                contact_method=payload.contact_method,
            ),
        )
        database_session.add(
            FollowUpCreateOperation(
                tenant_id=context.tenant.id,
                requested_by=context.user.id,
                idempotency_key=key,
                request_hash=request_hash,
                lead_id=payload.lead_id,
                task_id=task.id,
            )
        )
        database_session.commit()
    except IntegrityError as exception:
        database_session.rollback()
        winner = get_follow_up_operation(
            database_session, tenant_id=context.tenant.id, idempotency_key=key
        )
        if winner is not None:
            return _result_from_operation(
                database_session, context, winner, request_hash=request_hash
            )
        raise exception
    except Exception:
        database_session.rollback()
        raise
    return FollowUpCreateResult(
        task=get_follow_up_detail(database_session, context, task.id),
        idempotent_replay=False,
        pending_follow_up_count=count_pending_follow_ups(
            database_session,
            tenant_id=context.tenant.id,
            lead_id=payload.lead_id,
        ),
    )


OUTCOME_ACTIVITY_CHANNELS = {
    "phone_call": LeadActivityChannel.PHONE,
    "text_message": LeadActivityChannel.SMS,
    "email": LeadActivityChannel.EMAIL,
    "whatsapp": LeadActivityChannel.WHATSAPP,
    "other": LeadActivityChannel.OTHER,
}


def _outcome_request_hash(
    task_id: uuid.UUID, payload: FollowUpOutcomeRequest
) -> str:
    canonical = json.dumps(
        {"task_id": str(task_id), "payload": payload.model_dump(mode="json")},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _booking_summary(booking: LeadBooking | None) -> FollowUpBookingSummary | None:
    if booking is None:
        return None
    return FollowUpBookingSummary(
        id=booking.id,
        lead_id=booking.lead_id,
        scheduled_at=booking.scheduled_at,
        duration_minutes=booking.duration_minutes,
        ends_at=booking.ends_at,
        timezone=booking.timezone,
        responsible_user_id=booking.responsible_user_id,
        service_id=booking.service_id,
        status=booking.status,
        row_version=booking.row_version,
    )


def _outcome_result(
    database_session: Session,
    context: WorkspaceContext,
    outcome: FollowUpOutcome,
    *,
    idempotent_replay: bool,
) -> FollowUpOutcomeResultData:
    completed = get_follow_up_detail(database_session, context, outcome.task_id)
    if completed.outcome is None:
        raise FollowUpOutcomeConflictError(
            "outcome_history_incomplete",
            "The recorded outcome linkage is incomplete",
        )
    next_follow_up = (
        get_follow_up_detail(database_session, context, outcome.next_task_id)
        if outcome.next_task_id is not None
        else None
    )
    booking = (
        database_session.get(LeadBooking, outcome.booking_id)
        if outcome.booking_id is not None
        else None
    )
    if booking is not None and (
        booking.tenant_id != context.tenant.id or booking.lead_id != outcome.lead_id
    ):
        raise FollowUpOutcomeConflictError(
            "outcome_history_incomplete",
            "The recorded booking linkage is incomplete",
        )
    return FollowUpOutcomeResultData(
        follow_up=completed,
        outcome=completed.outcome,
        activity_id=outcome.activity_id,
        next_follow_up=next_follow_up,
        booking=_booking_summary(booking),
        idempotent_replay=idempotent_replay,
        updated_lead_row_version=outcome.updated_lead_row_version,
    )


def _replay_outcome(
    database_session: Session,
    context: WorkspaceContext,
    outcome: FollowUpOutcome,
    *,
    task_id: uuid.UUID,
    request_hash: str,
) -> FollowUpOutcomeResultData:
    if (
        outcome.task_id != task_id
        or outcome.request_hash != request_hash
        or outcome.requested_by != context.user.id
    ):
        raise FollowUpIdempotencyConflictError
    # Re-evaluate current authorization before returning any stored result.
    get_follow_up_detail(database_session, context, task_id)
    return _outcome_result(
        database_session, context, outcome, idempotent_replay=True
    )


def _validate_outcome_task_and_lead(
    context: WorkspaceContext,
    task: object,
    lead: object,
    payload: FollowUpOutcomeRequest,
) -> None:
    if task.task_type != LeadTaskType.FOLLOW_UP.value:
        raise FollowUpNotFoundError
    if lead.deleted_at is not None:
        raise FollowUpLeadIneligibleError(
            "lead_archived", "Archived leads cannot record a Follow-up outcome"
        )
    if task.row_version != payload.row_version:
        raise FollowUpOutcomeConflictError(
            "stale_task_version", "Follow-up was modified by another request"
        )
    if task.status not in {
        LeadTaskStatus.PENDING.value,
        LeadTaskStatus.IN_PROGRESS.value,
    }:
        raise FollowUpOutcomeConflictError(
            "task_not_open", "Only pending or in-progress Follow-ups can record an outcome"
        )
    if payload.occurred_at > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise FollowUpOutcomeValidationError(
            "occurred_at_in_future", "occurred_at cannot be in the future"
        )

    controls_lead = _team_scope(context) or lead.assigned_user_id == context.user.id
    requests_lead_change = (
        payload.service_interest_id is not None
        or payload.next_action.type != "none"
    )
    if requests_lead_change and not controls_lead:
        raise FollowUpPermissionError
    if payload.next_action.type != "none" and lead.status not in {
        "new",
        "qualified",
        "contacted",
        "engaged",
    }:
        raise FollowUpLeadIneligibleError(
            "lead_ineligible_for_acquisition_scheduling",
            "This Lead can record the historical outcome but cannot schedule a new acquisition action",
        )


def record_follow_up_outcome(
    database_session: Session,
    context: WorkspaceContext,
    task_id: uuid.UUID,
    payload: FollowUpOutcomeRequest,
    *,
    idempotency_key: str,
) -> FollowUpOutcomeResultData:
    key = _normalize_idempotency_key(idempotency_key)
    request_hash = _outcome_request_hash(task_id, payload)
    existing_key = get_follow_up_outcome_by_key(
        database_session, tenant_id=context.tenant.id, idempotency_key=key
    )
    if existing_key is not None:
        return _replay_outcome(
            database_session,
            context,
            existing_key,
            task_id=task_id,
            request_hash=request_hash,
        )

    # This projection enforces the same own/team visibility policy as Phase 1.
    get_follow_up_detail(database_session, context, task_id)
    initial_task = get_task(
        database_session, tenant_id=context.tenant.id, task_id=task_id
    )
    if initial_task is None or initial_task.task_type != LeadTaskType.FOLLOW_UP.value:
        raise FollowUpNotFoundError

    lead = get_lead(
        database_session,
        context.tenant.id,
        initial_task.lead_id,
        include_archived=True,
        for_update=True,
    )
    if lead is None:
        raise FollowUpNotFoundError
    task = get_task(
        database_session,
        tenant_id=context.tenant.id,
        task_id=task_id,
        for_update=True,
    )
    if task is None:
        raise FollowUpNotFoundError
    if get_follow_up_outcome_by_task(
        database_session, tenant_id=context.tenant.id, task_id=task_id
    ) is not None:
        raise FollowUpOutcomeConflictError(
            "outcome_already_recorded",
            "A Follow-up outcome has already been recorded for this task",
        )
    _validate_outcome_task_and_lead(context, task, lead, payload)

    if payload.service_interest_id is not None:
        if payload.lead_row_version != lead.row_version:
            raise FollowUpOutcomeConflictError(
                "stale_lead_version", "Lead was modified by another request"
            )
        if get_service_interest(
            database_session,
            tenant_id=context.tenant.id,
            service_id=payload.service_interest_id,
            active_only=True,
        ) is None:
            raise FollowUpOutcomeValidationError(
                "invalid_service_interest",
                "service_interest_id must reference an active service in this workspace",
            )

    next_task = None
    booking = None
    updated_lead_version = None
    try:
        activity = create_manual_lead_activity(
            database_session,
            context,
            task.lead_id,
            LeadActivityCreateRequest(
                activity_type=LeadActivityType.FOLLOW_UP,
                channel=OUTCOME_ACTIVITY_CHANNELS[payload.contact_method.value],
                direction=LeadActivityDirection.OUTBOUND,
                occurred_at=payload.occurred_at,
                performed_by=context.user.id,
                outcome=payload.outcome_code.value,
                notes=payload.remarks,
            ),
            commit=False,
            lead_access_validated=True,
        )
        complete_lead_task(
            database_session,
            context,
            task.id,
            LeadTaskCompleteRequest(
                row_version=payload.row_version,
                related_activity_id=activity.id,
            ),
            commit=False,
        )

        if payload.service_interest_id is not None:
            now = datetime.now(timezone.utc)
            if not update_lead_versioned(
                database_session,
                lead,
                payload.lead_row_version,
                {
                    "service_interest_id": payload.service_interest_id,
                    "updated_by": context.user.id,
                    "updated_at": now,
                },
            ):
                raise FollowUpOutcomeConflictError(
                    "stale_lead_version", "Lead was modified by another request"
                )
            database_session.expire(lead)
            database_session.refresh(lead)
            updated_lead_version = lead.row_version
            add_lead_event(
                database_session,
                lead=lead,
                actor_user_id=context.user.id,
                event_type="lead.service_interest_updated",
                details={
                    "service_interest_id": payload.service_interest_id,
                    "source": "follow_up_outcome",
                },
            )
            add_authorization_audit(
                database_session,
                tenant_id=context.tenant.id,
                actor_user_id=context.user.id,
                action="lead.service_interest.updated_from_follow_up",
                target_membership_id=context.membership.id,
                details={
                    "lead_id": str(lead.id),
                    "task_id": str(task.id),
                    "service_interest_id": payload.service_interest_id,
                },
            )

        if isinstance(payload.next_action, FollowUpNextFollowUpAction):
            next_task = add_lead_task(
                database_session,
                context,
                lead.id,
                LeadTaskCreateRequest(
                    assigned_user_id=payload.next_action.assigned_user_id,
                    task_type=LeadTaskType.FOLLOW_UP,
                    title=payload.next_action.purpose,
                    notes=payload.next_action.remarks,
                    due_at=payload.next_action.due_at,
                    priority=payload.next_action.priority,
                    contact_method=payload.next_action.contact_method,
                ),
            )
        elif isinstance(payload.next_action, FollowUpNextBookingAction):
            booking = add_booking(
                database_session,
                context,
                lead.id,
                BookingCreateRequest(
                    scheduled_at=payload.next_action.scheduled_at,
                    duration_minutes=payload.next_action.duration_minutes,
                    responsible_user_id=payload.next_action.responsible_user_id,
                    service_id=payload.next_action.service_id,
                    source=BookingSource(
                        {
                            "phone_call": "phone",
                            "text_message": "sms",
                            "email": "email",
                            "whatsapp": "whatsapp",
                            "other": "other",
                        }[payload.contact_method.value]
                    ),
                    status=BookingStatus.SCHEDULED,
                    notes=payload.next_action.remarks,
                ),
                origin_type="follow_up_outcome",
            )

        outcome = FollowUpOutcome(
            tenant_id=context.tenant.id,
            lead_id=lead.id,
            task_id=task.id,
            activity_id=activity.id,
            outcome_code=payload.outcome_code.value,
            contact_method=payload.contact_method.value,
            occurred_at=payload.occurred_at,
            remarks=payload.remarks,
            performed_by=context.user.id,
            next_action_type=payload.next_action.type,
            next_task_id=next_task.id if next_task is not None else None,
            booking_id=booking.id if booking is not None else None,
            updated_service_interest_id=payload.service_interest_id,
            updated_lead_row_version=updated_lead_version,
            requested_by=context.user.id,
            idempotency_key=key,
            request_hash=request_hash,
        )
        database_session.add(outcome)
        database_session.flush()
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="lead.follow_up.outcome_recorded",
            target_membership_id=context.membership.id,
            details={
                "lead_id": str(lead.id),
                "task_id": str(task.id),
                "activity_id": str(activity.id),
                "outcome_code": payload.outcome_code.value,
                "next_action": payload.next_action.type,
                "next_task_id": str(next_task.id) if next_task is not None else None,
                "booking_id": str(booking.id) if booking is not None else None,
            },
        )
        database_session.commit()
    except IntegrityError as exception:
        database_session.rollback()
        winner = get_follow_up_outcome_by_key(
            database_session, tenant_id=context.tenant.id, idempotency_key=key
        )
        if winner is not None:
            return _replay_outcome(
                database_session,
                context,
                winner,
                task_id=task_id,
                request_hash=request_hash,
            )
        task_winner = get_follow_up_outcome_by_task(
            database_session, tenant_id=context.tenant.id, task_id=task_id
        )
        if task_winner is not None:
            raise FollowUpOutcomeConflictError(
                "outcome_already_recorded",
                "A Follow-up outcome has already been recorded for this task",
            ) from exception
        raise
    except Exception:
        database_session.rollback()
        raise
    database_session.expire_all()
    stored = get_follow_up_outcome_by_task(
        database_session, tenant_id=context.tenant.id, task_id=task_id
    )
    if stored is None:
        raise FollowUpOutcomeConflictError(
            "outcome_history_incomplete", "The recorded outcome could not be reloaded"
        )
    return _outcome_result(
        database_session, context, stored, idempotent_replay=False
    )
