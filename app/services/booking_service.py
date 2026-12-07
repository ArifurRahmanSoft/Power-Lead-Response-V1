import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import (
    ClinicTimezoneNotConfiguredError,
    clinic_local_day_bounds,
    normalize_scheduled_instant,
    resolve_scheduling_timezone,
)
from app.core.security import WorkspaceContext
from app.models.lead import Lead
from app.models.lead_booking import LeadBooking, LeadBookingOperation
from app.repositories.booking_repository import (
    BookingPage,
    get_booking_operation,
    get_workspace_booking,
    list_workspace_bookings,
)
from app.repositories.follow_up_repository import (
    list_eligible_follow_up_leads,
    list_follow_up_assignees,
)
from app.repositories.customer_repository import get_conversion
from app.repositories.lead_engagement_repository import (
    EngagementPage,
    add_booking_event,
    list_booking_history,
    update_booking_versioned,
)
from app.repositories.lead_repository import get_lead
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.booking import (
    BookingActionRequest,
    BookingAttendRequest,
    BookingAttendAndConvertRequest,
    BookingPatientConversionSummary,
    BookingCapabilities,
    BookingEligibleLead,
    BookingLeadSummary,
    BookingListView,
    BookingMenuCreateRequest,
    BookingMenuData,
    BookingReasonActionRequest,
    BookingReferenceSummary,
    BookingRebookRequest,
    BookingRescheduleActionRequest,
)
from app.schemas.customer import LeadConversionRequest
from app.schemas.lead_engagement import BookingCreateRequest, BookingSource, BookingStatus
from app.services.lead_engagement_service import add_booking
from app.services.customer_service import ConversionResult, convert_lead_to_customer


class BookingNotFoundError(Exception):
    pass


class BookingPermissionError(Exception):
    pass


class BookingValidationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class BookingConflictError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class BookingIdempotencyConflictError(Exception):
    pass


@dataclass(frozen=True)
class BookingOperationResult:
    booking: BookingMenuData
    idempotent_replay: bool


@dataclass(frozen=True)
class BookingAttendAndConvertOperationResult:
    booking: BookingMenuData
    patient_conversion: BookingPatientConversionSummary
    idempotent_replay: bool


