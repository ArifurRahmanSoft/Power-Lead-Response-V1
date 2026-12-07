import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import ClinicTimezoneNotConfiguredError
from app.core.security import WorkspaceContext, require_any_permission, require_permission
from app.schemas.reporting import (
    DashboardResponse,
    ReportResponse,
    ReportSelectorsResponse,
    ReportType,
    ReportingScope,
)
from app.services.reporting_service import (
    EXPORT_ROW_LIMIT,
    ReportingExportLimitError,
    ReportingPermissionError,
    ReportingValidationError,
    build_report_workbook,
    get_dashboard,
    get_report,
    get_report_selectors,
)


dashboard_router = APIRouter()
reports_router = APIRouter()


SORTS = {
    ReportType.LEAD_ACQUISITION: {"received_at", "tracking_id", "lifecycle", "operational_position"},
    ReportType.FOLLOW_UP_PERFORMANCE: {"due_at", "completed_at", "status"},
    ReportType.BOOKING_ATTENDANCE: {"scheduled_at", "created_at", "status"},
    ReportType.LEAD_CONVERSION: {"received_at", "converted_at"},
    ReportType.SOURCE_PERFORMANCE: {"leads"},
}
DEFAULT_SORT = {
    ReportType.LEAD_ACQUISITION: "received_at",
    ReportType.FOLLOW_UP_PERFORMANCE: "due_at",
    ReportType.BOOKING_ATTENDANCE: "scheduled_at",
    ReportType.LEAD_CONVERSION: "received_at",
    ReportType.SOURCE_PERFORMANCE: "leads",
}


def _raise_reporting_error(exception: Exception) -> None:
    if isinstance(exception, ClinicTimezoneNotConfiguredError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "clinic_timezone_not_configured",
                "message": "Configure the workspace clinic timezone before using dashboard or reports",
            },
        ) from exception
    if isinstance(exception, ReportingPermissionError):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "reporting_scope_not_authorized",
                "message": "The requested reporting population is not authorized",
            },
        ) from exception
    if isinstance(exception, ReportingValidationError):
        raise HTTPException(
            status_code=422,
            detail={"code": exception.code, "message": str(exception)},
        ) from exception
    if isinstance(exception, ReportingExportLimitError):
        raise HTTPException(
            status_code=413,
            detail={"code": "report_export_too_large", "message": str(exception)},
        ) from exception
    raise exception


@dashboard_router.get("", response_model=DashboardResponse)
def clinic_dashboard(
    response: Response,
    context: Annotated[
        WorkspaceContext,
        Depends(
            require_any_permission(
                PermissionKey.DASHBOARD_READ,
                PermissionKey.OVERVIEW_VIEW,
            )
        ),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    date_from: date | None = None,
    date_to: date | None = None,
    scope: ReportingScope | None = None,
) -> DashboardResponse:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        data = get_dashboard(
            database_session,
            context,
            date_from=date_from,
            date_to=date_to,
            requested_scope=scope,
        )
    except Exception as exception:
        _raise_reporting_error(exception)
        raise
    return DashboardResponse(data=data)


def _report_filters(
    *, source_id: int | None, service_id: int | None, owner_id: uuid.UUID | None,
    lifecycle: str | None, operational_position: str | None,
    assignee_id: uuid.UUID | None, responsible_id: uuid.UUID | None,
    status: str | None, outcome: str | None, converted: bool | None,
) -> dict[str, object]:
    return {
        "source_id": source_id, "service_id": service_id, "owner_id": owner_id,
        "lifecycle": lifecycle, "operational_position": operational_position,
        "assignee_id": assignee_id, "responsible_id": responsible_id,
        "status": status, "outcome": outcome, "converted": converted,
    }


def _load_report(
    database_session: Session, context: WorkspaceContext, *, report: ReportType,
    date_from: date | None, date_to: date | None, scope: ReportingScope | None,
    filters: dict[str, object], page: int, size: int, sort: str | None,
    direction: Literal["asc", "desc"],
):
    selected_sort = sort or DEFAULT_SORT[report]
    if selected_sort not in SORTS[report]:
        raise ReportingValidationError(
            "invalid_report_sort", f"sort must be one of: {', '.join(sorted(SORTS[report]))}"
        )
    return get_report(
        database_session, context, report=report, date_from=date_from, date_to=date_to,
        requested_scope=scope, filters=filters, page=page, size=size,
        sort=selected_sort, descending=direction == "desc",
    )


@reports_router.get("/selectors", response_model=ReportSelectorsResponse)
def report_selectors(
    response: Response,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.REPORTS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ReportSelectorsResponse:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        data = get_report_selectors(database_session, context)
    except Exception as exception:
        _raise_reporting_error(exception)
        raise
    return ReportSelectorsResponse(data=data)


@reports_router.get("/{report}", response_model=ReportResponse)
def report_view(
    report: ReportType,
    response: Response,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.REPORTS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    date_from: date | None = None, date_to: date | None = None,
    scope: ReportingScope | None = None,
    source_id: Annotated[int | None, Query(ge=1)] = None,
    service_id: Annotated[int | None, Query(ge=1)] = None,
    owner_id: uuid.UUID | None = None, lifecycle: str | None = None,
    operational_position: str | None = None, assignee_id: uuid.UUID | None = None,
    responsible_id: uuid.UUID | None = None, status: str | None = None,
    outcome: str | None = None, converted: bool | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: str | None = None,
    direction: Literal["asc", "desc"] = "desc",
) -> ReportResponse:
    response.headers["Cache-Control"] = "private, no-store"
    filters = _report_filters(
        source_id=source_id, service_id=service_id, owner_id=owner_id,
        lifecycle=lifecycle, operational_position=operational_position,
        assignee_id=assignee_id, responsible_id=responsible_id, status=status,
        outcome=outcome, converted=converted,
    )
    try:
        data = _load_report(
            database_session, context, report=report, date_from=date_from,
            date_to=date_to, scope=scope, filters=filters, page=page, size=size,
            sort=sort, direction=direction,
        )
    except Exception as exception:
        _raise_reporting_error(exception)
        raise
    return ReportResponse(data=data)


@reports_router.get("/{report}/export")
def report_export(
    report: ReportType,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.REPORTS_EXPORT))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    date_from: date | None = None, date_to: date | None = None,
    scope: ReportingScope | None = None,
    source_id: Annotated[int | None, Query(ge=1)] = None,
    service_id: Annotated[int | None, Query(ge=1)] = None,
    owner_id: uuid.UUID | None = None, lifecycle: str | None = None,
    operational_position: str | None = None, assignee_id: uuid.UUID | None = None,
    responsible_id: uuid.UUID | None = None, status: str | None = None,
    outcome: str | None = None, converted: bool | None = None,
    sort: str | None = None, direction: Literal["asc", "desc"] = "desc",
) -> Response:
    filters = _report_filters(
        source_id=source_id, service_id=service_id, owner_id=owner_id,
        lifecycle=lifecycle, operational_position=operational_position,
        assignee_id=assignee_id, responsible_id=responsible_id, status=status,
        outcome=outcome, converted=converted,
    )
    try:
        data = _load_report(
            database_session, context, report=report, date_from=date_from,
            date_to=date_to, scope=scope, filters=filters, page=1,
            size=EXPORT_ROW_LIMIT + 1, sort=sort, direction=direction,
        )
        content = build_report_workbook(data)
    except Exception as exception:
        _raise_reporting_error(exception)
        raise
    filename = f"{report.value}-{data.context.date_range.date_from}-{data.context.date_range.date_to}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )
