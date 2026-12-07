import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey, RoleKey
from app.models.customer import Customer, LeadConversion
from app.models.lead import Lead
from app.models.role import Permission, RolePermission
from app.models.service import Service
from tests.test_leads import (
    add_membership,
    create_tenant,
    create_user,
    login_headers,
    owner_setup,
)


def _lead(
    *,
    identifier: int,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    assigned_user_id: uuid.UUID | None,
    created_at: datetime,
    status: str = "new",
    service_id: int | None = None,
    nullable_contacts: bool = False,
) -> Lead:
    email = None if nullable_contacts else f"all-lead-{identifier}@example.com"
    return Lead(
        id=uuid.UUID(int=identifier),
        tenant_id=tenant_id,
        tracking_id=f"LD-ALL-{identifier:04d}",
        first_name=f"Lead{identifier}",
        last_name="Person",
        email=email,
        email_original=email,
        email_status="unknown",
        phone=None if nullable_contacts else f"+155500{identifier:04d}",
        whatsapp_number=(
            None if nullable_contacts else f"+155599{identifier:04d}"
        ),
        source="manual",
        status=status,
        priority="normal",
        assigned_user_id=assigned_user_id,
        service_interest_id=service_id,
        consent_status="unknown",
        created_by=actor_id,
        updated_by=actor_id,
        created_at=created_at,
        updated_at=created_at,
    )


