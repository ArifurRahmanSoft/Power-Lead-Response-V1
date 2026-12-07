from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.customer import Customer, LeadConversion
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking, LeadBookingEvent, LeadBookingOperation
from app.models.outbound_message import OutboundMessage
from app.core.permissions import RoleKey
from tests.test_booking_menu import _create as create_booking
from tests.test_booking_menu import _service
from tests.test_customers import customer_payload
from tests.test_lead_engagements import create_lead
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    login_headers,
    owner_setup,
)


def _clinic_setup(client: TestClient, database_session: Session):
    roles, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = True
    database_session.commit()
    service = _service(database_session, tenant.id, owner.id)
    return roles, tenant, owner, headers, service


def _attended_booking(
    client: TestClient,
    headers: dict[str, str],
    *,
    lead: dict,
    owner_id: uuid.UUID,
    service_id: int,
    key_suffix: str,
) -> dict:
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner_id,
        service_id=service_id,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key=f"patient-booking-{key_suffix}",
    ).json()["data"]["booking"]
    attended = client.post(
        f"/api/bookings/{booking['id']}/attend",
        headers={**headers, "Idempotency-Key": f"patient-attend-{key_suffix}"},
        json={
            "row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
            "remarks": "Patient attended the clinic visit",
        },
    )
    assert attended.status_code == 200, attended.text
    return attended.json()["data"]["booking"]


def _convert_payload(lead: dict, booking: dict, **overrides: object) -> dict:
    payload: dict[str, object] = {
        "lead_row_version": lead["row_version"],
        "booking_row_version": booking["row_version"],
        "duplicate_resolution": "create_new",
        "pending_acquisition_task_disposition": "cancel",
        "pending_task_reason": "Lead became a Patient after attendance",
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize("deprecated_flag", [False, True])
def test_deprecated_clinic_flag_does_not_change_combined_eligibility_or_execution(
    client: TestClient,
    database_session: Session,
    deprecated_flag: bool,
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = deprecated_flag
    database_session.commit()
    service = _service(database_session, tenant.id, owner.id)
    suffix = "true" if deprecated_flag else "false"
    lead = create_lead(
        client,
        headers,
        f"deprecated-flag-{suffix}@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key=f"deprecated-flag-create-{suffix}",
    ).json()["data"]["booking"]
    assert booking["capabilities"]["can_mark_attended_and_convert"] is True
    assert booking["capabilities"]["attend_and_convert_blocking_reason"] is None
    list_item = next(
        item
        for item in client.get("/api/bookings?view=all", headers=headers).json()["data"]["items"]
        if item["id"] == booking["id"]
    )
    detail = client.get(f"/api/bookings/{booking['id']}", headers=headers).json()["data"]["booking"]
    assert list_item["capabilities"]["can_mark_attended_and_convert"] is True
    assert detail["capabilities"]["can_mark_attended_and_convert"] is True

    converted = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": f"deprecated-flag-convert-{suffix}"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        },
    )
    assert converted.status_code == 200, converted.text
    assert converted.json()["data"]["booking"]["status"] == "attended"
    assert converted.json()["data"]["booking"]["patient_conversion_completed"] is True


def test_deprecated_flag_false_allows_existing_attendance_conversion(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = False
    database_session.commit()
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(
        client,
        headers,
        "deprecated-existing-attendance@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="deprecated-existing-attendance",
    )
    assert booking["capabilities"]["can_convert_attended_booking"] is True
    assert booking["capabilities"]["attend_and_convert_blocking_reason"] is None
    converted = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "deprecated-existing-convert-001"},
        json=_convert_payload(lead, booking),
    )
    assert converted.status_code == 200, converted.text
    assert converted.json()["data"]["conversion"]["source_booking_id"] == booking["id"]


