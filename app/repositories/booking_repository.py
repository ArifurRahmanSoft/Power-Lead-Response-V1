import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.lead import Lead
from app.models.lead_booking import LeadBooking, LeadBookingOperation
from app.models.customer import LeadConversion
from app.models.service import Service
from app.models.user import User
from app.schemas.booking import BookingListView


ACTIVE_STATUSES = ("scheduled", "confirmed")


@dataclass(frozen=True)
class BookingPage:
    items: list[dict[str, Any]]
    total: int


def _visibility_conditions(
    *, current_user_id: uuid.UUID, team_scope: bool
) -> list[Any]:
    if team_scope:
        return []
    return [
        or_(
            LeadBooking.responsible_user_id == current_user_id,
            Lead.assigned_user_id == current_user_id,
        )
    ]


def _projection() -> Any:
    responsible = aliased(User)
    return (
        select(
            LeadBooking,
            Lead.tracking_id.label("lead_tracking_id"),
            Lead.first_name.label("lead_first_name"),
            Lead.last_name.label("lead_last_name"),
            Lead.email.label("lead_email"),
            Lead.phone.label("lead_phone"),
            Lead.whatsapp_number.label("lead_whatsapp_number"),
            Lead.status.label("lead_status"),
            Lead.deleted_at.label("lead_deleted_at"),
            Lead.assigned_user_id.label("lead_assigned_user_id"),
            Service.service_name.label("service_label"),
            responsible.name.label("responsible_label"),
            LeadConversion.id.label("conversion_id"),
            LeadConversion.customer_id.label("converted_customer_id"),
            LeadConversion.converted_at.label("patient_converted_at"),
        )
        .join(
            Lead,
            (Lead.id == LeadBooking.lead_id)
            & (Lead.tenant_id == LeadBooking.tenant_id),
        )
        .join(responsible, responsible.id == LeadBooking.responsible_user_id)
        .outerjoin(
            Service,
            (Service.tenant_id == LeadBooking.tenant_id)
            & (Service.oid == LeadBooking.service_id),
        )
        .outerjoin(
            LeadConversion,
            (LeadConversion.tenant_id == LeadBooking.tenant_id)
            & (LeadConversion.lead_id == LeadBooking.lead_id),
        )
    )


def _row(row: Any) -> dict[str, Any]:
    return {
        "booking": row.LeadBooking,
        "lead_tracking_id": row.lead_tracking_id,
        "lead_first_name": row.lead_first_name,
        "lead_last_name": row.lead_last_name,
        "lead_email": row.lead_email,
        "lead_phone": row.lead_phone,
        "lead_whatsapp_number": row.lead_whatsapp_number,
        "lead_status": row.lead_status,
        "lead_deleted_at": row.lead_deleted_at,
        "lead_assigned_user_id": row.lead_assigned_user_id,
        "service_label": row.service_label,
        "responsible_label": row.responsible_label,
        "conversion_id": row.conversion_id,
        "converted_customer_id": row.converted_customer_id,
        "patient_converted_at": row.patient_converted_at,
    }


def list_workspace_bookings(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    view: BookingListView,
    now_utc: datetime,
    today_start_utc: datetime,
    tomorrow_start_utc: datetime,
    search: str | None,
    service_id: int | None,
    responsible_user_id: uuid.UUID | None,
    status: str | None,
    range_start_utc: datetime | None,
    range_end_utc: datetime | None,
    page: int,
    size: int,
) -> BookingPage:
    conditions: list[Any] = [
        LeadBooking.tenant_id == tenant_id,
        Lead.tenant_id == tenant_id,
        *_visibility_conditions(current_user_id=current_user_id, team_scope=team_scope),
    ]
    effective_end = func.coalesce(LeadBooking.ends_at, LeadBooking.scheduled_at)
    if view == BookingListView.TODAY:
        conditions.extend(
            (LeadBooking.scheduled_at >= today_start_utc, LeadBooking.scheduled_at < tomorrow_start_utc)
        )
    elif view == BookingListView.UPCOMING:
        conditions.extend(
            (LeadBooking.status.in_(ACTIVE_STATUSES), LeadBooking.scheduled_at >= tomorrow_start_utc)
        )
    elif view == BookingListView.PAST_UNRESOLVED:
        conditions.extend((LeadBooking.status.in_(ACTIVE_STATUSES), effective_end < now_utc))
    elif view == BookingListView.ATTENDED:
        conditions.append(LeadBooking.status == "attended")
    elif view == BookingListView.NO_SHOW:
        conditions.append(LeadBooking.status == "no_show")
    elif view == BookingListView.CANCELLED:
        conditions.append(LeadBooking.status == "cancelled")

    if status is not None:
        conditions.append(LeadBooking.status == status)
    if service_id is not None:
        conditions.append(LeadBooking.service_id == service_id)
    if responsible_user_id is not None:
        conditions.append(LeadBooking.responsible_user_id == responsible_user_id)
    if range_start_utc is not None:
        conditions.append(LeadBooking.scheduled_at >= range_start_utc)
    if range_end_utc is not None:
        conditions.append(LeadBooking.scheduled_at < range_end_utc)
    if search and search.strip():
        cleaned = search.strip()
        term = f"%{cleaned}%"
        full_name = Lead.first_name + " " + Lead.last_name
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
            phone = Lead.phone
            whatsapp = Lead.whatsapp_number
            for character in ("+", " ", "-", "(", ")", "."):
                phone = func.replace(phone, character, "")
                whatsapp = func.replace(whatsapp, character, "")
            choices.extend((phone.contains(digit_term), whatsapp.contains(digit_term)))
        conditions.append(or_(*choices))

    projection = _projection().where(*conditions)
    total = database_session.scalar(
        select(func.count()).select_from(projection.subquery())
    ) or 0
    if view == BookingListView.ATTENDED:
        ordering = (LeadBooking.attended_at.desc(), LeadBooking.id.desc())
    elif view == BookingListView.NO_SHOW:
        ordering = (LeadBooking.no_show_recorded_at.desc(), LeadBooking.id.desc())
    elif view == BookingListView.CANCELLED:
        ordering = (LeadBooking.cancelled_at.desc(), LeadBooking.id.desc())
    elif view == BookingListView.ALL:
        ordering = (LeadBooking.scheduled_at.desc(), LeadBooking.id.desc())
    else:
        ordering = (LeadBooking.scheduled_at.asc(), LeadBooking.id.asc())
    rows = database_session.execute(
        projection.order_by(*ordering).offset((page - 1) * size).limit(size)
    ).all()
    return BookingPage(items=[_row(row) for row in rows], total=total)


def get_workspace_booking(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    current_user_id: uuid.UUID,
    team_scope: bool,
    booking_id: uuid.UUID,
    for_update: bool = False,
) -> dict[str, Any] | None:
    statement = _projection().where(
        LeadBooking.tenant_id == tenant_id,
        LeadBooking.id == booking_id,
        *_visibility_conditions(current_user_id=current_user_id, team_scope=team_scope),
    )
    if for_update:
        statement = statement.with_for_update(of=LeadBooking)
    row = database_session.execute(statement).one_or_none()
    return _row(row) if row is not None else None


def get_booking_operation(
    database_session: Session, *, tenant_id: uuid.UUID, idempotency_key: str
) -> LeadBookingOperation | None:
    return database_session.scalar(
        select(LeadBookingOperation).where(
            LeadBookingOperation.tenant_id == tenant_id,
            LeadBookingOperation.idempotency_key == idempotency_key,
        )
    )

