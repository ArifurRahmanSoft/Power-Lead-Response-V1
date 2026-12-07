import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.follow_up_create_operation import FollowUpCreateOperation
from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead import Lead
from app.models.lead_task import LeadTask
from app.models.membership import TenantMembership
from app.models.service import Service
from app.models.user import User
from app.schemas.follow_up import FollowUpListView
from app.schemas.lead_task import LeadTaskStatus


OPEN_STATUSES = (LeadTaskStatus.PENDING.value, LeadTaskStatus.IN_PROGRESS.value)


@dataclass(frozen=True)
class FollowUpPage:
    items: list[dict[str, Any]]
    total: int


def _visibility_conditions(
    *, current_user_id: uuid.UUID, team_scope: bool
) -> list[Any]:
    if team_scope:
        return []
    # A task assigned to the caller grants only the compact Lead context
    # returned by this projection; it does not change Lead ownership.
    return [
        or_(
            LeadTask.assigned_user_id == current_user_id,
            Lead.assigned_user_id == current_user_id,
        )
    ]


def _base_projection() -> tuple[Any, Any, Any]:
    assigned_user = aliased(User)
    creator = aliased(User)
    outcome_performer = aliased(User)
    statement = (
        select(
            LeadTask,
            Lead.tracking_id.label("tracking_id"),
            Lead.first_name.label("first_name"),
            Lead.last_name.label("last_name"),
            Lead.phone.label("phone"),
            Lead.whatsapp_number.label("whatsapp_number"),
            Lead.email.label("email"),
            Lead.status.label("lead_status"),
            Lead.deleted_at.label("lead_deleted_at"),
            Lead.assigned_user_id.label("lead_assigned_user_id"),
            Lead.service_interest_id.label("service_interest_id"),
            assigned_user.name.label("assigned_user_label"),
            creator.name.label("created_by_label"),
            Service.service_name.label("service_interest_label"),
            FollowUpOutcome,
            outcome_performer.name.label("outcome_performer_label"),
        )
        .join(Lead, Lead.id == LeadTask.lead_id)
        .join(assigned_user, assigned_user.id == LeadTask.assigned_user_id)
        .join(creator, creator.id == LeadTask.created_by)
        .outerjoin(
            Service,
            (Service.tenant_id == LeadTask.tenant_id)
            & (Service.oid == Lead.service_interest_id),
        )
        .outerjoin(FollowUpOutcome, FollowUpOutcome.task_id == LeadTask.id)
        .outerjoin(outcome_performer, outcome_performer.id == FollowUpOutcome.performed_by)
    )
    return statement, assigned_user, creator


def _row_dict(row: Any) -> dict[str, Any]:
    return {
        "task": row.LeadTask,
        "tracking_id": row.tracking_id,
        "first_name": row.first_name,
        "last_name": row.last_name,
        "phone": row.phone,
        "whatsapp_number": row.whatsapp_number,
        "email": row.email,
        "lead_status": row.lead_status,
        "lead_deleted_at": row.lead_deleted_at,
        "lead_assigned_user_id": row.lead_assigned_user_id,
        "service_interest_id": row.service_interest_id,
        "assigned_user_label": row.assigned_user_label,
        "created_by_label": row.created_by_label,
        "service_interest_label": row.service_interest_label,
        "outcome": row.FollowUpOutcome,
        "outcome_performer_label": row.outcome_performer_label,
    }


def list_follow_ups(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    view: FollowUpListView,
    assignee_id: uuid.UUID | None,
    contact_method: str | None,
    priority: str | None,
    search: str | None,
    today_start_utc: datetime | None,
    tomorrow_start_utc: datetime | None,
    now_utc: datetime,
    page: int,
    size: int,
) -> FollowUpPage:
    conditions: list[Any] = [
        LeadTask.tenant_id == tenant_id,
        Lead.tenant_id == tenant_id,
        LeadTask.task_type == "follow_up",
        *_visibility_conditions(current_user_id=current_user_id, team_scope=team_scope),
    ]
    if view == FollowUpListView.ALL_PENDING:
        conditions.append(LeadTask.status.in_(OPEN_STATUSES))
    elif view == FollowUpListView.TODAY:
        conditions.extend(
            (
                LeadTask.status.in_(OPEN_STATUSES),
                LeadTask.due_at >= today_start_utc,
                LeadTask.due_at < tomorrow_start_utc,
            )
        )
    elif view == FollowUpListView.OVERDUE:
        conditions.extend(
            (LeadTask.status.in_(OPEN_STATUSES), LeadTask.due_at < now_utc)
        )
    elif view == FollowUpListView.UPCOMING:
        conditions.extend(
            (
                LeadTask.status.in_(OPEN_STATUSES),
                LeadTask.due_at >= tomorrow_start_utc,
            )
        )
    elif view == FollowUpListView.COMPLETED:
        conditions.append(LeadTask.status == LeadTaskStatus.COMPLETED.value)
    else:
        conditions.append(LeadTask.status == LeadTaskStatus.CANCELLED.value)

    if assignee_id is not None:
        conditions.append(LeadTask.assigned_user_id == assignee_id)
    if contact_method is not None:
        conditions.append(LeadTask.contact_method == contact_method)
    if priority is not None:
        conditions.append(LeadTask.priority == priority)
    if search and search.strip():
        term = f"%{search.strip()}%"
        full_name = Lead.first_name + " " + Lead.last_name
        conditions.append(
            or_(
                Lead.tracking_id.ilike(term),
                Lead.first_name.ilike(term),
                Lead.last_name.ilike(term),
                full_name.ilike(term),
                Lead.email.ilike(term),
                Lead.phone.ilike(term),
                Lead.whatsapp_number.ilike(term),
            )
        )

    projection, _, _ = _base_projection()
    base = projection.where(*conditions)
    total = database_session.scalar(
        select(func.count()).select_from(base.subquery())
    ) or 0
    if view == FollowUpListView.COMPLETED:
        ordering = (LeadTask.completed_at.desc(), LeadTask.id.desc())
    elif view == FollowUpListView.CANCELLED:
        ordering = (LeadTask.cancelled_at.desc(), LeadTask.id.desc())
    else:
        ordering = (LeadTask.due_at.asc(), LeadTask.id.asc())
    rows = database_session.execute(
        base.order_by(*ordering).offset((page - 1) * size).limit(size)
    ).all()
    return FollowUpPage(items=[_row_dict(row) for row in rows], total=total)


def get_follow_up_projection(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    task_id: uuid.UUID,
) -> dict[str, Any] | None:
    projection, _, _ = _base_projection()
    row = database_session.execute(
        projection.where(
            LeadTask.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            LeadTask.id == task_id,
            LeadTask.task_type == "follow_up",
            *_visibility_conditions(
                current_user_id=current_user_id, team_scope=team_scope
            ),
        )
    ).one_or_none()
    return _row_dict(row) if row is not None else None


def list_eligible_follow_up_leads(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    search: str | None,
    page: int,
    size: int,
) -> FollowUpPage:
    pending_count = (
        select(func.count(LeadTask.id))
        .where(
            LeadTask.tenant_id == tenant_id,
            LeadTask.lead_id == Lead.id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_STATUSES),
        )
        .correlate(Lead)
        .scalar_subquery()
    )
    next_due = (
        select(func.min(LeadTask.due_at))
        .where(
            LeadTask.tenant_id == tenant_id,
            LeadTask.lead_id == Lead.id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_STATUSES),
        )
        .correlate(Lead)
        .scalar_subquery()
    )
    conditions: list[Any] = [
        Lead.tenant_id == tenant_id,
        Lead.deleted_at.is_(None),
        Lead.status.in_(("new", "qualified", "contacted", "engaged")),
    ]
    if not team_scope:
        conditions.append(Lead.assigned_user_id == current_user_id)
    if search and search.strip():
        cleaned = search.strip()
        term = f"%{cleaned}%"
        full_name = Lead.first_name + " " + Lead.last_name
        searchable_phone = Lead.phone
        searchable_whatsapp = Lead.whatsapp_number
        digit_term = "".join(character for character in cleaned if character.isdigit())
        choices: list[Any] = [
            Lead.first_name.ilike(term),
            Lead.last_name.ilike(term),
            full_name.ilike(term),
            Lead.tracking_id.ilike(term),
            Lead.email.ilike(term),
            Lead.phone.ilike(term),
            Lead.whatsapp_number.ilike(term),
        ]
        if digit_term:
            for character in ("+", " ", "-", "(", ")", "."):
                searchable_phone = func.replace(searchable_phone, character, "")
                searchable_whatsapp = func.replace(searchable_whatsapp, character, "")
            choices.extend(
                (
                    searchable_phone.contains(digit_term),
                    searchable_whatsapp.contains(digit_term),
                )
            )
        conditions.append(or_(*choices))

    statement = (
        select(
            Lead.id,
            Lead.tracking_id,
            Lead.first_name,
            Lead.last_name,
            Lead.phone,
            Lead.whatsapp_number,
            Lead.email,
            Lead.status.label("lead_status"),
            Service.service_name.label("service_interest_label"),
            pending_count.label("pending_follow_up_count"),
            next_due.label("next_pending_due_at"),
        )
        .outerjoin(
            Service,
            (Service.tenant_id == Lead.tenant_id)
            & (Service.oid == Lead.service_interest_id),
        )
        .where(*conditions)
    )
    total = database_session.scalar(
        select(func.count(Lead.id)).where(*conditions)
    ) or 0
    rows = database_session.execute(
        statement.order_by(Lead.created_at.desc(), Lead.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).mappings().all()
    return FollowUpPage(items=[dict(row) for row in rows], total=total)


def list_follow_up_assignees(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    can_assign_others: bool,
) -> list[dict[str, Any]]:
    conditions: list[Any] = [
        TenantMembership.tenant_id == tenant_id,
        TenantMembership.is_active.is_(True),
        TenantMembership.revoked_at.is_(None),
        User.is_active.is_(True),
    ]
    if not can_assign_others:
        conditions.append(User.id == current_user_id)
    rows = database_session.execute(
        select(User.id, User.name.label("label"))
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(*conditions)
        .order_by(func.lower(User.name), User.id)
    ).mappings().all()
    return [dict(row) for row in rows]


def get_follow_up_operation(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    idempotency_key: str,
) -> FollowUpCreateOperation | None:
    return database_session.scalar(
        select(FollowUpCreateOperation).where(
            FollowUpCreateOperation.tenant_id == tenant_id,
            FollowUpCreateOperation.idempotency_key == idempotency_key,
        )
    )


def get_follow_up_outcome_by_key(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    idempotency_key: str,
) -> FollowUpOutcome | None:
    return database_session.scalar(
        select(FollowUpOutcome).where(
            FollowUpOutcome.tenant_id == tenant_id,
            FollowUpOutcome.idempotency_key == idempotency_key,
        )
    )


def get_follow_up_outcome_by_task(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
) -> FollowUpOutcome | None:
    return database_session.scalar(
        select(FollowUpOutcome).where(
            FollowUpOutcome.tenant_id == tenant_id,
            FollowUpOutcome.task_id == task_id,
        )
    )


def count_pending_follow_ups(
    database_session: Session, *, tenant_id: uuid.UUID, lead_id: uuid.UUID
) -> int:
    return int(
        database_session.scalar(
            select(func.count(LeadTask.id)).where(
                LeadTask.tenant_id == tenant_id,
                LeadTask.lead_id == lead_id,
                LeadTask.task_type == "follow_up",
                LeadTask.status.in_(OPEN_STATUSES),
            )
        )
        or 0
    )
