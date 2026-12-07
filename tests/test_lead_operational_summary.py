import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.core.permissions import RoleKey
from app.repositories.lead_repository import list_authorized_lead_ids
from app.schemas.lead import LeadFilterParams
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    lead_payload,
    login_headers,
    owner_setup,
)


def _lead(client: TestClient, headers: dict[str, str], email: str) -> dict:
    response = client.post("/api/leads", headers=headers, json=lead_payload(email))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _activity(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    actor_id: uuid.UUID,
    occurred_at: datetime,
    outcome: str | None,
) -> LeadActivity:
    activity = LeadActivity(
        tenant_id=tenant_id,
        lead_id=lead_id,
        activity_type="follow_up",
        channel="phone",
        direction="outbound",
        occurred_at=occurred_at,
        performed_by=actor_id,
        recorded_by=actor_id,
        outcome=outcome,
        notes="Synthetic operational test activity",
    )
    database_session.add(activity)
    database_session.commit()
    return activity


def _task(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    actor_id: uuid.UUID,
    due_at: datetime,
) -> LeadTask:
    task = LeadTask(
        tenant_id=tenant_id,
        lead_id=lead_id,
        assigned_user_id=actor_id,
        task_type="follow_up",
        title="Operational Follow-up",
        due_at=due_at,
        timezone="UTC",
        status="pending",
        contact_method="phone_call",
        created_by=actor_id,
        updated_by=actor_id,
    )
    database_session.add(task)
    database_session.commit()
    return task


def _booking(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    actor_id: uuid.UUID,
    scheduled_at: datetime,
    ends_at: datetime | None,
    status: str = "confirmed",
    attended_at: datetime | None = None,
) -> LeadBooking:
    booking = LeadBooking(
        tenant_id=tenant_id,
        lead_id=lead_id,
        scheduled_at=scheduled_at,
        ends_at=ends_at,
        duration_minutes=(30 if ends_at is not None else None),
        timezone="UTC",
        responsible_user_id=actor_id,
        source="manual",
        status=status,
        attended_at=attended_at,
        attended_by=actor_id if attended_at else None,
        attendance_recorded_at=attended_at if attended_at else None,
        created_by=actor_id,
        updated_by=actor_id,
    )
    database_session.add(booking)
    database_session.commit()
    return booking


