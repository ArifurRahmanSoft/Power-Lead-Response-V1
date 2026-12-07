import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    lead_payload,
    login_headers,
    owner_setup,
    seed_access,
)


def _lead(client: TestClient, headers: dict[str, str], email: str, **values: object) -> dict:
    response = client.post("/api/leads", headers=headers, json=lead_payload(email, **values))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _activity(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    recorded_by_id: uuid.UUID | None = None,
    occurred_at: datetime,
    outcome: str | None,
    channel: str = "phone",
    activity_type: str = "follow_up",
    direction: str = "outbound",
    is_system: bool = False,
) -> LeadActivity:
    item = LeadActivity(
        tenant_id=tenant_id,
        lead_id=lead_id,
        activity_type=activity_type,
        channel=channel,
        direction=direction,
        occurred_at=occurred_at,
        performed_by=actor_id,
        recorded_by=recorded_by_id or actor_id,
        outcome=outcome,
        notes="Synthetic communication evidence",
        is_system=is_system,
    )
    database_session.add(item)
    database_session.commit()
    return item


def test_summary_uses_qualifying_activities_once_and_history_reconciles(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = False
    database_session.commit()
    lead = _lead(client, headers, "communication-summary@example.com")
    lead_id = uuid.UUID(lead["id"])
    now = datetime.now(timezone.utc)
    connected = _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=now - timedelta(days=2),
        outcome="connected",
    )
    linked_task = LeadTask(
        tenant_id=tenant.id,
        lead_id=lead_id,
        assigned_user_id=owner.id,
        task_type="follow_up",
        title="Linked completed Follow-up",
        due_at=now - timedelta(days=3),
        status="completed",
        related_activity_id=connected.id,
        completed_by=owner.id,
        completed_at=now - timedelta(days=2),
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add(linked_task)
    database_session.flush()
    database_session.add(
        FollowUpOutcome(
            tenant_id=tenant.id,
            lead_id=lead_id,
            task_id=linked_task.id,
            activity_id=connected.id,
            outcome_code="connected",
            contact_method="phone_call",
            occurred_at=connected.occurred_at,
            performed_by=owner.id,
            next_action_type="none",
            requested_by=owner.id,
            idempotency_key="communication-linked-outcome-001",
            request_hash="a" * 64,
        )
    )
    database_session.commit()
    _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=None,
        recorded_by_id=owner.id,
        occurred_at=now - timedelta(days=1),
        outcome="not_reached",
        channel="sms",
    )
    _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=now,
        outcome=None,
        channel="other",
        activity_type="note",
        direction="internal",
    )
    _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=now,
        outcome="sent",
        channel="email",
        is_system=True,
    )
    task_only = LeadTask(
        tenant_id=tenant.id,
        lead_id=lead_id,
        assigned_user_id=owner.id,
        task_type="follow_up",
        title="Legacy task-only completion",
        due_at=now - timedelta(days=3),
        status="completed",
        completed_by=owner.id,
        completed_at=now - timedelta(days=1),
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add(task_only)
    database_session.commit()

    response = client.get("/api/leads/communications", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["total"] == 1
    summary = data["items"][0]
    assert summary["lead_id"] == lead["id"]
    assert summary["total_attempts"] == 2
    assert summary["connected_count"] == 1
    assert summary["latest_method"] == "sms"
    assert summary["latest_outcome"] == "not_reached"

    history = client.get(f"/api/leads/{lead['id']}/communications", headers=headers)
    assert history.status_code == 200
    assert history.json()["data"]["total"] == summary["total_attempts"]
    assert {item["id"] for item in history.json()["data"]["items"]} >= {str(connected.id)}
    linked = next(
        item for item in history.json()["data"]["items"] if item["id"] == str(connected.id)
    )
    assert linked["source_type"] == "follow_up_outcome"
    assert linked["linked_follow_up"]["id"] == str(linked_task.id)
    unknown = history.json()["data"]["items"][0]["performer"]
    assert unknown == {"id": None, "label": "Unknown performer", "kind": "unknown"}


def test_filters_select_leads_but_keep_lifetime_aggregates_and_stable_order(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    first = _lead(client, headers, "communication-first@example.com", first_name="First")
    second = _lead(client, headers, "communication-second@example.com", first_name="Second")
    instant = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
    for lead, channel, outcome in (
        (first, "phone", "connected"),
        (first, "email", "not_reached"),
        (second, "phone", "busy"),
    ):
        _activity(
            database_session,
            tenant_id=tenant.id,
            lead_id=uuid.UUID(lead["id"]),
            actor_id=owner.id,
            occurred_at=instant,
            outcome=outcome,
            channel=channel,
        )

    filtered = client.get(
        "/api/leads/communications?method=email&date_from=2026-11-01&date_to=2026-11-01",
        headers=headers,
    )
    assert filtered.status_code == 200, filtered.text
    payload = filtered.json()["data"]
    assert payload["total"] == 1
    assert payload["items"][0]["lead_id"] == first["id"]
    assert payload["items"][0]["total_attempts"] == 2

    all_rows = client.get("/api/leads/communications?size=1", headers=headers).json()["data"]
    assert all_rows["total"] == 2
    expected_first = max(first["id"], second["id"])
    assert all_rows["items"][0]["lead_id"] == expected_first


def test_pending_follow_up_and_booking_summaries_coexist(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    lead = _lead(client, headers, "communication-actions@example.com")
    lead_id = uuid.UUID(lead["id"])
    now = datetime.now(timezone.utc)
    _activity(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead_id,
        actor_id=owner.id,
        occurred_at=now,
        outcome="connected",
    )
    task = LeadTask(
        tenant_id=tenant.id,
        lead_id=lead_id,
        assigned_user_id=owner.id,
        task_type="follow_up",
        title="Next call",
        due_at=now + timedelta(days=1),
        status="pending",
        contact_method="phone_call",
        created_by=owner.id,
        updated_by=owner.id,
    )
    booking = LeadBooking(
        tenant_id=tenant.id,
        lead_id=lead_id,
        scheduled_at=now + timedelta(days=2),
        timezone="UTC",
        responsible_user_id=owner.id,
        source="manual",
        status="confirmed",
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add_all((task, booking))
    database_session.commit()

    item = client.get("/api/leads/communications", headers=headers).json()["data"]["items"][0]
    assert item["next_pending_follow_up"]["id"] == str(task.id)
    assert item["next_active_booking"]["id"] == str(booking.id)


def test_assignment_tenant_and_converted_visibility(
    client: TestClient, database_session: Session
) -> None:
    roles = seed_access(database_session)
    tenant = create_tenant(database_session, "communication-scope")
    owner = create_user(database_session, "communication.owner")
    staff = create_user(database_session, "communication.staff")
    add_membership(database_session, owner, tenant, roles[RoleKey.OWNER])
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    owner_headers = login_headers(client, owner)
    staff_headers = login_headers(client, staff)
    assigned = _lead(
        client,
        owner_headers,
        "communication-assigned@example.com",
        assigned_user_id=str(staff.id),
    )
    other = _lead(client, owner_headers, "communication-other@example.com")
    for lead in (assigned, other):
        _activity(
            database_session,
            tenant_id=tenant.id,
            lead_id=uuid.UUID(lead["id"]),
            actor_id=owner.id,
            occurred_at=datetime.now(timezone.utc),
            outcome="connected",
        )
    scoped = client.get("/api/leads/communications", headers=staff_headers)
    assert scoped.status_code == 200
    assert [item["lead_id"] for item in scoped.json()["data"]["items"]] == [assigned["id"]]
    assert client.get(
        f"/api/leads/{other['id']}/communications", headers=staff_headers
    ).status_code == 403

    persisted = database_session.get(Lead, uuid.UUID(assigned["id"]))
    persisted.status = "converted"
    database_session.commit()
    assert client.get("/api/leads/communications", headers=staff_headers).json()["data"]["total"] == 0
    historical = client.get(
        f"/api/leads/{assigned['id']}/communications", headers=staff_headers
    )
    assert historical.status_code == 200
    assert historical.json()["data"]["total"] == 1


def test_filter_options_and_date_filter_errors(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, _, headers = owner_setup(client, database_session)
    options = client.get("/api/leads/communications/filter-options", headers=headers)
    assert options.status_code == 200
    assert {item["value"] for item in options.json()["data"]["methods"]} == {
        "email", "phone", "sms", "whatsapp", "other"
    }

    tenant.clinic_timezone = None
    database_session.commit()
    missing_timezone = client.get(
        "/api/leads/communications?date_from=2026-11-01", headers=headers
    )
    assert missing_timezone.status_code == 409
    assert missing_timezone.json()["detail"]["code"] == "clinic_timezone_not_configured"

    naive = client.get(
        "/api/leads/communications?occurred_from=2026-11-01T10:00:00", headers=headers
    )
    assert naive.status_code == 422
    assert naive.json()["detail"]["code"] == "timezone_required"
