from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import WorkspaceContext
from app.models.service import Service
from app.repositories.service_repository import (
    ServicePage,
    conflicting_service_fields,
    get_service,
    list_services,
    update_service_versioned,
)
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.service import ServiceCreateRequest, ServiceUpdateRequest


class ServiceNotFoundError(Exception):
    pass


class ServiceVersionConflictError(Exception):
    pass


class DuplicateServiceFieldError(Exception):
    def __init__(self, fields: frozenset[str]) -> None:
        self.fields = fields
        super().__init__("Service name conflict")


def _raise_duplicate_if_present(
    database_session: Session,
    context: WorkspaceContext,
    *,
    service_name: str,
    service_short_name: str,
    exclude_oid: int | None = None,
) -> None:
    fields = conflicting_service_fields(
        database_session,
        tenant_id=context.tenant.id,
        service_name=service_name,
        service_short_name=service_short_name,
        exclude_oid=exclude_oid,
    )
    if fields:
        raise DuplicateServiceFieldError(fields)


def get_services(
    database_session: Session,
    context: WorkspaceContext,
    *,
    page: int,
    size: int,
    search: str | None,
    status: str | None,
) -> ServicePage:
    return list_services(
        database_session,
        tenant_id=context.tenant.id,
        page=page,
        size=size,
        search=search,
        status=status,
    )


def get_service_for_context(
    database_session: Session,
    context: WorkspaceContext,
    oid: int,
) -> Service:
    service = get_service(
        database_session,
        tenant_id=context.tenant.id,
        oid=oid,
    )
    if service is None:
        raise ServiceNotFoundError
    return service


def create_service(
    database_session: Session,
    context: WorkspaceContext,
    payload: ServiceCreateRequest,
) -> Service:
    _raise_duplicate_if_present(
        database_session,
        context,
        service_name=payload.service_name,
        service_short_name=payload.service_short_name,
    )
    service = Service(
        tenant_id=context.tenant.id,
        service_name=payload.service_name,
        service_short_name=payload.service_short_name,
        status=payload.status.value,
        created_by=context.user.id,
        updated_by=context.user.id,
    )
    database_session.add(service)
    try:
        database_session.flush()
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="service.created",
            target_membership_id=context.membership.id,
            details={
                "service_oid": service.oid,
                "service_name": service.service_name,
                "service_short_name": service.service_short_name,
                "status": service.status,
            },
        )
        database_session.commit()
    except IntegrityError as exception:
        database_session.rollback()
        fields = conflicting_service_fields(
            database_session,
            tenant_id=context.tenant.id,
            service_name=payload.service_name,
            service_short_name=payload.service_short_name,
        )
        if fields:
            raise DuplicateServiceFieldError(fields) from exception
        raise
    database_session.refresh(service)
    return service


def update_service(
    database_session: Session,
    context: WorkspaceContext,
    oid: int,
    payload: ServiceUpdateRequest,
) -> Service:
    service = get_service(
        database_session,
        tenant_id=context.tenant.id,
        oid=oid,
        for_update=True,
    )
    if service is None:
        raise ServiceNotFoundError
    if service.row_version != payload.row_version:
        raise ServiceVersionConflictError

    changes = payload.model_dump(exclude_unset=True, mode="python")
    expected_version = int(changes.pop("row_version"))
    if "status" in changes:
        changes["status"] = changes["status"].value
    requested_name = str(changes.get("service_name", service.service_name))
    requested_short_name = str(
        changes.get("service_short_name", service.service_short_name)
    )
    _raise_duplicate_if_present(
        database_session,
        context,
        service_name=requested_name,
        service_short_name=requested_short_name,
        exclude_oid=service.oid,
    )

    previous = {field: getattr(service, field) for field in changes}
    now = datetime.now(timezone.utc)
    values = {
        **changes,
        "updated_by": context.user.id,
        "updated_at": now,
    }
    try:
        if not update_service_versioned(
            database_session,
            tenant_id=context.tenant.id,
            oid=service.oid,
            expected_version=expected_version,
            values=values,
        ):
            database_session.rollback()
            raise ServiceVersionConflictError
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="service.updated",
            target_membership_id=context.membership.id,
            details={
                "service_oid": service.oid,
                "changes": {
                    field: {"previous": previous[field], "current": value}
                    for field, value in changes.items()
                },
            },
        )
        database_session.commit()
    except IntegrityError as exception:
        database_session.rollback()
        fields = conflicting_service_fields(
            database_session,
            tenant_id=context.tenant.id,
            service_name=requested_name,
            service_short_name=requested_short_name,
            exclude_oid=oid,
        )
        if fields:
            raise DuplicateServiceFieldError(fields) from exception
        raise
    updated = get_service(
        database_session,
        tenant_id=context.tenant.id,
        oid=oid,
    )
    if updated is None:
        raise ServiceNotFoundError
    return updated


def delete_service(
    database_session: Session,
    context: WorkspaceContext,
    oid: int,
    row_version: int,
) -> None:
    service = get_service(
        database_session,
        tenant_id=context.tenant.id,
        oid=oid,
        for_update=True,
    )
    if service is None:
        raise ServiceNotFoundError
    if service.row_version != row_version:
        raise ServiceVersionConflictError

    now = datetime.now(timezone.utc)
    if not update_service_versioned(
        database_session,
        tenant_id=context.tenant.id,
        oid=oid,
        expected_version=row_version,
        values={
            "deleted_at": now,
            "deleted_by": context.user.id,
            "updated_at": now,
            "updated_by": context.user.id,
        },
    ):
        database_session.rollback()
        raise ServiceVersionConflictError
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="service.deleted",
        target_membership_id=context.membership.id,
        details={
            "service_oid": service.oid,
            "service_name": service.service_name,
            "service_short_name": service.service_short_name,
            "previous_status": service.status,
        },
    )
    database_session.commit()
