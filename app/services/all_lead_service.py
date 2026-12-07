from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.security import WorkspaceContext
from app.repositories.lead_repository import AllLeadRecord, list_all_leads
from app.schemas.lead import AllLeadFilterParams
from app.schemas.reporting import ReportingScope
from app.services.lead_operational_service import attach_lead_operational_summaries
from app.services.reporting_service import ReportingPermissionError, resolve_scope


class AllLeadScopePermissionError(Exception):
    pass


@dataclass(frozen=True)
class AllLeadPage:
    items: list[AllLeadRecord]
    total: int
    scope: ReportingScope
    calculated_at: datetime


def get_all_leads(
    database_session: Session,
    context: WorkspaceContext,
    *,
    page: int,
    size: int,
    filters: AllLeadFilterParams,
    requested_scope: ReportingScope | None,
) -> AllLeadPage:
    try:
        scope = resolve_scope(context, requested_scope)
    except ReportingPermissionError as exception:
        raise AllLeadScopePermissionError from exception
    now = datetime.now(timezone.utc)
    result = list_all_leads(
        database_session,
        tenant_id=context.tenant.id,
        page=page,
        size=size,
        filters=filters,
        assigned_scope_user_id=(
            None if scope == ReportingScope.TEAM else context.user.id
        ),
        now_utc=now,
    )
    leads = [record.lead for record in result.items]
    attach_lead_operational_summaries(
        database_session,
        context,
        leads,
        now_utc=now,
    )
    return AllLeadPage(
        items=result.items,
        total=result.total,
        scope=scope,
        calculated_at=now,
    )
