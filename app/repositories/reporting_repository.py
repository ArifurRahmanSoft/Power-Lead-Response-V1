import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.customer import Customer, LeadConversion
from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_dropdown import LeadSourceOption
from app.models.lead_task import LeadTask
from app.models.membership import TenantMembership
from app.models.service import Service
from app.models.user import User
from app.repositories.customer_repository import customer_scope_condition
from app.repositories.lead_communication_repository import qualifying_activity_conditions
from app.repositories.lead_operational_repository import operational_position_expression


OPEN_TASK = ("pending", "in_progress")
ACTIVE_BOOKING = ("scheduled", "confirmed")
ACTIVE_LEAD = ("new", "qualified", "contacted", "engaged")


def reporting_selectors(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    include_owners: bool,
) -> dict[str, list[dict[str, Any]]]:
    sources = database_session.execute(
        select(
            LeadSourceOption.id,
            LeadSourceOption.code,
            LeadSourceOption.label,
        )
        .where(LeadSourceOption.is_active.is_(True))
        .order_by(LeadSourceOption.sort_order.asc(), LeadSourceOption.id.asc())
    ).mappings().all()
    services = database_session.execute(
        select(Service.oid.label("id"), Service.service_name.label("label"))
        .where(
            Service.tenant_id == tenant_id,
            Service.status == "active",
            Service.deleted_at.is_(None),
        )
        .order_by(func.lower(Service.service_name).asc(), Service.oid.asc())
    ).mappings().all()
    owners: list[Any] = []
    if include_owners:
        owners = database_session.execute(
            select(User.id, User.name.label("label"))
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.is_active.is_(True),
                TenantMembership.revoked_at.is_(None),
                User.is_active.is_(True),
            )
            .order_by(func.lower(User.name).asc(), User.id.asc())
        ).mappings().all()
    return {
        "sources": [dict(row) for row in sources],
        "services": [dict(row) for row in services],
        "owners": [dict(row) for row in owners],
    }


def _lead_scope(user_id: uuid.UUID, team_scope: bool) -> list[Any]:
    return [] if team_scope else [Lead.assigned_user_id == user_id]


def _task_scope(user_id: uuid.UUID, team_scope: bool) -> list[Any]:
    return [] if team_scope else [
        or_(LeadTask.assigned_user_id == user_id, Lead.assigned_user_id == user_id)
    ]


def _booking_scope(user_id: uuid.UUID, team_scope: bool) -> list[Any]:
    return [] if team_scope else [
        or_(
            LeadBooking.responsible_user_id == user_id,
            Lead.assigned_user_id == user_id,
        )
    ]


def dashboard_all_time_headlines(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    team_scope: bool,
    include_patient_metrics: bool,
) -> dict[str, int | None]:
    conversion_exists = (
        select(LeadConversion.id)
        .where(
            LeadConversion.tenant_id == tenant_id,
            LeadConversion.lead_id == Lead.id,
        )
        .correlate(Lead)
        .exists()
    )
    lead_conditions = [
        Lead.tenant_id == tenant_id,
        Lead.deleted_at.is_(None),
        *_lead_scope(user_id, team_scope),
    ]
    total_leads = (
        select(func.count(func.distinct(Lead.id)))
        .where(*lead_conditions)
        .scalar_subquery()
    )
    converted_leads = (
        select(func.count(func.distinct(Lead.id)))
        .where(
            *lead_conditions,
            conversion_exists,
        )
        .scalar_subquery()
    )
    patient_conditions = [Customer.tenant_id == tenant_id]
    if not team_scope:
        patient_conditions.append(customer_scope_condition(user_id))
    total_patients = (
        select(func.count(func.distinct(Customer.id)))
        .where(*patient_conditions)
        .scalar_subquery()
    )
    row = database_session.execute(
        select(
            total_leads.label("total_leads"),
            (
                total_patients.label("total_patients")
                if include_patient_metrics
                else literal(None).label("total_patients")
            ),
            (
                converted_leads.label("converted_leads")
                if include_patient_metrics
                else literal(None).label("converted_leads")
            ),
        )
    ).mappings().one()
    return {
        "total_leads": int(row["total_leads"] or 0),
        "total_patients": (
            int(row["total_patients"] or 0)
            if row["total_patients"] is not None
            else None
        ),
        "converted_leads": (
            int(row["converted_leads"] or 0)
            if row["converted_leads"] is not None
            else None
        ),
    }