def test_flag_false_does_not_bypass_booking_write_or_conversion_permissions(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = False
    readonly = create_user(database_session, "deprecated.flag.readonly")
    add_membership(database_session, readonly, tenant, roles[RoleKey.READONLY])
    database_session.commit()
    service = _service(database_session, tenant.id, owner.id)
    lead = create_lead(
        client,
        headers,
        "deprecated-permission@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=readonly.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="deprecated-permission-create-001",
    ).json()["data"]["booking"]
    readonly_headers = login_headers(client, readonly)
    detail = client.get(
        f"/api/bookings/{booking['id']}", headers=readonly_headers
    )
    assert detail.status_code == 200
    capabilities = detail.json()["data"]["booking"]["capabilities"]
    assert capabilities["can_mark_attended_and_convert"] is False
    assert capabilities["attend_and_convert_blocking_reason"] == "booking_update_not_authorized"
    denied = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**readonly_headers, "Idempotency-Key": "deprecated-permission-denied-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        },
    )
    assert denied.status_code == 403

    attended = client.post(
        f"/api/bookings/{booking['id']}/attend",
        headers={**headers, "Idempotency-Key": "deprecated-permission-attend-001"},
        json={
            "row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        },
    ).json()["data"]["booking"]
    attended_detail = client.get(
        f"/api/bookings/{booking['id']}", headers=readonly_headers
    ).json()["data"]["booking"]
    assert attended_detail["capabilities"]["can_convert_attended_booking"] is False
    assert (
        attended_detail["capabilities"]["patient_conversion_blocking_reason"]
        == "booking_update_not_authorized"
    )
    denied_conversion = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**readonly_headers, "Idempotency-Key": "deprecated-permission-convert-001"},
        json=_convert_payload(lead, attended),
    )
    assert denied_conversion.status_code == 403


def test_attendance_conversion_idempotency_lists_and_provenance(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "attended-patient@example.com",
        assigned_user_id=str(owner.id),
        status="new",
    )
    booking = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="primary-001",
    )
    assert booking["capabilities"]["can_convert_to_patient"] is True
    assert booking["capabilities"]["patient_conversion_blocking_reason"] is None

    response = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-convert-primary-001"},
        json=_convert_payload(lead, booking),
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    patient = data["customer"]
    conversion = data["conversion"]
    assert data["idempotent_replay"] is False
    assert conversion["source_booking_id"] == booking["id"]
    assert conversion["booking_service_id"] == service.oid
    assert conversion["booking_service_label"] == service.service_name
    assert conversion["attended_at"] == booking["attended_at"]
    assert conversion["purchased_service"] is None
    assert conversion["reference"] is None

    replay = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-convert-primary-001"},
        json=_convert_payload(lead, booking),
    )
    assert replay.status_code == 200
    assert replay.json()["data"]["idempotent_replay"] is True
    assert replay.json()["data"]["customer"]["id"] == patient["id"]
    changed_body = _convert_payload(lead, booking, conversion_reason="Different request")
    conflict = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-convert-primary-001"},
        json=changed_body,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"
    assert database_session.scalar(select(func.count(Customer.id))) == 1
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 1

    lead_list = client.get("/api/leads?page=1&size=20", headers=headers)
    assert lead_list.status_code == 200
    assert all(item["id"] != lead["id"] for item in lead_list.json()["data"]["items"])
    eligible = client.get("/api/bookings/eligible-leads", headers=headers)
    assert all(item["id"] != lead["id"] for item in eligible.json()["data"]["items"])

    patients = client.get("/api/patients?search=attended-patient&page=1&size=20", headers=headers)
    assert patients.status_code == 200, patients.text
    item = patients.json()["data"]["items"][0]
    assert item["id"] == patient["id"]
    assert item["origin"]["type"] == "lead"
    assert item["origin"]["attendance_based_conversion_count"] == 1
    detail = client.get(f"/api/patients/{patient['id']}", headers=headers)
    assert detail.status_code == 200
    provenance = detail.json()["data"]["provenance"][0]
    assert provenance["source_lead_id"] == lead["id"]
    assert provenance["source_lead_tracking_id"] == lead["tracking_id"]
    assert provenance["source_booking_id"] == booking["id"]
    booking_after = client.get(f"/api/bookings/{booking['id']}", headers=headers)
    capabilities = booking_after.json()["data"]["booking"]["capabilities"]
    assert capabilities["can_convert_to_patient"] is False
    assert capabilities["patient_conversion_blocking_reason"] == "already_converted"
    assert capabilities["existing_patient_id"] == patient["id"]
    assert capabilities["can_view_patient"] is True
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


