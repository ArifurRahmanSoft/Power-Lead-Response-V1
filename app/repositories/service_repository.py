import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.models.service import Service


@dataclass(frozen=True)
class ServicePage:
    items: list[Service]
    total: int


def list_services(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    page: int,
    size: int,
    search: str | None,
    status: str | None,
) -> ServicePage:
    conditions: list[Any] = [
        Service.tenant_id == tenant_id,
        Service.deleted_at.is_(None),
    ]
    if search:
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(
                Service.service_name.ilike(pattern),
                Service.service_short_name.ilike(pattern),
            )
        )
    if status:
        conditions.append(Service.status == status)

    total = database_session.scalar(
        select(func.count(Service.oid)).where(*conditions)
    ) or 0
    items = list(
        database_session.scalars(
            select(Service)
            .where(*conditions)
            .order_by(Service.created_at.desc(), Service.oid.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
    )
    return ServicePage(items=items, total=total)


def get_service(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    oid: int,
    include_deleted: bool = False,
    for_update: bool = False,
) -> Service | None:
    statement = select(Service).where(
        Service.tenant_id == tenant_id,
        Service.oid == oid,
    )
    if not include_deleted:
        statement = statement.where(Service.deleted_at.is_(None))
    if for_update:
        statement = statement.with_for_update()
    return database_session.scalar(statement)


def conflicting_service_fields(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    service_name: str,
    service_short_name: str,
    exclude_oid: int | None = None,
) -> frozenset[str]:
    conditions = [
        Service.tenant_id == tenant_id,
        Service.deleted_at.is_(None),
    ]
    if exclude_oid is not None:
        conditions.append(Service.oid != exclude_oid)

    fields: set[str] = set()
    if database_session.scalar(
        select(Service.oid)
        .where(
            *conditions,
            func.lower(Service.service_name) == service_name.casefold(),
        )
        .limit(1)
    ) is not None:
        fields.add("service_name")
    if database_session.scalar(
        select(Service.oid)
        .where(
            *conditions,
            func.lower(Service.service_short_name)
            == service_short_name.casefold(),
        )
        .limit(1)
    ) is not None:
        fields.add("service_short_name")
    return frozenset(fields)


def update_service_versioned(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    oid: int,
    expected_version: int,
    values: dict[str, Any],
) -> bool:
    result = database_session.execute(
        update(Service)
        .where(
            Service.tenant_id == tenant_id,
            Service.oid == oid,
            Service.deleted_at.is_(None),
            Service.row_version == expected_version,
        )
        .values(**values, row_version=Service.row_version + 1)
        .returning(Service.oid)
    )
    return result.scalar_one_or_none() is not None
