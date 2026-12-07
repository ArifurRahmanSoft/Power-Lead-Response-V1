import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.lead_dropdown import LeadDropdownOption
from app.models.clinic_lead_create_operation import ClinicLeadCreateOperation
from app.models.membership import TenantMembership
from app.models.service import Service
from app.models.user import User
from app.repositories.lead_dropdown_repository import LOOKUP_MODELS


@dataclass(frozen=True)
class EligibleAssigneeRecord:
    id: uuid.UUID
    label: str


def get_lookup_option(
    database_session: Session,
    *,
    group: str,
    option_id: int,
    active_only: bool,
) -> LeadDropdownOption | None:
    model = LOOKUP_MODELS[group]
    statement = select(model).where(model.id == option_id)
    if active_only:
        statement = statement.where(model.is_active.is_(True))
    return database_session.scalar(statement)


def get_service_interest(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    service_id: int,
    active_only: bool,
) -> Service | None:
    statement = select(Service).where(
        Service.tenant_id == tenant_id,
        Service.oid == service_id,
    )
    if active_only:
        statement = statement.where(
            Service.status == "active",
            Service.deleted_at.is_(None),
        )
    return database_session.scalar(statement)


def list_eligible_assignees(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
) -> list[EligibleAssigneeRecord]:
    rows = database_session.execute(
        select(User.id, User.name)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.is_active.is_(True),
            TenantMembership.revoked_at.is_(None),
            User.is_active.is_(True),
        )
        .order_by(func.lower(User.name).asc(), User.id.asc())
    ).all()
    return [EligibleAssigneeRecord(id=row.id, label=row.name) for row in rows]


def get_clinic_create_operation(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    idempotency_key: str,
) -> ClinicLeadCreateOperation | None:
    return database_session.scalar(
        select(ClinicLeadCreateOperation).where(
            ClinicLeadCreateOperation.tenant_id == tenant_id,
            ClinicLeadCreateOperation.idempotency_key == idempotency_key,
        )
    )


def get_tenant_user_label(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
) -> str | None:
    return database_session.scalar(
        select(User.name)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.user_id == user_id,
        )
        .limit(1)
    )