@pytest.mark.parametrize(
    ("terminal_action", "expected_code"),
    [
        (None, "booking_not_attended"),
        ("confirm", "booking_not_attended"),
        ("no-show", "booking_not_attended"),
        ("cancel", "booking_not_attended"),
    ],
)
def test_non_attendance_states_cannot_authorize_patient_conversion(
    client: TestClient,
    database_session: Session,
    terminal_action: str | None,
    expected_code: str,
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    suffix = terminal_action or "scheduled"
    lead = create_lead(
        client,
        headers,
        f"patient-{suffix}@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key=f"patient-state-create-{suffix}",
    ).json()["data"]["booking"]
    if terminal_action == "confirm":
        changed = client.post(
            f"/api/bookings/{booking['id']}/confirm",
            headers={**headers, "Idempotency-Key": f"patient-state-confirm-{suffix}"},
            json={"row_version": booking["row_version"]},
        )
        booking = changed.json()["data"]["booking"]
    elif terminal_action == "no-show":
        changed = client.post(
            f"/api/bookings/{booking['id']}/no-show",
            headers={**headers, "Idempotency-Key": f"patient-state-noshow-{suffix}"},
            json={"row_version": booking["row_version"], "reason": "Did not attend"},
        )
        booking = changed.json()["data"]["booking"]
    elif terminal_action == "cancel":
        changed = client.post(
            f"/api/bookings/{booking['id']}/cancel",
            headers={**headers, "Idempotency-Key": f"patient-state-cancel-{suffix}"},
            json={"row_version": booking["row_version"], "reason": "Cancelled"},
        )
        booking = changed.json()["data"]["booking"]

    rejected = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": f"patient-state-convert-{suffix}"},
        json=_convert_payload(lead, booking),
    )
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == expected_code
    assert database_session.scalar(select(func.count(Customer.id))) == 0

def test_link_existing_does_not_overwrite_patient_and_multiple_attendance_reuses_conversion(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    direct = client.post(
        "/api/customers",
        headers=headers,
        json=customer_payload(
            "existing.patient@example.com",
            first_name="Existing",
            last_name="Patient",
            assigned_user_id=str(owner.id),
        ),
    )
    assert direct.status_code == 201, direct.text
    existing = direct.json()["data"]
    lead = create_lead(
        client,
        headers,
        "different.lead@example.com",
        first_name="Different",
        last_name="Lead",
        assigned_user_id=str(owner.id),
    )
    first = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="link-first-001",
    )
    second = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="link-second-001",
    )
    candidates = client.get(
        f"/api/bookings/{first['id']}/patient-candidates?search=existing.patient",
        headers=headers,
    )
    assert candidates.status_code == 200
    assert candidates.json()["data"]["items"][0]["id"] == existing["id"]

    linked = client.post(
        f"/api/bookings/{first['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-link-existing-001"},
        json=_convert_payload(
            lead,
            first,
            duplicate_resolution="link_existing",
            existing_patient_id=existing["id"],
        ),
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["data"]["customer"]["id"] == existing["id"]
    stored = database_session.get(Customer, uuid.UUID(existing["id"]))
    assert stored is not None
    assert stored.first_name == "Existing"
    assert stored.email == "existing.patient@example.com"

    through_second = client.post(
        f"/api/bookings/{second['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-link-second-001"},
        json=_convert_payload(
            lead,
            second,
            duplicate_resolution="link_existing",
            existing_patient_id=existing["id"],
        ),
    )
    assert through_second.status_code == 200, through_second.text
    assert through_second.json()["data"]["idempotent_replay"] is True
    assert through_second.json()["data"]["customer"]["id"] == existing["id"]
    assert database_session.scalar(select(func.count(Customer.id))) == 1
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 1


def test_duplicate_is_actionable_and_stale_versions_write_nothing(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    existing = client.post(
        "/api/customers",
        headers=headers,
        json=customer_payload("shared.patient@example.com", assigned_user_id=str(owner.id)),
    ).json()["data"]
    lead = create_lead(
        client,
        headers,
        "shared.patient@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="duplicate-001",
    )
    stale = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-stale-version-001"},
        json=_convert_payload(lead, booking, booking_row_version=booking["row_version"] + 1),
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_booking_version"
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 0

    stale_lead = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-stale-lead-version-001"},
        json=_convert_payload(
            lead,
            booking,
            lead_row_version=lead["row_version"] + 1,
        ),
    )
    assert stale_lead.status_code == 409
    assert stale_lead.json()["detail"] == "Lead was modified by another request"
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 0

    duplicate = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-duplicate-email-001"},
        json=_convert_payload(lead, booking),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["existing_customer_id"] == existing["id"]
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 0
    assert database_session.get(Lead, uuid.UUID(lead["id"])).status == lead["status"]
    assert database_session.scalar(select(func.count(LeadActivity.id))) == 0


