"""Read model for Lead communication views.

A qualifying attempt is the current (not superseded by an amendment), manually
recorded initial contact, follow-up, or inbound reply activity. System/provider
activities, message-linked delivery records, and non-attempt states are excluded. Follow-up
outcomes are represented by their linked activity, so the task and activity are
never counted separately. Only the normalized explicit outcome ``connected``
counts as connected; missing and free-text legacy outcomes remain truthful but
do not imply success.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.service import Service
from app.models.user import User


ACTIVE_ACQUISITION_STATUSES = ("new", "qualified", "contacted", "engaged")
KNOWN_OUTCOMES = (
    "connected",
    "not_reached",
    "busy",
    "callback_requested",
    "invalid_contact",
    "not_interested",
    "other",
)
NON_ATTEMPT_OUTCOMES = ("queued", "processing", "failed", "unknown", "cancelled", "skipped")


@dataclass(frozen=True)
class CommunicationPage:
    items: list[dict[str, Any]]
    total: int


def normalized_outcome_expression(activity: Any = LeadActivity) -> Any:
    normalized = func.lower(func.trim(activity.outcome))
    return case(
        (or_(activity.outcome.is_(None), func.length(func.trim(activity.outcome)) == 0), "unspecified"),
        (normalized.in_(KNOWN_OUTCOMES), normalized),
        else_="other",
    )


def qualifying_activity_conditions(activity: Any = LeadActivity) -> list[Any]:
    normalized = func.lower(func.trim(activity.outcome))
    amendment = aliased(LeadActivity)
    superseding_amendment_exists = (
        select(amendment.id)
        .where(
            amendment.tenant_id == activity.tenant_id,
            amendment.lead_id == activity.lead_id,
            amendment.related_activity_id == activity.id,
            amendment.is_amendment.is_(True),
            amendment.is_system.is_(False),
        )
        .exists()
    )
    return [
        activity.activity_type.in_(("initial_contact", "follow_up", "inbound_reply")),
        activity.direction.in_(("outbound", "inbound")),
        activity.is_system.is_(False),
        activity.provider_verified.is_(False),
        activity.outbound_message_id.is_(None),
        activity.sms_message_id.is_(None),
        activity.whatsapp_message_id.is_(None),
        or_(activity.outcome.is_(None), ~normalized.in_(NON_ATTEMPT_OUTCOMES)),
        ~superseding_amendment_exists,
    ]


def list_lead_communications(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    search: str | None,
    assigned_user_id: uuid.UUID | None,
    method: str | None,
    outcome: str | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
    page: int,
    size: int,
) -> CommunicationPage:
    canonical = normalized_outcome_expression()
    qualifying = select(
        LeadActivity.id.label("activity_id"),
        LeadActivity.lead_id,
        LeadActivity.occurred_at,
        LeadActivity.channel,
        LeadActivity.outcome,
        canonical.label("outcome_code"),
    ).where(
        LeadActivity.tenant_id == tenant_id,
        *qualifying_activity_conditions(),
    ).subquery()

    aggregates = select(
        qualifying.c.lead_id,
        func.count(qualifying.c.activity_id).label("total_attempts"),
        func.sum(case((qualifying.c.outcome_code == "connected", 1), else_=0)).label(
            "connected_count"
        ),
        func.min(qualifying.c.occurred_at).label("first_communication_at"),
        func.max(qualifying.c.occurred_at).label("latest_communication_at"),
    ).group_by(qualifying.c.lead_id).subquery()

    ranked = select(
        qualifying,
        func.row_number().over(
            partition_by=qualifying.c.lead_id,
            order_by=(qualifying.c.occurred_at.desc(), qualifying.c.activity_id.desc()),
        ).label("position"),
    ).subquery()

    owner = aliased(User)
    conditions: list[Any] = [
        Lead.tenant_id == tenant_id,
        Lead.deleted_at.is_(None),
        Lead.status.in_(ACTIVE_ACQUISITION_STATUSES),
        ranked.c.position == 1,
    ]
    if not team_scope:
        conditions.append(Lead.assigned_user_id == current_user_id)
    if assigned_user_id is not None:
        conditions.append(Lead.assigned_user_id == assigned_user_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        conditions.append(
            or_(
                Lead.tracking_id.ilike(term),
                Lead.first_name.ilike(term),
                Lead.last_name.ilike(term),
                (Lead.first_name + " " + Lead.last_name).ilike(term),
                Lead.email.ilike(term),
                Lead.phone.ilike(term),
                Lead.whatsapp_number.ilike(term),
            )
        )

    matching_event = select(qualifying.c.activity_id).where(
        qualifying.c.lead_id == Lead.id
    )
    if method is not None:
        matching_event = matching_event.where(qualifying.c.channel == method)
    if outcome is not None:
        matching_event = matching_event.where(qualifying.c.outcome_code == outcome)
    if occurred_from is not None:
        matching_event = matching_event.where(qualifying.c.occurred_at >= occurred_from)
    if occurred_to is not None:
        matching_event = matching_event.where(qualifying.c.occurred_at < occurred_to)
    if any(value is not None for value in (method, outcome, occurred_from, occurred_to)):
        conditions.append(matching_event.exists())

    statement = (
        select(
            Lead.id.label("lead_id"),
            Lead.tracking_id,
            Lead.first_name,
            Lead.last_name,
            Lead.phone,
            Lead.whatsapp_number,
            Lead.email,
            Lead.assigned_user_id,
            owner.name.label("owner_label"),
            Lead.status.label("lifecycle_status"),
            Service.service_name.label("service_interest_label"),
            aggregates.c.total_attempts,
            aggregates.c.connected_count,
            aggregates.c.first_communication_at,
            aggregates.c.latest_communication_at,
            ranked.c.channel.label("latest_method"),
            ranked.c.outcome.label("latest_outcome"),
        )
        .join(aggregates, aggregates.c.lead_id == Lead.id)
        .join(ranked, ranked.c.lead_id == Lead.id)
        .outerjoin(owner, owner.id == Lead.assigned_user_id)
        .outerjoin(
            Service,
            (Service.tenant_id == Lead.tenant_id) & (Service.oid == Lead.service_interest_id),
        )
        .where(*conditions)
    )
    total = database_session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = database_session.execute(
        statement.order_by(
            aggregates.c.latest_communication_at.desc(), Lead.id.desc()
        ).offset((page - 1) * size).limit(size)
    ).mappings().all()
    return CommunicationPage(items=[dict(row) for row in rows], total=total)


def list_next_follow_ups(
    database_session: Session, *, tenant_id: uuid.UUID, lead_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    ranked = select(
        LeadTask.id,
        LeadTask.lead_id,
        LeadTask.due_at,
        LeadTask.status,
        LeadTask.contact_method,
        LeadTask.assigned_user_id,
        func.row_number().over(
            partition_by=LeadTask.lead_id,
            order_by=(LeadTask.due_at.asc(), LeadTask.id.asc()),
        ).label("position"),
    ).where(
        LeadTask.tenant_id == tenant_id,
        LeadTask.lead_id.in_(lead_ids),
        LeadTask.task_type == "follow_up",
        LeadTask.status.in_(("pending", "in_progress")),
    ).subquery()
    rows = database_session.execute(
        select(ranked, User.name.label("assigned_user_label"))
        .join(User, User.id == ranked.c.assigned_user_id)
        .where(ranked.c.position == 1)
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}


def list_next_bookings(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    now_utc: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    ranked = select(
        LeadBooking.id,
        LeadBooking.lead_id,
        LeadBooking.scheduled_at,
        LeadBooking.status,
        LeadBooking.responsible_user_id,
        func.row_number().over(
            partition_by=LeadBooking.lead_id,
            order_by=(LeadBooking.scheduled_at.asc(), LeadBooking.id.asc()),
        ).label("position"),
    ).where(
        LeadBooking.tenant_id == tenant_id,
        LeadBooking.lead_id.in_(lead_ids),
        LeadBooking.status.in_(("scheduled", "confirmed")),
        LeadBooking.scheduled_at >= now_utc,
    ).subquery()
    rows = database_session.execute(
        select(ranked, User.name.label("responsible_user_label"))
        .join(User, User.id == ranked.c.responsible_user_id)
        .where(ranked.c.position == 1)
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}


def list_communication_history(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    page: int,
    size: int,
) -> CommunicationPage:
    performer = aliased(User)
    conditions = [
        LeadActivity.tenant_id == tenant_id,
        LeadActivity.lead_id == lead_id,
        *qualifying_activity_conditions(),
    ]
    total = database_session.scalar(select(func.count(LeadActivity.id)).where(*conditions)) or 0
    rows = database_session.execute(
        select(
            LeadActivity,
            normalized_outcome_expression().label("outcome_code"),
            performer.name.label("performer_label"),
            FollowUpOutcome.id.label("follow_up_outcome_id"),
            FollowUpOutcome.task_id.label("follow_up_task_id"),
            FollowUpOutcome.next_task_id,
            FollowUpOutcome.booking_id,
        )
        .outerjoin(performer, performer.id == LeadActivity.performed_by)
        .outerjoin(
            FollowUpOutcome,
            (FollowUpOutcome.tenant_id == tenant_id)
            & (FollowUpOutcome.lead_id == lead_id)
            & or_(
                FollowUpOutcome.activity_id == LeadActivity.id,
                FollowUpOutcome.activity_id == LeadActivity.related_activity_id,
            ),
        )
        .where(*conditions)
        .order_by(LeadActivity.occurred_at.desc(), LeadActivity.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).mappings().all()
    return CommunicationPage(items=[dict(row) for row in rows], total=total)
