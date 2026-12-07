import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey, RoleKey
from app.models.customer import Customer, LeadConversion
from app.models.lead import Lead
from app.models.lead_activity import LeadActivity
from app.models.lead_booking import LeadBooking
from app.models.lead_dropdown import LeadSourceOption
from app.models.lead_task import LeadTask
from app.models.role import Permission, RolePermission
from app.schemas.reporting import (
    AppliedDateRange,
    ReportData,
    ReportType,
    ReportingContextData,
    ReportingScope,
)
from app.services.reporting_service import (
    EXPORT_ROW_LIMIT,
    ReportingExportLimitError,
    build_report_workbook,
)
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    lead_payload,
    login_headers,
    owner_setup,
)


def _add_patient(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    email: str,
    source_type: str | None,
    assigned_user_id: uuid.UUID | None,
) -> Customer:
    patient = Customer(
        tenant_id=tenant_id,
        first_name="Dashboard",
        last_name="Patient",
        email=email,
        assigned_user_id=assigned_user_id,
        source_type=source_type,
        communication_purpose="customer_relationship",
        communication_consent_status="unknown",
        channel_restrictions=[],
        created_by=actor_id,
    )
    database_session.add(patient)
    database_session.flush()
    return patient


def _add_conversion(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    patient_id: uuid.UUID,
    actor_id: uuid.UUID,
    duplicate_resolution: str,
) -> LeadConversion:
    conversion = LeadConversion(
        tenant_id=tenant_id,
        lead_id=lead_id,
        customer_id=patient_id,
        converted_by=actor_id,
        duplicate_resolution=duplicate_resolution,
        pending_task_disposition="cancel",
        pending_task_reason="Dashboard test conversion",
        cancelled_nurture_job_count=0,
        affected_task_count=0,
        source_consent_status="unknown",
    )
    database_session.add(conversion)
    return conversion


