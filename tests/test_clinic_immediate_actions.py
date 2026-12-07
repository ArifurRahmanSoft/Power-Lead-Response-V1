import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.clinic_lead_create_operation import ClinicLeadCreateOperation
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.outbound_message import OutboundMessage
from app.models.service import Service
from tests.test_clinic_intake import _payload, _seed_clinic_catalog
from tests.test_lead_voice import clinic_voice_setup
from tests.test_settings_administration import (
    create_tenant,
    create_user,
    headers,
    owner_setup,
)


def _create(
    client: TestClient,
    token: str,
    payload: dict,
    *,
    key: str,
):
    return client.post(
        "/api/leads/clinic",
        headers={**headers(token), "Idempotency-Key": key},
        json=payload,
    )


def test_clinic_lead_only_create_is_idempotent_and_has_no_side_effects(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    payload["immediate_action"] = {"type": "none"}

    created = _create(client, token, payload, key="clinic-none-operation-001")
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["immediate_action"] == {
        "type": "none",
        "task_id": None,
        "booking_id": None,
        "status": None,
        "due_at": None,
        "scheduled_at": None,
        "timezone": None,
        "contact_method": None,
        "assignee": None,
        "service": None,
    }
    assert body["idempotent_replay"] is False
    lead_id = uuid.UUID(body["data"]["id"])
    lead = database_session.get(Lead, lead_id)
    assert lead is not None
    assert lead.status == "new"
    assert lead.safety_flag_id is None
    assert lead.next_action_id is None
    assert lead.follow_up_due is None
    assert lead.consent_status == "unknown"
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0

    replay = _create(client, token, payload, key="clinic-none-operation-001")
    assert replay.status_code == 201, replay.text
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["data"]["id"] == str(lead_id)
    assert database_session.scalar(select(func.count(Lead.id))) == 1
    assert database_session.scalar(
        select(func.count(ClinicLeadCreateOperation.id))
    ) == 1

    changed = dict(payload)
    changed["internal_note"] = "Different payload"
    conflict = _create(client, token, changed, key="clinic-none-operation-001")
    assert conflict.status_code == 409
    assert database_session.scalar(select(func.count(Lead.id))) == 1


def test_clinic_create_recovers_a_concurrent_idempotency_winner(
    client: TestClient,
    database_session: Session,
    monkeypatch,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    key = "clinic-concurrent-operation-001"
    first = _create(client, token, payload, key=key)
    assert first.status_code == 201, first.text

    from app.repositories.clinic_intake_repository import (
        get_clinic_create_operation as actual_lookup,
    )

    calls = 0

    def stale_then_current(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return actual_lookup(*args, **kwargs)

    monkeypatch.setattr(
        "app.services.clinic_intake_service.get_clinic_create_operation",
        stale_then_current,
    )
    recovered = _create(client, token, payload, key=key)

    assert recovered.status_code == 201, recovered.text
    assert recovered.json()["idempotent_replay"] is True
    assert recovered.json()["data"]["id"] == first.json()["data"]["id"]
    assert database_session.scalar(select(func.count(Lead.id))) == 1
    assert database_session.scalar(
        select(func.count(ClinicLeadCreateOperation.id))
    ) == 1


def test_immediate_action_requires_update_permission_and_rolls_back(
    client: TestClient,
    database_session: Session,
) -> None:
    request_headers, _, user, options, service = clinic_voice_setup(
        database_session,
        can_assign=True,
    )
    payload = _payload(options, service, user.id)
    payload["email"] = "permission-action@example.com"
    payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-01T10:30:00+06:00",
        "assigned_user_id": str(user.id),
        "contact_method": "phone_call",
        "purpose": "Permission-gated follow-up",
    }

    response = client.post(
        "/api/leads/clinic",
        headers={**request_headers, "Idempotency-Key": "clinic-permission-operation-001"},
        json=payload,
    )

    assert response.status_code == 403
    assert database_session.scalar(
        select(Lead.id).where(Lead.email == "permission-action@example.com")
    ) is None
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(
        select(ClinicLeadCreateOperation.id).where(
            ClinicLeadCreateOperation.idempotency_key
            == "clinic-permission-operation-001"
        )
    ) is None


def test_clinic_create_with_follow_up_creates_real_assigned_task(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    tenant.clinic_timezone = "Asia/Dhaka"
    database_session.commit()
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-01T10:30:00+06:00",
        "assigned_user_id": str(owner.id),
        "contact_method": "phone_call",
        "purpose": "Complete intake follow-up",
        "remarks": "Synthetic follow-up",
        "priority": "high",
    }

    response = _create(client, token, payload, key="clinic-follow-up-operation-001")

    assert response.status_code == 201, response.text
    action = response.json()["immediate_action"]
    assert action["type"] == "follow_up"
    assert action["status"] == "pending"
    assert action["contact_method"] == "phone_call"
    assert action["assignee"] == {"id": str(owner.id), "label": owner.name}
    task = database_session.get(LeadTask, uuid.UUID(action["task_id"]))
    assert task is not None
    assert task.lead_id == uuid.UUID(response.json()["data"]["id"])
    assert task.assigned_user_id == owner.id
    assert task.task_type == "follow_up"
    assert task.title == "Complete intake follow-up"
    assert task.contact_method == "phone_call"
    assert task.priority == "high"
    assert task.created_by == owner.id
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0
    assert database_session.get(Lead, task.lead_id).status == "new"


def test_clinic_create_with_appointment_validates_service_and_rolls_back_on_failure(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    payload["immediate_action"] = {
        "type": "appointment",
        "scheduled_at": "2026-12-02T14:00:00+06:00",
        "timezone": "Asia/Dhaka",
        "service_id": service.oid,
        "responsible_user_id": str(owner.id),
        "remarks": "Synthetic appointment",
    }

    response = _create(client, token, payload, key="clinic-appointment-operation-001")

    assert response.status_code == 201, response.text
    action = response.json()["immediate_action"]
    assert action["type"] == "appointment"
    assert action["status"] == "scheduled"
    assert action["service"] == {"id": service.oid, "label": service.service_name}
    booking = database_session.get(LeadBooking, uuid.UUID(action["booking_id"]))
    assert booking is not None
    assert booking.service_id == service.oid
    assert booking.responsible_user_id == owner.id
    assert booking.provider_verified is False
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0
    assert database_session.get(Lead, booking.lead_id).status == "new"

    other_tenant = create_tenant(database_session, f"other-clinic-{uuid.uuid4().hex[:8]}")
    other_user = create_user(database_session, f"other.clinic.{uuid.uuid4().hex[:8]}")
    other_service = Service(
        tenant_id=other_tenant.id,
        service_name="Other tenant service",
        service_short_name="OTHER",
        status="active",
        created_by=other_user.id,
        updated_by=other_user.id,
    )
    database_session.add(other_service)
    database_session.commit()
    failed_payload = _payload(options, service, owner.id)
    failed_payload["email"] = "rollback-action@example.com"
    failed_payload["immediate_action"] = {
        **payload["immediate_action"],
        "service_id": other_service.oid,
    }
    failed = _create(
        client,
        token,
        failed_payload,
        key="clinic-invalid-appointment-001",
    )
    assert failed.status_code == 422
    assert database_session.scalar(
        select(Lead.id).where(Lead.email == "rollback-action@example.com")
    ) is None
    assert database_session.scalar(
        select(ClinicLeadCreateOperation.id).where(
            ClinicLeadCreateOperation.idempotency_key
            == "clinic-invalid-appointment-001"
        )
    ) is None

    cross_tenant_assignee_payload = _payload(options, service, owner.id)
    cross_tenant_assignee_payload["email"] = "cross-tenant-action@example.com"
    cross_tenant_assignee_payload["immediate_action"] = {
        "type": "follow_up",
        "due_at": "2026-12-03T09:00:00+06:00",
        "assigned_user_id": str(other_user.id),
        "contact_method": "email",
        "purpose": "Must not cross tenant boundaries",
    }
    cross_tenant = _create(
        client,
        token,
        cross_tenant_assignee_payload,
        key="clinic-cross-tenant-action-001",
    )
    assert cross_tenant.status_code == 400
    assert database_session.scalar(
        select(Lead.id).where(Lead.email == "cross-tenant-action@example.com")
    ) is None
