"""Database projection for the read-only Lead operational summary."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.customer import LeadConversion
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.user import User
from app.repositories.lead_communication_repository import (
    normalized_outcome_expression,
    qualifying_activity_conditions,
)


OPEN_TASK_STATUSES = ("pending", "in_progress")
ACTIVE_BOOKING_STATUSES = ("scheduled", "confirmed")


def _conversion_exists(lead: Any = Lead) -> Any:
    return (
        select(LeadConversion.id)
        .where(
            LeadConversion.tenant_id == lead.tenant_id,
            LeadConversion.lead_id == lead.id,
        )
        .exists()
    )


def _genuine_attendance_conditions(booking: Any = LeadBooking) -> list[Any]:
    return [
        booking.status == "attended",
        booking.attended_at.is_not(None),
        booking.attended_by.is_not(None),
        booking.attendance_recorded_at.is_not(None),
    ]


def operational_position_expression(now_utc: datetime, lead: Any = Lead) -> Any:
    conversion_exists = _conversion_exists(lead)
    attended_exists = (
        select(LeadBooking.id)
        .where(
            LeadBooking.tenant_id == lead.tenant_id,
            LeadBooking.lead_id == lead.id,
            *_genuine_attendance_conditions(),
        )
        .exists()
    )
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    unresolved_past_exists = (
        select(LeadBooking.id)
        .where(
            LeadBooking.tenant_id == lead.tenant_id,
            LeadBooking.lead_id == lead.id,
            LeadBooking.status.in_(ACTIVE_BOOKING_STATUSES),
            effective_end < now_utc,
        )
        .exists()
    )
    active_booking_exists = (
        select(LeadBooking.id)
        .where(
            LeadBooking.tenant_id == lead.tenant_id,
            LeadBooking.lead_id == lead.id,
            LeadBooking.status.in_(ACTIVE_BOOKING_STATUSES),
        )
        .exists()
    )
    overdue_follow_up_exists = (
        select(LeadTask.id)
        .where(
            LeadTask.tenant_id == lead.tenant_id,
            LeadTask.lead_id == lead.id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_TASK_STATUSES),
            LeadTask.due_at < now_utc,
        )
        .exists()
    )
    pending_follow_up_exists = (
        select(LeadTask.id)
        .where(
            LeadTask.tenant_id == lead.tenant_id,
            LeadTask.lead_id == lead.id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_TASK_STATUSES),
        )
        .exists()
    )
    communication_exists = (
        select(LeadActivity.id)
        .where(
            LeadActivity.tenant_id == lead.tenant_id,
            LeadActivity.lead_id == lead.id,
            *qualifying_activity_conditions(),
        )
        .exists()
    )
    return case(
        (conversion_exists, "patient"),
        (lead.deleted_at.is_not(None), "archived"),
        (lead.status == "disqualified", "closed"),
        (attended_exists & ~conversion_exists, "attended_conversion_pending"),
        (unresolved_past_exists, "attendance_pending"),
        (active_booking_exists, "booked"),
        (overdue_follow_up_exists, "follow_up_overdue"),
        (pending_follow_up_exists, "follow_up_scheduled"),
        (communication_exists, "needs_next_action"),
        else_="new_contact_pending",
    )


def overdue_follow_up_exists_expression(now_utc: datetime, lead: Any = Lead) -> Any:
    return (
        select(LeadTask.id)
        .where(
            LeadTask.tenant_id == lead.tenant_id,
            LeadTask.lead_id == lead.id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_TASK_STATUSES),
            LeadTask.due_at < now_utc,
        )
        .exists()
    )


def get_conversions(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    rows = database_session.execute(
        select(
            LeadConversion.lead_id,
            LeadConversion.id.label("conversion_id"),
            LeadConversion.customer_id,
            LeadConversion.converted_at,
        ).where(
            LeadConversion.tenant_id == tenant_id,
            LeadConversion.lead_id.in_(lead_ids),
        )
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}


def get_follow_up_facts(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    now_utc: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    aggregates = select(
        LeadTask.lead_id,
        func.count(LeadTask.id).label("pending_count"),
        func.sum(case((LeadTask.due_at < now_utc, 1), else_=0)).label(
            "overdue_count"
        ),
    ).where(
        LeadTask.tenant_id == tenant_id,
        LeadTask.lead_id.in_(lead_ids),
        LeadTask.task_type == "follow_up",
        LeadTask.status.in_(OPEN_TASK_STATUSES),
    ).group_by(LeadTask.lead_id).subquery()
    ranked = select(
        LeadTask.id,
        LeadTask.lead_id,
        LeadTask.due_at,
        LeadTask.timezone,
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
        LeadTask.status.in_(OPEN_TASK_STATUSES),
    ).subquery()
    rows = database_session.execute(
        select(
            aggregates,
            ranked,
            User.name.label("assigned_user_label"),
        )
        .join(ranked, ranked.c.lead_id == aggregates.c.lead_id)
        .join(User, User.id == ranked.c.assigned_user_id)
        .where(ranked.c.position == 1)
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}


def get_booking_counts(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    now_utc: datetime,
) -> dict[uuid.UUID, int]:
    if not lead_ids:
        return {}
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    rows = database_session.execute(
        select(
            LeadBooking.lead_id,
            func.count(LeadBooking.id).label("unresolved_past_count"),
        )
        .where(
            LeadBooking.tenant_id == tenant_id,
            LeadBooking.lead_id.in_(lead_ids),
            LeadBooking.status.in_(ACTIVE_BOOKING_STATUSES),
            effective_end < now_utc,
        )
        .group_by(LeadBooking.lead_id)
    ).all()
    return {row.lead_id: int(row.unresolved_past_count) for row in rows}


def _booking_candidates(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    conditions: list[Any],
    ordering: tuple[Any, ...],
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    ranked = select(
        LeadBooking.id,
        LeadBooking.lead_id,
        LeadBooking.scheduled_at,
        LeadBooking.ends_at,
        LeadBooking.timezone,
        LeadBooking.status,
        LeadBooking.responsible_user_id,
        LeadBooking.attended_at,
        func.row_number().over(
            partition_by=LeadBooking.lead_id,
            order_by=ordering,
        ).label("position"),
    ).where(
        LeadBooking.tenant_id == tenant_id,
        LeadBooking.lead_id.in_(lead_ids),
        *conditions,
    ).subquery()
    rows = database_session.execute(
        select(ranked, User.name.label("responsible_user_label"))
        .join(User, User.id == ranked.c.responsible_user_id)
        .where(ranked.c.position == 1)
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}


def get_attended_booking_candidates(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    return _booking_candidates(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        conditions=_genuine_attendance_conditions(),
        ordering=(LeadBooking.attended_at.desc(), LeadBooking.id.desc()),
    )


def get_past_booking_candidates(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    now_utc: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    return _booking_candidates(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        conditions=[
            LeadBooking.status.in_(ACTIVE_BOOKING_STATUSES),
            effective_end < now_utc,
        ],
        ordering=(effective_end.asc(), LeadBooking.id.asc()),
    )


def get_active_booking_candidates(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
    now_utc: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    return _booking_candidates(
        database_session,
        tenant_id=tenant_id,
        lead_ids=lead_ids,
        conditions=[
            LeadBooking.status.in_(ACTIVE_BOOKING_STATUSES),
            effective_end >= now_utc,
        ],
        ordering=(LeadBooking.scheduled_at.asc(), LeadBooking.id.asc()),
    )


def get_last_communications(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_ids: list[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    if not lead_ids:
        return {}
    ranked = select(
        LeadActivity.id.label("activity_id"),
        LeadActivity.lead_id,
        LeadActivity.channel,
        LeadActivity.occurred_at,
        LeadActivity.performed_by,
        normalized_outcome_expression().label("outcome_code"),
        func.row_number().over(
            partition_by=LeadActivity.lead_id,
            order_by=(LeadActivity.occurred_at.desc(), LeadActivity.id.desc()),
        ).label("position"),
    ).where(
        LeadActivity.tenant_id == tenant_id,
        LeadActivity.lead_id.in_(lead_ids),
        *qualifying_activity_conditions(),
    ).subquery()
    performer = aliased(User)
    rows = database_session.execute(
        select(ranked, performer.name.label("performer_label"))
        .outerjoin(performer, performer.id == ranked.c.performed_by)
        .where(ranked.c.position == 1)
    ).mappings().all()
    return {row["lead_id"]: dict(row) for row in rows}
