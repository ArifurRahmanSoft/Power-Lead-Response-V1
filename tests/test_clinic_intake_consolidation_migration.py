from datetime import date, datetime, timezone
import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa


MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "migrations"
    / "versions"
    / "b5e9f7a3c214_consolidate_clinic_intake_into_lead.py"
)
SPEC = importlib.util.spec_from_file_location("clinic_consolidation_migration", MIGRATION_PATH)
assert SPEC is not None and SPEC.loader is not None
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


BOOLEAN_FIELDS = {"okay_voicemail", "okay_sms", "patient_referral_consent"}
DATE_FIELDS = {"date_of_birth"}
DATETIME_FIELDS = {
    "received_at",
    "follow_up_due",
    "created_at",
    "updated_at",
    "clinic_intake_created_at",
    "clinic_intake_updated_at",
}
INTEGER_FIELDS = {
    name
    for source, target in MIGRATION.COLUMN_MAPPING
    for name in (source, target)
    if name.endswith("_id")
    and name
    not in {
        "created_by",
        "updated_by",
        "clinic_intake_created_by",
        "clinic_intake_updated_by",
    }
}


def _type_for(name: str) -> sa.TypeEngine:
    if name in BOOLEAN_FIELDS:
        return sa.Boolean()
    if name in DATE_FIELDS:
        return sa.Date()
    if name in DATETIME_FIELDS:
        return sa.DateTime(timezone=True)
    if name in INTEGER_FIELDS:
        return sa.Integer()
    return sa.String(500)


def _database() -> tuple[sa.Engine, sa.Table, sa.Table]:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    metadata = sa.MetaData()
    target_names = [target for _, target in MIGRATION.COLUMN_MAPPING]
    source_names = [source for source, _ in MIGRATION.COLUMN_MAPPING]
    lead = sa.Table(
        "t_lead",
        metadata,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        *(sa.Column(name, _type_for(name), nullable=True) for name in target_names),
    )
    intake = sa.Table(
        "t_lead_clinic_intake",
        metadata,
        sa.Column("lead_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        *(sa.Column(name, _type_for(name), nullable=True) for name in source_names),
    )
    metadata.create_all(engine)
    return engine, lead, intake


def _legacy_values() -> dict[str, object]:
    values = {source: None for source, _ in MIGRATION.COLUMN_MAPPING}
    values.update(
        {
            "preferred_name": "Synthetic Patient",
            "date_of_birth": date(1990, 5, 10),
            "contact_method": "phone_call",
            "okay_voicemail": False,
            "okay_sms": True,
            "lead_source_id": 10,
            "received_at": datetime(2026, 11, 20, 3, 0, tzinfo=timezone.utc),
            "service_interest_id": 20,
            "patient_referral_consent": False,
            "follow_up_due": datetime(2026, 11, 23, 4, 0, tzinfo=timezone.utc),
            "created_by": "11111111-1111-1111-1111-111111111111",
            "updated_by": "22222222-2222-2222-2222-222222222222",
            "created_at": datetime(2026, 11, 20, 3, 1, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 11, 21, 3, 1, tzinfo=timezone.utc),
        }
    )
    return values


def test_backfill_preserves_null_false_and_provenance_and_verifies_counts() -> None:
    engine, lead, intake = _database()
    with engine.begin() as connection:
        connection.execute(lead.insert().values(id="lead-1", tenant_id="tenant-1"))
        connection.execute(
            intake.insert().values(
                lead_id="lead-1", tenant_id="tenant-1", **_legacy_values()
            )
        )
        counts = MIGRATION._validate_and_copy(connection)
        stored = connection.execute(sa.select(lead)).mappings().one()

    assert counts == {
        "legacy_count": 1,
        "copied_count": 1,
        "orphan_or_tenant_mismatch_count": 0,
        "conflict_count": 0,
        "value_mismatch_count": 0,
    }
    assert stored["preferred_name"] == "Synthetic Patient"
    assert stored["okay_voicemail"] is False
    assert stored["okay_sms"] is True
    assert stored["inquiry_summary"] is None
    assert stored["clinic_intake_created_by"] == "11111111-1111-1111-1111-111111111111"
    assert stored["clinic_intake_updated_by"] == "22222222-2222-2222-2222-222222222222"


@pytest.mark.parametrize("lead_tenant", [None, "tenant-2"])
def test_backfill_rejects_orphan_and_tenant_mismatch(lead_tenant: str | None) -> None:
    engine, lead, intake = _database()
    with engine.begin() as connection:
        if lead_tenant is not None:
            connection.execute(lead.insert().values(id="lead-1", tenant_id=lead_tenant))
        connection.execute(
            intake.insert().values(
                lead_id="lead-1", tenant_id="tenant-1", **_legacy_values()
            )
        )
        with pytest.raises(RuntimeError, match="orphan or tenant-mismatched"):
            MIGRATION._validate_and_copy(connection)


def test_backfill_rejects_conflicting_target_values() -> None:
    engine, lead, intake = _database()
    with engine.begin() as connection:
        connection.execute(
            lead.insert().values(
                id="lead-1", tenant_id="tenant-1", preferred_name="Different"
            )
        )
        connection.execute(
            intake.insert().values(
                lead_id="lead-1", tenant_id="tenant-1", **_legacy_values()
            )
        )
        with pytest.raises(RuntimeError, match="conflicting target values"):
            MIGRATION._validate_and_copy(connection)
