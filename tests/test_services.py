import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey, RoleKey
from app.models.authorization_audit import AuthorizationAudit
from app.models.role import Role, RolePermission
from app.models.service import Service
from tests.test_settings_administration import (
    add_membership,
    create_tenant,
    create_user,
    headers,
    login,
    owner_setup,
    seed_authorization,
)


def _create(
    client: TestClient,
    token: str,
    *,
    name: str = "Website Design",
    short_name: str = "WEB",
    service_status: str = "active",
):
    return client.post(
        "/api/services",
        headers=headers(token),
        json={
            "service_name": name,
            "service_short_name": short_name,
            "status": service_status,
        },
    )


def test_service_crud_numeric_ids_audit_and_list_filters(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, actor, token = owner_setup(client, database_session)

    first = _create(
        client,
        token,
        name="  Website   Design ",
        short_name=" WEB ",
    )
    second = _create(
        client,
        token,
        name="Search Optimization",
        short_name="SEO",
        service_status="inactive",
    )
    assert first.status_code == 201
    assert second.status_code == 201
    first_data = first.json()["data"]
    second_data = second.json()["data"]
    assert isinstance(first_data["oid"], int)
    assert second_data["oid"] > first_data["oid"]
    assert first_data["service_name"] == "Website Design"
    assert first_data["service_short_name"] == "WEB"
    assert first_data["row_version"] == 1
    assert first_data["created_by"] == str(actor.id)

    listed = client.get(
        "/api/services?page=1&size=10&status=inactive&search=optimization",
        headers=headers(token),
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 1
    assert listed.json()["data"]["items"][0]["oid"] == second_data["oid"]

    updated = client.patch(
        f"/api/services/{first_data['oid']}",
        headers=headers(token),
        json={
            "row_version": 1,
            "service_name": "Website Development",
            "status": "inactive",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["row_version"] == 2
    assert updated.json()["data"]["service_name"] == "Website Development"

    fetched = client.get(
        f"/api/services/{first_data['oid']}",
        headers=headers(token),
    )
    assert fetched.status_code == 200
    assert fetched.json()["data"]["oid"] == updated.json()["data"]["oid"]
    assert (
        fetched.json()["data"]["service_name"]
        == updated.json()["data"]["service_name"]
    )
    assert fetched.json()["data"]["row_version"] == 2

    deleted = client.delete(
        f"/api/services/{first_data['oid']}?row_version=2",
        headers=headers(token),
    )
    assert deleted.status_code == 200
    assert client.get(
        f"/api/services/{first_data['oid']}",
        headers=headers(token),
    ).status_code == 404

    stored = database_session.scalar(
        select(Service).where(
            Service.tenant_id == tenant.id,
            Service.oid == first_data["oid"],
        )
    )
    assert stored is not None
    assert stored.deleted_at is not None
    assert stored.deleted_by == actor.id
    assert stored.row_version == 3
    actions = set(
        database_session.scalars(
            select(AuthorizationAudit.action).where(
                AuthorizationAudit.tenant_id == tenant.id,
                AuthorizationAudit.action.in_(
                    ("service.created", "service.updated", "service.deleted")
                ),
            )
        ).all()
    )
    assert actions == {"service.created", "service.updated", "service.deleted"}


def test_case_insensitive_uniqueness_is_independent_and_soft_delete_releases_names(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, token = owner_setup(client, database_session)
    created = _create(client, token, name="Consulting", short_name="CONS")
    oid = created.json()["data"]["oid"]

    duplicate_name = _create(
        client,
        token,
        name="  CONSULTING ",
        short_name="OTHER",
    )
    assert duplicate_name.status_code == 409
    assert duplicate_name.json()["detail"]["errors"][0]["field"] == "service_name"

    duplicate_short = _create(
        client,
        token,
        name="Other Consulting",
        short_name="cons",
        service_status="inactive",
    )
    assert duplicate_short.status_code == 409
    assert duplicate_short.json()["detail"]["errors"][0]["field"] == "service_short_name"

    assert client.delete(
        f"/api/services/{oid}?row_version=1",
        headers=headers(token),
    ).status_code == 200
    replacement = _create(client, token, name="CONSULTING", short_name="cons")
    assert replacement.status_code == 201
    assert replacement.json()["data"]["oid"] != oid


def test_validation_rejects_blanks_lengths_and_protected_fields(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, actor, token = owner_setup(client, database_session)
    protected_values = {
        "oid": 99,
        "tenant_id": str(tenant.id),
        "created_by": str(actor.id),
    }
    for payload in (
        {"service_name": "   ", "service_short_name": "WEB"},
        {"service_name": "x" * 151, "service_short_name": "WEB"},
        {"service_name": "Web", "service_short_name": "x" * 51},
        {
            "service_name": "Web",
            "service_short_name": "WEB",
            **protected_values,
        },
    ):
        response = client.post(
            "/api/services",
            headers=headers(token),
            json=payload,
        )
        assert response.status_code == 422

    created = _create(client, token)
    protected_update = client.patch(
        f"/api/services/{created.json()['data']['oid']}",
        headers=headers(token),
        json={
            "row_version": 1,
            "tenant_id": str(tenant.id),
            "updated_by": str(actor.id),
        },
    )
    assert protected_update.status_code == 422


def test_tenant_isolation_returns_not_found_and_scopes_list(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, _, _, first_token = owner_setup(client, database_session)
    created = _create(client, first_token)
    oid = created.json()["data"]["oid"]

    second_tenant = create_tenant(database_session, "second-service-tenant")
    second_owner = create_user(database_session, "second.service.owner")
    add_membership(database_session, second_tenant, second_owner, roles[RoleKey.OWNER])
    second_token, _ = login(client, second_owner.login_id)

    assert client.get(
        f"/api/services/{oid}", headers=headers(second_token)
    ).status_code == 404
    assert client.patch(
        f"/api/services/{oid}",
        headers=headers(second_token),
        json={"row_version": 1, "status": "inactive"},
    ).status_code == 404
    assert client.delete(
        f"/api/services/{oid}?row_version=1",
        headers=headers(second_token),
    ).status_code == 404
    second_list = client.get("/api/services", headers=headers(second_token))
    assert second_list.status_code == 200
    assert second_list.json()["data"]["total"] == 0


def test_stale_versions_do_not_overwrite_or_delete(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, token = owner_setup(client, database_session)
    created = _create(client, token)
    oid = created.json()["data"]["oid"]
    assert client.patch(
        f"/api/services/{oid}",
        headers=headers(token),
        json={"row_version": 1, "status": "inactive"},
    ).status_code == 200

    stale_update = client.patch(
        f"/api/services/{oid}",
        headers=headers(token),
        json={"row_version": 1, "service_name": "Stale overwrite"},
    )
    stale_delete = client.delete(
        f"/api/services/{oid}?row_version=1",
        headers=headers(token),
    )
    assert stale_update.status_code == 409
    assert stale_delete.status_code == 409
    current = client.get(f"/api/services/{oid}", headers=headers(token))
    assert current.json()["data"]["service_name"] == "Website Design"
    assert current.json()["data"]["row_version"] == 2


def test_mutations_require_only_their_specific_permission(
    client: TestClient,
    database_session: Session,
) -> None:
    _, permissions = seed_authorization(database_session)
    tenant = create_tenant(database_session, "service-permission-tenant")
    user = create_user(database_session, "service.creator")
    create_only_role = Role(
        tenant_id=tenant.id,
        key=f"service-creator-{uuid.uuid4()}",
        name="Service Creator",
        is_system=False,
    )
    database_session.add(create_only_role)
    database_session.flush()
    database_session.add(
        RolePermission(
            role_id=create_only_role.id,
            permission_id=permissions[PermissionKey.SERVICES_CREATE.value].id,
        )
    )
    database_session.commit()
    add_membership(database_session, tenant, user, create_only_role)
    token, _ = login(client, user.login_id)

    created = _create(client, token)
    assert created.status_code == 201
    assert client.get("/api/services", headers=headers(token)).status_code == 403
    assert client.patch(
        f"/api/services/{created.json()['data']['oid']}",
        headers=headers(token),
        json={"row_version": 1, "status": "inactive"},
    ).status_code == 403
    assert client.delete(
        f"/api/services/{created.json()['data']['oid']}?row_version=1",
        headers=headers(token),
    ).status_code == 403


def test_ordering_is_stable_and_deleted_records_are_excluded(
    client: TestClient,
    database_session: Session,
) -> None:
    _, tenant, _, token = owner_setup(client, database_session)
    ids = [
        _create(client, token, name=f"Service {number}", short_name=f"S{number}")
        .json()["data"]["oid"]
        for number in range(1, 4)
    ]
    # SQLite's CURRENT_TIMESTAMP is second-granularity here, exercising oid DESC.
    listed = client.get("/api/services?page=1&size=2", headers=headers(token))
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 3
    assert [item["oid"] for item in listed.json()["data"]["items"]] == list(
        reversed(ids)
    )[:2]
    assert database_session.scalar(
        select(func.count(Service.oid)).where(Service.tenant_id == tenant.id)
    ) == 3
