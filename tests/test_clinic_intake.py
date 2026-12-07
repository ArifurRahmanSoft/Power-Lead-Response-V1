import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.main import app
from app.models.lead import Lead, LeadEvent
from app.models.lead_clinic_intake import LeadClinicIntake
from app.models.role import Permission, Role, RolePermission
from app.models.service import Service
from app.repositories.lead_dropdown_repository import LOOKUP_MODELS
from tests.test_settings_administration import (
    add_membership,
    create_tenant,
    create_user,
    headers,
    login,
    owner_setup,
)


def _seed_clinic_catalog(
    database_session: Session,
    tenant,
    owner,
) -> tuple[dict[str, object], Service]:
    options: dict[str, object] = {}
    codes = {
        "lead_source": "website_inquiry",
        "safety_flag": "no_concern_reported",
        "next_action": "call_intake_screening",
    }
    for group, model in LOOKUP_MODELS.items():
        option = model(
            code=codes.get(group, f"{group}_choice"),
            label=f"{group} choice",
            sort_order=1,
        )
        database_session.add(option)
        options[group] = option
    service = Service(
        tenant_id=tenant.id,
        service_name="TMS consultation",
        service_short_name="TMS",
        status="active",
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add(service)
    database_session.commit()
    database_session.refresh(service)
    return options, service


def _payload(options: dict[str, object], service: Service, assignee_id) -> dict:
    return {
        "first_name": "Clinic",
        "last_name": "Patient",
        "email": None,
        "phone": "+12025550125",
        "whatsapp_number": "+12025550126",
        "date_of_birth": "1990-05-10",
        "contact_method": "phone_call",
        "best_contact_time_id": options["best_contact_time"].id,
        "preferred_language_id": options["preferred_language"].id,
        "lead_source_id": options["lead_source"].id,
        "received_at": "2026-11-21T09:00:00+06:00",
        "service_interest_id": service.oid,
        "primary_concern_id": options["primary_concern"].id,
        "initial_lead_status_id": options["initial_lead_status"].id,
        "assigned_owner_id": str(assignee_id),
        "okay_voicemail": False,
        "okay_sms": False,
        "patient_referral_consent": False,
    }


def _enable(client: TestClient, token: str) -> None:
    response = client.put(
        "/api/settings/workspace/clinic-intake",
        headers=headers(token),
        json={"enabled": True},
    )
    assert response.status_code == 200
    assert response.json()["data"]["clinic_intake_enabled"] is True


def test_workspace_enablement_and_clinic_create_detail_are_isolated_from_generic_list(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)

    feature = client.get(
        "/api/settings/workspace/features",
        headers=headers(token),
    )
    assert feature.status_code == 200
    assert feature.json() == {
        "success": True,
        "data": {"clinic_intake_enabled": False},
    }

    # The compatibility setting remains readable but is deprecated and has no
    # functional effect on clinic intake access.
    assert client.get(
        "/api/leads/dropdown-options", headers=headers(token)
    ).status_code == 200
    created = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert data["email"] is None
    assert data["phone"] == "+12025550125"
    assert data["whatsapp_number"] == "+12025550126"
    assert data["assigned_owner_id"] == str(owner.id)
    assert data["intake"]["entered_by_user_id"] == str(owner.id)
    assert data["intake"]["okay_voicemail"] is False
    assert data["intake"]["okay_sms"] is False
    assert data["intake"]["patient_referral_consent"] is False
    assert data["intake"]["initial_lead_status"]["code"] == "initial_lead_status_choice"

    detail = client.get(
        f"/api/leads/{data['id']}/clinic-intake",
        headers=headers(token),
    )
    assert detail.status_code == 200
    assert detail.json()["data"]["intake"]["service_interest"]["id"] == service.oid

    generic_list = client.get("/api/leads", headers=headers(token))
    assert generic_list.status_code == 200
    generic_item = generic_list.json()["data"]["items"][0]
    assert generic_item["email"] is None
    assert "intake" not in generic_item
    stored = database_session.get(Lead, uuid.UUID(data["id"]))
    assert stored is not None and stored.status == "new"
    assert stored.clinic_intake_created_by == owner.id
    assert stored.service_interest_id == service.oid
    assert database_session.scalar(select(func.count(LeadClinicIntake.lead_id))) == 0


def test_complete_manual_create_detail_round_trip(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    referral_source = LOOKUP_MODELS["lead_source"](
        code="therapist_referral",
        label="Therapist referral",
        sort_order=2,
    )
    database_session.add(referral_source)
    database_session.commit()
    _enable(client, token)
    payload = _payload(options, service, owner.id)
    payload.update(
        {
            "email": "patient@example.com",
            "contact_method": "email",
            "okay_voicemail": True,
            "okay_sms": True,
            "lead_source_id": referral_source.id,
            "inquiry_summary": "Complete synthetic inquiry",
            "referrer_name": "Synthetic Referrer",
            "referrer_role_id": options["referrer_role"].id,
            "referrer_organization": "Synthetic Clinic",
            "referrer_phone": "+12025550126",
            "patient_referral_consent": True,
            "diagnosis_status_id": options["diagnosis_status"].id,
            "current_provider_status_id": options["current_provider_status"].id,
            "medication_trial_status_id": options["medication_trial_status"].id,
            "psychotherapy_status_id": options["psychotherapy_status"].id,
            "previous_tms_id": options["previous_tms"].id,
            "insurance_status_id": options["insurance_status"].id,
            "implant_flag_id": options["implant_flag"].id,
            "neurological_flag_id": options["neurological_flag"].id,
            "clinical_handoff_note": "Synthetic handoff",
            "internal_note": "Synthetic internal note",
        }
    )
    created = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert created.status_code == 201, created.text
    detail = client.get(
        f"/api/leads/{created.json()['data']['id']}/clinic-intake",
        headers=headers(token),
    )
    assert detail.status_code == 200
    data = detail.json()["data"]
    assert data["first_name"] == payload["first_name"]
    assert data["last_name"] == payload["last_name"]
    assert data["email"] == payload["email"]
    assert data["phone"] == payload["phone"]
    intake = data["intake"]
    assert data["whatsapp_number"] == payload["whatsapp_number"]
    assert intake["contact_method"] == "email"
    assert intake["lead_source"]["code"] == "therapist_referral"
    assert intake["referrer_name"] == payload["referrer_name"]
    assert intake["patient_referral_consent"] is True
    for response_field in (
        "diagnosis_status",
        "current_provider_status",
        "medication_trial_status",
        "psychotherapy_status",
        "previous_tms",
        "insurance_status",
        "implant_flag",
        "neurological_flag",
    ):
        assert intake[response_field] is not None
    assert intake["clinical_handoff_note"] == "Synthetic handoff"
    assert intake["internal_note"] == "Synthetic internal note"


def test_generic_lead_path_still_requires_email_and_legacy_leads_need_no_intake(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, token = owner_setup(client, database_session)
    missing_email = client.post(
        "/api/leads",
        headers=headers(token),
        json={"first_name": "Legacy", "last_name": "Lead"},
    )
    assert missing_email.status_code == 422

    created = client.post(
        "/api/leads",
        headers=headers(token),
        json={
            "first_name": "Legacy",
            "last_name": "Lead",
            "email": "legacy-clinic-test@example.com",
        },
    )
    assert created.status_code == 201
    lead_id = created.json()["data"]["id"]
    assert client.get(
        f"/api/leads/{lead_id}/clinic-intake", headers=headers(token)
    ).status_code == 404
    rejected_clinic_field = client.patch(
        f"/api/leads/{lead_id}",
        headers=headers(token),
        json={"row_version": 1, "preferred_name": "Not allowed"},
    )
    assert rejected_clinic_field.status_code == 422
    updated = client.patch(
        f"/api/leads/{lead_id}",
        headers=headers(token),
        json={"row_version": 1, "company": "Existing Company"},
    )
    assert updated.status_code == 200


def test_clinic_validation_rejects_email_contact_invalid_lookup_and_cross_tenant_service(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)
    payload = _payload(options, service, owner.id)

    payload["contact_method"] = "email"
    response = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert response.status_code == 422

    payload["contact_method"] = "phone_call"
    payload["received_at"] = "2026-11-21T09:00:00"
    response = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert response.status_code == 422
    payload["received_at"] = "2026-11-21T09:00:00+06:00"

    payload["contact_method"] = "phone_call"
    payload["safety_flag_id"] = 999999
    response = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "safety_flag_id"

    payload["safety_flag_id"] = options["safety_flag"].id
    other_tenant = create_tenant(database_session, "clinic-service-other")
    other_service = Service(
        tenant_id=other_tenant.id,
        service_name="Other Service",
        service_short_name="OTHER",
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add(other_service)
    database_session.commit()
    payload["service_interest_id"] = other_service.oid
    response = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "service_interest_id"


def test_create_requires_assignment_permission_and_workspace_setting_write_stays_admin_only(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, owner_token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, owner_token)
    create_permission = database_session.scalar(
        select(Permission).where(Permission.key == "leads.create")
    )
    assert create_permission is not None
    create_only_role = Role(
        tenant_id=tenant.id,
        key="clinic-create-without-assign",
        name="Clinic Create Without Assign",
        is_system=False,
    )
    database_session.add(create_only_role)
    database_session.flush()
    database_session.add(
        RolePermission(
            role_id=create_only_role.id,
            permission_id=create_permission.id,
        )
    )
    database_session.commit()
    creator = create_user(database_session, "clinic.create.only")
    add_membership(database_session, tenant, creator, create_only_role)
    creator_token, _ = login(client, creator.login_id)

    feature = client.get(
        "/api/settings/workspace/features",
        headers=headers(creator_token),
    )
    assert feature.status_code == 200
    assert feature.json()["data"]["clinic_intake_enabled"] is True
    denied_create = client.post(
        "/api/leads/clinic",
        headers=headers(creator_token),
        json=_payload(options, service, owner.id),
    )
    assert denied_create.status_code == 403
    denied_setting = client.put(
        "/api/settings/workspace/clinic-intake",
        headers=headers(creator_token),
        json={"enabled": False},
    )
    assert denied_setting.status_code == 403


def test_clinic_create_rolls_back_lead_and_intake_on_audit_failure(
    client: TestClient,
    database_session: Session,
    monkeypatch,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)

    def fail_audit(*args, **kwargs):
        del args, kwargs
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(
        "app.services.clinic_intake_service.add_authorization_audit",
        fail_audit,
    )
    with TestClient(app, raise_server_exceptions=False) as safe_client:
        response = safe_client.post(
            "/api/leads/clinic",
            headers=headers(token),
            json=_payload(options, service, owner.id),
        )
    assert response.status_code == 500
    assert database_session.scalar(select(func.count(Lead.id))) == 0
    assert database_session.scalar(select(func.count(LeadClinicIntake.lead_id))) == 0


def test_referral_source_requires_name_and_non_referral_change_clears_values(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)
    referral_source = LOOKUP_MODELS["lead_source"](
        code="provider_referral",
        label="Provider referral",
        sort_order=2,
    )
    database_session.add(referral_source)
    database_session.commit()
    payload = _payload(options, service, owner.id)
    payload["lead_source_id"] = referral_source.id

    missing = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert missing.status_code == 422
    payload.update(
        {
            "referrer_name": "Dr. Example",
            "referrer_organization": "Clinic",
            "patient_referral_consent": True,
        }
    )
    created = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert created.status_code == 201, created.text
    lead_id = created.json()["data"]["id"]
    version = created.json()["data"]["row_version"]

    changed = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={
            "row_version": version,
            "lead_source_id": options["lead_source"].id,
        },
    )
    assert changed.status_code == 200, changed.text
    intake = changed.json()["data"]["intake"]
    assert intake["referrer_name"] is None
    assert intake["referrer_organization"] is None
    assert intake["patient_referral_consent"] is False


def test_inactive_historical_selection_is_readable_and_does_not_block_unrelated_edit(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)
    payload = _payload(options, service, owner.id)
    payload["safety_flag_id"] = options["safety_flag"].id
    created = client.post(
        "/api/leads/clinic",
        headers=headers(token),
        json=payload,
    )
    assert created.status_code == 201
    lead_id = created.json()["data"]["id"]
    options["safety_flag"].is_active = False
    database_session.commit()

    updated = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={
            "row_version": created.json()["data"]["row_version"],
            "internal_note": "Administrative note",
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["intake"]["safety_flag"]["is_active"] is False

    inactive_new = LOOKUP_MODELS["safety_flag"](
        code="inactive_new",
        label="Inactive new",
        sort_order=2,
        is_active=False,
    )
    database_session.add(inactive_new)
    database_session.commit()
    rejected = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={
            "row_version": updated.json()["data"]["row_version"],
            "safety_flag_id": inactive_new.id,
        },
    )
    assert rejected.status_code == 422


def test_assignment_permissions_assignee_endpoint_and_tenant_isolation(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)
    staff = create_user(database_session, "clinic.assignee")
    add_membership(database_session, tenant, staff, roles[RoleKey.STAFF])

    assignees = client.get(
        "/api/leads/eligible-assignees",
        headers=headers(token),
    )
    assert assignees.status_code == 200
    assert {item["id"] for item in assignees.json()["data"]} == {
        str(owner.id),
        str(staff.id),
    }

    created = client.post(
        "/api/leads/clinic",
        headers=headers(token),
        json=_payload(options, service, owner.id),
    )
    assert created.status_code == 201
    lead_id = created.json()["data"]["id"]
    no_reason = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={
            "row_version": 1,
            "assigned_owner_id": str(staff.id),
        },
    )
    assert no_reason.status_code == 400
    reassigned = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={
            "row_version": 1,
            "assigned_owner_id": str(staff.id),
            "assignment_reason": "Transfer clinic ownership",
            "pending_task_disposition": "retain",
        },
    )
    assert reassigned.status_code == 200, reassigned.text

    staff_token, _ = login(client, staff.login_id)
    assert client.get(
        "/api/leads/eligible-assignees", headers=headers(staff_token)
    ).status_code == 403

    other_tenant = create_tenant(database_session, "clinic-other-tenant")
    other_owner = create_user(database_session, "clinic.other.owner")
    add_membership(database_session, other_tenant, other_owner, roles[RoleKey.OWNER])
    other_tenant.clinic_intake_enabled = True
    database_session.commit()
    other_token, _ = login(client, other_owner.login_id)
    assert client.get(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(other_token),
    ).status_code == 404


def test_clinic_update_is_optimistic_and_records_audit_event(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    _enable(client, token)
    created = client.post(
        "/api/leads/clinic",
        headers=headers(token),
        json=_payload(options, service, owner.id),
    )
    lead_id = created.json()["data"]["id"]
    lead_uuid = uuid.UUID(lead_id)
    historical = database_session.get(Lead, lead_uuid)
    historical.preferred_name = "Historical preferred name"
    database_session.commit()
    updated = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={"row_version": 1, "whatsapp_number": "+14155552671"},
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["row_version"] == 2
    assert updated.json()["data"]["whatsapp_number"] == "+14155552671"
    assert database_session.get(Lead, lead_uuid).preferred_name == "Historical preferred name"
    stale = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={"row_version": 1, "whatsapp_number": "+442079460018"},
    )
    assert stale.status_code == 409
    database_session.expire_all()
    assert database_session.get(Lead, lead_uuid).whatsapp_number == "+14155552671"
    omitted = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={"row_version": 2, "internal_note": "WhatsApp omitted"},
    )
    assert omitted.status_code == 200
    assert omitted.json()["data"]["whatsapp_number"] == "+14155552671"
    cleared = client.patch(
        f"/api/leads/{lead_id}/clinic-intake",
        headers=headers(token),
        json={"row_version": 3, "whatsapp_number": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["whatsapp_number"] is None
    assert database_session.get(Lead, lead_uuid).preferred_name == "Historical preferred name"
    assert database_session.scalar(
        select(LeadEvent).where(
            LeadEvent.lead_id == lead_uuid,
            LeadEvent.event_type == "lead.clinic_intake.updated",
        )
    ) is not None


def test_clinic_whatsapp_validation_is_independent_from_mobile(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    payload = _payload(options, service, owner.id)
    payload["phone"] = "01712345678"
    payload["whatsapp_number"] = "01712345678"

    invalid = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert invalid.status_code == 422
    assert any(
        item["field"] == "whatsapp_number"
        for item in invalid.json()["errors"]
    )

    payload["whatsapp_number"] = "   "
    created = client.post("/api/leads/clinic", headers=headers(token), json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["data"]["phone"] == "01712345678"
    assert created.json()["data"]["whatsapp_number"] is None