def test_patient_conversion_permission_tenant_scope_and_email_optional(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "temporary-clinic-email@example.com",
        assigned_user_id=str(owner.id),
    )
    stored_lead = database_session.get(Lead, uuid.UUID(lead["id"]))
    assert stored_lead is not None
    stored_lead.email = None
    stored_lead.email_original = None
    database_session.commit()
    booking = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="email-optional-001",
    )

    staff = create_user(database_session, "patient.conversion.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    staff_headers = login_headers(client, staff)
    denied = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**staff_headers, "Idempotency-Key": "patient-denied-staff-001"},
        json=_convert_payload(lead, booking),
    )
    assert denied.status_code == 403
    combined_denied = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**staff_headers, "Idempotency-Key": "combined-denied-staff-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
        },
    )
    # Booking visibility is independently scoped; an unrelated staff member
    # receives the same not-found response as any inaccessible booking.
    assert combined_denied.status_code == 404

    other_tenant = create_tenant(database_session, "patient-other-tenant")
    other_tenant.clinic_intake_enabled = True
    other_owner = create_user(database_session, "patient.other.owner")
    add_membership(database_session, other_owner, other_tenant, roles[RoleKey.OWNER])
    database_session.commit()
    cross_tenant = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={
            **login_headers(client, other_owner),
            "Idempotency-Key": "patient-cross-tenant-001",
        },
        json=_convert_payload(lead, booking),
    )
    assert cross_tenant.status_code == 404
    combined_cross_tenant = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={
            **login_headers(client, other_owner),
            "Idempotency-Key": "combined-cross-tenant-001",
        },
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
        },
    )
    assert combined_cross_tenant.status_code == 404

    converted = client.post(
        f"/api/bookings/{booking['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "patient-email-optional-001"},
        json=_convert_payload(lead, booking),
    )
    assert converted.status_code == 200, converted.text
    assert converted.json()["data"]["customer"]["email"] is None


def test_combined_attendance_conversion_replay_and_booking_patient_state(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "combined.patient@example.com",
        assigned_user_id=str(owner.id),
        status="new",
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="combined-create-001",
    ).json()["data"]["booking"]
    assert booking["capabilities"]["can_mark_attended_and_convert"] is True
    assert booking["capabilities"]["can_convert_attended_booking"] is False
    assert booking["capabilities"]["attend_and_convert_blocking_reason"] is None
    before_list = client.get("/api/bookings?view=all", headers=headers)
    before_list_item = next(
        item for item in before_list.json()["data"]["items"] if item["id"] == booking["id"]
    )
    before_detail = client.get(f"/api/bookings/{booking['id']}", headers=headers)
    assert before_list_item["capabilities"]["can_mark_attended_and_convert"] is True
    assert (
        before_detail.json()["data"]["booking"]["capabilities"]
        ["can_mark_attended_and_convert"]
        is True
    )
    payload = {
        "lead_row_version": lead["row_version"],
        "booking_row_version": booking["row_version"],
        "attended_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        "attendance_remarks": "Arrived for the scheduled visit",
        "duplicate_resolution": "create_new",
        "pending_acquisition_task_disposition": "cancel",
    }
    response = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-convert-001"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["idempotent_replay"] is False
    assert data["booking"]["status"] == "attended"
    assert data["booking"]["row_version"] == booking["row_version"] + 1
    assert data["booking"]["patient_conversion_completed"] is True
    assert data["booking"]["patient_display_state"] == "attended_patient"
    assert data["booking"]["patient_display_label"] == "Attended · Patient"
    assert data["booking"]["capabilities"]["can_view_patient"] is True
    assert data["patient_conversion"]["patient_id"] == data["booking"]["capabilities"]["existing_patient_id"]
    assert data["patient_conversion"]["source_booking_id"] == booking["id"]
    assert data["patient_conversion"]["booking_service_id"] == service.oid

    replay = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-convert-001"},
        json=payload,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["idempotent_replay"] is True
    assert replay.json()["data"]["patient_conversion"]["conversion_id"] == data["patient_conversion"]["conversion_id"]

    changed = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-convert-001"},
        json={**payload, "conversion_reason": "Different request"},
    )
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "idempotency_conflict"

    attended_list = client.get("/api/bookings?view=attended", headers=headers)
    listed = next(
        item for item in attended_list.json()["data"]["items"] if item["id"] == booking["id"]
    )
    assert listed["patient_conversion_completed"] is True
    after_detail = client.get(f"/api/bookings/{booking['id']}", headers=headers)
    detail_data = after_detail.json()["data"]["booking"]
    assert detail_data["patient_conversion_completed"] is True
    assert detail_data["patient_display_state"] == "attended_patient"
    assert detail_data["capabilities"]["can_mark_attended_and_convert"] is False
    assert listed["patient_display_label"] == "Attended · Patient"
    assert database_session.scalar(
        select(func.count(LeadBookingEvent.id)).where(
            LeadBookingEvent.event_type == "attended"
        )
    ) == 1
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 1
    assert database_session.scalar(select(func.count(Customer.id))) == 1
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


