from io import BytesIO
import uuid

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey, RoleKey
from app.imports.lead_excel import CLINIC_COLUMN_HEADERS, CLINIC_TEMPLATE_VERSION
from app.models.lead import Lead, LeadImportRow
from app.models.lead_booking import LeadBooking
from app.models.lead_clinic_intake import LeadClinicIntake
from app.models.lead_task import LeadTask
from app.models.outbound_message import OutboundMessage
from app.models.service import Service
from app.repositories.lead_dropdown_repository import LOOKUP_MODELS
from tests.test_clinic_intake import _payload, _seed_clinic_catalog
from tests.test_settings_administration import (
    add_membership,
    create_user,
    headers,
    owner_setup,
)


def _fill_clinic_row(
    workbook,
    *,
    options: dict[str, object],
    service: Service,
    owner_id: uuid.UUID,
    email: str | None = "synthetic.import@example.com",
    overrides: dict[str, object] | None = None,
) -> bytes:
    sheet = workbook["Leads"]
    headers_by_column = {cell.value: cell.column for cell in sheet[1]}
    values: dict[str, object] = {
        "Legal first name": "Synthetic",
        "Legal last name": "Patient",
        "Date of birth": "1990-05-10",
        "Mobile phone": "01712345678",
        "WhatsApp number": "+8801812345678",
        "Email": email,
        "Preferred contact method": "phone_call",
        "Best time to contact": options["best_contact_time"].label,
        "Preferred language": options["preferred_language"].code,
        "Voicemail permission": "No",
        "Care-related SMS consent": "false",
        "Lead source": options["lead_source"].code,
        "Received on": "2026-11-22T09:00:00+06:00",
        "Service interest": service.service_short_name,
        "Primary concern": options["primary_concern"].label,
        "Inquiry summary": "Synthetic inquiry",
        "Initial intake status": options["initial_lead_status"].code,
        "Assigned owner ID": str(owner_id),
        "Patient referral consent": "No",
        "Diagnosis status": options["diagnosis_status"].code,
        "Current mental health provider": options["current_provider_status"].label,
        "Prior medication trials": options["medication_trial_status"].code,
        "Prior psychotherapy": options["psychotherapy_status"].label,
        "Previous TMS": options["previous_tms"].code,
        "Insurance status": options["insurance_status"].label,
        "Metal or implanted device concern": options["implant_flag"].code,
        "Seizure / neurological history": options["neurological_flag"].label,
        "Clinical handoff note": "Synthetic handoff",
        "Internal routing note": "Synthetic routing note",
    }
    values.update(overrides or {})
    for label, value in values.items():
        if label in headers_by_column and value is not None:
            sheet.cell(2, headers_by_column[label], value)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _preview(client: TestClient, token: str, data: bytes, name: str = "clinic.xlsx"):
    return client.post(
        "/api/leads/imports/preview",
        headers=headers(token),
        files={
            "file": (
                name,
                data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def test_clinic_template_download_preview_commit_round_trip(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)

    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    assert downloaded.status_code == 200
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    assert {
        "Instructions",
        "Leads",
        "Lookup References",
        "Service References",
        "Eligible Owners",
        "Allowed Values",
        "_Template",
    } <= set(workbook.sheetnames)
    assert [cell.value for cell in workbook["Leads"][1]] == [
        label for _, label in CLINIC_COLUMN_HEADERS
    ]
    assert not any(
        cell.value is not None
        for row in workbook["Leads"].iter_rows(min_row=2)
        for cell in row
    )
    assert workbook["Eligible Owners"]["A2"].value == str(owner.id)
    assert workbook["Service References"]["A2"].value == service.service_name
    assert len(workbook["Leads"].data_validations.dataValidation) > 10
    header_index = {
        cell.value: cell.column for cell in workbook["Leads"][1]
    }
    assert header_index["WhatsApp number"] == header_index["Mobile phone"] + 1
    assert workbook["Leads"].cell(2, header_index["Mobile phone"]).number_format == "@"
    assert workbook["Leads"].cell(2, header_index["WhatsApp number"]).number_format == "@"
    assert "Preferred name" not in header_index
    assert "Urgent safety concern" not in header_index
    assert "Next action" not in header_index
    assert "Follow-up due" not in header_index
    assert workbook["Leads"].cell(2, header_index["Assigned owner ID"]).number_format == "@"
    instruction_text = " ".join(
        str(cell.value or "")
        for row in workbook["Instructions"].iter_rows()
        for cell in row
    )
    assert "previewing validates rows only; it does not create Leads" in instruction_text
    assert "Only an explicit import commit creates eligible Leads" in instruction_text
    assert "do not grant email, SMS or WhatsApp messaging consent" in instruction_text

    upload = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
    )
    preview = _preview(client, token, upload)
    assert preview.status_code == 201, preview.text
    summary = preview.json()["data"]["summary"]
    assert summary == {
        "total": 1,
        "valid": 1,
        "warning": 0,
        "invalid": 0,
        "duplicate": 0,
        "inserted": 0,
        "skipped": 0,
        "failed": 0,
    }
    batch_id = uuid.UUID(preview.json()["data"]["id"])
    row = database_session.scalar(
        select(LeadImportRow).where(LeadImportRow.batch_id == batch_id)
    )
    assert row.row_number == 2
    assert row.normalized_data["service_interest_id"] == service.oid
    assert "safety_flag_id" not in row.normalized_data
    assert database_session.scalar(select(func.count(Lead.id))) == 0

    committed = client.post(
        f"/api/leads/imports/{batch_id}/commit", headers=headers(token)
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["data"]["summary"]["inserted"] == 1
    lead = database_session.scalar(
        select(Lead).where(Lead.email == "synthetic.import@example.com")
    )
    assert lead is not None
    assert lead.tenant_id == tenant.id
    assert lead.assigned_user_id == owner.id
    assert lead.phone == "01712345678"
    assert lead.whatsapp_number == "+8801812345678"
    assert lead.preferred_name is None
    assert lead.date_of_birth.isoformat() == "1990-05-10"
    assert lead.contact_method == "phone_call"
    assert lead.best_contact_time_id == options["best_contact_time"].id
    assert lead.preferred_language_id == options["preferred_language"].id
    assert lead.lead_source_id == options["lead_source"].id
    assert lead.service_interest_id == service.oid
    assert lead.primary_concern_id == options["primary_concern"].id
    assert lead.initial_lead_status_id == options["initial_lead_status"].id
    assert lead.diagnosis_status_id == options["diagnosis_status"].id
    assert lead.current_provider_status_id == options["current_provider_status"].id
    assert lead.medication_trial_status_id == options["medication_trial_status"].id
    assert lead.psychotherapy_status_id == options["psychotherapy_status"].id
    assert lead.previous_tms_id == options["previous_tms"].id
    assert lead.insurance_status_id == options["insurance_status"].id
    assert lead.implant_flag_id == options["implant_flag"].id
    assert lead.neurological_flag_id == options["neurological_flag"].id
    assert lead.safety_flag_id is None
    assert lead.next_action_id is None
    assert lead.inquiry_summary == "Synthetic inquiry"
    assert lead.clinical_handoff_note == "Synthetic handoff"
    assert lead.internal_note == "Synthetic routing note"
    assert lead.received_at is not None and lead.follow_up_due is None
    assert lead.okay_voicemail is False
    assert lead.okay_sms is False
    assert lead.clinic_intake_created_by == owner.id
    assert database_session.scalar(select(func.count(LeadClinicIntake.lead_id))) == 0
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0

    repeated = client.post(
        f"/api/leads/imports/{batch_id}/commit", headers=headers(token)
    )
    assert repeated.status_code == 200
    assert database_session.scalar(
        select(func.count(Lead.id)).where(Lead.email == "synthetic.import@example.com")
    ) == 1


def test_clinic_import_accepts_v1_without_whatsapp_and_rejects_numeric_whatsapp(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    assert downloaded.status_code == 200
    current = load_workbook(BytesIO(downloaded.content), read_only=False)
    assert current["_Template"]["A1"].value == CLINIC_TEMPLATE_VERSION == "clinic-v3"

    old_upload = _fill_clinic_row(
        current,
        options=options,
        service=service,
        owner_id=owner.id,
        email="clinic-v1@example.com",
    )
    old_book = load_workbook(BytesIO(old_upload), read_only=False)
    old_book["_Template"]["A1"] = "clinic-v1"
    old_headers = {cell.value: cell.column for cell in old_book["Leads"][1]}
    whatsapp_column = old_headers["WhatsApp number"]
    old_book["Leads"].cell(1, whatsapp_column, "Preferred name")
    old_book["Leads"].cell(2, whatsapp_column, "Historical workbook value")
    output = BytesIO()
    old_book.save(output)

    preview = _preview(client, token, output.getvalue(), "clinic-v1.xlsx")
    assert preview.status_code == 201, preview.text
    assert preview.json()["data"]["summary"]["valid"] == 1
    committed = client.post(
        f"/api/leads/imports/{preview.json()['data']['id']}/commit",
        headers=headers(token),
    )
    assert committed.status_code == 200
    lead = database_session.scalar(select(Lead).where(Lead.email == "clinic-v1@example.com"))
    assert lead is not None
    assert lead.whatsapp_number is None
    assert lead.preferred_name is None

    current = load_workbook(BytesIO(downloaded.content), read_only=False)
    numeric_upload = _fill_clinic_row(
        current,
        options=options,
        service=service,
        owner_id=owner.id,
        email="numeric-whatsapp@example.com",
        overrides={"WhatsApp number": 8801812345678},
    )
    numeric_preview = _preview(client, token, numeric_upload, "numeric-whatsapp.xlsx")
    assert numeric_preview.status_code == 201
    assert numeric_preview.json()["data"]["summary"]["invalid"] == 1
    errors = client.get(
        f"/api/leads/imports/{numeric_preview.json()['data']['id']}/errors",
        headers=headers(token),
    ).json()["data"]["items"][0]["errors"]
    assert any(item["field"] == "whatsapp_number" and "Text" in item["message"] for item in errors)


def test_clinic_import_accepts_v2_with_blank_optional_whatsapp(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    workbook["_Template"]["A1"] = "clinic-v2"
    upload = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="clinic-v2-blank-whatsapp@example.com",
        overrides={"WhatsApp number": None},
    )

    preview = _preview(client, token, upload, "clinic-v2.xlsx")
    assert preview.status_code == 201, preview.text
    assert preview.json()["data"]["summary"]["valid"] == 1
    committed = client.post(
        f"/api/leads/imports/{preview.json()['data']['id']}/commit",
        headers=headers(token),
    )
    assert committed.status_code == 200, committed.text
    lead = database_session.scalar(
        select(Lead).where(Lead.email == "clinic-v2-blank-whatsapp@example.com")
    )
    assert lead is not None
    assert lead.whatsapp_number is None
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


def test_clinic_import_reports_invalid_whatsapp_and_does_not_duplicate_blank_email(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))

    invalid_book = load_workbook(BytesIO(downloaded.content), read_only=False)
    invalid_upload = _fill_clinic_row(
        invalid_book,
        options=options,
        service=service,
        owner_id=owner.id,
        email="invalid-whatsapp@example.com",
        overrides={"WhatsApp number": "not-a-phone-number"},
    )
    invalid_preview = _preview(client, token, invalid_upload, "invalid-whatsapp.xlsx")
    assert invalid_preview.status_code == 201
    assert invalid_preview.json()["data"]["summary"]["invalid"] == 1
    errors = client.get(
        f"/api/leads/imports/{invalid_preview.json()['data']['id']}/errors",
        headers=headers(token),
    )
    assert any(
        error["field"] == "whatsapp_number"
        for error in errors.json()["data"]["items"][0]["errors"]
    )

    no_email_book = load_workbook(BytesIO(downloaded.content), read_only=False)
    no_email_upload = _fill_clinic_row(
        no_email_book,
        options=options,
        service=service,
        owner_id=owner.id,
        email=None,
        overrides={"WhatsApp number": None},
    )
    no_email_book = load_workbook(BytesIO(no_email_upload), read_only=False)
    sheet = no_email_book["Leads"]
    for column in range(1, sheet.max_column + 1):
        sheet.cell(3, column, sheet.cell(2, column).value)
    sheet.cell(3, 1, "Second")
    output = BytesIO()
    no_email_book.save(output)

    preview = _preview(client, token, output.getvalue(), "two-no-email.xlsx")
    assert preview.status_code == 201, preview.text
    summary = preview.json()["data"]["summary"]
    assert summary["valid"] == 2
    assert summary["duplicate"] == 0


def test_clinic_import_warns_and_ignores_unknown_scheduling_columns(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    upload = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="ignored-scheduling-column@example.com",
    )
    workbook = load_workbook(BytesIO(upload), read_only=False)
    sheet = workbook["Leads"]
    action_column = sheet.max_column + 1
    sheet.cell(1, action_column, "Appointment time")
    sheet.cell(2, action_column, "2026-12-05T10:00:00+06:00")
    output = BytesIO()
    workbook.save(output)

    preview = _preview(client, token, output.getvalue(), "unsupported-action.xlsx")
    assert preview.status_code == 201, preview.text
    assert preview.json()["data"]["summary"]["warning"] == 1
    rows = client.get(
        f"/api/leads/imports/{preview.json()['data']['id']}/rows",
        headers=headers(token),
    )
    assert rows.status_code == 200
    warnings = rows.json()["data"]["items"][0]["warnings"]
    assert warnings == [
        {
            "field": "immediate_action",
            "message": (
                "Scheduling columns are ignored by clinic import; use manual "
                "Lead entry or an explicit Lead Details action."
            ),
        }
    ]
    committed = client.post(
        f"/api/leads/imports/{preview.json()['data']['id']}/commit",
        headers=headers(token),
    )
    assert committed.status_code == 200, committed.text
    lead = database_session.scalar(
        select(Lead).where(Lead.email == "ignored-scheduling-column@example.com")
    )
    assert lead is not None
    assert lead.status == "new"
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


def test_clinic_import_optional_email_boolean_and_referral_validation(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    upload = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email=None,
        overrides={
            "Care-related SMS consent": "maybe",
            "Referring provider / contact": "Should be cleared",
        },
    )

    preview = _preview(client, token, upload)
    assert preview.status_code == 201
    assert preview.json()["data"]["summary"]["invalid"] == 1
    errors = client.get(
        f"/api/leads/imports/{preview.json()['data']['id']}/errors",
        headers=headers(token),
    )
    assert errors.status_code == 200
    assert any(
        item["field"] == "okay_sms" and "Yes" in item["message"]
        for item in errors.json()["data"]["items"][0]["errors"]
    )
    rows = client.get(
        f"/api/leads/imports/{preview.json()['data']['id']}/rows",
        headers=headers(token),
    )
    assert rows.status_code == 200
    assert rows.json()["data"]["items"][0]["row_number"] == 2
    assert "tenant_id" not in rows.json()["data"]["items"][0]["values"]
    error_download = client.get(
        f"/api/leads/imports/{preview.json()['data']['id']}/errors.xlsx",
        headers=headers(token),
    )
    assert error_download.status_code == 200
    error_book = load_workbook(BytesIO(error_download.content), read_only=True)
    assert error_book["Import Errors"]["A2"].value == 2

    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    valid_without_email = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email=None,
        overrides={"Referring provider / contact": "Synthetic referral contact"},
    )
    valid_preview = _preview(client, token, valid_without_email, "no-email.xlsx")
    assert valid_preview.status_code == 201
    assert valid_preview.json()["data"]["summary"]["valid"] == 1
    assert valid_preview.json()["data"]["summary"]["warning"] == 1

    referral_source = LOOKUP_MODELS["lead_source"](
        code="provider_referral",
        label="Provider referral",
        sort_order=2,
    )
    database_session.add(referral_source)
    database_session.commit()
    refreshed = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(refreshed.content), read_only=False)
    missing_referrer = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="referral@example.com",
        overrides={"Lead source": referral_source.code},
    )
    referral_preview = _preview(
        client, token, missing_referrer, "missing-referrer.xlsx"
    )
    assert referral_preview.status_code == 201
    assert referral_preview.json()["data"]["summary"]["invalid"] == 1
    referral_errors = client.get(
        f"/api/leads/imports/{referral_preview.json()['data']['id']}/errors",
        headers=headers(token),
    )
    assert any(
        error["field"] == "referrer_name"
        for error in referral_errors.json()["data"]["items"][0]["errors"]
    )