def _team_scope(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_ASSIGN.value in context.permissions


def _has_update(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_UPDATE.value in context.permissions


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _can_write(context: WorkspaceContext, record: dict) -> bool:
    booking = record["booking"]
    return _has_update(context) and (
        _team_scope(context)
        or booking.responsible_user_id == context.user.id
        or record["lead_assigned_user_id"] == context.user.id
    )


def _acquisition_eligible(record: dict) -> bool:
    return record["lead_deleted_at"] is None and record["lead_status"] in {
        "new",
        "qualified",
        "contacted",
        "engaged",
    }


def _conversion_actor_allowed(context: WorkspaceContext, record: dict) -> bool:
    return (
        PermissionKey.CUSTOMERS_CONVERT.value in context.permissions
        or (
            record["lead_assigned_user_id"] == context.user.id
            and PermissionKey.LEADS_UPDATE.value in context.permissions
        )
    )


def _attend_and_convert_blocking_reason(
    context: WorkspaceContext, record: dict
) -> str | None:
    booking: LeadBooking = record["booking"]
    if not _can_write(context, record):
        return "booking_update_not_authorized"
    if not _conversion_actor_allowed(context, record):
        return "conversion_not_authorized"
    if booking.status in {"no_show", "cancelled", "completed"}:
        return "booking_concluded"
    if booking.status == "attended" and record["conversion_id"] is not None:
        return "already_attended_and_converted"
    if booking.status == "attended" and (
        booking.attended_at is None
        or booking.attended_by is None
        or booking.attendance_recorded_at is None
    ):
        return "missing_attendance_evidence"
    if booking.status not in {"scheduled", "confirmed", "attended"}:
        return "invalid_booking_transition"
    if record["conversion_id"] is None and record["lead_deleted_at"] is not None:
        return "lead_archived"
    if record["conversion_id"] is None and record["lead_status"] == "disqualified":
        return "lead_disqualified"
    return None


def _capabilities(
    context: WorkspaceContext, record: dict, *, now_utc: datetime
) -> BookingCapabilities:
    booking = record["booking"]
    active = booking.status in {"scheduled", "confirmed"}
    can_write = _can_write(context, record)
    expected_end = booking.ends_at or booking.scheduled_at
    elapsed = _aware_utc(expected_end) <= now_utc
    terminal = booking.status in {"attended", "no_show", "cancelled", "completed"}
    conversion_actor_allowed = _conversion_actor_allowed(context, record)
    can_view_patient = bool(
        record["converted_customer_id"]
        and PermissionKey.CUSTOMERS_VIEW.value in context.permissions
        and (
            _team_scope(context)
            or record["lead_assigned_user_id"] == context.user.id
        )
    )
    patient_blocking_reason = None
    if record["conversion_id"] is not None or record["lead_status"] == "converted":
        patient_blocking_reason = "already_converted"
    elif booking.status != "attended":
        patient_blocking_reason = "booking_not_attended"
    elif (
        booking.attended_at is None
        or booking.attended_by is None
        or booking.attendance_recorded_at is None
    ):
        patient_blocking_reason = "missing_attendance_evidence"
    elif record["lead_deleted_at"] is not None:
        patient_blocking_reason = "lead_archived"
    elif record["lead_status"] == "disqualified":
        patient_blocking_reason = "lead_disqualified"
    elif not can_write:
        patient_blocking_reason = "booking_update_not_authorized"
    elif not conversion_actor_allowed:
        patient_blocking_reason = "conversion_not_authorized"
    combined_blocking_reason = _attend_and_convert_blocking_reason(context, record)
    reasons: list[str] = []
    if not can_write:
        reasons.append("booking_update_not_authorized")
    if record["lead_deleted_at"] is not None:
        reasons.append("lead_archived")
    if record["lead_status"] in {"converted", "disqualified"}:
        reasons.append(f"lead_{record['lead_status']}")
    if terminal:
        reasons.append("booking_concluded")
    if active and not elapsed:
        reasons.append("visit_not_elapsed")
    if patient_blocking_reason is not None:
        reasons.append(patient_blocking_reason)
    if combined_blocking_reason is not None:
        reasons.append(combined_blocking_reason)
    return BookingCapabilities(
        can_confirm=can_write and booking.status == "scheduled",
        can_reschedule=can_write and active,
        can_cancel=can_write and active,
        can_mark_attended=can_write and active,
        can_mark_no_show=can_write and active and elapsed,
        can_rebook=can_write and terminal and _acquisition_eligible(record),
        can_view_lead=_team_scope(context) or record["lead_assigned_user_id"] == context.user.id,
        can_convert_to_patient=patient_blocking_reason is None,
        patient_conversion_blocking_reason=patient_blocking_reason,
        existing_patient_id=(
            record["converted_customer_id"] if can_view_patient else None
        ),
        conversion_id=(record["conversion_id"] if can_view_patient else None),
        can_view_patient=can_view_patient,
        can_mark_attended_and_convert=(
            combined_blocking_reason is None and booking.status in {"scheduled", "confirmed"}
        ),
        can_convert_attended_booking=(
            patient_blocking_reason is None and booking.status == "attended"
        ),
        attend_and_convert_blocking_reason=combined_blocking_reason,
        blocking_reasons=sorted(set(reasons)),
    )


def _booking_data(
    context: WorkspaceContext, record: dict, *, now_utc: datetime | None = None
) -> BookingMenuData:
    booking = record["booking"]
    now = now_utc or datetime.now(timezone.utc)
    conversion_completed = record["conversion_id"] is not None
    if booking.status == "attended" and conversion_completed:
        patient_display_state = "attended_patient"
        patient_display_label = "Attended · Patient"
    else:
        patient_display_state = booking.status
        patient_display_label = booking.status.replace("_", " ").title()
    return BookingMenuData(
        id=booking.id,
        row_version=booking.row_version,
        lead=BookingLeadSummary(
            id=booking.lead_id,
            tracking_id=record["lead_tracking_id"],
            name=" ".join(
                part for part in (record["lead_first_name"], record["lead_last_name"]) if part
            ),
            email=record["lead_email"],
            phone=record["lead_phone"],
            whatsapp_number=record["lead_whatsapp_number"],
            lifecycle_status=record["lead_status"],
        ),
        service=(
            BookingReferenceSummary(id=booking.service_id, label=record["service_label"])
            if booking.service_id is not None and record["service_label"] is not None
            else None
        ),
        responsible_user=BookingReferenceSummary(
            id=booking.responsible_user_id, label=record["responsible_label"]
        ),
        scheduled_at=booking.scheduled_at,
        duration_minutes=booking.duration_minutes,
        ends_at=booking.ends_at,
        timezone=booking.timezone,
        status=booking.status,
        remarks=booking.notes,
        attended_at=booking.attended_at,
        attended_by=booking.attended_by,
        attendance_recorded_at=booking.attendance_recorded_at,
        attendance_remarks=booking.attendance_remarks,
        no_show_recorded_at=booking.no_show_recorded_at,
        no_show_recorded_by=booking.no_show_recorded_by,
        no_show_reason=booking.no_show_reason,
        cancelled_at=booking.cancelled_at,
        cancelled_by=booking.cancelled_by,
        cancellation_reason=booking.cancellation_reason,
        source=booking.source,
        origin_type=booking.origin_type,
        rebooked_from_booking_id=booking.rebooked_from_booking_id,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
        patient_conversion_completed=conversion_completed,
        patient_converted_at=record["patient_converted_at"],
        patient_display_state=patient_display_state,
        patient_display_label=patient_display_label,
        capabilities=_capabilities(context, record, now_utc=now),
    )


def _normalize_key(value: str) -> str:
    cleaned = value.strip()
    if not 8 <= len(cleaned) <= 120:
        raise ValueError("Idempotency-Key must contain 8 to 120 characters")
    if any(ord(character) < 33 or ord(character) > 126 for character in cleaned):
        raise ValueError("Idempotency-Key must contain visible ASCII characters only")
    return cleaned


def _hash_request(operation: str, payload: object, booking_id: uuid.UUID | None = None) -> str:
    body = payload.model_dump(mode="json") if hasattr(payload, "model_dump") else payload
    canonical = json.dumps(
        {"operation": operation, "booking_id": str(booking_id) if booking_id else None, "payload": body},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _record_for_context(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> dict:
    record = get_workspace_booking(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        booking_id=booking_id,
        for_update=for_update,
    )
    if record is None:
        raise BookingNotFoundError
    return record


def _result_from_operation(
    database_session: Session,
    context: WorkspaceContext,
    operation: LeadBookingOperation,
    request_hash: str,
) -> BookingOperationResult:
    if operation.requested_by != context.user.id or operation.request_hash != request_hash:
        raise BookingIdempotencyConflictError
    record = _record_for_context(database_session, context, operation.booking_id)
    return BookingOperationResult(_booking_data(context, record), True)


def _existing_operation(
    database_session: Session,
    context: WorkspaceContext,
    key: str,
    request_hash: str,
) -> BookingOperationResult | None:
    operation = get_booking_operation(
        database_session, tenant_id=context.tenant.id, idempotency_key=key
    )
    if operation is None:
        return None
    return _result_from_operation(database_session, context, operation, request_hash)


def _validate_creation_lead(
    database_session: Session, context: WorkspaceContext, lead_id: uuid.UUID
) -> Lead:
    lead = get_lead(
        database_session, context.tenant.id, lead_id, include_archived=True, for_update=True
    )
    if lead is None:
        raise BookingNotFoundError
    if lead.deleted_at is not None:
        raise BookingValidationError("lead_archived", "Archived leads cannot receive bookings")
    if lead.status not in {"new", "qualified", "contacted", "engaged"}:
        raise BookingValidationError(
            "lead_not_acquisition_active", "Only active acquisition leads can receive bookings"
        )
    if not _team_scope(context) and lead.assigned_user_id != context.user.id:
        raise BookingPermissionError
    return lead


def create_menu_booking(
    database_session: Session,
    context: WorkspaceContext,
    payload: BookingMenuCreateRequest,
    *,
    idempotency_key: str,
) -> BookingOperationResult:
    key = _normalize_key(idempotency_key)
    request_hash = _hash_request("create", payload)
    replay = _existing_operation(database_session, context, key, request_hash)
    if replay is not None:
        return replay
    _validate_creation_lead(database_session, context, payload.lead_id)
    try:
        booking = add_booking(
            database_session,
            context,
            payload.lead_id,
            BookingCreateRequest(
                scheduled_at=payload.scheduled_at,
                duration_minutes=payload.duration_minutes,
                timezone=payload.timezone,
                responsible_user_id=payload.responsible_user_id,
                service_id=payload.service_id,
                source=BookingSource.MANUAL,
                status=BookingStatus.SCHEDULED,
                notes=payload.remarks,
            ),
            origin_type="booking_menu",
        )
        database_session.add(
            LeadBookingOperation(
                tenant_id=context.tenant.id,
                requested_by=context.user.id,
                idempotency_key=key,
                request_hash=request_hash,
                operation_type="create",
                booking_id=booking.id,
            )
        )
        database_session.commit()
    except IntegrityError:
        database_session.rollback()
        replay = _existing_operation(database_session, context, key, request_hash)
        if replay is not None:
            return replay
        raise
    except Exception:
        database_session.rollback()
        raise
    record = _record_for_context(database_session, context, booking.id)
    return BookingOperationResult(_booking_data(context, record), False)


def _effective_list_timezone(context: WorkspaceContext, view: BookingListView, has_dates: bool) -> str:
    configured = context.tenant.clinic_timezone
    if configured is None:
        if view == BookingListView.ALL and not has_dates:
            return "UTC"
        raise ClinicTimezoneNotConfiguredError
    return resolve_scheduling_timezone(configured)


def _date_bounds(
    value: date | None, *, zone: ZoneInfo, end_exclusive: bool
) -> datetime | None:
    if value is None:
        return None
    target = value + timedelta(days=1) if end_exclusive else value
    return datetime.combine(target, time.min, zone).astimezone(timezone.utc)


def _validate_status_view(view: BookingListView, status: str | None) -> None:
    allowed = {
        BookingListView.UPCOMING: {"scheduled", "confirmed"},
        BookingListView.PAST_UNRESOLVED: {"scheduled", "confirmed"},
        BookingListView.ATTENDED: {"attended"},
        BookingListView.NO_SHOW: {"no_show"},
        BookingListView.CANCELLED: {"cancelled"},
    }
    if status is not None and view in allowed and status not in allowed[view]:
        raise BookingValidationError(
            "incompatible_status_view", "The selected status is incompatible with this booking view"
        )


def get_booking_list(
    database_session: Session,
    context: WorkspaceContext,
    *,
    view: BookingListView,
    search: str | None,
    service_id: int | None,
    responsible_user_id: uuid.UUID | None,
    status: str | None,
    date_from: date | None,
    date_to: date | None,
    page: int,
    size: int,
) -> tuple[list[BookingMenuData], int, str]:
    _validate_status_view(view, status)
    if date_from is not None and date_to is not None and date_from > date_to:
        raise BookingValidationError("invalid_date_range", "date_from must not be after date_to")
    timezone_name = _effective_list_timezone(
        context, view, date_from is not None or date_to is not None
    )
    now = datetime.now(timezone.utc)
    today_start, tomorrow_start = clinic_local_day_bounds(now, timezone_name)
    zone = ZoneInfo(timezone_name)
    result = list_workspace_bookings(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        view=view,
        now_utc=now,
        today_start_utc=today_start,
        tomorrow_start_utc=tomorrow_start,
        search=search,
        service_id=service_id,
        responsible_user_id=responsible_user_id,
        status=status,
        range_start_utc=_date_bounds(date_from, zone=zone, end_exclusive=False),
        range_end_utc=_date_bounds(date_to, zone=zone, end_exclusive=True),
        page=page,
        size=size,
    )
    return ([_booking_data(context, item, now_utc=now) for item in result.items], result.total, timezone_name)


def get_booking_detail(
    database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID
) -> BookingMenuData:
    return _booking_data(context, _record_for_context(database_session, context, booking_id))


def get_booking_history(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> EngagementPage:
    _record_for_context(database_session, context, booking_id)
    return list_booking_history(
        database_session,
        tenant_id=context.tenant.id,
        booking_id=booking_id,
        page=page,
        size=size,
    )


def get_eligible_booking_leads(
    database_session: Session,
    context: WorkspaceContext,
    *,
    search: str | None,
    page: int,
    size: int,
) -> tuple[list[BookingEligibleLead], int]:
    result = list_eligible_follow_up_leads(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        search=search,
        page=page,
        size=size,
    )
    return (
        [
            BookingEligibleLead(
                id=row["id"],
                tracking_id=row["tracking_id"],
                name=" ".join(part for part in (row["first_name"], row["last_name"]) if part),
                email=row["email"],
                phone=row["phone"],
                whatsapp_number=row["whatsapp_number"],
                lifecycle_status=row["lead_status"],
                service_interest_id=row["service_interest_id"] if "service_interest_id" in row else None,
                service_interest_label=row["service_interest_label"],
            )
            for row in result.items
        ],
        result.total,
    )


def get_eligible_booking_assignees(
    database_session: Session, context: WorkspaceContext
) -> list[BookingReferenceSummary]:
    return [
        BookingReferenceSummary(**row)
        for row in list_follow_up_assignees(
            database_session,
            tenant_id=context.tenant.id,
            current_user_id=context.user.id,
            can_assign_others=_team_scope(context),
        )
    ]


def _write_operation(
    database_session: Session,
    context: WorkspaceContext,
    *,
    operation_type: str,
    booking_id: uuid.UUID,
    source_booking_id: uuid.UUID | None,
    key: str,
    request_hash: str,
    conversion_id: uuid.UUID | None = None,
    result_snapshot: dict | None = None,
) -> None:
    database_session.add(
        LeadBookingOperation(
            tenant_id=context.tenant.id,
            requested_by=context.user.id,
            idempotency_key=key,
            request_hash=request_hash,
            operation_type=operation_type,
            booking_id=booking_id,
            source_booking_id=source_booking_id,
            conversion_id=conversion_id,
            result_snapshot=result_snapshot,
        )
    )


def _record_attendance_in_transaction(
    database_session: Session,
    context: WorkspaceContext,
    record: dict,
    *,
    row_version: int,
    attended_at: datetime,
    remarks: str | None,
) -> None:
    booking: LeadBooking = record["booking"]
    if not _can_write(context, record):
        raise BookingPermissionError
    if booking.row_version != row_version:
        raise BookingConflictError(
            "stale_booking_version", "Booking was modified by another request"
        )
    if booking.status not in {"scheduled", "confirmed"}:
        raise BookingConflictError(
            "booking_concluded", "Only an active booking can be marked attended"
        )
    actual_at = _aware_utc(attended_at)
    recorded_at = datetime.now(timezone.utc)
    if actual_at > recorded_at + timedelta(minutes=5):
        raise BookingValidationError(
            "future_attendance", "Attendance time cannot be in the future"
        )
    previous_status = booking.status
    if not update_booking_versioned(
        database_session,
        booking,
        row_version,
        {
            "status": "attended",
            "attended_at": actual_at,
            "attended_by": context.user.id,
            "attendance_recorded_at": recorded_at,
            "attendance_remarks": remarks,
            "updated_by": context.user.id,
            "updated_at": recorded_at,
        },
    ):
        raise BookingConflictError(
            "stale_booking_version", "Booking was modified by another request"
        )
    add_booking_event(
        database_session,
        booking=booking,
        event_type="attended",
        previous_status=previous_status,
        new_status="attended",
        previous_scheduled_at=booking.scheduled_at,
        new_scheduled_at=booking.scheduled_at,
        previous_timezone=booking.timezone,
        new_timezone=booking.timezone,
        previous_ends_at=booking.ends_at,
        new_ends_at=booking.ends_at,
        previous_duration_minutes=booking.duration_minutes,
        new_duration_minutes=booking.duration_minutes,
        actual_at=actual_at,
        reason=None,
        notes=remarks,
        recorded_by=context.user.id,
    )
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="booking.attend",
        target_membership_id=context.membership.id,
        details={"booking_id": str(booking.id), "lead_id": str(booking.lead_id)},
    )
    database_session.flush()
    database_session.expire(booking)


def _attend_booking(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: BookingAttendRequest,
    *,
    idempotency_key: str,
) -> BookingOperationResult:
    key = _normalize_key(idempotency_key)
    request_hash = _hash_request("attend", payload, booking_id)
    replay = _existing_operation(database_session, context, key, request_hash)
    if replay is not None:
        return replay
    record = _record_for_context(database_session, context, booking_id, for_update=True)
    _record_attendance_in_transaction(
        database_session,
        context,
        record,
        row_version=payload.row_version,
        attended_at=payload.attended_at,
        remarks=payload.remarks,
    )
    _write_operation(
        database_session,
        context,
        operation_type="attend",
        booking_id=booking_id,
        source_booking_id=None,
        key=key,
        request_hash=request_hash,
    )
    try:
        database_session.commit()
    except IntegrityError:
        database_session.rollback()
        replay = _existing_operation(database_session, context, key, request_hash)
        if replay is not None:
            return replay
        raise
    return BookingOperationResult(
        _booking_data(context, _record_for_context(database_session, context, booking_id)), False
    )


def _mutate_booking(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: object,
    *,
    idempotency_key: str,
    operation_type: str,
) -> BookingOperationResult:
    key = _normalize_key(idempotency_key)
    request_hash = _hash_request(operation_type, payload, booking_id)
    replay = _existing_operation(database_session, context, key, request_hash)
    if replay is not None:
        return replay
    record = _record_for_context(database_session, context, booking_id, for_update=True)
    booking: LeadBooking = record["booking"]
    if not _can_write(context, record):
        raise BookingPermissionError
    if booking.row_version != payload.row_version:
        raise BookingConflictError("stale_booking_version", "Booking was modified by another request")
    if booking.status not in {"scheduled", "confirmed"}:
        raise BookingConflictError("booking_concluded", "Only active bookings can use this action")

    now = datetime.now(timezone.utc)
    previous_status = booking.status
    previous_start = booking.scheduled_at
    previous_end = booking.ends_at
    previous_timezone = booking.timezone
    previous_duration = booking.duration_minutes
    values: dict[str, object] = {"updated_by": context.user.id, "updated_at": now}
    event_type = operation_type
    new_status = booking.status
    new_start = booking.scheduled_at
    new_timezone = booking.timezone
    new_duration = booking.duration_minutes
    actual_at: datetime | None = None
    reason: str | None = None
    remarks: str | None = None

    if operation_type == "confirm":
        if booking.status != "scheduled":
            raise BookingConflictError("invalid_booking_transition", "Only scheduled bookings can be confirmed")
        new_status = "confirmed"
        remarks = payload.remarks
    elif operation_type == "reschedule":
        effective_timezone = resolve_scheduling_timezone(context.tenant.clinic_timezone, payload.timezone)
        new_start = normalize_scheduled_instant(payload.scheduled_at, effective_timezone)
        new_timezone = effective_timezone
        new_duration = payload.duration_minutes
        values.update(
            scheduled_at=new_start,
            timezone=new_timezone,
            duration_minutes=new_duration,
            ends_at=new_start + timedelta(minutes=new_duration),
        )
        reason = payload.reason
    elif operation_type == "cancel":
        new_status = "cancelled"
        reason = payload.reason
        values.update(
            cancelled_at=now,
            cancelled_by=context.user.id,
            cancellation_reason=reason,
        )
    elif operation_type == "attend":
        actual_at = _aware_utc(payload.attended_at)
        if actual_at > now + timedelta(minutes=5):
            raise BookingValidationError("future_attendance", "Attendance time cannot be in the future")
        new_status = "attended"
        remarks = payload.remarks
        values.update(
            attended_at=actual_at,
            attended_by=context.user.id,
            attendance_recorded_at=now,
            attendance_remarks=remarks,
        )
    elif operation_type == "no_show":
        expected_end = booking.ends_at or booking.scheduled_at
        if _aware_utc(expected_end) > now:
            raise BookingValidationError(
                "visit_not_elapsed", "A booking cannot be marked no-show before its expected end"
            )
        new_status = "no_show"
        reason = payload.reason
        values.update(
            no_show_recorded_at=now,
            no_show_recorded_by=context.user.id,
            no_show_reason=reason,
        )
    else:
        raise AssertionError("Unsupported booking operation")

    values["status"] = new_status
    if remarks is not None and operation_type == "confirm":
        values["notes"] = remarks
    if not update_booking_versioned(database_session, booking, payload.row_version, values):
        database_session.rollback()
        raise BookingConflictError("stale_booking_version", "Booking was modified by another request")
    event_names = {
        "confirm": "confirmed",
        "reschedule": "rescheduled",
        "cancel": "cancelled",
        "attend": "attended",
        "no_show": "no_show",
    }
    add_booking_event(
        database_session,
        booking=booking,
        event_type=event_names[operation_type],
        previous_status=previous_status,
        new_status=new_status,
        previous_scheduled_at=previous_start,
        new_scheduled_at=new_start,
        previous_timezone=previous_timezone,
        new_timezone=new_timezone,
        previous_ends_at=previous_end,
        new_ends_at=(
            new_start + timedelta(minutes=new_duration)
            if new_duration is not None
            else None
        ),
        previous_duration_minutes=previous_duration,
        new_duration_minutes=new_duration,
        actual_at=actual_at,
        reason=reason,
        notes=remarks,
        recorded_by=context.user.id,
    )
    _write_operation(
        database_session,
        context,
        operation_type=operation_type,
        booking_id=booking.id,
        source_booking_id=None,
        key=key,
        request_hash=request_hash,
    )
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action=f"booking.{operation_type}",
        target_membership_id=context.membership.id,
        details={"booking_id": str(booking.id), "lead_id": str(booking.lead_id)},
    )
    try:
        database_session.commit()
    except IntegrityError:
        database_session.rollback()
        replay = _existing_operation(database_session, context, key, request_hash)
        if replay is not None:
            return replay
        raise
    return BookingOperationResult(
        _booking_data(context, _record_for_context(database_session, context, booking.id)), False
    )


def confirm_menu_booking(database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID, payload: BookingActionRequest, *, idempotency_key: str) -> BookingOperationResult:
    return _mutate_booking(database_session, context, booking_id, payload, idempotency_key=idempotency_key, operation_type="confirm")


def reschedule_menu_booking(database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID, payload: BookingRescheduleActionRequest, *, idempotency_key: str) -> BookingOperationResult:
    return _mutate_booking(database_session, context, booking_id, payload, idempotency_key=idempotency_key, operation_type="reschedule")


def cancel_menu_booking(database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID, payload: BookingReasonActionRequest, *, idempotency_key: str) -> BookingOperationResult:
    return _mutate_booking(database_session, context, booking_id, payload, idempotency_key=idempotency_key, operation_type="cancel")


def attend_menu_booking(database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID, payload: BookingAttendRequest, *, idempotency_key: str) -> BookingOperationResult:
    return _attend_booking(
        database_session,
        context,
        booking_id,
        payload,
        idempotency_key=idempotency_key,
    )


def _combined_summary(
    *,
    operation: LeadBookingOperation,
    conversion: object,
    booking: BookingMenuData,
) -> BookingPatientConversionSummary:
    snapshot = operation.result_snapshot or {}
    if booking.attended_at is None:
        raise BookingConflictError(
            "missing_attendance_evidence",
            "The booking does not contain complete attendance evidence",
        )
    return BookingPatientConversionSummary(
        conversion_id=conversion.id,
        patient_id=(conversion.customer_id if booking.capabilities.can_view_patient else None),
        source_booking_id=conversion.source_booking_id,
        booking_service_id=conversion.booking_service_id,
        booking_service_label=conversion.booking_service_label,
        source_attended_at=conversion.attended_at,
        converted_at=conversion.converted_at,
        converted_by=conversion.converted_by,
        duplicate_resolution=conversion.duplicate_resolution,
        lead_status=snapshot.get("lead_status", booking.lead.lifecycle_status),
        lead_row_version=int(snapshot.get("lead_row_version", 1)),
    )


def _combined_result_from_operation(
    database_session: Session,
    context: WorkspaceContext,
    operation: LeadBookingOperation,
    request_hash: str,
    *,
    replay: bool,
) -> BookingAttendAndConvertOperationResult:
    if (
        operation.operation_type != "attend_and_convert"
        or operation.requested_by != context.user.id
        or operation.request_hash != request_hash
    ):
        raise BookingIdempotencyConflictError
    record = _record_for_context(database_session, context, operation.booking_id)
    if not _can_write(context, record) or not _conversion_actor_allowed(context, record):
        raise BookingPermissionError
    if operation.conversion_id is None:
        raise BookingConflictError(
            "incomplete_combined_operation",
            "The saved combined operation has no Patient conversion result",
        )
    conversion = get_conversion(
        database_session,
        tenant_id=context.tenant.id,
        conversion_id=operation.conversion_id,
    )
    if conversion is None or conversion.lead_id != record["booking"].lead_id:
        raise BookingConflictError(
            "conversion_not_found", "The Patient conversion result is unavailable"
        )
    booking_data = _booking_data(context, record)
    return BookingAttendAndConvertOperationResult(
        booking=booking_data,
        patient_conversion=_combined_summary(
            operation=operation,
            conversion=conversion,
            booking=booking_data,
        ),
        idempotent_replay=replay,
    )


def _existing_combined_operation(
    database_session: Session,
    context: WorkspaceContext,
    *,
    key: str,
    request_hash: str,
) -> BookingAttendAndConvertOperationResult | None:
    operation = get_booking_operation(
        database_session,
        tenant_id=context.tenant.id,
        idempotency_key=key,
    )
    if operation is None:
        return None
    return _combined_result_from_operation(
        database_session,
        context,
        operation,
        request_hash,
        replay=True,
    )


def _attend_and_convert_once(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: BookingAttendAndConvertRequest,
    *,
    key: str,
    request_hash: str,
) -> BookingAttendAndConvertOperationResult:
    record = _record_for_context(database_session, context, booking_id, for_update=True)
    booking: LeadBooking = record["booking"]
    blocking_reason = _attend_and_convert_blocking_reason(context, record)
    if blocking_reason in {"booking_update_not_authorized", "conversion_not_authorized"}:
        raise BookingPermissionError
    if blocking_reason is not None:
        raise BookingConflictError(
            blocking_reason,
            "The booking is not eligible for attendance-based Patient conversion",
        )
    if booking.row_version != payload.booking_row_version:
        raise BookingConflictError(
            "stale_booking_version", "Booking was modified by another request"
        )
    lead = get_lead(
        database_session,
        context.tenant.id,
        booking.lead_id,
        include_archived=True,
        for_update=True,
    )
    if lead is None:
        raise BookingNotFoundError
    if lead.row_version != payload.lead_row_version:
        raise BookingConflictError(
            "stale_lead_version", "Lead was modified by another request"
        )

    attendance_recorded_by_combined = booking.status in {"scheduled", "confirmed"}
    if attendance_recorded_by_combined:
        if payload.attended_at is None:
            raise BookingValidationError(
                "attendance_time_required",
                "attended_at is required for an active booking",
            )
        _record_attendance_in_transaction(
            database_session,
            context,
            record,
            row_version=payload.booking_row_version,
            attended_at=payload.attended_at,
            remarks=payload.attendance_remarks,
        )
        conversion_booking_version = payload.booking_row_version + 1
    elif booking.status == "attended":
        if {"attended_at", "attendance_remarks"} & payload.model_fields_set:
            raise BookingConflictError(
                "attendance_already_recorded",
                "Omit attendance fields when converting an already-attended booking",
            )
        if (
            booking.attended_at is None
            or booking.attended_by is None
            or booking.attendance_recorded_at is None
        ):
            raise BookingConflictError(
                "missing_attendance_evidence",
                "The booking does not contain complete attendance evidence",
            )
        conversion_booking_version = payload.booking_row_version
    else:
        raise BookingConflictError(
            "invalid_booking_transition",
            "Cancelled, no-show, and other concluded bookings cannot use this operation",
        )

    conversion_result: ConversionResult = convert_lead_to_customer(
        database_session,
        context,
        booking.lead_id,
        LeadConversionRequest(
            row_version=payload.lead_row_version,
            source_booking_id=booking.id,
            booking_row_version=conversion_booking_version,
            reason=payload.conversion_reason,
            duplicate_resolution=payload.duplicate_resolution,
            existing_customer_id=payload.existing_patient_id,
            pending_acquisition_task_disposition=(
                payload.pending_acquisition_task_disposition
            ),
            pending_task_reason=payload.pending_task_reason,
        ),
        idempotency_key=key,
        commit=False,
    )
    database_session.flush()
    database_session.expire_all()
    current_lead = get_lead(
        database_session,
        context.tenant.id,
        booking.lead_id,
        include_archived=True,
    )
    if current_lead is None:
        raise BookingNotFoundError
    current_record = _record_for_context(database_session, context, booking_id)
    current_booking: LeadBooking = current_record["booking"]
    snapshot = {
        "conversion_id": str(conversion_result.conversion.id),
        "patient_id": str(conversion_result.customer.id),
        "attended_at": (
            _aware_utc(current_booking.attended_at).isoformat()
            if current_booking.attended_at is not None
            else None
        ),
        "lead_status": current_lead.status,
        "lead_row_version": current_lead.row_version,
    }
    _write_operation(
        database_session,
        context,
        operation_type="attend_and_convert",
        booking_id=booking_id,
        source_booking_id=None,
        key=key,
        request_hash=request_hash,
        conversion_id=conversion_result.conversion.id,
        result_snapshot=snapshot,
    )
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="booking.attend_and_convert",
        target_membership_id=context.membership.id,
        details={
            "booking_id": str(booking_id),
            "lead_id": str(current_lead.id),
            "conversion_id": str(conversion_result.conversion.id),
            "patient_id": str(conversion_result.customer.id),
            "attendance_recorded_by_combined_operation": attendance_recorded_by_combined,
        },
    )
    database_session.commit()
    operation = get_booking_operation(
        database_session,
        tenant_id=context.tenant.id,
        idempotency_key=key,
    )
    if operation is None:
        raise BookingConflictError(
            "operation_result_unavailable", "The combined operation result is unavailable"
        )
    return _combined_result_from_operation(
        database_session,
        context,
        operation,
        request_hash,
        replay=False,
    )


def attend_and_convert_booking(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: BookingAttendAndConvertRequest,
    *,
    idempotency_key: str,
) -> BookingAttendAndConvertOperationResult:
    key = _normalize_key(idempotency_key)
    request_hash = _hash_request("attend_and_convert", payload, booking_id)
    replay = _existing_combined_operation(
        database_session,
        context,
        key=key,
        request_hash=request_hash,
    )
    if replay is not None:
        return replay
    for attempt in range(2):
        try:
            return _attend_and_convert_once(
                database_session,
                context,
                booking_id,
                payload,
                key=key,
                request_hash=request_hash,
            )
        except IntegrityError:
            database_session.rollback()
            replay = _existing_combined_operation(
                database_session,
                context,
                key=key,
                request_hash=request_hash,
            )
            if replay is not None:
                return replay
            if attempt == 0:
                continue
            raise
        except Exception:
            database_session.rollback()
            raise
    raise AssertionError("Combined operation retry loop exhausted")


def no_show_menu_booking(database_session: Session, context: WorkspaceContext, booking_id: uuid.UUID, payload: BookingReasonActionRequest, *, idempotency_key: str) -> BookingOperationResult:
    return _mutate_booking(database_session, context, booking_id, payload, idempotency_key=idempotency_key, operation_type="no_show")


def rebook_menu_booking(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: BookingRebookRequest,
    *,
    idempotency_key: str,
) -> BookingOperationResult:
    key = _normalize_key(idempotency_key)
    request_hash = _hash_request("rebook", payload, booking_id)
    replay = _existing_operation(database_session, context, key, request_hash)
    if replay is not None:
        return replay
    source_record = _record_for_context(database_session, context, booking_id, for_update=True)
    source: LeadBooking = source_record["booking"]
    if not _can_write(context, source_record):
        raise BookingPermissionError
    if source.row_version != payload.row_version:
        raise BookingConflictError("stale_booking_version", "Booking was modified by another request")
    if source.status not in {"attended", "no_show", "cancelled", "completed"}:
        raise BookingConflictError("booking_not_concluded", "Only concluded bookings can be rebooked")
    _validate_creation_lead(database_session, context, source.lead_id)
    try:
        if not update_booking_versioned(
            database_session,
            source,
            payload.row_version,
            {"updated_by": context.user.id, "updated_at": datetime.now(timezone.utc)},
        ):
            database_session.rollback()
            raise BookingConflictError(
                "stale_booking_version", "Booking was modified by another request"
            )
        new_booking = add_booking(
            database_session,
            context,
            source.lead_id,
            BookingCreateRequest(
                scheduled_at=payload.scheduled_at,
                duration_minutes=payload.duration_minutes,
                timezone=payload.timezone,
                responsible_user_id=payload.responsible_user_id,
                service_id=payload.service_id,
                source=BookingSource.MANUAL,
                status=BookingStatus.SCHEDULED,
                notes=payload.remarks,
            ),
            origin_type="rebook",
            rebooked_from_booking_id=source.id,
        )
        add_booking_event(
            database_session,
            booking=source,
            event_type="rebooked",
            previous_status=source.status,
            new_status=source.status,
            previous_scheduled_at=source.scheduled_at,
            new_scheduled_at=source.scheduled_at,
            previous_timezone=source.timezone,
            new_timezone=source.timezone,
            previous_ends_at=source.ends_at,
            new_ends_at=source.ends_at,
            previous_duration_minutes=source.duration_minutes,
            new_duration_minutes=source.duration_minutes,
            actual_at=None,
            reason=payload.reason,
            notes=None,
            related_booking_id=new_booking.id,
            recorded_by=context.user.id,
        )
        _write_operation(
            database_session,
            context,
            operation_type="rebook",
            booking_id=new_booking.id,
            source_booking_id=source.id,
            key=key,
            request_hash=request_hash,
        )
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="booking.rebook",
            target_membership_id=context.membership.id,
            details={"source_booking_id": str(source.id), "booking_id": str(new_booking.id)},
        )
        database_session.commit()
    except IntegrityError:
        database_session.rollback()
        replay = _existing_operation(database_session, context, key, request_hash)
        if replay is not None:
            return replay
        raise
    except Exception:
        database_session.rollback()
        raise
    return BookingOperationResult(
        _booking_data(context, _record_for_context(database_session, context, new_booking.id)), False
    )