def test_combined_duplicate_failure_rolls_back_attendance(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    existing = client.post(
        "/api/customers",
        headers=headers,
        json=customer_payload("combined.duplicate@example.com", assigned_user_id=str(owner.id)),
    )
    assert existing.status_code == 201
    lead = create_lead(
        client,
        headers,
        "combined.duplicate@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="combined-duplicate-create-001",
    ).json()["data"]["booking"]
    rejected = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-duplicate-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
            "duplicate_resolution": "create_new",
        },
    )
    assert rejected.status_code == 409, rejected.text
    stored_booking = database_session.get(LeadBooking, uuid.UUID(booking["id"]))
    assert stored_booking is not None
    database_session.refresh(stored_booking)
    assert stored_booking.status == "scheduled"
    assert stored_booking.attended_at is None
    assert database_session.scalar(
        select(func.count(LeadBookingEvent.id)).where(
            LeadBookingEvent.event_type == "attended"
        )
    ) == 0
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 0
    assert database_session.scalar(
        select(func.count(LeadBookingOperation.id)).where(
            LeadBookingOperation.operation_type == "attend_and_convert"
        )
    ) == 0


def test_combined_existing_attendance_is_preserved_and_can_link_patient(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    patient = client.post(
        "/api/customers",
        headers=headers,
        json=customer_payload(
            "combined.existing.patient@example.com",
            first_name="Existing",
            last_name="Patient",
            assigned_user_id=str(owner.id),
        ),
    ).json()["data"]
    lead = create_lead(
        client,
        headers,
        "combined.link.lead@example.com",
        assigned_user_id=str(owner.id),
    )
    attended = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="combined-link-001",
    )
    original_attended_at = attended["attended_at"]
    original_attended_by = attended["attended_by"]
    original_recorded_at = attended["attendance_recorded_at"]
    conflicting = client.post(
        f"/api/bookings/{attended['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-link-conflict-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": attended["row_version"],
            "attended_at": original_attended_at,
            "duplicate_resolution": "link_existing",
            "existing_patient_id": patient["id"],
        },
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["detail"]["code"] == "attendance_already_recorded"

    linked = client.post(
        f"/api/bookings/{attended['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-link-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": attended["row_version"],
            "duplicate_resolution": "link_existing",
            "existing_patient_id": patient["id"],
        },
    )
    assert linked.status_code == 200, linked.text
    result_booking = linked.json()["data"]["booking"]
    assert result_booking["attended_at"] == original_attended_at
    assert result_booking["attended_by"] == original_attended_by
    assert result_booking["attendance_recorded_at"] == original_recorded_at
    assert linked.json()["data"]["patient_conversion"]["patient_id"] == patient["id"]
    assert database_session.scalar(
        select(func.count(LeadBookingEvent.id)).where(
            LeadBookingEvent.event_type == "attended"
        )
    ) == 1

def test_combined_attends_other_booking_for_already_converted_lead_without_new_patient(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "combined.multiple.booking@example.com",
        assigned_user_id=str(owner.id),
    )
    first = _attended_booking(
        client,
        headers,
        lead=lead,
        owner_id=owner.id,
        service_id=service.oid,
        key_suffix="combined-multi-first-001",
    )
    second = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="combined-multi-second-create-001",
    ).json()["data"]["booking"]
    converted = client.post(
        f"/api/bookings/{first['id']}/convert-to-patient",
        headers={**headers, "Idempotency-Key": "combined-multi-convert-first-001"},
        json=_convert_payload(lead, first),
    )
    assert converted.status_code == 200, converted.text
    patient_id = converted.json()["data"]["customer"]["id"]
    current_lead = database_session.get(Lead, uuid.UUID(lead["id"]))
    assert current_lead is not None
    database_session.refresh(current_lead)

    combined = client.post(
        f"/api/bookings/{second['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-multi-second-001"},
        json={
            "lead_row_version": current_lead.row_version,
            "booking_row_version": second["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
            "duplicate_resolution": "create_new",
        },
    )
    assert combined.status_code == 200, combined.text
    assert combined.json()["data"]["booking"]["status"] == "attended"
    assert combined.json()["data"]["patient_conversion"]["patient_id"] == patient_id
    assert combined.json()["data"]["patient_conversion"]["source_booking_id"] == first["id"]
    assert database_session.scalar(select(func.count(Customer.id))) == 1
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 1


