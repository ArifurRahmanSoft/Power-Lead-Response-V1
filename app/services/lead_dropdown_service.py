from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.security import WorkspaceContext
from app.models.lead_dropdown import LeadDropdownOption
from app.models.service import Service
from app.repositories.lead_dropdown_repository import (
    list_active_lead_dropdowns,
    list_active_service_interests,
)


@dataclass(frozen=True)
class LeadDropdownOptions:
    groups: dict[str, list[LeadDropdownOption]]
    service_interest: list[Service]


def get_lead_dropdown_options(
    database_session: Session,
    context: WorkspaceContext,
) -> LeadDropdownOptions:
    return LeadDropdownOptions(
        groups=list_active_lead_dropdowns(database_session),
        service_interest=list_active_service_interests(
            database_session,
            context.tenant.id,
        ),
    )
