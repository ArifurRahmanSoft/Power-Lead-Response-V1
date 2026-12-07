import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import (
    ClinicTimezoneNotConfiguredError,
    SchedulingTimezoneOffsetMismatchError,
)
from app.core.security import WorkspaceContext, require_permission
from app.schemas.follow_up import (
    EligibleFollowUpLeadPage,
    EligibleFollowUpLeadResponse,
    FollowUpAssigneeListResponse,
    FollowUpCreateData,
    FollowUpCreateRequest,
    FollowUpCreateResponse,
    FollowUpDetailResponse,
    FollowUpListResponse,
    FollowUpListView,
    FollowUpOutcomeRequest,
    FollowUpOutcomeResponse,
    FollowUpPageData,
)
from app.schemas.lead_task import LeadTaskContactMethod, LeadTaskPriority
from app.services.follow_up_service import (
    FollowUpIdempotencyConflictError,
    FollowUpLeadIneligibleError,
    FollowUpNotFoundError,
    FollowUpOutcomeConflictError,
    FollowUpOutcomeValidationError,
    FollowUpPermissionError,
    create_follow_up,
    get_eligible_assignees,
    get_eligible_leads,
    get_follow_up_detail,
    get_follow_up_list,
    record_follow_up_outcome,
)
from app.services.lead_service import LeadNotFoundError, LeadPermissionError, LeadScopeError
from app.services.lead_task_service import (
    LeadTaskAssignmentError,
    LeadTaskConflictError,
    LeadTaskPermissionError,
    LeadTaskReferenceError,
    LeadTaskStateError,
)
from app.services.lead_engagement_service import (
    LeadEngagementAssignmentError,
    LeadEngagementPermissionError,
    LeadEngagementReferenceError,
)


router = APIRouter()


def _raise_follow_up_error(exception: Exception) -> None:
    if isinstance(exception, ClinicTimezoneNotConfiguredError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "clinic_timezone_not_configured",
                "message": "Configure the workspace clinic timezone before scheduling or using clinic-day filters",
            },
        ) from exception
    if isinstance(exception, SchedulingTimezoneOffsetMismatchError):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "scheduling_timezone_offset_mismatch",
                "message": str(exception),
            },
        ) from exception
    if isinstance(exception, FollowUpLeadIneligibleError):
        raise HTTPException(
            status_code=409,
            detail={"code": exception.code, "message": str(exception)},
        ) from exception
    if isinstance(exception, FollowUpIdempotencyConflictError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "idempotency_conflict",
                "message": "Idempotency-Key was already used for a different Follow-up request",
            },
        ) from exception
    if isinstance(exception, FollowUpOutcomeConflictError):
        raise HTTPException(
            status_code=409,
            detail={"code": exception.code, "message": str(exception)},
        ) from exception
    if isinstance(exception, FollowUpOutcomeValidationError):
        raise HTTPException(
            status_code=422,
            detail={"code": exception.code, "message": str(exception)},
        ) from exception
    if isinstance(exception, LeadTaskConflictError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "stale_task_version",
                "message": "Follow-up was modified by another request",
            },
        ) from exception
    if isinstance(exception, LeadTaskStateError):
        raise HTTPException(
            status_code=409,
            detail={"code": "task_not_open", "message": str(exception)},
        ) from exception
    if isinstance(exception, (FollowUpNotFoundError, LeadNotFoundError)):
        raise HTTPException(status_code=404, detail="Follow-up or lead not found") from exception
    if isinstance(exception, (LeadTaskAssignmentError, LeadEngagementAssignmentError)):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_assignee",
                "message": "Assignee must be an active member of this workspace",
            },
        ) from exception
    if isinstance(exception, (LeadTaskReferenceError, LeadEngagementReferenceError)):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_reference", "message": str(exception)},
        ) from exception
    if isinstance(
        exception,
        (
            FollowUpPermissionError,
            LeadTaskPermissionError,
            LeadEngagementPermissionError,
            LeadPermissionError,
            LeadScopeError,
        ),
    ):
        raise HTTPException(status_code=403, detail="Follow-up operation is not authorized") from exception
    if isinstance(exception, ValueError):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_request", "message": str(exception)},
        ) from exception
    raise exception


@router.get("/eligible-leads", response_model=EligibleFollowUpLeadResponse)
def eligible_leads_route(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EligibleFollowUpLeadResponse:
    items, total = get_eligible_leads(
        database_session, context, search=search, page=page, size=size
    )
    return EligibleFollowUpLeadResponse(
        data=EligibleFollowUpLeadPage(
            items=items, page=page, size=size, total=total
        )
    )


@router.get("/eligible-assignees", response_model=FollowUpAssigneeListResponse)
def eligible_assignees_route(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> FollowUpAssigneeListResponse:
    return FollowUpAssigneeListResponse(
        data=get_eligible_assignees(database_session, context)
    )


@router.get("", response_model=FollowUpListResponse)
def list_follow_ups_route(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    view: FollowUpListView = FollowUpListView.ALL_PENDING,
    assignee_id: uuid.UUID | None = None,
    contact_method: LeadTaskContactMethod | None = None,
    priority: LeadTaskPriority | None = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> FollowUpListResponse:
    try:
        items, total = get_follow_up_list(
            database_session,
            context,
            view=view,
            assignee_id=assignee_id,
            contact_method=contact_method.value if contact_method else None,
            priority=priority.value if priority else None,
            search=search,
            page=page,
            size=size,
        )
    except Exception as exception:
        _raise_follow_up_error(exception)
        raise
    return FollowUpListResponse(
        data=FollowUpPageData(items=items, page=page, size=size, total=total)
    )


@router.post(
    "",
    response_model=FollowUpCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_follow_up_route(
    payload: FollowUpCreateRequest,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=120)
    ],
) -> FollowUpCreateResponse:
    try:
        result = create_follow_up(
            database_session,
            context,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_follow_up_error(exception)
        raise
    warnings = (
        ["This Lead has other pending Follow-ups"]
        if result.pending_follow_up_count > 1
        else []
    )
    return FollowUpCreateResponse(
        message=(
            "Follow-up already exists"
            if result.idempotent_replay
            else "Follow-up created"
        ),
        data=FollowUpCreateData(
            task=result.task,
            idempotent_replay=result.idempotent_replay,
            pending_follow_up_count=result.pending_follow_up_count,
            warnings=warnings,
        ),
    )


@router.post("/{task_id}/outcome", response_model=FollowUpOutcomeResponse)
def record_follow_up_outcome_route(
    task_id: uuid.UUID,
    payload: FollowUpOutcomeRequest,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_UPDATE))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=120)
    ],
) -> FollowUpOutcomeResponse:
    try:
        result = record_follow_up_outcome(
            database_session,
            context,
            task_id,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_follow_up_error(exception)
        raise
    return FollowUpOutcomeResponse(
        message=(
            "Follow-up outcome already recorded"
            if result.idempotent_replay
            else "Follow-up outcome recorded"
        ),
        data=result,
    )


@router.get("/{task_id}", response_model=FollowUpDetailResponse)
def follow_up_detail_route(
    task_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> FollowUpDetailResponse:
    try:
        task = get_follow_up_detail(database_session, context, task_id)
    except Exception as exception:
        _raise_follow_up_error(exception)
        raise
    return FollowUpDetailResponse(data=task)