def test_combined_confirmed_booking_stale_version_then_success(
    client: TestClient, database_session: Session
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "combined.confirmed@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="combined-confirmed-create-001",
    ).json()["data"]["booking"]
    confirmed = client.post(
        f"/api/bookings/{booking['id']}/confirm",
        headers={**headers, "Idempotency-Key": "combined-confirm-001"},
        json={"row_version": booking["row_version"]},
    ).json()["data"]["booking"]
    payload = {
        "lead_row_version": lead["row_version"],
        "booking_row_version": booking["row_version"],
        "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
    }
    stale = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-confirmed-stale-001"},
        json=payload,
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_booking_version"
    stored = database_session.get(LeadBooking, uuid.UUID(booking["id"]))
    assert stored is not None
    database_session.refresh(stored)
    assert stored.status == "confirmed"

    success = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-confirmed-success-001"},
        json={**payload, "booking_row_version": confirmed["row_version"]},
    )
    assert success.status_code == 200, success.text
    assert success.json()["data"]["booking"]["status"] == "attended"


@pytest.mark.parametrize("terminal_action", ["no-show", "cancel"])
def test_combined_rejects_terminal_booking_without_partial_writes(
    client: TestClient,
    database_session: Session,
    terminal_action: str,
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        f"combined.{terminal_action}@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key=f"combined-terminal-create-{terminal_action}",
    ).json()["data"]["booking"]
    endpoint = "no-show" if terminal_action == "no-show" else "cancel"
    concluded = client.post(
        f"/api/bookings/{booking['id']}/{endpoint}",
        headers={**headers, "Idempotency-Key": f"combined-terminal-{terminal_action}"},
        json={"row_version": booking["row_version"], "reason": "Concluded visit"},
    ).json()["data"]["booking"]
    rejected = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={
            **headers,
            "Idempotency-Key": f"combined-terminal-convert-{terminal_action}",
        },
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": concluded["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        },
    )
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "booking_concluded"
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 0
    assert database_session.scalar(select(func.count(Customer.id))) == 0


def test_combined_recovers_committed_competing_result_without_duplicate_writes(
    client: TestClient,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, owner, headers, service = _clinic_setup(client, database_session)
    lead = create_lead(
        client,
        headers,
        "combined.race.recovery@example.com",
        assigned_user_id=str(owner.id),
    )
    booking = create_booking(
        client,
        headers,
        lead_id=lead["id"],
        user_id=owner.id,
        service_id=service.oid,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2),
        duration=30,
        key="combined-race-create-001",
    ).json()["data"]["booking"]

    import app.services.booking_service as booking_service

    original_once = booking_service._attend_and_convert_once
    raised = False

    def committed_then_uncertain(*args: object, **kwargs: object):
        nonlocal raised
        result = original_once(*args, **kwargs)
        if not raised:
            raised = True
            raise IntegrityError(
                "simulated competing commit",
                {},
                Exception("uncertain response"),
            )
        return result

    monkeypatch.setattr(
        booking_service,
        "_attend_and_convert_once",
        committed_then_uncertain,
    )
    response = client.post(
        f"/api/bookings/{booking['id']}/attend-and-convert",
        headers={**headers, "Idempotency-Key": "combined-race-recovery-001"},
        json={
            "lead_row_version": lead["row_version"],
            "booking_row_version": booking["row_version"],
            "attended_at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["idempotent_replay"] is True
    assert database_session.scalar(select(func.count(Customer.id))) == 1
    assert database_session.scalar(select(func.count(LeadConversion.id))) == 1
    assert database_session.scalar(
        select(func.count(LeadBookingEvent.id)).where(
            LeadBookingEvent.event_type == "attended"
        )
    ) == 1