def _patient(
    database_session: Session,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    assigned_user_id: uuid.UUID | None,
    email: str,
    source_type: str | None,
) -> Customer:
    patient = Customer(
        tenant_id=tenant_id,
        first_name="All Leads",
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


def _conversion(
    *,
    tenant_id: uuid.UUID,
    lead_id: uuid.UUID,
    patient_id: uuid.UUID,
    actor_id: uuid.UUID,
    resolution: str,
) -> LeadConversion:
    return LeadConversion(
        tenant_id=tenant_id,
        lead_id=lead_id,
        customer_id=patient_id,
        converted_by=actor_id,
        duplicate_resolution=resolution,
        pending_task_disposition="cancel",
        pending_task_reason="All Leads test conversion",
        cancelled_nurture_job_count=0,
        affected_task_count=0,
        source_consent_status="unknown",
    )


def test_all_leads_population_reconciles_dashboard_and_preserves_active_list(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    base_time = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    leads = [
        _lead(
            identifier=index + 1,
            tenant_id=tenant.id,
            actor_id=owner.id,
            assigned_user_id=owner.id,
            created_at=(
                base_time + timedelta(seconds=index)
                if index < 98
                else base_time + timedelta(seconds=200)
            ),
            status=(
                "converted"
                if index < 30
                else "disqualified" if index == 30 else "new"
            ),
            nullable_contacts=index == 50,
        )
        for index in range(100)
    ]
    archived = _lead(
        identifier=1001,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        created_at=base_time + timedelta(days=1),
    )
    archived.deleted_at = base_time + timedelta(days=1)
    archived.deleted_by = owner.id
    database_session.add_all([*leads, archived])
    shared_patient = _patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        email="all-leads-shared@example.com",
        source_type="lead",
    )
    _patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        email="all-leads-direct@example.com",
        source_type="direct",
    )
    database_session.add_all(
        _conversion(
            tenant_id=tenant.id,
            lead_id=lead.id,
            patient_id=shared_patient.id,
            actor_id=owner.id,
            resolution="create_new" if index == 0 else "link_existing",
        )
        for index, lead in enumerate(leads[:30])
    )
    database_session.commit()

    statement_count = 0

    def count_statement(*_args) -> None:
        nonlocal statement_count
        statement_count += 1

    engine = database_session.get_bind()
    event.listen(engine, "before_cursor_execute", count_statement)
    try:
        all_response = client.get("/api/leads/all?size=100", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", count_statement)
    assert all_response.status_code == 200, all_response.text
    data = all_response.json()["data"]
    assert data["total"] == 100
    assert len(data["items"]) == 100
    assert len({item["id"] for item in data["items"]}) == 100
    assert statement_count <= 20

    active = client.get("/api/leads?size=100", headers=headers)
    assert active.status_code == 200, active.text
    assert active.json()["data"]["total"] == 70
    dashboard = client.get("/api/dashboard", headers=headers)
    assert dashboard.status_code == 200, dashboard.text
    assert (
        dashboard.json()["data"]["headline_metrics"]["total_leads"]["value"]
        == data["total"]
    )

    by_tracking = {item["tracking_id"]: item for item in data["items"]}
    assert by_tracking["LD-ALL-0031"]["operational_summary"]["position_code"] == "closed"
    assert by_tracking["LD-ALL-0001"]["operational_summary"]["position_code"] == "patient"
    assert by_tracking["LD-ALL-0001"]["can_view_patient"] is True
    assert by_tracking["LD-ALL-0001"]["patient_reference"]["id"] == str(shared_patient.id)
    assert by_tracking["LD-ALL-0051"]["email"] is None
    assert by_tracking["LD-ALL-0051"]["phone"] is None
    assert by_tracking["LD-ALL-0051"]["whatsapp_number"] is None
    assert by_tracking["LD-ALL-0051"]["service_interest"] is None
    assert data["items"][0]["id"] == str(uuid.UUID(int=100))
    assert data["items"][1]["id"] == str(uuid.UUID(int=99))
    assert all(item["id"] != str(archived.id) for item in data["items"])


def test_all_leads_search_filters_and_pagination_are_database_backed(
    client: TestClient, database_session: Session
) -> None:
    _, tenant, owner, headers = owner_setup(client, database_session)
    service = Service(
        tenant_id=tenant.id,
        service_name="TMS Evaluation",
        service_short_name="TMS",
        status="active",
        created_by=owner.id,
        updated_by=owner.id,
    )
    database_session.add(service)
    database_session.flush()
    created_at = datetime(2026, 12, 2, 10, tzinfo=timezone.utc)
    patient_lead = _lead(
        identifier=2001,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        created_at=created_at,
        status="converted",
        service_id=service.oid,
    )
    patient_lead.first_name = "Searchable"
    patient_lead.phone = "+8801700000001"
    patient_lead.whatsapp_number = "+8801800000001"
    closed_lead = _lead(
        identifier=2002,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=None,
        created_at=created_at,
        status="disqualified",
    )
    database_session.add_all((patient_lead, closed_lead))
    patient = _patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        email="filtered-patient@example.com",
        source_type="lead",
    )
    database_session.add(
        _conversion(
            tenant_id=tenant.id,
            lead_id=patient_lead.id,
            patient_id=patient.id,
            actor_id=owner.id,
            resolution="create_new",
        )
    )
    database_session.commit()

    cases = (
        ({"search": "Searchable"}, patient_lead.id),
        ({"search": patient_lead.email}, patient_lead.id),
        ({"search": "+8801700000001"}, patient_lead.id),
        ({"search": "+8801800000001"}, patient_lead.id),
        ({"search": patient_lead.tracking_id}, patient_lead.id),
        ({"service_id": service.oid}, patient_lead.id),
        ({"status": "disqualified"}, closed_lead.id),
        ({"operational_position": "patient"}, patient_lead.id),
        ({"operational_position": "closed"}, closed_lead.id),
        ({"conversion": "converted"}, patient_lead.id),
        ({"conversion": "not_converted"}, closed_lead.id),
        ({"assigned_user_id": owner.id}, patient_lead.id),
    )
    for params, expected_id in cases:
        response = client.get("/api/leads/all", headers=headers, params=params)
        assert response.status_code == 200, (params, response.text)
        payload = response.json()["data"]
        assert payload["total"] == 1, params
        assert payload["items"][0]["id"] == str(expected_id), params

    page_one = client.get(
        "/api/leads/all", headers=headers, params={"page": 1, "size": 1}
    ).json()["data"]
    page_two = client.get(
        "/api/leads/all", headers=headers, params={"page": 2, "size": 1}
    ).json()["data"]
    assert page_one["total"] == 2
    assert page_one["items"][0]["id"] == str(closed_lead.id)
    assert page_one["items"][0]["assigned_user"] is None
    assert page_one["items"][0]["service_interest"] is None
    assert page_two["items"][0]["id"] == str(patient_lead.id)


