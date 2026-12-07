from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking, LeadBookingEvent, LeadBookingOperation
from app.models.service import Service
from tests.test_lead_engagements import create_lead
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    login_headers,
    owner_setup,
)


def _service(database_session: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> Service:
    service = Service(
        tenant_id=tenant_id,
        service_name="Initial Consultation",
        service_short_name="Consult",
        status="active",
        created_by=user_id,
        updated_by=user_id,
    )
    database_session.add(service)
    database_session.commit()
    return service


def _create(
    client: TestClient,
    headers: dict[str, str],
    *,
    lead_id: str,
    user_id: uuid.UUID,
    service_id: int,
    scheduled_at: datetime,
    key: str,
    duration: int = 45,
):
    return client.post(
        "/api/bookings",
        headers={**headers, "Idempotency-Key": key},
        json={
            "lead_id": lead_id,
            "scheduled_at": scheduled_at.isoformat(),
            "duration_minutes": duration,
            "timezone": "UTC",
            "responsible_user_id": str(user_id),
            "service_id": service_id,
            "remarks": "Clinic intake appointment",
        },
    )


def test_booking_menu_create_list_duration_replay_and_filters(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(client, headers, "booking-menu@example.com", assigned_user_id=str(owner.id))
    scheduled = datetime.now(timezone.utc) + timedelta(days=2)

    created = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=scheduled,
        key="booking-menu-create-001",
    )
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    booking = data["booking"]
    assert data["idempotent_replay"] is False
    assert booking["duration_minutes"] == 45
    assert datetime.fromisoformat(booking["ends_at"]) - datetime.fromisoformat(
        booking["scheduled_at"]
    ) == timedelta(minutes=45)
    assert booking["origin_type"] == "booking_menu"
    assert booking["lead"]["id"] == lead["id"]
    assert booking["service"] == {"id": service.oid, "label": "Initial Consultation"}
    assert booking["capabilities"]["can_reschedule"] is True

    replay = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=scheduled,
        key="booking-menu-create-001",
    )
    assert replay.status_code == 201
    assert replay.json()["data"]["idempotent_replay"] is True
    assert replay.json()["data"]["booking"]["id"] == booking["id"]
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 1
    assert database_session.scalar(select(func.count(LeadBookingOperation.id))) == 1

    conflict = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=scheduled,
        key="booking-menu-create-001",
        duration=60,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    listed = client.get(
        f"/api/bookings?view=all&service_id={service.oid}&search={lead['tracking_id']}&page=1&size=10",
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"]["total"] == 1
    assert listed.json()["data"]["items"][0]["id"] == booking["id"]


def test_booking_actions_history_no_show_and_rebook(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(client, headers, "booking-actions@example.com", assigned_user_id=str(owner.id))
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    created = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=past,
        key="booking-menu-create-002",
        duration=30,
    ).json()["data"]["booking"]

    no_show = client.post(
        f"/api/bookings/{created['id']}/no-show",
        headers={**headers, "Idempotency-Key": "booking-no-show-001"},
        json={"row_version": created["row_version"], "reason": "Patient did not attend"},
    )
    assert no_show.status_code == 200, no_show.text
    concluded = no_show.json()["data"]["booking"]
    assert concluded["status"] == "no_show"
    assert concluded["no_show_reason"] == "Patient did not attend"
    assert concluded["capabilities"]["can_rebook"] is True

    stale_cancel = client.post(
        f"/api/bookings/{created['id']}/cancel",
        headers={**headers, "Idempotency-Key": "booking-stale-cancel-001"},
        json={"row_version": created["row_version"], "reason": "Late cancellation"},
    )
    assert stale_cancel.status_code == 409

    future = datetime.now(timezone.utc) + timedelta(days=5)
    rebooked = client.post(
        f"/api/bookings/{created['id']}/rebook",
        headers={**headers, "Idempotency-Key": "booking-rebook-001"},
        json={
            "row_version": concluded["row_version"],
            "scheduled_at": future.isoformat(),
            "duration_minutes": 60,
            "timezone": "UTC",
            "responsible_user_id": str(owner.id),
            "service_id": service.oid,
            "reason": "Patient requested a new visit",
            "remarks": "Fresh appointment remarks",
        },
    )
    assert rebooked.status_code == 201, rebooked.text
    replacement = rebooked.json()["data"]["booking"]
    assert replacement["status"] == "scheduled"
    assert replacement["rebooked_from_booking_id"] == created["id"]
    assert replacement["origin_type"] == "rebook"
    original = database_session.get(LeadBooking, uuid.UUID(created["id"]))
    assert original is not None and original.status == "no_show"

    history = client.get(f"/api/bookings/{created['id']}/history", headers=headers)
    assert history.status_code == 200, history.text
    event_types = {item["event_type"] for item in history.json()["data"]["items"]}
    assert event_types == {"created", "no_show", "rebooked"}
    rebook_event = next(
        item for item in history.json()["data"]["items"] if item["event_type"] == "rebooked"
    )
    assert rebook_event["related_booking_id"] == replacement["id"]
    assert rebook_event["reason"] == "Patient requested a new visit"
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0


def test_booking_reschedule_attendance_and_required_reasons(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(client, headers, "booking-attendance@example.com", assigned_user_id=str(owner.id))
    created = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=1),
        key="booking-menu-create-003",
        duration=30,
    ).json()["data"]["booking"]

    blank_cancel = client.post(
        f"/api/bookings/{created['id']}/cancel",
        headers={**headers, "Idempotency-Key": "booking-cancel-blank-001"},
        json={"row_version": created["row_version"], "reason": "   "},
    )
    assert blank_cancel.status_code == 422

    next_start = datetime.now(timezone.utc) + timedelta(days=1)
    moved = client.post(
        f"/api/bookings/{created['id']}/reschedule",
        headers={**headers, "Idempotency-Key": "booking-reschedule-001"},
        json={
            "row_version": created["row_version"],
            "scheduled_at": next_start.isoformat(),
            "duration_minutes": 50,
            "timezone": "UTC",
            "reason": "Clinic schedule changed",
        },
    )
    assert moved.status_code == 200, moved.text
    moved_data = moved.json()["data"]["booking"]
    assert moved_data["duration_minutes"] == 50

    attendance = client.post(
        f"/api/bookings/{created['id']}/attend",
        headers={**headers, "Idempotency-Key": "booking-attend-001"},
        json={
            "row_version": moved_data["row_version"],
            "attended_at": datetime.now(timezone.utc).isoformat(),
            "remarks": "Visit completed in clinic",
        },
    )
    assert attendance.status_code == 200, attendance.text
    attended = attendance.json()["data"]["booking"]
    assert attended["status"] == "attended"
    assert attended["attendance_remarks"] == "Visit completed in clinic"
    assert attended["attended_by"] == str(owner.id)

    history = client.get(f"/api/bookings/{created['id']}/history", headers=headers).json()["data"]
    reschedule = next(item for item in history["items"] if item["event_type"] == "rescheduled")
    assert reschedule["previous_duration_minutes"] == 30
    assert reschedule["new_duration_minutes"] == 50
    assert reschedule["previous_ends_at"] is not None
    assert reschedule["new_ends_at"] is not None
    assert reschedule["reason"] == "Clinic schedule changed"
    assert database_session.scalar(
        select(func.count(LeadBookingEvent.id)).where(
            LeadBookingEvent.booking_id == uuid.UUID(created["id"])
        )
    ) == 3


def test_booking_menu_preserves_record_scope_and_tenant_isolation(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, headers = owner_setup(client, database_session)
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(client, headers, "booking-scope-menu@example.com", assigned_user_id=str(owner.id))
    booking = _create(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
        key="booking-menu-scope-001",
    ).json()["data"]["booking"]

    staff = create_user(database_session, "booking.menu.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    staff_headers = login_headers(client, staff)
    scoped_list = client.get("/api/bookings?view=all", headers=staff_headers)
    assert scoped_list.status_code == 200
    assert scoped_list.json()["data"]["total"] == 0
    assert client.get(f"/api/bookings/{booking['id']}", headers=staff_headers).status_code == 404

    other_tenant = create_tenant(database_session, "other-booking-menu")
    other_owner = create_user(database_session, "other.booking.menu.owner")
    add_membership(database_session, other_owner, other_tenant, roles[RoleKey.OWNER])
    other_headers = login_headers(client, other_owner)
    assert client.get(f"/api/bookings/{booking['id']}", headers=other_headers).status_code == 404