def _lead(client: TestClient, headers: dict[str, str], email: str) -> dict:
    response = client.post("/api/leads", headers=headers, json=lead_payload(email))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _seed_reporting_records(
    client: TestClient, database_session: Session
) -> tuple[dict[str, str], dict, datetime]:
    _, tenant, owner, headers = owner_setup(client, database_session)
    tenant.clinic_timezone = "America/New_York"
    source = LeadSourceOption(
        code="website", label="Website", sort_order=1, is_active=True
    )
    database_session.add(source)
    database_session.flush()
    lead_data = _lead(client, headers, "reporting@example.com")
    lead = database_session.get(Lead, uuid.UUID(lead_data["id"]))
    now = datetime.now(timezone.utc)
    lead.received_at = now - timedelta(days=1)
    lead.lead_source_id = source.id
    lead.assigned_user_id = owner.id
    activity = LeadActivity(
        tenant_id=tenant.id,
        lead_id=lead.id,
        activity_type="follow_up",
        channel="phone",
        direction="outbound",
        occurred_at=now - timedelta(hours=6),
        performed_by=owner.id,
        recorded_by=owner.id,
        outcome="connected",
    )
    overdue = LeadTask(
        tenant_id=tenant.id,
        lead_id=lead.id,
        assigned_user_id=owner.id,
        task_type="follow_up",
        title="Call patient",
        due_at=now - timedelta(hours=2),
        timezone="America/New_York",
        status="pending",
        contact_method="phone_call",
        created_by=owner.id,
        updated_by=owner.id,
    )
    booking = LeadBooking(
        tenant_id=tenant.id,
        lead_id=lead.id,
        scheduled_at=now,
        ends_at=now + timedelta(minutes=30),
        duration_minutes=30,
        timezone="America/New_York",
        responsible_user_id=owner.id,
        source="manual",
        status="confirmed",
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add_all((activity, overdue, booking))
    database_session.commit()
    return headers, lead_data, now


def test_dashboard_current_snapshot_period_charts_and_lists(
    client: TestClient, database_session: Session
) -> None:
    headers, lead, now = _seed_reporting_records(client, database_session)
    local_date = now.astimezone(ZoneInfo("America/New_York")).date()
    response = client.get(
        f"/api/dashboard?date_from={local_date.isoformat()}&date_to={local_date.isoformat()}",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()["data"]
    assert data["context"]["timezone"] == "America/New_York"
    assert data["context"]["scope"] == "team"
    cards = {item["code"]: item for item in data["current_snapshot_metrics"]}
    assert cards["overdue_follow_ups"]["unit"] == "tasks"
    assert cards["overdue_follow_ups"]["value"] == 1
    assert cards["today_active_bookings"]["unit"] == "bookings"
    assert len(data["lists"]) == 2
    assert all(len(item["items"]) <= 5 for item in data["lists"])
    assert {item["code"] for item in data["charts"]} == {
        "leads_received_trend", "active_lead_positions"
    }
    assert data["charts"][1]["definition"].startswith("Current authorized")
    selectors = client.get("/api/reports/selectors", headers=headers)
    assert selectors.status_code == 200, selectors.text
    selector_data = selectors.json()["data"]
    assert selector_data["sources"][0]["code"] == "website"
    assert selector_data["sources"][0]["label"] == "Website"
    assert selector_data["scopes"] == ["own", "team"]
    assert selector_data["owners"]


def test_all_five_reports_are_paginated_and_rates_are_cohort_safe(
    client: TestClient, database_session: Session
) -> None:
    headers, _, now = _seed_reporting_records(client, database_session)
    date_from = (now.date() - timedelta(days=2)).isoformat()
    date_to = (now.date() + timedelta(days=1)).isoformat()
    names = (
        "lead-acquisition", "follow-up-performance", "booking-attendance",
        "lead-conversion", "source-performance",
    )
    payloads = {}
    for name in names:
        response = client.get(
            f"/api/reports/{name}?date_from={date_from}&date_to={date_to}&page=1&size=10",
            headers=headers,
        )
        assert response.status_code == 200, (name, response.text)
        assert response.headers["cache-control"] == "private, no-store"
        payloads[name] = response.json()["data"]
        assert payloads[name]["page"] == 1
        assert payloads[name]["size"] == 10
        assert payloads[name]["context"]["calculated_at"]
    assert payloads["lead-acquisition"]["total"] == 1
    assert payloads["lead-conversion"]["summary"] == {
        "cohort_leads": 1,
        "converted_leads": 0,
        "conversion_rate": 0.0,
    }
    booking_summary = payloads["booking-attendance"]["summary"]
    assert booking_summary["attendance_rate"] is None
    assert booking_summary["attendance_rate_numerator"] == 0
    assert booking_summary["attendance_rate_denominator"] == 0
    assert booking_summary["confirmed"] == 1
    follow_up_summary = payloads["follow-up-performance"]["summary"]
    assert follow_up_summary["current_pending_as_of_calculated_at"] == 1
    assert follow_up_summary["current_overdue_as_of_calculated_at"] == 1
    assert payloads["source-performance"]["items"][0]["source_code"] == "website"


def test_report_export_matches_filters_and_is_formula_safe(
    client: TestClient, database_session: Session
) -> None:
    headers, lead_data, now = _seed_reporting_records(client, database_session)
    lead = database_session.get(Lead, uuid.UUID(lead_data["id"]))
    lead.first_name = "=FORMULA"
    database_session.commit()
    response = client.get(
        "/api/reports/lead-acquisition/export",
        headers=headers,
        params={
            "date_from": (now.date() - timedelta(days=2)).isoformat(),
            "date_to": (now.date() + timedelta(days=1)).isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    workbook = load_workbook(BytesIO(response.content), data_only=False)
    assert workbook.sheetnames == ["Report", "Information"]
    sheet = workbook["Report"]
    headers_row = [cell.value for cell in sheet[1]]
    first_name_column = headers_row.index("first_name") + 1
    assert sheet.cell(2, first_name_column).value == "'=FORMULA"
    info = {row[0].value: row[1].value for row in workbook["Information"].iter_rows()}
    assert info["Timezone"] == "America/New_York"


def test_reporting_permissions_scope_and_missing_timezone(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, _, owner_headers = owner_setup(client, database_session)
    staff = create_user(database_session, "reporting.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    staff_headers = login_headers(client, staff)
    assert client.get("/api/reports/lead-acquisition", headers=staff_headers).status_code == 403
    assert client.get("/api/dashboard?scope=team", headers=staff_headers).status_code == 403

    tenant.clinic_timezone = None
    database_session.commit()
    missing = client.get("/api/dashboard", headers=owner_headers)
    assert missing.status_code == 409
    assert missing.json()["detail"]["code"] == "clinic_timezone_not_configured"


def test_dashboard_and_reports_reject_unbounded_or_invalid_dates(
    client: TestClient, database_session: Session
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    invalid = client.get(
        "/api/dashboard?date_from=2026-12-02&date_to=2026-12-01", headers=headers
    )
    assert invalid.status_code == 422
    too_large = client.get(
        "/api/reports/lead-acquisition?date_from=2024-01-01&date_to=2026-12-01",
        headers=headers,
    )
    assert too_large.status_code == 422
    assert too_large.json()["detail"]["code"] == "date_range_too_large"


def test_dashboard_date_range_uses_dst_safe_half_open_local_boundaries(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, _, headers = owner_setup(client, database_session)
    tenant.clinic_timezone = "America/New_York"
    database_session.commit()

    response = client.get(
        "/api/dashboard?date_from=2026-03-08&date_to=2026-03-08",
        headers=headers,
    )

    assert response.status_code == 200, response.text
    window = response.json()["data"]["context"]["date_range"]
    assert window["start_utc"] == "2026-03-08T05:00:00Z"
    assert window["end_utc"] == "2026-03-09T04:00:00Z"


def test_report_workbook_refuses_to_silently_truncate_over_limit() -> None:
    generated_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    report = ReportData(
        report=ReportType.LEAD_ACQUISITION,
        context=ReportingContextData(
            scope=ReportingScope.TEAM,
            scope_description="Authorized workspace team records",
            timezone="UTC",
            calculated_at=generated_at,
            date_range=AppliedDateRange(
                date_from=generated_at.date(),
                date_to=generated_at.date(),
                start_utc=generated_at,
                end_utc=generated_at + timedelta(days=1),
            ),
        ),
        applied_filters={},
        definitions={},
        summary={},
        items=[],
        page=1,
        size=EXPORT_ROW_LIMIT + 1,
        total=EXPORT_ROW_LIMIT + 1,
    )

    try:
        build_report_workbook(report)
    except ReportingExportLimitError as exception:
        assert str(EXPORT_ROW_LIMIT) in str(exception)
    else:
        raise AssertionError("Oversized exports must fail instead of truncating")


def test_dashboard_all_time_headlines_use_canonical_populations_and_ignore_dates(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, headers = owner_setup(client, database_session)
    lead_payloads = [
        _lead(client, headers, f"headline-{index}@example.com")
        for index in range(4)
    ]
    leads = [
        database_session.get(Lead, uuid.UUID(item["id"]))
        for item in lead_payloads
    ]
    now = datetime.now(timezone.utc)
    leads[0].received_at = None
    leads[1].status = "disqualified"
    leads[2].status = "converted"
    leads[3].deleted_at = now
    leads[3].deleted_by = owner.id

    shared_patient = _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="shared.patient@example.com",
        source_type="lead",
        assigned_user_id=owner.id,
    )
    _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="direct.patient@example.com",
        source_type="direct",
        assigned_user_id=owner.id,
    )
    _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="legacy.patient@example.com",
        source_type=None,
        assigned_user_id=owner.id,
    )
    _add_conversion(
        database_session,
        tenant_id=tenant.id,
        lead_id=leads[1].id,
        patient_id=shared_patient.id,
        actor_id=owner.id,
        duplicate_resolution="create_new",
    )
    _add_conversion(
        database_session,
        tenant_id=tenant.id,
        lead_id=leads[2].id,
        patient_id=shared_patient.id,
        actor_id=owner.id,
        duplicate_resolution="link_existing",
    )

    other_tenant = create_tenant(database_session, "headline-other")
    other_owner = create_user(database_session, "headline.other.owner")
    add_membership(database_session, other_owner, other_tenant, roles[RoleKey.OWNER])
    other_headers = login_headers(client, other_owner)
    _lead(client, other_headers, "other.headline@example.com")
    _add_patient(
        database_session,
        tenant_id=other_tenant.id,
        actor_id=other_owner.id,
        email="other.patient@example.com",
        source_type="direct",
        assigned_user_id=other_owner.id,
    )
    database_session.commit()

    early = client.get(
        "/api/dashboard?date_from=2020-01-01&date_to=2020-01-02",
        headers=headers,
    )
    recent = client.get(
        "/api/dashboard?date_from=2026-12-01&date_to=2026-12-02",
        headers=headers,
    )
    assert early.status_code == 200, early.text
    assert recent.status_code == 200, recent.text
    early_headlines = early.json()["data"]["headline_metrics"]
    recent_headlines = recent.json()["data"]["headline_metrics"]
    assert early_headlines == recent_headlines
    assert early_headlines["period"] == "all_time"
    assert early_headlines["total_leads"]["value"] == 3
    assert early_headlines["total_patients"]["value"] == 3
    assert early_headlines["converted_leads"]["value"] == 2
    assert early_headlines["lead_to_patient_percentage"]["value"] == 66.67
    assert early_headlines["total_leads"]["drill_down"] is None


def test_dashboard_headline_zero_denominator_is_null(
    client: TestClient, database_session: Session
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    response = client.get("/api/dashboard", headers=headers)
    assert response.status_code == 200, response.text
    headlines = response.json()["data"]["headline_metrics"]
    assert headlines["total_leads"]["value"] == 0
    assert headlines["converted_leads"]["value"] == 0
    assert headlines["total_patients"]["value"] == 0
    assert headlines["lead_to_patient_percentage"]["value"] is None
    assert headlines["lead_to_patient_percentage"]["availability"] == "available"


def test_dashboard_patient_headlines_are_unavailable_without_customer_permission(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, _, owner_headers = owner_setup(client, database_session)
    staff = create_user(database_session, "headline.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    created = client.post(
        "/api/leads",
        headers=owner_headers,
        json=lead_payload(
            "headline.staff.lead@example.com",
            assigned_user_id=str(staff.id),
        ),
    )
    assert created.status_code == 201, created.text

    customer_view = database_session.scalar(
        select(Permission).where(
            Permission.key == PermissionKey.CUSTOMERS_VIEW.value
        )
    )
    database_session.execute(
        delete(RolePermission).where(
            RolePermission.role_id == roles[RoleKey.STAFF].id,
            RolePermission.permission_id == customer_view.id,
        )
    )
    database_session.commit()
    staff_headers = login_headers(client, staff)
    response = client.get("/api/dashboard?scope=own", headers=staff_headers)
    assert response.status_code == 200, response.text
    headlines = response.json()["data"]["headline_metrics"]
    assert headlines["total_leads"]["value"] == 1
    for code in (
        "total_patients",
        "converted_leads",
        "lead_to_patient_percentage",
    ):
        assert headlines[code]["value"] is None
        assert headlines[code]["availability"] == "unavailable"
        assert headlines[code]["unavailable_reason"] == "customers_view_required"


def test_dashboard_headlines_apply_independent_lead_and_patient_own_scope(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, owner_headers = owner_setup(client, database_session)
    staff = create_user(database_session, "headline.scope.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    created = client.post(
        "/api/leads",
        headers=owner_headers,
        json=lead_payload(
            "headline.scope.lead@example.com",
            assigned_user_id=str(staff.id),
        ),
    )
    assert created.status_code == 201, created.text
    lead = database_session.get(Lead, uuid.UUID(created.json()["data"]["id"]))
    lead.status = "converted"
    linked_patient = _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="headline.scope.linked@example.com",
        source_type="lead",
        assigned_user_id=owner.id,
    )
    _add_conversion(
        database_session,
        tenant_id=tenant.id,
        lead_id=lead.id,
        patient_id=linked_patient.id,
        actor_id=owner.id,
        duplicate_resolution="create_new",
    )
    _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="headline.scope.staff.direct@example.com",
        source_type="direct",
        assigned_user_id=staff.id,
    )
    _add_patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        email="headline.scope.owner.direct@example.com",
        source_type="direct",
        assigned_user_id=owner.id,
    )
    database_session.commit()

    staff_headers = login_headers(client, staff)
    response = client.get("/api/dashboard?scope=own", headers=staff_headers)
    assert response.status_code == 200, response.text
    headlines = response.json()["data"]["headline_metrics"]
    assert headlines["total_leads"]["value"] == 1
    assert headlines["total_patients"]["value"] == 2
    assert headlines["converted_leads"]["value"] == 1
    assert headlines["lead_to_patient_percentage"]["value"] == 100.0