def test_all_leads_scope_tenant_and_patient_capabilities(
    client: TestClient, database_session: Session
) -> None:
    roles, tenant, owner, owner_headers = owner_setup(client, database_session)
    staff = create_user(database_session, "all.leads.staff")
    add_membership(database_session, staff, tenant, roles[RoleKey.STAFF])
    base_time = datetime(2026, 12, 3, tzinfo=timezone.utc)
    owner_lead = _lead(
        identifier=3001,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        created_at=base_time,
    )
    staff_lead = _lead(
        identifier=3002,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=staff.id,
        created_at=base_time + timedelta(seconds=1),
        status="converted",
    )
    database_session.add_all((owner_lead, staff_lead))
    patient = _patient(
        database_session,
        tenant_id=tenant.id,
        actor_id=owner.id,
        assigned_user_id=owner.id,
        email="all-leads-staff-patient@example.com",
        source_type="lead",
    )
    database_session.add(
        _conversion(
            tenant_id=tenant.id,
            lead_id=staff_lead.id,
            patient_id=patient.id,
            actor_id=owner.id,
            resolution="create_new",
        )
    )

    other_tenant = create_tenant(database_session, "all-leads-other")
    other_owner = create_user(database_session, "all.leads.other.owner")
    add_membership(database_session, other_owner, other_tenant, roles[RoleKey.OWNER])
    database_session.add(
        _lead(
            identifier=4001,
            tenant_id=other_tenant.id,
            actor_id=other_owner.id,
            assigned_user_id=other_owner.id,
            created_at=base_time,
        )
    )
    database_session.commit()

    staff_headers = login_headers(client, staff)
    own = client.get("/api/leads/all", headers=staff_headers)
    assert own.status_code == 200, own.text
    own_data = own.json()["data"]
    assert own_data["scope"] == "own"
    assert own_data["total"] == 1
    assert own_data["items"][0]["id"] == str(staff_lead.id)
    assert own_data["items"][0]["can_view_lead"] is True
    assert own_data["items"][0]["can_view_patient"] is True
    assert own_data["items"][0]["patient_reference"]["id"] == str(patient.id)
    denied = client.get("/api/leads/all?scope=team", headers=staff_headers)
    assert denied.status_code == 403

    owner_team = client.get("/api/leads/all", headers=owner_headers)
    assert owner_team.status_code == 200
    assert owner_team.json()["data"]["total"] == 2
    other_headers = login_headers(client, other_owner)
    other = client.get("/api/leads/all", headers=other_headers)
    assert other.status_code == 200
    assert other.json()["data"]["total"] == 1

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
    hidden_patient = client.get("/api/leads/all", headers=staff_headers)
    assert hidden_patient.status_code == 200
    hidden_item = hidden_patient.json()["data"]["items"][0]
    assert hidden_item["is_converted"] is True
    assert hidden_item["can_view_patient"] is False
    assert hidden_item["patient_reference"] is None


def test_all_leads_menu_is_distinct_and_read_only() -> None:
    from app.core.menu_catalog import MENU_CATALOG

    menu = next(item for item in MENU_CATALOG if item.key == "all_leads")
    assert menu.label == "All Leads"
    assert menu.actions == ("view",)
    assert menu.resolved_permission_keys() == ("leads.view",)
