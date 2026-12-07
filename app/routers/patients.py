import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext, require_permission
from app.schemas.patient import (
    PatientDetailResponse,
    PatientListResponse,
    PatientPage,
)
from app.services.patient_service import (
    PatientNotFoundError,
    get_patient_detail,
    get_patients,
)


router = APIRouter()


@router.get("", response_model=PatientListResponse)
def list_patients_route(
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.CUSTOMERS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=255)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PatientListResponse:
    items, total = get_patients(
        database_session, context, search=search, page=page, size=size
    )
    return PatientListResponse(
        data=PatientPage(items=items, page=page, size=size, total=total)
    )


@router.get("/{patient_id}", response_model=PatientDetailResponse)
def patient_detail_route(
    patient_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext, Depends(require_permission(PermissionKey.CUSTOMERS_VIEW))
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> PatientDetailResponse:
    try:
        data = get_patient_detail(database_session, context, patient_id)
    except PatientNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Patient not found") from exception
    return PatientDetailResponse(data=data)