def test_clinic_import_rejects_legacy_formula_cross_tenant_service_and_stale_lookup(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)

    legacy = Workbook()
    legacy.active.title = "Leads"
    legacy.active.append(["first_name", "last_name", "email"])
    legacy.active.append(["Old", "Template", "old@example.com"])
    output = BytesIO()
    legacy.save(output)
    old_preview = _preview(client, token, output.getvalue(), "legacy.xlsx")
    assert old_preview.status_code == 400
    assert "download the current clinic template" in old_preview.json()["detail"].casefold()

    other_service = Service(
        tenant_id=uuid.uuid4(),
        service_name="Other Workspace Service",
        service_short_name="OWS",
        status="active",
        created_by=owner.id,
        updated_by=owner.id,
    )
    # Use a real tenant FK while retaining a cross-tenant service.
    from tests.test_settings_administration import create_tenant

    other_tenant = create_tenant(database_session, f"clinic-import-{uuid.uuid4().hex[:8]}")
    other_service.tenant_id = other_tenant.id
    database_session.add(other_service)
    database_session.commit()

    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    tampered = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        overrides={"Service interest": other_service.service_name},
    )
    cross_tenant = _preview(client, token, tampered, "tampered.xlsx")
    assert cross_tenant.status_code == 201
    assert cross_tenant.json()["data"]["summary"]["invalid"] == 1

    other_owner = create_user(database_session, f"other.import.{uuid.uuid4().hex[:8]}")
    add_membership(database_session, other_tenant, other_owner, roles[RoleKey.OWNER])
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    foreign_assignee = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="foreign-assignee@example.com",
        overrides={"Assigned owner ID": str(other_owner.id)},
    )
    assignee_preview = _preview(
        client, token, foreign_assignee, "foreign-assignee.xlsx"
    )
    assert assignee_preview.status_code == 201
    assert assignee_preview.json()["data"]["summary"]["invalid"] == 1

    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    formula = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        overrides={"Inquiry summary": "=HYPERLINK(\"https://invalid\")"},
    )
    formula_preview = _preview(client, token, formula, "formula.xlsx")
    assert formula_preview.status_code == 201
    assert formula_preview.json()["data"]["summary"]["invalid"] == 1

    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    stale_data = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="stale@example.com",
    )
    stale_preview = _preview(client, token, stale_data, "stale.xlsx")
    assert stale_preview.json()["data"]["summary"]["valid"] == 1
    options["primary_concern"].is_active = False
    database_session.commit()
    stale_commit = client.post(
        f"/api/leads/imports/{stale_preview.json()['data']['id']}/commit",
        headers=headers(token),
    )
    assert stale_commit.status_code == 200
    assert stale_commit.json()["data"]["summary"]["failed"] == 1
    assert database_session.scalar(
        select(Lead).where(Lead.email == "stale@example.com")
    ) is None


