from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.scheduling_timezone import list_supported_timezones
from app.core.security import WorkspaceContext
from app.models.tenant import Tenant
from app.repositories.workspace_repository import add_authorization_audit, lock_tenant


class WorkspaceSettingsConflictError(Exception):
    pass


def set_clinic_intake_enabled(
    database_session: Session,
    context: WorkspaceContext,
    *,
    enabled: bool,
) -> bool:
    context.tenant.clinic_intake_enabled = enabled
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="workspace.clinic_intake.updated",
        target_membership_id=context.membership.id,
        details={"enabled": enabled},
    )
    database_session.commit()
    database_session.refresh(context.tenant)
    return context.tenant.clinic_intake_enabled


def update_clinic_timezone(
    database_session: Session,
    context: WorkspaceContext,
    *,
    timezone_name: str | None,
    row_version: int,
) -> Tenant:
    tenant = lock_tenant(database_session, context.tenant.id)
    if tenant is None or tenant.settings_row_version != row_version:
        raise WorkspaceSettingsConflictError
    previous = tenant.clinic_timezone
    if previous != timezone_name:
        tenant.clinic_timezone = timezone_name
        tenant.settings_row_version += 1
        add_authorization_audit(
            database_session,
            tenant_id=tenant.id,
            actor_user_id=context.user.id,
            action="workspace.clinic_timezone.updated",
            target_membership_id=context.membership.id,
            details={
                "previous_timezone": previous,
                "new_timezone": timezone_name,
                "previous_row_version": row_version,
                "new_row_version": tenant.settings_row_version,
                "changed_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    database_session.commit()
    database_session.refresh(tenant)
    return tenant


def get_timezone_options(
    *,
    page: int,
    size: int,
    search: str | None,
) -> tuple[list[str], int]:
    timezones = list_supported_timezones(search=search)
    start = (page - 1) * size
    return timezones[start : start + size], len(timezones)
