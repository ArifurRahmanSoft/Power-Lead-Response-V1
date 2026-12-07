import uuid

from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext
from app.repositories.booking_repository import get_workspace_booking
from app.repositories.patient_repository import (
    PatientPageRecord,
    get_patient,
    list_patient_provenance,
    list_patients,
)
from app.schemas.patient import (
    PatientConversionProvenance,
    PatientDetailData,
    PatientListItem,
    PatientOriginSummary,
    PatientOriginType,
)


class PatientNotFoundError(Exception):
    pass


class PatientPermissionError(Exception):
    pass


class PatientBookingNotFoundError(Exception):
    pass


def _team_scope(context: WorkspaceContext) -> bool:
    return PermissionKey.LEADS_ASSIGN.value in context.permissions


def _assigned_scope(context: WorkspaceContext) -> uuid.UUID | None:
    return None if _team_scope(context) else context.user.id


def _origin(record: dict) -> PatientOriginSummary:
    customer = record["customer"]
    lead_count = record["source_lead_count"]
    if lead_count:
        origin_type = (
            PatientOriginType.MIXED
            if customer.source_type == "direct"
            else PatientOriginType.LEAD
        )
    elif customer.source_type == "direct":
        origin_type = PatientOriginType.DIRECT
    else:
        origin_type = PatientOriginType.UNKNOWN
    return PatientOriginSummary(
        type=origin_type,
        source_lead_count=lead_count,
        attendance_based_conversion_count=record["attendance_conversion_count"],
        latest_converted_at=record["latest_converted_at"],
    )


def _patient_item(record: dict) -> PatientListItem:
    customer = record["customer"]
    return PatientListItem(
        id=customer.id,
        display_identifier=str(customer.id),
        first_name=customer.first_name,
        last_name=customer.last_name,
        name=" ".join(part for part in (customer.first_name, customer.last_name) if part),
        email=customer.email,
        phone=customer.phone,
        whatsapp_number=customer.whatsapp_number,
        created_at=customer.created_at,
        origin=_origin(record),
    )


def get_patients(
    database_session: Session,
    context: WorkspaceContext,
    *,
    search: str | None,
    page: int,
    size: int,
) -> tuple[list[PatientListItem], int]:
    result = list_patients(
        database_session,
        tenant_id=context.tenant.id,
        assigned_scope_user_id=_assigned_scope(context),
        search=search,
        page=page,
        size=size,
    )
    return [_patient_item(record) for record in result.items], result.total


def get_patient_detail(
    database_session: Session,
    context: WorkspaceContext,
    patient_id: uuid.UUID,
) -> PatientDetailData:
    record = get_patient(
        database_session,
        tenant_id=context.tenant.id,
        patient_id=patient_id,
        assigned_scope_user_id=_assigned_scope(context),
    )
    if record is None:
        raise PatientNotFoundError
    item = _patient_item(record)
    provenance = []
    for source in list_patient_provenance(
        database_session,
        tenant_id=context.tenant.id,
        patient_id=patient_id,
        assigned_scope_user_id=_assigned_scope(context),
    ):
        conversion = source["conversion"]
        provenance.append(
            PatientConversionProvenance(
                conversion_id=conversion.id,
                source_lead_id=conversion.lead_id,
                source_lead_tracking_id=source["source_lead_tracking_id"],
                source_lead_label=source["source_lead_label"],
                source_booking_id=conversion.source_booking_id,
                booking_service_id=conversion.booking_service_id,
                booking_service_label=conversion.booking_service_label,
                attended_at=conversion.attended_at,
                converted_at=conversion.converted_at,
                converted_by=conversion.converted_by,
                duplicate_resolution=conversion.duplicate_resolution,
            )
        )
    return PatientDetailData(
        **item.model_dump(),
        row_version=record["customer"].row_version,
        provenance=provenance,
    )


def get_patient_candidates(
    database_session: Session,
    context: WorkspaceContext,
    booking_id: uuid.UUID,
    *,
    search: str | None,
    page: int,
    size: int,
) -> tuple[list[PatientListItem], int]:
    if PermissionKey.CUSTOMERS_VIEW.value not in context.permissions:
        raise PatientPermissionError
    record = get_workspace_booking(
        database_session,
        tenant_id=context.tenant.id,
        current_user_id=context.user.id,
        team_scope=_team_scope(context),
        booking_id=booking_id,
    )
    if record is None:
        raise PatientBookingNotFoundError
    actor_allowed = (
        PermissionKey.CUSTOMERS_CONVERT.value in context.permissions
        or (
            record["lead_assigned_user_id"] == context.user.id
            and PermissionKey.LEADS_UPDATE.value in context.permissions
        )
    )
    if not actor_allowed:
        raise PatientPermissionError
    return get_patients(
        database_session, context, search=search, page=page, size=size
    )

