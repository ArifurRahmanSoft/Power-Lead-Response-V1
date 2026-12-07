from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext, require_permission
from app.schemas.service import (
    ServiceCreateRequest,
    ServiceData,
    ServiceDeleteResponse,
    ServiceListData,
    ServiceListResponse,
    ServiceResponse,
    ServiceStatus,
    ServiceUpdateRequest,
)
from app.services.service_service import (
    DuplicateServiceFieldError,
    ServiceNotFoundError,
    ServiceVersionConflictError,
    create_service,
    delete_service,
    get_service_for_context,
    get_services,
    update_service,
)

router = APIRouter()


def _raise_service_error(exception: Exception) -> None:
    if isinstance(exception, ServiceNotFoundError):
        raise HTTPException(status_code=404, detail="Service not found") from exception
    if isinstance(exception, ServiceVersionConflictError):
        raise HTTPException(
            status_code=409,
            detail="Service was modified by another request",
        ) from exception
    if isinstance(exception, DuplicateServiceFieldError):
        errors = []
        if "service_name" in exception.fields:
            errors.append(
                {
                    "field": "service_name",
                    "message": "Service name already exists in this workspace",
                }
            )
        if "service_short_name" in exception.fields:
            errors.append(
                {
                    "field": "service_short_name",
                    "message": "Service short name already exists in this workspace",
                }
            )
        raise HTTPException(
            status_code=409,
            detail={"message": "Service already exists", "errors": errors},
        ) from exception
    raise exception


@router.post("", response_model=ServiceResponse, status_code=status.HTTP_201_CREATED)
def create_service_route(
    payload: ServiceCreateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.SERVICES_CREATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ServiceResponse:
    try:
        service = create_service(database_session, context, payload)
    except Exception as exception:
        _raise_service_error(exception)
        raise
    return ServiceResponse(
        message="Service created",
        data=ServiceData.model_validate(service),
    )


@router.get("", response_model=ServiceListResponse)
def list_services_route(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.SERVICES_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=150)] = None,
    status_filter: Annotated[ServiceStatus | None, Query(alias="status")] = None,
) -> ServiceListResponse:
    result = get_services(
        database_session,
        context,
        page=page,
        size=size,
        search=search,
        status=status_filter.value if status_filter else None,
    )
    return ServiceListResponse(
        data=ServiceListData(
            items=[ServiceData.model_validate(item) for item in result.items],
            page=page,
            size=size,
            total=result.total,
        )
    )


@router.get("/{oid}", response_model=ServiceResponse)
def get_service_route(
    oid: int,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.SERVICES_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ServiceResponse:
    try:
        service = get_service_for_context(database_session, context, oid)
    except Exception as exception:
        _raise_service_error(exception)
        raise
    return ServiceResponse(
        message="Service retrieved",
        data=ServiceData.model_validate(service),
    )


@router.patch("/{oid}", response_model=ServiceResponse)
def update_service_route(
    oid: int,
    payload: ServiceUpdateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.SERVICES_UPDATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ServiceResponse:
    try:
        service = update_service(database_session, context, oid, payload)
    except Exception as exception:
        _raise_service_error(exception)
        raise
    return ServiceResponse(
        message="Service updated",
        data=ServiceData.model_validate(service),
    )


@router.delete("/{oid}", response_model=ServiceDeleteResponse)
def delete_service_route(
    oid: int,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.SERVICES_DELETE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    row_version: Annotated[int, Query(ge=1)],
) -> ServiceDeleteResponse:
    try:
        delete_service(database_session, context, oid, row_version)
    except Exception as exception:
        _raise_service_error(exception)
        raise
    return ServiceDeleteResponse(message="Service deleted")
