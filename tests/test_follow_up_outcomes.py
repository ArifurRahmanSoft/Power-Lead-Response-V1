from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.models.authorization_audit import AuthorizationAudit
from app.models.follow_up_outcome import FollowUpOutcome
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.service import Service
from tests.test_follow_ups import _lead, _task
from tests.test_leads import add_membership, create_user, owner_setup


def _outcome(
    client: TestClient,
    auth: dict[str, str],
    task: dict,
    *,
    key: str,
    **overrides: object,
):
    payload: dict[str, object] = {
        "row_version": task["row_version"],
        "occurred_at": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        "contact_method": "phone_call",
        "outcome_code": "connected",
        "remarks": "Patient answered the call.",
        "next_action": {"type": "none"},
    }
    payload.update(overrides)
    return client.post(
        f"/api/follow-ups/{task['id']}/outcome",
        headers={**auth, "Idempotency-Key": key},
        json=payload,
    )


def _service(database_session: Session, tenant_id: uuid.UUID, actor_id: uuid.UUID, name: str) -> Service:
    item = Service(
        tenant_id=tenant_id,
        service_name=name,
        service_short_name=name[:8].upper(),
        status="active",
        created_by=actor_id,
        updated_by=actor_id,
    )
    database_session.add(item)
    database_session.commit()
    return item


