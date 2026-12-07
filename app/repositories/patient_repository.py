import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from app.models.customer import Customer, LeadConversion
from app.models.lead import Lead


@dataclass(frozen=True)
class PatientPageRecord:
    items: list[dict[str, Any]]
    total: int


def _customer_visible_to(user_id: uuid.UUID) -> Any:
    converted_assigned = exists(
        select(LeadConversion.id)
        .join(Lead, Lead.id == LeadConversion.lead_id)
        .where(
            LeadConversion.customer_id == Customer.id,
            LeadConversion.tenant_id == Customer.tenant_id,
            Lead.tenant_id == Customer.tenant_id,
            Lead.assigned_user_id == user_id,
        )
    )
    return or_(Customer.assigned_user_id == user_id, converted_assigned)


def _conversion_scope_conditions(
    *, tenant_id: uuid.UUID, assigned_scope_user_id: uuid.UUID | None
) -> list[Any]:
    conditions: list[Any] = [
        LeadConversion.tenant_id == tenant_id,
        LeadConversion.customer_id == Customer.id,
    ]
    if assigned_scope_user_id is not None:
        conditions.extend(
            (
                Lead.id == LeadConversion.lead_id,
                Lead.tenant_id == tenant_id,
                Lead.assigned_user_id == assigned_scope_user_id,
            )
        )
    return conditions


def _patient_projection(
    *, tenant_id: uuid.UUID, assigned_scope_user_id: uuid.UUID | None
) -> Any:
    scope_conditions = _conversion_scope_conditions(
        tenant_id=tenant_id, assigned_scope_user_id=assigned_scope_user_id
    )
    lead_count = (
        select(func.count(LeadConversion.id))
        .select_from(LeadConversion)
        .outerjoin(Lead, Lead.id == LeadConversion.lead_id)
        .where(*scope_conditions)
        .correlate(Customer)
        .scalar_subquery()
    )
    attendance_count = (
        select(func.count(LeadConversion.id))
        .select_from(LeadConversion)
        .outerjoin(Lead, Lead.id == LeadConversion.lead_id)
        .where(*scope_conditions, LeadConversion.source_booking_id.is_not(None))
        .correlate(Customer)
        .scalar_subquery()
    )
    latest_converted_at = (
        select(func.max(LeadConversion.converted_at))
        .select_from(LeadConversion)
        .outerjoin(Lead, Lead.id == LeadConversion.lead_id)
        .where(*scope_conditions)
        .correlate(Customer)
        .scalar_subquery()
    )
    return select(
        Customer,
        lead_count.label("source_lead_count"),
        attendance_count.label("attendance_conversion_count"),
        latest_converted_at.label("latest_converted_at"),
    )


def _row_dict(row: Any) -> dict[str, Any]:
    return {
        "customer": row.Customer,
        "source_lead_count": row.source_lead_count or 0,
        "attendance_conversion_count": row.attendance_conversion_count or 0,
        "latest_converted_at": row.latest_converted_at,
    }


def list_patients(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    assigned_scope_user_id: uuid.UUID | None,
    search: str | None,
    page: int,
    size: int,
) -> PatientPageRecord:
    conditions: list[Any] = [Customer.tenant_id == tenant_id]
    if assigned_scope_user_id is not None:
        conditions.append(_customer_visible_to(assigned_scope_user_id))
    if search and search.strip():
        pattern = f"%{search.strip().lower()}%"
        full_name = func.lower(Customer.first_name + " " + Customer.last_name)
        conditions.append(
            or_(
                func.lower(Customer.first_name).like(pattern),
                func.lower(Customer.last_name).like(pattern),
                full_name.like(pattern),
                func.lower(func.coalesce(Customer.email, "")).like(pattern),
                func.lower(func.coalesce(Customer.phone, "")).like(pattern),
                func.lower(func.coalesce(Customer.whatsapp_number, "")).like(pattern),
                cast(Customer.id, String).like(pattern),
            )
        )
    projection = _patient_projection(
        tenant_id=tenant_id, assigned_scope_user_id=assigned_scope_user_id
    ).where(*conditions)
    total = database_session.scalar(
        select(func.count()).select_from(projection.subquery())
    ) or 0
    rows = database_session.execute(
        projection.order_by(Customer.created_at.desc(), Customer.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    return PatientPageRecord([_row_dict(row) for row in rows], total)


def get_patient(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    patient_id: uuid.UUID,
    assigned_scope_user_id: uuid.UUID | None,
) -> dict[str, Any] | None:
    conditions: list[Any] = [
        Customer.tenant_id == tenant_id,
        Customer.id == patient_id,
    ]
    if assigned_scope_user_id is not None:
        conditions.append(_customer_visible_to(assigned_scope_user_id))
    row = database_session.execute(
        _patient_projection(
            tenant_id=tenant_id, assigned_scope_user_id=assigned_scope_user_id
        ).where(*conditions)
    ).one_or_none()
    return _row_dict(row) if row is not None else None


def list_patient_provenance(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    patient_id: uuid.UUID,
    assigned_scope_user_id: uuid.UUID | None,
) -> list[dict[str, Any]]:
    conditions: list[Any] = [
        LeadConversion.tenant_id == tenant_id,
        LeadConversion.customer_id == patient_id,
        Lead.tenant_id == tenant_id,
    ]
    if assigned_scope_user_id is not None:
        conditions.append(Lead.assigned_user_id == assigned_scope_user_id)
    rows = database_session.execute(
        select(
            LeadConversion,
            Lead.tracking_id.label("source_lead_tracking_id"),
            Lead.first_name.label("source_first_name"),
            Lead.last_name.label("source_last_name"),
        )
        .join(Lead, Lead.id == LeadConversion.lead_id)
        .where(*conditions)
        .order_by(LeadConversion.converted_at.desc(), LeadConversion.id.desc())
    ).all()
    return [
        {
            "conversion": row.LeadConversion,
            "source_lead_tracking_id": row.source_lead_tracking_id,
            "source_lead_label": " ".join(
                part for part in (row.source_first_name, row.source_last_name) if part
            ),
        }
        for row in rows
    ]