def dashboard_snapshot(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    team_scope: bool,
    now_utc: datetime,
    today_start: datetime,
    tomorrow_start: datetime,
) -> dict[str, Any]:
    position = operational_position_expression(now_utc)
    lead_conditions = [
        Lead.tenant_id == tenant_id,
        Lead.deleted_at.is_(None),
        Lead.status.in_(ACTIVE_LEAD),
        *_lead_scope(user_id, team_scope),
    ]
    position_rows = database_session.execute(
        select(position.label("code"), func.count(Lead.id).label("count"))
        .where(*lead_conditions)
        .group_by(position)
    ).all()
    positions = {row.code: int(row.count) for row in position_rows}

    task_base = [
        LeadTask.tenant_id == tenant_id,
        Lead.tenant_id == tenant_id,
        LeadTask.task_type == "follow_up",
        LeadTask.status.in_(OPEN_TASK),
        *_task_scope(user_id, team_scope),
    ]
    today_follow_ups = database_session.scalar(
        select(func.count(LeadTask.id))
        .join(Lead, Lead.id == LeadTask.lead_id)
        .where(
            *task_base,
            LeadTask.due_at >= today_start,
            LeadTask.due_at < tomorrow_start,
        )
    ) or 0
    overdue_follow_ups = database_session.scalar(
        select(func.count(LeadTask.id))
        .join(Lead, Lead.id == LeadTask.lead_id)
        .where(*task_base, LeadTask.due_at < now_utc)
    ) or 0

    booking_base = [
        LeadBooking.tenant_id == tenant_id,
        Lead.tenant_id == tenant_id,
        *_booking_scope(user_id, team_scope),
    ]
    today_bookings = database_session.scalar(
        select(func.count(LeadBooking.id))
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .where(
            *booking_base,
            LeadBooking.status.in_(ACTIVE_BOOKING),
            LeadBooking.scheduled_at >= today_start,
            LeadBooking.scheduled_at < tomorrow_start,
        )
    ) or 0
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    attendance_unresolved = database_session.scalar(
        select(func.count(LeadBooking.id))
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .where(
            *booking_base,
            LeadBooking.status.in_(ACTIVE_BOOKING),
            effective_end < now_utc,
        )
    ) or 0
    attended_conversion_pending = database_session.scalar(
        select(func.count(LeadBooking.id))
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .outerjoin(
            LeadConversion,
            (LeadConversion.tenant_id == tenant_id)
            & (LeadConversion.lead_id == Lead.id),
        )
        .where(
            *booking_base,
            LeadBooking.status == "attended",
            LeadBooking.attended_at.is_not(None),
            LeadBooking.attended_by.is_not(None),
            LeadBooking.attendance_recorded_at.is_not(None),
            LeadConversion.id.is_(None),
        )
    ) or 0
    return {
        "positions": positions,
        "today_follow_ups": int(today_follow_ups),
        "overdue_follow_ups": int(overdue_follow_ups),
        "today_bookings": int(today_bookings),
        "attendance_unresolved": int(attendance_unresolved),
        "attended_conversion_pending": int(attended_conversion_pending),
    }


