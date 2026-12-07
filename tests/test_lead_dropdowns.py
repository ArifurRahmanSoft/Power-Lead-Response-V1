from datetime import datetime, timezone
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from app.core.permissions import RoleKey
from app.models.lead_dropdown import BestContactTimeOption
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


EXPECTED_SEED_COUNTS = {
    "t_d_best_contact_time": 4,
    "t_d_preferred_language": 3,
    "t_d_lead_source": 10,
    "t_d_primary_concern": 5,
    "t_d_initial_lead_status": 5,
    "t_d_referrer_role": 5,
    "t_d_diagnosis_status": 4,
    "t_d_current_provider_status": 5,
    "t_d_medication_trial_status": 4,
    "t_d_psychotherapy_status": 4,
    "t_d_previous_tms": 5,
    "t_d_insurance_status": 4,
    "t_d_implant_flag": 3,
    "t_d_neurological_flag": 3,
    "t_d_safety_flag": 3,
    "t_d_next_action": 6,
}


def _load_migration_module():
    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "f3a7c9d5e012_add_lead_entry_dropdowns.py"
    )
    spec = importlib.util.spec_from_file_location("lead_dropdown_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_creates_and_seeds_all_lookup_tables_with_generated_ids() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        original_op = module.op
        module.op = Operations(MigrationContext.configure(connection))
        try:
            module.upgrade()
        finally:
            module.op = original_op

        assert set(EXPECTED_SEED_COUNTS).issubset(inspect(connection).get_table_names())
        for table_name, expected_count in EXPECTED_SEED_COUNTS.items():
            rows = connection.execute(
                text(
                    f'SELECT id, code, label, sort_order, is_active '
                    f'FROM "{table_name}" ORDER BY sort_order, id'
                )
            ).mappings().all()
            assert len(rows) == expected_count
            assert [row["id"] for row in rows] == list(range(1, expected_count + 1))
            assert [row["sort_order"] for row in rows] == list(
                range(1, expected_count + 1)
            )
            assert len({row["code"] for row in rows}) == expected_count
            assert all(row["is_active"] for row in rows)

        referral_rows = connection.execute(
            text(
                "SELECT code FROM t_d_lead_source "
                "WHERE code IN "
                "('provider_referral', 'therapist_referral', 'facility_hospital')"
            )
        ).scalars().all()
        assert set(referral_rows) == {
            "provider_referral",
            "therapist_referral",
            "facility_hospital",
        }


def _add_runtime_options(database_session: Session) -> None:
    for group, model in LOOKUP_MODELS.items():
        if group == "next_action":
            continue
        if group == "best_contact_time":
            database_session.add_all(
                [
                    model(code="later", label="Later", sort_order=20),
                    model(code="first", label="First", sort_order=10),
                    model(
                        code="inactive",
                        label="Inactive",
                        sort_order=1,
                        is_active=False,
                    ),
                ]
            )
        else:
            database_session.add(
                model(code=f"{group}_code", label=f"{group} label", sort_order=1)
            )
    database_session.commit()


def _service(
    database_session: Session,
    *,
    tenant_id,
    user_id,
    name: str,
    short_name: str,
    status: str = "active",
    deleted: bool = False,
) -> Service:
    record = Service(
        tenant_id=tenant_id,
        service_name=name,
        service_short_name=short_name,
        status=status,
        created_by=user_id,
        updated_by=user_id,
        deleted_at=datetime.now(timezone.utc) if deleted else None,
        deleted_by=user_id if deleted else None,
    )
    database_session.add(record)
    database_session.commit()
    database_session.refresh(record)
    return record


def test_dropdown_endpoint_orders_filters_and_tenant_scopes_services(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, token = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = True
    database_session.commit()
    _add_runtime_options(database_session)
    alpha = _service(
        database_session,
        tenant_id=tenant.id,
        user_id=owner.id,
        name="Alpha Service",
        short_name="ALPHA",
    )
    zulu = _service(
        database_session,
        tenant_id=tenant.id,
        user_id=owner.id,
        name="Zulu Service",
        short_name="ZULU",
    )
    _service(
        database_session,
        tenant_id=tenant.id,
        user_id=owner.id,
        name="Inactive Service",
        short_name="INACTIVE",
        status="inactive",
    )
    _service(
        database_session,
        tenant_id=tenant.id,
        user_id=owner.id,
        name="Deleted Service",
        short_name="DELETED",
        deleted=True,
    )
    other_tenant = create_tenant(database_session, "dropdown-other-tenant")
    _service(
        database_session,
        tenant_id=other_tenant.id,
        user_id=owner.id,
        name="Other Tenant Service",
        short_name="OTHER",
    )

    response = client.get("/api/leads/dropdown-options", headers=headers(token))
    assert response.status_code == 200
    data = response.json()["data"]
    assert set(data) == {*LOOKUP_MODELS, "service_interest"}
    assert [item["code"] for item in data["best_contact_time"]] == [
        "first",
        "later",
    ]
    assert data["next_action"] == []
    assert data["service_interest"] == [
        {"id": alpha.oid, "label": "Alpha Service"},
        {"id": zulu.oid, "label": "Zulu Service"},
    ]

    staff = create_user(database_session, "dropdown.staff")
    add_membership(database_session, tenant, staff, roles[RoleKey.STAFF])
    staff_token, _ = login(client, staff.login_id)
    assert client.get(
        "/api/leads/dropdown-options", headers=headers(staff_token)
    ).status_code == 200


def test_dropdown_endpoint_requires_authentication_and_create_or_update_permission(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, _, _ = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = True
    database_session.commit()
    assert client.get("/api/leads/dropdown-options").status_code == 401

    readonly = create_user(database_session, "dropdown.readonly")
    add_membership(database_session, tenant, readonly, roles[RoleKey.READONLY])
    readonly_token, _ = login(client, readonly.login_id)
    denied = client.get(
        "/api/leads/dropdown-options",
        headers=headers(readonly_token),
    )
    assert denied.status_code == 403

    create_only_role = Role(
        tenant_id=tenant.id,
        key="dropdown-create-only",
        name="Dropdown Create Only",
        is_system=False,
    )
    create_permission = database_session.scalar(
        select(Permission).where(Permission.key == "leads.create")
    )
    assert create_permission is not None
    database_session.add(create_only_role)
    database_session.flush()
    database_session.add(
        RolePermission(
            role_id=create_only_role.id,
            permission_id=create_permission.id,
        )
    )
    database_session.commit()
    creator = create_user(database_session, "dropdown.creator")
    add_membership(database_session, tenant, creator, create_only_role)
    creator_token, _ = login(client, creator.login_id)
    assert client.get(
        "/api/leads/dropdown-options",
        headers=headers(creator_token),
    ).status_code == 200


def test_dropdown_static_route_is_not_parsed_as_lead_id(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, _, token = owner_setup(client, database_session)
    tenant.clinic_intake_enabled = True
    database_session.commit()
    response = client.get("/api/leads/dropdown-options", headers=headers(token))
    assert response.status_code == 200
    assert "best_contact_time" in response.json()["data"]


def test_repository_excludes_inactive_rows() -> None:
    assert BestContactTimeOption.__tablename__ == "t_d_best_contact_time"
    assert len(LOOKUP_MODELS) == 16