def test_connected_and_not_reached_record_exactly_one_activity_and_actual_actor(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, auth = owner_setup(client, database_session)
    assignee = create_user(database_session, "outcome.assignee")
    add_membership(database_session, assignee, tenant, roles[RoleKey.STAFF])
    lead = _lead(client, auth, "outcome-connected@example.com", assigned_user_id=str(owner.id))
    task = _task(client, auth, lead["id"], assignee.id, due_at=datetime.now(timezone.utc) - timedelta(days=1))
    occurred_at = datetime.now(timezone.utc) - timedelta(hours=2)

    response = _outcome(
        client,
        auth,
        task,
        key="outcome-connected-001",
        occurred_at=occurred_at.isoformat(),
        outcome_code="connected",
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["follow_up"]["status"] == "completed"
    assert data["outcome"]["code"] == "connected"
    assert data["outcome"]["performed_by"]["id"] == str(owner.id)
    assert data["follow_up"]["assigned_user"]["id"] == str(assignee.id)
    assert data["activity_id"] == data["outcome"]["activity_id"]
    assert data["follow_up"]["due_at"] != data["outcome"]["occurred_at"]
    assert data["follow_up"]["completed_at"] is not None

    persisted_task = database_session.get(LeadTask, uuid.UUID(task["id"]))
    activity = database_session.get(LeadActivity, uuid.UUID(data["activity_id"]))
    assert persisted_task.related_activity_id == activity.id
    assert activity.performed_by == owner.id
    assert activity.recorded_by == owner.id
    assert activity.direction == "outbound"
    assert activity.outcome == "connected"
    assert activity.provider_verified is False
    assert database_session.scalar(
        select(func.count(LeadActivity.id)).where(LeadActivity.lead_id == uuid.UUID(lead["id"]))
    ) == 1
    assert database_session.get(Lead, uuid.UUID(lead["id"])).status == lead["status"]

    second_lead = _lead(client, auth, "outcome-not-reached@example.com")
    second_task = _task(client, auth, second_lead["id"], owner.id)
    not_reached = _outcome(
        client,
        auth,
        second_task,
        key="outcome-not-reached-001",
        outcome_code="not_reached",
        remarks=None,
    )
    assert not_reached.status_code == 200
    assert not_reached.json()["data"]["follow_up"]["status"] == "completed"
    assert database_session.get(Lead, uuid.UUID(second_lead["id"])).status == "new"


def test_none_replay_conflict_and_legacy_completion_compatibility(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, auth = owner_setup(client, database_session)
    lead = _lead(client, auth, "outcome-replay@example.com")
    task = _task(client, auth, lead["id"], owner.id)
    occurred = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    first = _outcome(
        client, auth, task, key="outcome-replay-001", occurred_at=occurred
    )
    replay = _outcome(
        client, auth, task, key="outcome-replay-001", occurred_at=occurred
    )
    assert first.status_code == 200
    assert replay.status_code == 200
    assert replay.json()["data"]["idempotent_replay"] is True
    assert replay.json()["data"]["activity_id"] == first.json()["data"]["activity_id"]
    assert database_session.scalar(select(func.count(FollowUpOutcome.id))) == 1
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 1

    changed = _outcome(
        client,
        auth,
        task,
        key="outcome-replay-001",
        occurred_at=occurred,
        outcome_code="busy",
    )
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "idempotency_conflict"
    other_key = _outcome(
        client, auth, task, key="outcome-other-key-001", occurred_at=occurred
    )
    assert other_key.status_code == 409
    assert other_key.json()["detail"]["code"] in {"task_not_open", "outcome_already_recorded"}

    legacy_lead = _lead(client, auth, "legacy-complete@example.com")
    legacy_task = _task(client, auth, legacy_lead["id"], owner.id)
    legacy = client.post(
        f"/api/tasks/{legacy_task['id']}/complete",
        headers=auth,
        json={
            "row_version": legacy_task["row_version"],
            "activity": {
                "activity_type": "follow_up",
                "channel": "phone",
                "direction": "outbound",
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "performed_by": str(owner.id),
                "outcome": "Legacy completion",
            },
        },
    )
    assert legacy.status_code == 200
    phase_two = _outcome(client, auth, legacy_task, key="legacy-after-complete-001")
    assert phase_two.status_code == 409
    assert database_session.scalar(
        select(func.count(FollowUpOutcome.id)).where(
            FollowUpOutcome.task_id == uuid.UUID(legacy_task["id"])
        )
    ) == 0


def test_next_follow_up_timezone_snapshot_and_missing_timezone_atomicity(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, auth = owner_setup(client, database_session)
    tenant.clinic_timezone = "Asia/Dhaka"
    database_session.commit()
    lead = _lead(client, auth, "next-follow-up@example.com")
    task = _task(
        client,
        auth,
        lead["id"],
        owner.id,
        due_at=datetime.fromisoformat("2026-11-29T09:00:00+06:00"),
    )
    request = {
        "occurred_at": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        "next_action": {
            "type": "follow_up",
            "due_at": "2026-12-05T10:00:00+06:00",
            "assigned_user_id": str(owner.id),
            "contact_method": "whatsapp",
            "purpose": "Second clinic Follow-up",
            "remarks": "Use the dedicated WhatsApp number.",
            "priority": "high",
        }
    }
    first = _outcome(client, auth, task, key="outcome-next-follow-up-001", **request)
    assert first.status_code == 200, first.text
    next_task = first.json()["data"]["next_follow_up"]
    assert next_task["timezone"] == "Asia/Dhaka"
    assert next_task["purpose"] == "Second clinic Follow-up"
    assert first.json()["data"]["outcome"]["next_task_id"] == next_task["id"]

    tenant.clinic_timezone = "UTC"
    database_session.commit()
    replay = _outcome(client, auth, task, key="outcome-next-follow-up-001", **request)
    assert replay.status_code == 200
    assert replay.json()["data"]["next_follow_up"]["timezone"] == "Asia/Dhaka"

    missing_lead = _lead(client, auth, "missing-timezone-outcome@example.com")
    source_task = _task(client, auth, missing_lead["id"], owner.id)
    tenant.clinic_timezone = None
    database_session.commit()
    blocked = _outcome(
        client,
        auth,
        source_task,
        key="outcome-missing-timezone-schedule-001",
        next_action={
            "type": "follow_up",
            "due_at": "2026-12-10T10:00:00+00:00",
            "assigned_user_id": str(owner.id),
            "contact_method": "phone_call",
            "purpose": "Cannot schedule yet",
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "clinic_timezone_not_configured"
    assert database_session.get(LeadTask, uuid.UUID(source_task["id"])).status == "pending"
    assert database_session.scalar(
        select(func.count(FollowUpOutcome.id)).where(
            FollowUpOutcome.task_id == uuid.UUID(source_task["id"])
        )
    ) == 0
    outcome_only = _outcome(
        client, auth, source_task, key="outcome-missing-timezone-none-001"
    )
    assert outcome_only.status_code == 200, outcome_only.text


def test_booking_branch_service_update_and_history_links(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, auth = owner_setup(client, database_session)
    service = _service(database_session, tenant.id, owner.id, "Clinic Consultation")
    lead = _lead(client, auth, "outcome-booking@example.com")
    task = _task(client, auth, lead["id"], owner.id)
    response = _outcome(
        client,
        auth,
        task,
        key="outcome-booking-001",
        service_interest_id=service.oid,
        lead_row_version=lead["row_version"],
        next_action={
            "type": "booking",
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
            "service_id": service.oid,
            "responsible_user_id": str(owner.id),
            "remarks": "Initial consultation booking",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["booking"]["service_id"] == service.oid
    assert data["booking"]["timezone"] == "UTC"
    assert data["outcome"]["booking_id"] == data["booking"]["id"]
    assert data["updated_lead_row_version"] == lead["row_version"] + 1
    persisted = database_session.get(Lead, uuid.UUID(lead["id"]))
    assert persisted.service_interest_id == service.oid
    assert database_session.get(LeadBooking, uuid.UUID(data["booking"]["id"])) is not None
    listed = client.get(f"/api/leads/{lead['id']}/bookings", headers=auth)
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 1
    detail = client.get(f"/api/follow-ups/{task['id']}", headers=auth)
    assert detail.json()["data"]["outcome"]["booking_id"] == data["booking"]["id"]
    assert database_session.scalar(
        select(func.count(AuthorizationAudit.id)).where(
            AuthorizationAudit.action == "lead.service_interest.updated_from_follow_up"
        )
    ) == 1


def test_invalid_branch_stale_versions_and_ineligible_lead_roll_back(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, auth = owner_setup(client, database_session)
    lead = _lead(client, auth, "outcome-rollback@example.com")
    task = _task(client, auth, lead["id"], owner.id)
    invalid = _outcome(
        client,
        auth,
        task,
        key="outcome-invalid-branch-001",
        next_action={
            "type": "none",
            "due_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
    )
    assert invalid.status_code == 422
    assert database_session.get(LeadTask, uuid.UUID(task["id"])).status == "pending"
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0

    stale = _outcome(
        client,
        auth,
        task,
        key="outcome-stale-task-001",
        row_version=task["row_version"] + 1,
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_task_version"

    converted_lead = _lead(client, auth, "outcome-converted@example.com")
    converted_task = _task(client, auth, converted_lead["id"], owner.id)
    database_session.get(Lead, uuid.UUID(converted_lead["id"])).status = "converted"
    database_session.commit()
    blocked_next = _outcome(
        client,
        auth,
        converted_task,
        key="outcome-converted-next-001",
        next_action={
            "type": "follow_up",
            "due_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
            "assigned_user_id": str(owner.id),
            "contact_method": "email",
            "purpose": "Not allowed",
        },
    )
    assert blocked_next.status_code == 409
    assert blocked_next.json()["detail"]["code"] == "lead_ineligible_for_acquisition_scheduling"
    assert database_session.get(LeadTask, uuid.UUID(converted_task["id"])).status == "pending"
    historical = _outcome(
        client, auth, converted_task, key="outcome-converted-history-001"
    )
    assert historical.status_code == 200
    assert database_session.get(Lead, uuid.UUID(converted_lead["id"])).status == "converted"
