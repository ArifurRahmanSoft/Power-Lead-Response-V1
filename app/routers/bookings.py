import uuid
from datetime import date
from typing import Annotated, Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status as http_status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import (
    ClinicTimezoneNotConfiguredError,
    SchedulingTimezoneOffsetMismatchError,
)
from app.core.security import WorkspaceContext, require_permission
from app.schemas.booking import (
    BookingActionRequest,
    BookingAssigneeListResponse,
    BookingAttendRequest,
    BookingAttendAndConvertRequest,
    BookingAttendAndConvertResponse,
    BookingAttendAndConvertResult,
    BookingEligibleLeadPage,
    BookingEligibleLeadResponse,
    BookingEventMenuData,
    BookingHistoryMenuResponse,
    BookingHistoryPage,
    BookingListView,
    BookingMenuCreateRequest,
    BookingMenuListResponse,
    BookingMenuPage,
    BookingMenuResponse,
    BookingMenuResult,
    BookingReasonActionRequest,
    BookingRebookRequest,
    BookingRescheduleActionRequest,
)
from app.schemas.lead_engagement import BookingStatus
from app.schemas.customer import (
    CustomerData,
    LeadConversionData,
    LeadConversionResponse,
    LeadConversionResponseData,
)
from app.schemas.patient import (
    BookingPatientConversionRequest,
    PatientCandidatePage,
    PatientCandidateResponse,
)
from app.services.booking_service import (
    BookingConflictError,
    BookingIdempotencyConflictError,
    BookingNotFoundError,
    BookingOperationResult,
    BookingPermissionError,
    BookingValidationError,
    attend_menu_booking,
    attend_and_convert_booking,
    cancel_menu_booking,
    confirm_menu_booking,
    create_menu_booking,
    get_booking_detail,
    get_booking_history,
    get_booking_list,
    get_eligible_booking_assignees,
    get_eligible_booking_leads,
    no_show_menu_booking,
    rebook_menu_booking,
    reschedule_menu_booking,
)
from app.services.lead_engagement_service import (
    LeadEngagementAssignmentError,
    LeadEngagementPermissionError,
    LeadEngagementReferenceError,
)
from app.services.customer_service import convert_attended_booking_to_patient
from app.services.patient_service import (
    PatientBookingNotFoundError,
    PatientPermissionError,
    get_patient_candidates,
)
from app.routers.customers import _raise_customer_error


router = APIRouter()


def _raise_booking_error(exception: Exception) -> None:
    if isinstance(exception, ClinicTimezoneNotConfiguredError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "clinic_timezone_not_configured",
                "message": "Configure the workspace clinic timezone before scheduling or using clinic-day views",
            },
        ) from exception
    if isinstance(exception, SchedulingTimezoneOffsetMismatchError):
        raise HTTPException(
            status_code=422,
            detail={"code": "scheduling_timezone_offset_mismatch", "message": str(exception)},
        ) from exception
    if isinstance(exception, BookingNotFoundError):
        raise HTTPException(status_code=404, detail="Booking not found") from exception
    if isinstance(exception, BookingIdempotencyConflictError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "idempotency_conflict",
                "message": "Idempotency-Key was already used for a different booking request",
            },
        ) from exception
    if isinstance(exception, BookingConflictError):
        raise HTTPException(
            status_code=409, detail={"code": exception.code, "message": str(exception)}
        ) from exception
    if isinstance(exception, BookingValidationError):
        raise HTTPException(
            status_code=422, detail={"code": exception.code, "message": str(exception)}
        ) from exception
    if isinstance(exception, LeadEngagementAssignmentError):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_responsible_user",
                "message": "Responsible user must be an active workspace member",
            },
        ) from exception
    if isinstance(exception, LeadEngagementReferenceError):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_reference", "message": str(exception)},
        ) from exception
    if isinstance(exception, (BookingPermissionError, LeadEngagementPermissionError)):
        raise HTTPException(status_code=403, detail="Booking operation is not authorized") from exception
    if isinstance(exception, ValueError):
        raise HTTPException(
            status_code=422, detail={"code": "invalid_request", "message": str(exception)}
        ) from exception
    return None


