import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import ClinicTimezoneNotConfiguredError
from app.core.security import WorkspaceContext, require_permission
from app.schemas.lead_communication import (
    CommunicationFilterOptionsData,
    CommunicationFilterOptionsResponse,
    CommunicationHistoryPage,
    CommunicationHistoryResponse,
    LeadCommunicationListResponse,
    LeadCommunicationPage,
)
from app.services.lead_communication_service import (
    METHOD_OPTIONS,
    OUTCOME_OPTIONS,
    CommunicationFilterError,
    get_communication_history,
    get_lead_communication_list,
    resolve_communication_range,
)
from app.services.lead_service import LeadNotFoundError, LeadPermissionError, LeadScopeError


router = APIRouter()


def _raise_error(exception: Exception) -> None:
    if isinstance(exception, ClinicTimezoneNotConfiguredError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "clinic_timezone_not_configured",
                "message": "Configure the workspace clinic timezone before using date-only communication filters",
            },
        ) from exception
    if isinstance(exception, CommunicationFilterError):
        raise HTTPException(
            status_code=422,
            detail={"code": exception.code, "message": str(exception)},
        ) from exception
    if isinstance(exception, LeadNotFoundError):
        raise HTTPException(status_code=404, detail="Lead not found") from exception
    if isinstance(exception, (LeadPermissionError, LeadScopeError)):
        raise HTTPException(status_code=403, detail="Lead communication history is not authorized") from exception
    raise exception


@router.get("/communications/filter-options", response_model=CommunicationFilterOptionsResponse)
def communication_filter_options(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
) -> CommunicationFilterOptionsResponse:
    del context
    return CommunicationFilterOptionsResponse(
        data=CommunicationFilterOptionsData(
            methods=list(METHOD_OPTIONS), outcomes=list(OUTCOME_OPTIONS)
        )
    )


@router.get("/communications", response_model=LeadCommunicationListResponse)
def lead_communication_list(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=200)] = None,
    assigned_user_id: uuid.UUID | None = None,
    method: Annotated[str | None, Query(max_length=30)] = None,
    outcome: Annotated[str | None, Query(max_length=40)] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> LeadCommunicationListResponse:
    try:
        range_start, range_end = resolve_communication_range(
            context,
            date_from=date_from,
            date_to=date_to,
            occurred_from=occurred_from,
            occurred_to=occurred_to,
        )
        items, total = get_lead_communication_list(
            database_session,
            context,
            search=search,
            assigned_user_id=assigned_user_id,
            method=method,
            outcome=outcome,
            occurred_from=range_start,
            occurred_to=range_end,
            page=page,
            size=size,
        )
    except Exception as exception:
        _raise_error(exception)
        raise
    return LeadCommunicationListResponse(
        data=LeadCommunicationPage(items=items, page=page, size=size, total=total)
    )


@router.get("/{lead_id}/communications", response_model=CommunicationHistoryResponse)
def communication_history(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.LEADS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CommunicationHistoryResponse:
    try:
        items, total = get_communication_history(
            database_session, context, lead_id, page=page, size=size
        )
    except Exception as exception:
        _raise_error(exception)
        raise
    return CommunicationHistoryResponse(
        data=CommunicationHistoryPage(
            lead_id=lead_id, items=items, page=page, size=size, total=total
        )
    )
