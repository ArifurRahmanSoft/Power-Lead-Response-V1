from datetime import datetime, time, timedelta, timezone
import uuid
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.core.scheduling_timezone import (
    SchedulingTimezoneOffsetMismatchError,
    clinic_local_day_bounds,
    normalize_scheduled_instant,
)
from app.models.authorization_audit import AuthorizationAudit
from app.models.lead import Lead
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from tests.test_clinic_intake import _payload, _seed_clinic_catalog
from tests.test_leads import lead_payload
from tests.test_settings_administration import (
    add_membership,
    create_tenant,
    create_user,
    headers,
    login,
    owner_setup,
)


def _set_timezone(
    client: TestClient,
    token: str,
    *,
    timezone_name: str | None,
    row_version: int,
):
    return client.put(
        "/api/settings/workspace/clinic-timezone",
        headers=headers(token),
        json={"timezone": timezone_name, "row_version": row_version},
    )


def _general_lead(client: TestClient, token: str, email: str) -> dict:
    response = client.post(
        "/api/leads",
        headers=headers(token),
        json=lead_payload(email),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def test_workspace_timezone_read_update_options_permissions_and_audit(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, token = owner_setup(client, database_session)
    tenant.clinic_timezone = None
    database_session.commit()

    initial = client.get(
        "/api/settings/workspace/clinic-timezone",
        headers=headers(token),
    )
    assert initial.status_code == 200
    assert initial.json()["data"] == {
        "timezone": None,
        "configured": False,
        "row_version": 1,
    }

    invalid = _set_timezone(
        client,
        token,
        timezone_name="+06:00",
        row_version=1,
    )
    assert invalid.status_code == 422

    updated = _set_timezone(
        client,
        token,
        timezone_name="America/Los_Angeles",
        row_version=1,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"] == {
        "timezone": "America/Los_Angeles",
        "configured": True,
        "row_version": 2,
    }
    stale = _set_timezone(client, token, timezone_name="UTC", row_version=1)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "workspace_settings_conflict"

    options = client.get(
        "/api/settings/workspace/timezone-options?search=Los_Angeles&page=1&size=10",
        headers=headers(token),
    )
    assert options.status_code == 200
    assert options.json()["data"]["items"] == [
        {"value": "America/Los_Angeles", "label": "America/Los_Angeles"}
    ]

    readonly = create_user(database_session, f"timezone.readonly.{uuid.uuid4().hex[:8]}")
    add_membership(database_session, tenant, readonly, roles[RoleKey.READONLY])
    readonly_token, _ = login(client, readonly.login_id)
    readable = client.get(
        "/api/settings/workspace/clinic-timezone",
        headers=headers(readonly_token),
    )
    assert readable.status_code == 200
    denied = _set_timezone(
        client,
        readonly_token,
        timezone_name="UTC",
        row_version=2,
    )
    assert denied.status_code == 403

    other_tenant = create_tenant(database_session, f"timezone-other-{uuid.uuid4().hex[:8]}")
    other_tenant.clinic_timezone = "Asia/Dhaka"
    database_session.commit()
    # The authenticated workspace is authoritative; no tenant selector exists.
    isolated = client.get(
        "/api/settings/workspace/clinic-timezone",
        headers=headers(token),
    )
    assert isolated.json()["data"]["timezone"] == "America/Los_Angeles"

    audit = database_session.scalar(
        select(AuthorizationAudit).where(
            AuthorizationAudit.tenant_id == tenant.id,
            AuthorizationAudit.action == "workspace.clinic_timezone.updated",
        )
    )
    assert audit is not None
    assert audit.actor_user_id == owner.id
    assert audit.details["previous_timezone"] is None
    assert audit.details["new_timezone"] == "America/Los_Angeles"


def test_missing_timezone_allows_lead_only_but_blocks_all_new_scheduling(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    existing_lead = _general_lead(client, token, "existing-before-timezone-clear@example.com")
    existing_task_response = client.post(
        f"/api/leads/{existing_lead['id']}/tasks",
        headers=headers(token),
        json={
            "assigned_user_id": str(owner.id),
            "task_type": "review",
            "title": "Existing task",
            "due_at": "2026-12-01T10:30:00+00:00",
        },
    )
    assert existing_task_response.status_code == 201
    existing_task = existing_task_response.json()["data"]
    tenant.clinic_timezone = None
    database_session.commit()

    cancelled = client.post(
        f"/api/tasks/{existing_task['id']}/cancel",
        headers=headers(token),
        json={"row_version": existing_task["row_version"]},
    )
    assert cancelled.status_code == 200

    lead_only_payload = _payload(options, service, owner.id)
    lead_only_payload["immediate_action"] = {"type": "none"}
    lead_only = client.post(
        "/api/leads/clinic",
        headers={**headers(token), "Idempotency-Key": "timezone-lead-only-001"},
        json=lead_only_payload,
    )
    assert lead_only.status_code == 201, lead_only.text
    assert lead_only.json()["data"]["intake"]["date_of_birth"] == "1990-05-10"

    follow_up_payload = _payload(options, service, owner.id)
    follow_up_payload["email"] = "missing-timezone-follow-up@example.com"
    follow_up_payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-01T10:30:00+06:00",
        "assigned_user_id": str(owner.id),
        "contact_method": "phone_call",
        "purpose": "Blocked scheduling",
    }
    blocked = client.post(
        "/api/leads/clinic",
        headers={**headers(token), "Idempotency-Key": "timezone-blocked-action-001"},
        json=follow_up_payload,
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "clinic_timezone_not_configured"
    assert database_session.scalar(
        select(Lead.id).where(Lead.email == "missing-timezone-follow-up@example.com")
    ) is None

    general = _general_lead(client, token, "missing-timezone-general@example.com")
    task = client.post(
        f"/api/leads/{general['id']}/tasks",
        headers=headers(token),
        json={
            "assigned_user_id": str(owner.id),
            "task_type": "review",
            "title": "Blocked task",
            "due_at": "2026-12-01T10:30:00+06:00",
        },
    )
    assert task.status_code == 409
    booking = client.post(
        f"/api/leads/{general['id']}/bookings",
        headers=headers(token),
        json={
            "scheduled_at": "2026-12-02T14:00:00+06:00",
            "responsible_user_id": str(owner.id),
        },
    )
    assert booking.status_code == 409


def test_immediate_actions_use_timezone_and_replay_preserves_snapshot(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    tenant.clinic_timezone = "Asia/Dhaka"
    database_session.commit()

    payload = _payload(options, service, owner.id)
    payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-01T10:30:00+06:00",
        "assigned_user_id": str(owner.id),
        "contact_method": "phone_call",
        "purpose": "Timezone snapshot",
    }
    request_headers = {
        **headers(token),
        "Idempotency-Key": "timezone-idempotent-follow-up-001",
    }
    created = client.post("/api/leads/clinic", headers=request_headers, json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["immediate_action"]["timezone"] == "Asia/Dhaka"
    task_id = uuid.UUID(created.json()["immediate_action"]["task_id"])

    appointment_payload = _payload(options, service, owner.id)
    appointment_payload["email"] = "central-timezone-appointment@example.com"
    appointment_payload["immediate_action"] = {
        "type": "appointment",
        "scheduled_at": "2026-12-02T14:00:00+06:00",
        "service_id": service.oid,
        "responsible_user_id": str(owner.id),
    }
    appointment = client.post(
        "/api/leads/clinic",
        headers={
            **headers(token),
            "Idempotency-Key": "timezone-central-appointment-001",
        },
        json=appointment_payload,
    )
    assert appointment.status_code == 201, appointment.text
    assert appointment.json()["immediate_action"]["timezone"] == "Asia/Dhaka"

    tenant.clinic_timezone = "America/Los_Angeles"
    database_session.commit()
    replay = client.post("/api/leads/clinic", headers=request_headers, json=payload)
    assert replay.status_code == 201, replay.text
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["immediate_action"]["task_id"] == str(task_id)
    assert replay.json()["immediate_action"]["timezone"] == "Asia/Dhaka"
    assert database_session.scalar(select(func.count(LeadTask.id))) == 1
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 1


def test_booking_override_history_and_non_scheduling_edits_preserve_snapshots(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    tenant.clinic_timezone = "UTC"
    database_session.commit()
    lead = _general_lead(client, token, "timezone-history@example.com")

    task_response = client.post(
        f"/api/leads/{lead['id']}/tasks",
        headers=headers(token),
        json={
            "assigned_user_id": str(owner.id),
            "task_type": "review",
            "title": "Historical task",
            "due_at": "2026-12-01T10:00:00+00:00",
        },
    )
    assert task_response.status_code == 201, task_response.text
    task = task_response.json()["data"]
    assert task["timezone"] == "UTC"

    booking_response = client.post(
        f"/api/leads/{lead['id']}/bookings",
        headers=headers(token),
        json={
            "scheduled_at": "2026-12-02T14:00:00+06:00",
            "timezone": "Asia/Dhaka",
            "responsible_user_id": str(owner.id),
        },
    )
    assert booking_response.status_code == 201, booking_response.text
    booking = booking_response.json()["data"]
    assert booking["timezone"] == "Asia/Dhaka"
    old_booking_instant = booking["scheduled_at"]

    mismatch = client.post(
        f"/api/leads/{lead['id']}/bookings",
        headers=headers(token),
        json={
            "scheduled_at": "2026-12-02T14:00:00+00:00",
            "timezone": "Asia/Dhaka",
            "responsible_user_id": str(owner.id),
        },
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["detail"]["code"] == "scheduling_timezone_offset_mismatch"

    timezone_update = _set_timezone(
        client,
        token,
        timezone_name="Asia/Dhaka",
        row_version=1,
    )
    assert timezone_update.status_code == 200, timezone_update.text

    edited_task = client.patch(
        f"/api/tasks/{task['id']}",
        headers=headers(token),
        json={"row_version": task["row_version"], "title": "Notes-only edit"},
    )
    assert edited_task.status_code == 200
    assert edited_task.json()["data"]["timezone"] == "UTC"
    assert edited_task.json()["data"]["due_at"] == task["due_at"]

    confirmed = client.post(
        f"/api/leads/{lead['id']}/bookings/{booking['id']}/confirm",
        headers=headers(token),
        json={"row_version": booking["row_version"]},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["data"]["timezone"] == "Asia/Dhaka"
    assert confirmed.json()["data"]["scheduled_at"] == old_booking_instant

    rescheduled = client.post(
        f"/api/leads/{lead['id']}/bookings/{booking['id']}/reschedule",
        headers=headers(token),
        json={
            "row_version": confirmed.json()["data"]["row_version"],
            "scheduled_at": "2026-12-05T10:00:00+06:00",
        },
    )
    assert rescheduled.status_code == 200, rescheduled.text
    assert rescheduled.json()["data"]["timezone"] == "Asia/Dhaka"


def test_timezone_offset_dst_and_central_local_day_rules() -> None:
    spring_start, spring_end = clinic_local_day_bounds(
        datetime(2026, 3, 8, 12, tzinfo=timezone.utc),
        "America/New_York",
    )
    assert spring_end - spring_start == timedelta(hours=23)
    fall_start, fall_end = clinic_local_day_bounds(
        datetime(2026, 11, 1, 12, tzinfo=timezone.utc),
        "America/New_York",
    )
    assert fall_end - fall_start == timedelta(hours=25)

    first_repeated = normalize_scheduled_instant(
        datetime.fromisoformat("2026-11-01T01:30:00-04:00"),
        "America/New_York",
    )
    second_repeated = normalize_scheduled_instant(
        datetime.fromisoformat("2026-11-01T01:30:00-05:00"),
        "America/New_York",
    )
    assert second_repeated - first_repeated == timedelta(hours=1)
    with pytest.raises(SchedulingTimezoneOffsetMismatchError):
        normalize_scheduled_instant(
            datetime.fromisoformat("2026-03-08T02:30:00-05:00"),
            "America/New_York",
        )


def test_due_today_uses_central_timezone_when_query_override_is_omitted(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    tenant.clinic_timezone = "Asia/Dhaka"
    database_session.commit()
    lead = _general_lead(client, token, "central-day-filter@example.com")
    zone = ZoneInfo("Asia/Dhaka")
    local_today = datetime.now(timezone.utc).astimezone(zone).date()
    due_at = datetime.combine(local_today, time(hour=23, minute=30), zone)
    task = client.post(
        f"/api/leads/{lead['id']}/tasks",
        headers=headers(token),
        json={
            "assigned_user_id": str(owner.id),
            "task_type": "review",
            "title": "Central timezone today",
            "due_at": due_at.isoformat(),
        },
    )
    assert task.status_code == 201, task.text

    listing = client.get("/api/tasks?due_today=true", headers=headers(token))
    assert listing.status_code == 200, listing.text
    assert [item["title"] for item in listing.json()["data"]["items"]] == [
        "Central timezone today"
    ]