def dashboard_period_counts(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    team_scope: bool,
    start_utc: datetime,
    end_utc: datetime,
) -> dict[str, int]:
    lead_scope = _lead_scope(user_id, team_scope)
    leads_received = database_session.scalar(
        select(func.count(Lead.id)).where(
            Lead.tenant_id == tenant_id,
            *lead_scope,
            Lead.received_at >= start_utc,
            Lead.received_at < end_utc,
        )
    ) or 0
    attempts = database_session.scalar(
        select(func.count(LeadActivity.id))
        .join(Lead, Lead.id == LeadActivity.lead_id)
        .where(
            LeadActivity.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            *lead_scope,
            *qualifying_activity_conditions(),
            LeadActivity.occurred_at >= start_utc,
            LeadActivity.occurred_at < end_utc,
        )
    ) or 0
    bookings_created = database_session.scalar(
        select(func.count(LeadBooking.id))
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .where(
            LeadBooking.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            *_booking_scope(user_id, team_scope),
            LeadBooking.created_at >= start_utc,
            LeadBooking.created_at < end_utc,
        )
    ) or 0
    attended = database_session.scalar(
        select(func.count(LeadBooking.id))
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .where(
            LeadBooking.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            *_booking_scope(user_id, team_scope),
            LeadBooking.status == "attended",
            LeadBooking.attended_at >= start_utc,
            LeadBooking.attended_at < end_utc,
            LeadBooking.attended_by.is_not(None),
            LeadBooking.attendance_recorded_at.is_not(None),
        )
    ) or 0
    converted = database_session.scalar(
        select(func.count(LeadConversion.id))
        .join(Lead, Lead.id == LeadConversion.lead_id)
        .where(
            LeadConversion.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            *lead_scope,
            LeadConversion.converted_at >= start_utc,
            LeadConversion.converted_at < end_utc,
        )
    ) or 0
    return {
        "leads_received": int(leads_received),
        "contact_attempts": int(attempts),
        "bookings_created": int(bookings_created),
        "visits_attended": int(attended),
        "leads_converted": int(converted),
    }


def dashboard_lists(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    team_scope: bool,
    now_utc: datetime,
    today_start: datetime,
    tomorrow_start: datetime,
) -> dict[str, list[dict[str, Any]]]:
    assignee = aliased(User)
    overdue = database_session.execute(
        select(
            LeadTask.id,
            LeadTask.lead_id,
            Lead.tracking_id,
            Lead.first_name,
            Lead.last_name,
            LeadTask.due_at,
            LeadTask.timezone,
            LeadTask.status,
            LeadTask.assigned_user_id,
            assignee.name.label("assigned_label"),
        )
        .join(Lead, Lead.id == LeadTask.lead_id)
        .join(assignee, assignee.id == LeadTask.assigned_user_id)
        .where(
            LeadTask.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            LeadTask.task_type == "follow_up",
            LeadTask.status.in_(OPEN_TASK),
            LeadTask.due_at < now_utc,
            *_task_scope(user_id, team_scope),
        )
        .order_by(LeadTask.due_at.asc(), LeadTask.id.asc())
        .limit(5)
    ).mappings().all()
    responsible = aliased(User)
    bookings = database_session.execute(
        select(
            LeadBooking.id,
            LeadBooking.lead_id,
            Lead.tracking_id,
            Lead.first_name,
            Lead.last_name,
            LeadBooking.scheduled_at,
            LeadBooking.ends_at,
            LeadBooking.timezone,
            LeadBooking.status,
            LeadBooking.responsible_user_id,
            responsible.name.label("responsible_label"),
        )
        .join(Lead, Lead.id == LeadBooking.lead_id)
        .join(responsible, responsible.id == LeadBooking.responsible_user_id)
        .where(
            LeadBooking.tenant_id == tenant_id,
            Lead.tenant_id == tenant_id,
            LeadBooking.status.in_(ACTIVE_BOOKING),
            LeadBooking.scheduled_at >= today_start,
            LeadBooking.scheduled_at < tomorrow_start,
            *_booking_scope(user_id, team_scope),
        )
        .order_by(LeadBooking.scheduled_at.asc(), LeadBooking.id.asc())
        .limit(5)
    ).mappings().all()
    return {
        "overdue_follow_ups": [dict(row) for row in overdue],
        "today_bookings": [dict(row) for row in bookings],
    }