def _response(message: str, result: BookingOperationResult) -> BookingMenuResponse:
    return BookingMenuResponse(
        message=(f"{message} already recorded" if result.idempotent_replay else message),
        data=BookingMenuResult(
            booking=result.booking, idempotent_replay=result.idempotent_replay
        ),
    )


# Static selector routes intentionally precede /{booking_id}.
@router.get("/eligible-leads", response_model=BookingEligibleLeadResponse)
def eligible_booking_leads_route(
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))],
    database_session: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> BookingEligibleLeadResponse:
    items, total = get_eligible_booking_leads(
        database_session, context, search=search, page=page, size=size
    )
    return BookingEligibleLeadResponse(
        data=BookingEligibleLeadPage(items=items, page=page, size=size, total=total)
    )


@router.get("/eligible-assignees", response_model=BookingAssigneeListResponse)
def eligible_booking_assignees_route(
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))],
    database_session: Annotated[Session, Depends(get_db)],
) -> BookingAssigneeListResponse:
    return BookingAssigneeListResponse(
        data=get_eligible_booking_assignees(database_session, context)
    )


@router.get(
    "/{booking_id}/patient-candidates", response_model=PatientCandidateResponse
)
def patient_candidates_route(
    booking_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=255)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PatientCandidateResponse:
    try:
        items, total = get_patient_candidates(
            database_session,
            context,
            booking_id,
            search=search,
            page=page,
            size=size,
        )
    except PatientPermissionError as exception:
        raise HTTPException(
            status_code=403, detail="Patient candidate access is not authorized"
        ) from exception
    except PatientBookingNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Booking not found") from exception
    return PatientCandidateResponse(
        data=PatientCandidatePage(items=items, page=page, size=size, total=total)
    )


@router.get("", response_model=BookingMenuListResponse)
def list_bookings_route(
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))],
    database_session: Annotated[Session, Depends(get_db)],
    view: BookingListView = BookingListView.TODAY,
    search: Annotated[str | None, Query(max_length=200)] = None,
    service_id: Annotated[int | None, Query(ge=1)] = None,
    responsible_user_id: uuid.UUID | None = None,
    booking_status: Annotated[BookingStatus | None, Query(alias="status")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> BookingMenuListResponse:
    try:
        items, total, timezone_name = get_booking_list(
            database_session,
            context,
            view=view,
            search=search,
            service_id=service_id,
            responsible_user_id=responsible_user_id,
            status=booking_status.value if booking_status else None,
            date_from=date_from,
            date_to=date_to,
            page=page,
            size=size,
        )
    except Exception as exception:
        _raise_booking_error(exception)
        raise
    return BookingMenuListResponse(
        data=BookingMenuPage(
            items=items,
            page=page,
            size=size,
            total=total,
            view=view,
            timezone=timezone_name,
        )
    )


@router.post("", response_model=BookingMenuResponse, status_code=http_status.HTTP_201_CREATED)
def create_booking_route(
    payload: BookingMenuCreateRequest,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)],
) -> BookingMenuResponse:
    try:
        result = create_menu_booking(
            database_session, context, payload, idempotency_key=idempotency_key
        )
    except Exception as exception:
        _raise_booking_error(exception)
        raise
    return _response("Booking created", result)


@router.get("/{booking_id}/history", response_model=BookingHistoryMenuResponse)
def booking_history_route(
    booking_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> BookingHistoryMenuResponse:
    try:
        result = get_booking_history(
            database_session, context, booking_id, page=page, size=size
        )
    except Exception as exception:
        _raise_booking_error(exception)
        raise
    return BookingHistoryMenuResponse(
        data=BookingHistoryPage(
            items=[BookingEventMenuData.model_validate(item) for item in result.items],
            page=page,
            size=size,
            total=result.total,
        )
    )


@router.get("/{booking_id}", response_model=BookingMenuResponse)
def booking_detail_route(
    booking_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))],
    database_session: Annotated[Session, Depends(get_db)],
) -> BookingMenuResponse:
    try:
        booking = get_booking_detail(database_session, context, booking_id)
    except Exception as exception:
        _raise_booking_error(exception)
        raise
    return BookingMenuResponse(
        message="Booking retrieved",
        data=BookingMenuResult(booking=booking, idempotent_replay=False),
    )