def test_clinic_import_requires_import_create_and_assign_permissions(
    client: TestClient,
    database_session: Session,
) -> None:
    from tests.test_lead_voice import authenticated_headers

    import_only_headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_IMPORT
    )
    response = client.get(
        "/api/leads/import-template", headers=import_only_headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Clinic import requires leads.import, leads.create, and leads.assign"
    )


def test_clinic_import_mixed_rows_preserve_excel_numbers_and_duplicate_policy(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, owner, token = owner_setup(client, database_session)
    options, service = _seed_clinic_catalog(database_session, tenant, owner)
    downloaded = client.get("/api/leads/import-template", headers=headers(token))
    workbook = load_workbook(BytesIO(downloaded.content), read_only=False)
    first_row_bytes = _fill_clinic_row(
        workbook,
        options=options,
        service=service,
        owner_id=owner.id,
        email="mixed@example.com",
    )
    workbook = load_workbook(BytesIO(first_row_bytes), read_only=False)
    sheet = workbook["Leads"]
    for column in range(1, sheet.max_column + 1):
        sheet.cell(3, column, sheet.cell(2, column).value)
        sheet.cell(4, column, sheet.cell(2, column).value)
    headers_by_column = {cell.value: cell.column for cell in sheet[1]}
    sheet.cell(4, headers_by_column["Email"], "invalid-row@example.com")
    sheet.cell(4, headers_by_column["Primary concern"], "Unknown concern value")
    output = BytesIO()
    workbook.save(output)

    preview = _preview(client, token, output.getvalue(), "mixed.xlsx")

    assert preview.status_code == 201
    summary = preview.json()["data"]["summary"]
    assert summary["valid"] == 1
    assert summary["duplicate"] == 1
    assert summary["invalid"] == 1
    rows = client.get(
        f"/api/leads/imports/{preview.json()['data']['id']}/rows",
        headers=headers(token),
    )
    assert [item["row_number"] for item in rows.json()["data"]["items"]] == [2, 3, 4]