def _summary(
    client: TestClient, headers: dict[str, str], lead_id: str
) -> dict:
    response = client.get(f"/api/leads/{lead_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["operational_summary"]


def test_new_and_communication_only_positions_are_read_only(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    lead = _lead(client, headers, "operational-new@example.com")
    lead_id = uuid.UUID(lead["id"])
    before_version = database_session.get(Lead, lead_id).row_version

    initial = _summary(client, headers, lead["id"])
    assert initial["position_code"] == "new_contact_pending"
    assert initial["recommended_action"]["code"] == "create_first_follow_up_or_log_contact"
    assert initial["last_communication"] is None

    activity = _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        outcome=None,
    )
    communication = _summary(client, headers, lead["id"])
    assert communication["position_code"] == "needs_next_action"
    assert communication["last_communication"] == {
        "activity_id": str(activity.id),
        "method": "phone",
        "outcome_code": "unspecified",
        "outcome_label": "Outcome not recorded",
        "occurred_at": communication["last_communication"]["occurred_at"],
        "performer": {"id": str(owner.id), "label": owner.name},
    }
    database_session.expire_all()
    assert database_session.get(Lead, lead_id).row_version == before_version

    rejected = client.patch(
        f"/api/leads/{lead['id']}",
        headers=headers,
        json={"row_version": before_version, "operational_summary": {}},
    )
    assert rejected.status_code == 422


def test_follow_up_precedence_counts_and_position_filters_before_pagination(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    now = datetime.now(timezone.utc)
    overdue_lead = _lead(client, headers, "operational-overdue@example.com")
    scheduled_lead = _lead(client, headers, "operational-scheduled@example.com")
    oldest = _task(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(overdue_lead["id"]),
        actor_id=owner.id,
        due_at=now - timedelta(days=2),
    )
    _task(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(overdue_lead["id"]),
        actor_id=owner.id,
        due_at=now - timedelta(days=1),
    )
    _task(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(scheduled_lead["id"]),
        actor_id=owner.id,
        due_at=now + timedelta(days=1),
    )

    overdue = _summary(client, headers, overdue_lead["id"])
    assert overdue["position_code"] == "follow_up_overdue"
    assert overdue["attention"]["pending_follow_up_count"] == 2
    assert overdue["attention"]["overdue_follow_up_count"] == 2
    assert overdue["next_follow_up"]["id"] == str(oldest.id)

    filtered = client.get(
        "/api/leads?operational_position=follow_up_scheduled&page=1&size=1",
        headers=headers,
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["data"]["total"] == 1
    assert filtered.json()["data"]["items"][0]["id"] == scheduled_lead["id"]

    ids, total = list_authorized_lead_ids(
        database_session,
        tenant_id=tenant.id,
        filters=LeadFilterParams(operational_position="follow_up_overdue"),
        assigned_scope_user_id=None,
        limit=100,
        now_utc=now,
    )
    assert total == 1
    assert ids == [uuid.UUID(overdue_lead["id"])]


def test_booking_precedence_keeps_overdue_follow_up_visible(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    lead = _lead(client, headers, "operational-booked@example.com")
    lead_id = uuid.UUID(lead["id"])
    now = datetime.now(timezone.utc)
    _task(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        due_at=now - timedelta(hours=2),
    )
    booking = _booking(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        scheduled_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, minutes=30),
    )

    summary = _summary(client, headers, lead["id"])
    assert summary["position_code"] == "booked"
    assert summary["next_booking"]["id"] == str(booking.id)
    assert summary["attention"]["overdue_follow_up_count"] == 1
    assert "overdue_follow_up" in summary["attention"]["indicators"]
    assert summary["next_follow_up"] is not None
    assert summary["recommended_action"]["code"] == "view_scheduled_booking"

    attention_filter = client.get(
        "/api/leads?operational_position=booked&has_overdue_follow_up=true",
        headers=headers,
    )
    assert attention_filter.status_code == 200
    assert attention_filter.json()["data"]["total"] == 1


def test_past_unresolved_attended_and_terminal_bookings(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    now = datetime.now(timezone.utc)
    past_lead = _lead(client, headers, "operational-past-booking@example.com")
    legacy = _booking(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(past_lead["id"]),
        actor_id=owner.id,
        scheduled_at=now - timedelta(hours=2),
        ends_at=None,
    )
    past = _summary(client, headers, past_lead["id"])
    assert past["position_code"] == "attendance_pending"
    assert past["next_booking"]["id"] == str(legacy.id)
    assert past["next_booking"]["expected_end_at"] == past["next_booking"]["scheduled_at"]

    attended_lead = _lead(client, headers, "operational-attended@example.com")
    older = _booking(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(attended_lead["id"]),
        actor_id=owner.id,
        scheduled_at=now - timedelta(days=3),
        ends_at=now - timedelta(days=3) + timedelta(minutes=30),
        status="attended",
        attended_at=now - timedelta(days=3),
    )
    newest = _booking(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(attended_lead["id"]),
        actor_id=owner.id,
        scheduled_at=now - timedelta(days=1),
        ends_at=now - timedelta(days=1) + timedelta(minutes=30),
        status="attended",
        attended_at=now - timedelta(days=1),
    )
    attended = _summary(client, headers, attended_lead["id"])
    assert attended["position_code"] == "attended_conversion_pending"
    assert attended["next_booking"]["id"] == str(newest.id)
    assert attended["next_booking"]["id"] != str(older.id)
    assert attended["recommended_action"]["code"] == "convert_attended_booking"

    terminal_lead = _lead(client, headers, "operational-terminal@example.com")
    _booking(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(terminal_lead["id"]),
        actor_id=owner.id,
        scheduled_at=now - timedelta(days=1),
        ends_at=now - timedelta(days=1) + timedelta(minutes=30),
        status="cancelled",
    )
    terminal = _summary(client, headers, terminal_lead["id"])
    assert terminal["position_code"] == "new_contact_pending"


def test_conversion_is_patient_and_disqualified_is_closed(
    client: TestClient, database_session: Session
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    lead = _lead(client, headers, "operational-conversion@example.com")
    converted = client.post(
        f"/api/leads/{lead['id']}/convert",
        headers=headers,
        json={"row_version": lead["row_version"]},
    )
    assert converted.status_code == 200, converted.text
    patient_id = converted.json()["data"]["customer"]["id"]
    patient = _summary(client, headers, lead["id"])
    assert patient["position_code"] == "patient"
    assert patient["recommended_action"]["target"] == {
        "type": "patient",
        "id": patient_id,
    }
    assert client.get("/api/leads", headers=headers).json()["data"]["total"] == 0

    closed = _lead(client, headers, "operational-closed@example.com")
    updated = client.patch(
        f"/api/leads/{closed['id']}",
        headers=headers,
        json={"row_version": closed["row_version"], "status": "disqualified"},
    )
    assert updated.status_code == 200
    closed_summary = _summary(client, headers, closed["id"])
    assert closed_summary["position_code"] == "closed"
    assert closed_summary["recommended_action"]["blocking_reasons"] == ["lead_closed"]


def test_last_outcome_deduplicates_task_and_activity_and_excludes_system_callbacks(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    lead = _lead(client, headers, "operational-last-outcome@example.com")
    lead_id = uuid.UUID(lead["id"])
    now = datetime.now(timezone.utc)
    actual = _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=now - timedelta(minutes=2),
        outcome="not_reached",
    )
    completed_task = LeadTask(
        tenant_id=tenant.id,
        lead_id=lead_id,
        assigned_user_id=owner.id,
        task_type="follow_up",
        title="Completed linked Follow-up",
        due_at=now - timedelta(days=1),
        status="completed",
        related_activity_id=actual.id,
        completed_by=owner.id,
        completed_at=now - timedelta(minutes=1),
        created_by=owner.id,
        updated_by=owner.id,
    )
    callback = LeadActivity(
        tenant_id=tenant.id,
        lead_id=lead_id,
        activity_type="follow_up",
        channel="email",
        direction="outbound",
        occurred_at=now,
        recorded_by=owner.id,
        outcome="delivered",
        is_system=True,
        provider_verified=True,
    )
    database_session.add_all((completed_task, callback))
    database_session.commit()

    summary = _summary(client, headers, lead["id"])
    assert summary["position_code"] == "needs_next_action"
    assert summary["last_communication"]["activity_id"] == str(actual.id)
    assert summary["last_communication"]["outcome_code"] == "not_reached"
    assert summary["attention"]["pending_follow_up_count"] == 0
    assert database_session.scalar(
        select(func.count(LeadActivity.id)).where(LeadActivity.lead_id == lead_id)
    ) == 2


def test_related_record_details_follow_permissions_and_tenant_scope(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, owner_headers = owner_setup(client, database_session)
    readonly = create_user(database_session, "operational.readonly")
    add_membership(database_session, readonly, tenant, roles[RoleKey.READONLY])
    readonly_headers = login_headers(client, readonly)
    lead = _lead(client, owner_headers, "operational-safe-summary@example.com")
    _task(
        database_session,
        tenant_id=tenant.id,
        lead_id=uuid.UUID(lead["id"]),
        actor_id=owner.id,
        due_at=datetime.now(timezone.utc) + timedelta(days=1),
    )

    visible = client.get("/api/leads", headers=readonly_headers)
    assert visible.status_code == 200
    item = next(
        row for row in visible.json()["data"]["items"] if row["id"] == lead["id"]
    )
    summary = item["operational_summary"]
    assert summary["position_code"] == "follow_up_scheduled"
    assert summary["attention"]["pending_follow_up_count"] == 1
    assert summary["next_follow_up"] is None
    assert summary["recommended_action"]["target"] is None
    assert summary["recommended_action"]["blocking_reasons"] == [
        "follow_up_not_authorized"
    ]

    foreign_tenant = create_tenant(database_session, "operational-foreign")
    foreign_owner = create_user(database_session, "operational.foreign.owner")
    add_membership(
        database_session, foreign_owner, foreign_tenant, roles[RoleKey.OWNER]
    )
    foreign_headers = login_headers(client, foreign_owner)
    assert client.get(
        f"/api/leads/{lead['id']}", headers=foreign_headers
    ).status_code == 404
    assert client.get("/api/leads", headers=foreign_headers).json()["data"]["total"] == 0