def _action(
    action: Callable[..., BookingOperationResult],
    message: str,
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    payload: object,
    idempotency_key: str,
) -> BookingMenuResponse:
    try:
        result = action(
            database_session,
            context,
            booking_id,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_booking_error(exception)
        raise
    return _response(message, result)


@router.post("/{booking_id}/confirm", response_model=BookingMenuResponse)
def confirm_booking_route(booking_id: uuid.UUID, payload: BookingActionRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(confirm_menu_booking, "Booking confirmed", database_session, context, booking_id, payload, idempotency_key)


@router.post("/{booking_id}/reschedule", response_model=BookingMenuResponse)
def reschedule_booking_route(booking_id: uuid.UUID, payload: BookingRescheduleActionRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(reschedule_menu_booking, "Booking rescheduled", database_session, context, booking_id, payload, idempotency_key)


@router.post("/{booking_id}/cancel", response_model=BookingMenuResponse)
def cancel_booking_route(booking_id: uuid.UUID, payload: BookingReasonActionRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(cancel_menu_booking, "Booking cancelled", database_session, context, booking_id, payload, idempotency_key)


@router.post("/{booking_id}/attend", response_model=BookingMenuResponse)
def attend_booking_route(booking_id: uuid.UUID, payload: BookingAttendRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(attend_menu_booking, "Attendance recorded", database_session, context, booking_id, payload, idempotency_key)


@router.post(
    "/{booking_id}/attend-and-convert",
    response_model=BookingAttendAndConvertResponse,
)
def attend_and_convert_booking_route(
    booking_id: uuid.UUID,
    payload: BookingAttendAndConvertRequest,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=120)
    ],
) -> BookingAttendAndConvertResponse:
    try:
        result = attend_and_convert_booking(
            database_session,
            context,
            booking_id,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_booking_error(exception)
        _raise_customer_error(exception)
        raise
    return BookingAttendAndConvertResponse(
        message=(
            "Combined attendance and Patient result already recorded"
            if result.idempotent_replay
            else "Booking attendance and Patient conversion confirmed"
        ),
        data=BookingAttendAndConvertResult(
            booking=result.booking,
            patient_conversion=result.patient_conversion,
            idempotent_replay=result.idempotent_replay,
        ),
    )


@router.post("/{booking_id}/no-show", response_model=BookingMenuResponse)
def no_show_booking_route(booking_id: uuid.UUID, payload: BookingReasonActionRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(no_show_menu_booking, "No-show recorded", database_session, context, booking_id, payload, idempotency_key)


@router.post("/{booking_id}/rebook", response_model=BookingMenuResponse, status_code=http_status.HTTP_201_CREATED)
def rebook_booking_route(booking_id: uuid.UUID, payload: BookingRebookRequest, context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))], database_session: Annotated[Session, Depends(get_db)], idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]) -> BookingMenuResponse:
    return _action(rebook_menu_booking, "Booking rebooked", database_session, context, booking_id, payload, idempotency_key)


@router.post(
    "/{booking_id}/convert-to-patient", response_model=LeadConversionResponse
)
def convert_booking_to_patient_route(
    booking_id: uuid.UUID,
    payload: BookingPatientConversionRequest,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=120)
    ],
) -> LeadConversionResponse:
    try:
        result = convert_attended_booking_to_patient(
            database_session,
            context,
            booking_id,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_customer_error(exception)
        raise
    return LeadConversionResponse(
        success=True,
        message=(
            "Lead was already converted to Patient"
            if result.idempotent_replay
            else "Lead converted to Patient"
        ),
        data=LeadConversionResponseData(
            customer=CustomerData.model_validate(result.customer),
            conversion=LeadConversionData.model_validate(result.conversion),
            idempotent_replay=result.idempotent_replay,
        ),
    )