def leads_received_trend(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    team_scope: bool,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str,
    granularity: str,
) -> list[dict[str, Any]]:
    column: Any = Lead.received_at
    dialect = database_session.get_bind().dialect.name
    if dialect == "postgresql":
        local = column.op("AT TIME ZONE")(timezone_name)
        bucket = func.date_trunc(granularity, local)
    else:
        bucket = func.date(column) if granularity == "day" else func.strftime("%Y-%m-01", column)
    rows = database_session.execute(
        select(bucket.label("bucket"), func.count(Lead.id).label("count"))
        .where(
            Lead.tenant_id == tenant_id,
            *_lead_scope(user_id, team_scope),
            Lead.received_at >= start_utc,
            Lead.received_at < end_utc,
        )
        .group_by(bucket)
        .order_by(bucket.asc())
    ).all()
    return [{"bucket": str(row.bucket), "count": int(row.count)} for row in rows]


def _apply_lead_report_filters(statement: Any, filters: dict[str, Any]) -> Any:
    if filters.get("source_id") is not None:
        statement = statement.where(Lead.lead_source_id == filters["source_id"])
    if filters.get("service_id") is not None:
        statement = statement.where(Lead.service_interest_id == filters["service_id"])
    if filters.get("owner_id") is not None:
        statement = statement.where(Lead.assigned_user_id == filters["owner_id"])
    if filters.get("lifecycle") is not None:
        statement = statement.where(Lead.status == filters["lifecycle"])
    return statement


