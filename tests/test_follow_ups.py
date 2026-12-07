from datetime import datetime, time, timedelta, timezone
import uuid
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from tests.test_clinic_immediate_actions import _create, _payload, _seed_clinic_catalog
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    lead_payload,
    login_headers,
    owner_setup,
    seed_access,
)


def _lead(client: TestClient, auth: dict[str, str], email: str, **values: object) -> dict:
    response = client.post("/api/leads", headers=auth, json=lead_payload(email, **values))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _task(
    client: TestClient,
    auth: dict[str, str],
    lead_id: str,
    user_id: uuid.UUID,
    *,
    task_type: str = "follow_up",
    title: str = "Call patient",
    due_at: datetime | None = None,
) -> dict:
    response = client.post(
        f"/api/leads/{lead_id}/tasks",
        headers=auth,
        json={
            "assigned_user_id": str(user_id),
            "task_type": task_type,
            "title": title,
            "due_at": (due_at or datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "contact_method": "phone_call" if task_type == "follow_up" else None,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def test_shared_follow_up_classification_and_clinic_entry_visibility(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, auth = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    payload["email"] = "clinic-follow-up-list@example.com"
    payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-01T10:30:00+00:00",
        "assigned_user_id": str(owner.id),
        "contact_method": "phone_call",
        "purpose": "Clinic intake Follow-up",
        "remarks": "Permitted operational remark",
        "priority": "high",
    }
    created = _create(client, auth["Authorization"].split(" ", 1)[1], payload, key="clinic-shared-list-001")
    assert created.status_code == 201, created.text
    lead_id = created.json()["data"]["id"]
    _task(client, auth, lead_id, owner.id, task_type="review", title="Unrelated review")

    response = client.get("/api/follow-ups?view=all_pending", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["purpose"] == "Clinic intake Follow-up"
    assert body["items"][0]["lead"]["id"] == lead_id
    assert body["items"][0]["lead"]["service_interest_label"] == service.service_name

    # Historical Follow-ups remain visible after conversion; only new
    # acquisition Follow-ups are blocked.
    database_session.get(Lead, uuid.UUID(lead_id)).status = "converted"
    database_session.commit()
    historical = client.get("/api/follow-ups?view=all_pending", headers=auth)
    assert historical.json()["data"]["total"] == 1


def test_follow_up_filters_stable_order_and_missing_timezone_behavior(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, auth = owner_setup(client, database_session)
    tenant.clinic_timezone = "America/New_York"
    database_session.commit()
    lead = _lead(client, auth, "follow-up-filters@example.com")
    zone = ZoneInfo("America/New_York")
    local_today = datetime.now(timezone.utc).astimezone(zone).date()
    today_due = datetime.combine(local_today, time(0, 1), zone)
    tomorrow_due = datetime.combine(local_today + timedelta(days=1), time(9), zone)
    yesterday_due = datetime.combine(local_today - timedelta(days=1), time(9), zone)
    today_task = _task(client, auth, lead["id"], owner.id, title="Today", due_at=today_due)
    upcoming_task = _task(client, auth, lead["id"], owner.id, title="Upcoming", due_at=tomorrow_due)
    overdue_task = _task(client, auth, lead["id"], owner.id, title="Overdue", due_at=yesterday_due)

    today = client.get("/api/follow-ups?view=today", headers=auth)
    assert today.status_code == 200
    assert [item["id"] for item in today.json()["data"]["items"]] == [today_task["id"]]
    overdue = client.get("/api/follow-ups?view=overdue", headers=auth)
    assert overdue.status_code == 200
    overdue_ids = {item["id"] for item in overdue.json()["data"]["items"]}
    assert overdue_task["id"] in overdue_ids
    assert today_task["id"] in overdue_ids
    upcoming = client.get("/api/follow-ups?view=upcoming", headers=auth)
    assert [item["id"] for item in upcoming.json()["data"]["items"]] == [upcoming_task["id"]]

    offset_mismatch = client.post(
        "/api/follow-ups",
        headers={**auth, "Idempotency-Key": "follow-up-offset-mismatch-001"},
        json={
            "lead_id": lead["id"],
            "due_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
            "assigned_user_id": str(owner.id),
            "contact_method": "email",
            "purpose": "Invalid clinic offset",
        },
    )
    assert offset_mismatch.status_code == 422
    assert offset_mismatch.json()["detail"]["code"] == "scheduling_timezone_offset_mismatch"

    first = database_session.get(LeadTask, uuid.UUID(today_task["id"]))
    second = database_session.get(LeadTask, uuid.UUID(upcoming_task["id"]))
    assert first is not None and second is not None
    second.due_at = first.due_at
    database_session.commit()
    ordered = client.get("/api/follow-ups?view=all_pending&size=3", headers=auth)
    ids = [uuid.UUID(item["id"]) for item in ordered.json()["data"]["items"]]
    equal_due_ids = sorted([first.id, second.id])
    listed_equal_ids = [item for item in ids if item in equal_due_ids]
    assert listed_equal_ids == equal_due_ids

    tenant.clinic_timezone = None
    database_session.commit()
    assert client.get("/api/follow-ups?view=today", headers=auth).status_code == 409
    assert client.get("/api/follow-ups?view=all_pending", headers=auth).status_code == 200
    assert client.get("/api/follow-ups?view=overdue", headers=auth).status_code == 200


def test_eligible_lead_search_and_ineligible_creation(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, auth = owner_setup(client, database_session)
    one = _lead(
        client,
        auth,
        "selector.one@example.com",
        first_name="Amina",
        last_name="Rahman",
        phone="+880 1711-123456",
        whatsapp_number="+8801811123456",
    )
    two = _lead(
        client,
        auth,
        "selector.two@example.com",
        first_name="Amina",
        last_name="Karim",
        phone="01711-123456",
    )
    converted = _lead(client, auth, "selector.converted@example.com")
    disqualified = _lead(client, auth, "selector.disqualified@example.com")
    archived = _lead(client, auth, "selector.archived@example.com")
    database_session.get(Lead, uuid.UUID(converted["id"])).status = "converted"
    database_session.get(Lead, uuid.UUID(disqualified["id"])).status = "disqualified"
    database_session.get(Lead, uuid.UUID(archived["id"])).deleted_at = datetime.now(timezone.utc)
    database_session.commit()

    by_name = client.get("/api/follow-ups/eligible-leads?search=Amina", headers=auth)
    assert by_name.status_code == 200
    assert by_name.json()["data"]["total"] == 2
    by_phone = client.get("/api/follow-ups/eligible-leads?search=1711123456", headers=auth)
    assert {item["id"] for item in by_phone.json()["data"]["items"]} == {one["id"], two["id"]}
    by_whatsapp = client.get("/api/follow-ups/eligible-leads?search=1811123456", headers=auth)
    assert [item["id"] for item in by_whatsapp.json()["data"]["items"]] == [one["id"]]

    for blocked, code in (
        (converted, "lead_converted"),
        (disqualified, "lead_disqualified"),
        (archived, "lead_archived"),
    ):
        response = client.post(
            "/api/follow-ups",
            headers={**auth, "Idempotency-Key": f"blocked-{code}-001"},
            json={
                "lead_id": blocked["id"],
                "due_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                "assigned_user_id": str(owner.id),
                "contact_method": "phone_call",
                "purpose": "Should not be created",
            },
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == code


def test_follow_up_create_idempotency_warning_and_no_side_effects(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, auth = owner_setup(client, database_session)
    lead = _lead(client, auth, "idempotent-follow-up@example.com")
    request = {
        "lead_id": lead["id"],
        "due_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "assigned_user_id": str(owner.id),
        "contact_method": "whatsapp",
        "purpose": "Confirm benefits",
        "remarks": "Call only if WhatsApp is unavailable",
        "priority": "urgent",
    }
    request_headers = {**auth, "Idempotency-Key": "follow-up-create-001"}
    before_activities = database_session.scalar(select(func.count(LeadActivity.id))) or 0
    before_bookings = database_session.scalar(select(func.count(LeadBooking.id))) or 0
    first = client.post("/api/follow-ups", headers=request_headers, json=request)
    replay = client.post("/api/follow-ups", headers=request_headers, json=request)
    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json()["data"]["idempotent_replay"] is True
    assert replay.json()["data"]["task"]["id"] == first.json()["data"]["task"]["id"]
    assert database_session.scalar(select(func.count(LeadTask.id))) == 1
    assert (database_session.scalar(select(func.count(LeadActivity.id))) or 0) == before_activities
    assert (database_session.scalar(select(func.count(LeadBooking.id))) or 0) == before_bookings
    assert database_session.get(Lead, uuid.UUID(lead["id"])).status == lead["status"]

    conflict = client.post(
        "/api/follow-ups",
        headers=request_headers,
        json={**request, "purpose": "Different request"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    second = client.post(
        "/api/follow-ups",
        headers={**auth, "Idempotency-Key": "follow-up-create-002"},
        json={**request, "purpose": "Second legitimate Follow-up"},
    )
    assert second.status_code == 201
    assert second.json()["data"]["pending_follow_up_count"] == 2
    assert second.json()["data"]["warnings"]


def test_task_assignment_grants_limited_context_and_not_lead_ownership(
    client: TestClient, database_session: Session
) -> None:
    roles = seed_access(database_session)
    tenant = create_tenant(database_session, "follow-up-scope")
    owner = create_user(database_session, "followup.owner")
    staff = create_user(database_session, "followup.staff")
    outsider = create_user(database_session, "followup.outsider")
    add_membership(database_session, owner, tenant, roles[RoleKey.OWNER])
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    add_membership(database_session, outsider, tenant, roles[RoleKey.STAFF])
    owner_auth = login_headers(client, owner)
    staff_auth = login_headers(client, staff)
    outsider_auth = login_headers(client, outsider)
    lead = _lead(client, owner_auth, "limited-context@example.com", assigned_user_id=str(owner.id))
    task = _task(client, owner_auth, lead["id"], staff.id)

    staff_list = client.get("/api/follow-ups", headers=staff_auth)
    assert staff_list.status_code == 200
    assert [item["id"] for item in staff_list.json()["data"]["items"]] == [task["id"]]
    assert staff_list.json()["data"]["items"][0]["capabilities"]["can_update"] is True
    assert client.get(f"/api/leads/{lead['id']}", headers=staff_auth).status_code == 403
    assert client.get("/api/follow-ups", headers=outsider_auth).json()["data"]["total"] == 0
    persisted = database_session.get(Lead, uuid.UUID(lead["id"]))
    assert persisted.assigned_user_id == owner.id

    assignees = client.get("/api/follow-ups/eligible-assignees", headers=staff_auth)
    assert assignees.status_code == 200
    assert assignees.json()["data"] == [{"id": str(staff.id), "label": staff.name}]