def lead_acquisition_report(
    database_session: Session,
    *, tenant_id: uuid.UUID, user_id: uuid.UUID, team_scope: bool,
    start_utc: datetime, end_utc: datetime, now_utc: datetime,
    filters: dict[str, Any], page: int, size: int, sort: str, descending: bool,
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    owner = aliased(User)
    position = operational_position_expression(now_utc)
    converted_at = (
        select(LeadConversion.converted_at)
        .where(
            LeadConversion.tenant_id == Lead.tenant_id,
            LeadConversion.lead_id == Lead.id,
        )
        .correlate(Lead)
        .scalar_subquery()
    )
    statement = select(
        Lead.id.label("lead_id"), Lead.tracking_id, Lead.first_name, Lead.last_name,
        Lead.received_at, Lead.status.label("lifecycle_status"),
        LeadSourceOption.code.label("source_code"), LeadSourceOption.label.label("source_label"),
        Service.service_name.label("service_label"), Lead.assigned_user_id,
        owner.name.label("owner_label"), position.label("operational_position"),
        converted_at.label("converted_at"),
    ).outerjoin(LeadSourceOption, LeadSourceOption.id == Lead.lead_source_id).outerjoin(
        Service, (Service.tenant_id == Lead.tenant_id) & (Service.oid == Lead.service_interest_id)
    ).outerjoin(owner, owner.id == Lead.assigned_user_id).where(
        Lead.tenant_id == tenant_id, *_lead_scope(user_id, team_scope),
        Lead.received_at >= start_utc, Lead.received_at < end_utc,
    )
    statement = _apply_lead_report_filters(statement, filters)
    if filters.get("operational_position"):
        statement = statement.where(position == filters["operational_position"])
    total = database_session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    sort_columns = {"received_at": Lead.received_at, "tracking_id": Lead.tracking_id,
                    "lifecycle": Lead.status, "operational_position": position}
    order = sort_columns.get(sort, Lead.received_at)
    order = order.desc() if descending else order.asc()
    rows = database_session.execute(
        statement.order_by(order, Lead.id.desc()).offset((page - 1) * size).limit(size)
    ).mappings().all()
    return [dict(row) for row in rows], int(total), {"cohort_leads": int(total)}


def follow_up_report(
    database_session: Session,
    *, tenant_id: uuid.UUID, user_id: uuid.UUID, team_scope: bool,
    start_utc: datetime, end_utc: datetime, now_utc: datetime,
    filters: dict[str, Any], page: int, size: int, sort: str, descending: bool,
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    assignee = aliased(User); performer = aliased(User)
    statement = select(
        LeadTask.id.label("task_id"), LeadTask.lead_id, Lead.tracking_id,
        LeadTask.title, LeadTask.status, LeadTask.due_at, LeadTask.completed_at,
        LeadTask.assigned_user_id, assignee.name.label("assignee_label"),
        FollowUpOutcome.outcome_code, FollowUpOutcome.contact_method,
        FollowUpOutcome.occurred_at.label("attempt_occurred_at"),
        FollowUpOutcome.performed_by, performer.name.label("performer_label"),
        case((LeadTask.status.in_(OPEN_TASK) & (LeadTask.due_at < now_utc), True), else_=False).label("is_currently_overdue"),
    ).join(Lead, Lead.id == LeadTask.lead_id).join(assignee, assignee.id == LeadTask.assigned_user_id).outerjoin(
        FollowUpOutcome, FollowUpOutcome.task_id == LeadTask.id
    ).outerjoin(performer, performer.id == FollowUpOutcome.performed_by).where(
        LeadTask.tenant_id == tenant_id, Lead.tenant_id == tenant_id,
        LeadTask.task_type == "follow_up", *_task_scope(user_id, team_scope),
        LeadTask.due_at >= start_utc, LeadTask.due_at < end_utc,
    )
    if filters.get("assignee_id"): statement = statement.where(LeadTask.assigned_user_id == filters["assignee_id"])
    if filters.get("status"): statement = statement.where(LeadTask.status == filters["status"])
    if filters.get("outcome"): statement = statement.where(FollowUpOutcome.outcome_code == filters["outcome"])
    total = database_session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    summary_source = statement.subquery()
    summary_row = database_session.execute(select(
        func.count().label("tasks"),
        func.sum(case((summary_source.c.outcome_code.is_not(None), 1), else_=0)).label("attempts"),
        func.sum(case((summary_source.c.outcome_code == "connected", 1), else_=0)).label("connected"),
        func.sum(
            case((summary_source.c.status.in_(OPEN_TASK), 1), else_=0)
        ).label("current_pending"),
        func.sum(
            case((summary_source.c.is_currently_overdue.is_(True), 1), else_=0)
        ).label("current_overdue"),
    ).select_from(summary_source)).mappings().one()
    sort_columns = {"due_at": LeadTask.due_at, "completed_at": LeadTask.completed_at, "status": LeadTask.status}
    order = sort_columns.get(sort, LeadTask.due_at); order = order.desc() if descending else order.asc()
    rows = database_session.execute(statement.order_by(order, LeadTask.id.desc()).offset((page-1)*size).limit(size)).mappings().all()
    return [dict(row) for row in rows], int(total), {
        "tasks": int(summary_row["tasks"] or 0),
        "tasks_with_attempt": int(summary_row["attempts"] or 0),
        "connected_outcomes": int(summary_row["connected"] or 0),
        "current_pending_as_of_calculated_at": int(
            summary_row["current_pending"] or 0
        ),
        "current_overdue_as_of_calculated_at": int(
            summary_row["current_overdue"] or 0
        ),
    }


def booking_report(
    database_session: Session,
    *, tenant_id: uuid.UUID, user_id: uuid.UUID, team_scope: bool,
    start_utc: datetime, end_utc: datetime, now_utc: datetime,
    filters: dict[str, Any], page: int, size: int, sort: str, descending: bool,
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    responsible = aliased(User)
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    unresolved = LeadBooking.status.in_(ACTIVE_BOOKING) & (effective_end < now_utc)
    base_conditions = [LeadBooking.tenant_id == tenant_id, Lead.tenant_id == tenant_id,
                       *_booking_scope(user_id, team_scope),
                       LeadBooking.scheduled_at >= start_utc, LeadBooking.scheduled_at < end_utc]
    if filters.get("responsible_id"): base_conditions.append(LeadBooking.responsible_user_id == filters["responsible_id"])
    if filters.get("status"): base_conditions.append(LeadBooking.status == filters["status"])
    if filters.get("service_id"): base_conditions.append(LeadBooking.service_id == filters["service_id"])
    statement = select(
        LeadBooking.id.label("booking_id"), LeadBooking.lead_id, Lead.tracking_id,
        LeadBooking.scheduled_at, LeadBooking.ends_at, LeadBooking.duration_minutes,
        LeadBooking.timezone, LeadBooking.status, LeadBooking.created_at,
        LeadBooking.attended_at, LeadBooking.no_show_recorded_at, LeadBooking.cancelled_at,
        unresolved.label("is_currently_unresolved"), Service.service_name.label("service_label"),
        LeadBooking.responsible_user_id, responsible.name.label("responsible_label"),
    ).join(Lead, Lead.id == LeadBooking.lead_id).join(responsible, responsible.id == LeadBooking.responsible_user_id).outerjoin(
        Service, (Service.tenant_id == tenant_id) & (Service.oid == LeadBooking.service_id)
    ).where(*base_conditions)
    total = database_session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    counts = database_session.execute(select(
        func.sum(case((LeadBooking.status == "scheduled", 1), else_=0)).label("scheduled"),
        func.sum(case((LeadBooking.status == "confirmed", 1), else_=0)).label("confirmed"),
        func.sum(case((LeadBooking.status == "attended", 1), else_=0)).label("attended"),
        func.sum(case((LeadBooking.status == "no_show", 1), else_=0)).label("no_show"),
        func.sum(case((LeadBooking.status == "cancelled", 1), else_=0)).label("cancelled"),
        func.sum(case((LeadBooking.status == "completed", 1), else_=0)).label("completed"),
        func.sum(case((unresolved, 1), else_=0)).label("unresolved"),
    ).join(Lead, Lead.id == LeadBooking.lead_id).where(*base_conditions)).mappings().one()
    attended = int(counts["attended"] or 0); no_show = int(counts["no_show"] or 0); denominator = attended + no_show
    summary = {
        "scheduled": int(counts["scheduled"] or 0),
        "confirmed": int(counts["confirmed"] or 0),
        "attended": attended,
        "no_show": no_show,
        "cancelled": int(counts["cancelled"] or 0),
        "completed": int(counts["completed"] or 0),
        "unresolved": int(counts["unresolved"] or 0),
        "attendance_rate": (attended / denominator if denominator else None),
        "attendance_rate_numerator": attended,
        "attendance_rate_denominator": denominator,
    }
    order = {"scheduled_at": LeadBooking.scheduled_at, "status": LeadBooking.status, "created_at": LeadBooking.created_at}.get(sort, LeadBooking.scheduled_at)
    order = order.desc() if descending else order.asc()
    rows = database_session.execute(statement.order_by(order, LeadBooking.id.desc()).offset((page-1)*size).limit(size)).mappings().all()
    return [dict(row) for row in rows], int(total), summary


def conversion_report(
    database_session: Session,
    *, tenant_id: uuid.UUID, user_id: uuid.UUID, team_scope: bool,
    start_utc: datetime, end_utc: datetime, filters: dict[str, Any],
    page: int, size: int, sort: str, descending: bool,
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    statement = select(
        Lead.id.label("lead_id"), Lead.tracking_id, Lead.first_name, Lead.last_name,
        Lead.received_at, LeadConversion.id.label("conversion_id"), LeadConversion.customer_id,
        LeadConversion.converted_at, LeadConversion.attended_at,
        LeadConversion.duplicate_resolution,
    ).outerjoin(LeadConversion, (LeadConversion.tenant_id == tenant_id) & (LeadConversion.lead_id == Lead.id)).where(
        Lead.tenant_id == tenant_id, *_lead_scope(user_id, team_scope),
        Lead.received_at >= start_utc, Lead.received_at < end_utc,
    )
    statement = _apply_lead_report_filters(statement, filters)
    if filters.get("converted") is True: statement = statement.where(LeadConversion.id.is_not(None))
    if filters.get("converted") is False: statement = statement.where(LeadConversion.id.is_(None))
    total = database_session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    cohort_stmt = select(Lead.id).outerjoin(LeadConversion, (LeadConversion.tenant_id == tenant_id) & (LeadConversion.lead_id == Lead.id)).where(
        Lead.tenant_id == tenant_id, *_lead_scope(user_id, team_scope), Lead.received_at >= start_utc, Lead.received_at < end_utc)
    cohort_stmt = _apply_lead_report_filters(cohort_stmt, filters)
    cohort = database_session.scalar(select(func.count()).select_from(cohort_stmt.subquery())) or 0
    converted_count = database_session.scalar(select(func.count()).select_from(cohort_stmt.where(LeadConversion.id.is_not(None)).subquery())) or 0
    summary = {"cohort_leads": int(cohort), "converted_leads": int(converted_count),
               "conversion_rate": (int(converted_count) / int(cohort) if cohort else None)}
    order = Lead.received_at if sort == "received_at" else LeadConversion.converted_at
    order = order.desc() if descending else order.asc()
    rows = database_session.execute(statement.order_by(order, Lead.id.desc()).offset((page-1)*size).limit(size)).mappings().all()
    return [dict(row) for row in rows], int(total), summary


def source_performance_report(
    database_session: Session,
    *, tenant_id: uuid.UUID, user_id: uuid.UUID, team_scope: bool,
    start_utc: datetime, end_utc: datetime, filters: dict[str, Any],
    page: int, size: int, descending: bool,
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    booking_exists = select(LeadBooking.id).where(LeadBooking.tenant_id == tenant_id, LeadBooking.lead_id == Lead.id).exists()
    attended_exists = select(LeadBooking.id).where(
        LeadBooking.tenant_id == tenant_id, LeadBooking.lead_id == Lead.id,
        LeadBooking.status == "attended", LeadBooking.attended_at.is_not(None),
        LeadBooking.attendance_recorded_at.is_not(None)).exists()
    conversion_exists = select(LeadConversion.id).where(LeadConversion.tenant_id == tenant_id, LeadConversion.lead_id == Lead.id).exists()
    source_code = func.coalesce(LeadSourceOption.code, "unknown")
    source_label = func.coalesce(LeadSourceOption.label, "Unknown / not recorded")
    conditions = [Lead.tenant_id == tenant_id, *_lead_scope(user_id, team_scope),
                  Lead.received_at >= start_utc, Lead.received_at < end_utc]
    if filters.get("service_id"): conditions.append(Lead.service_interest_id == filters["service_id"])
    if filters.get("source_id"): conditions.append(Lead.lead_source_id == filters["source_id"])
    grouped = select(
        source_code.label("source_code"), source_label.label("source_label"),
        func.count(Lead.id).label("leads"),
        func.sum(case((booking_exists, 1), else_=0)).label("leads_with_booking"),
        func.sum(case((attended_exists, 1), else_=0)).label("leads_with_attendance"),
        func.sum(case((conversion_exists, 1), else_=0)).label("converted_leads"),
    ).outerjoin(LeadSourceOption, LeadSourceOption.id == Lead.lead_source_id).where(*conditions).group_by(source_code, source_label)
    total = database_session.scalar(select(func.count()).select_from(grouped.subquery())) or 0
    order = func.count(Lead.id).desc() if descending else func.count(Lead.id).asc()
    rows = database_session.execute(grouped.order_by(order, source_code.asc()).offset((page-1)*size).limit(size)).mappings().all()
    items=[]
    for row in rows:
        item=dict(row); denominator=int(item["leads"]); item["conversion_rate"]=(int(item["converted_leads"])/denominator if denominator else None); items.append(item)
    cohort = database_session.scalar(select(func.count(Lead.id)).where(*conditions)) or 0
    return items, int(total), {"cohort_leads": int(cohort)}
