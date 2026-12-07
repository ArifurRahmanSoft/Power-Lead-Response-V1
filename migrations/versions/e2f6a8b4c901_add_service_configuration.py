"""add tenant service configuration

Revision ID: e2f6a8b4c901
Revises: c9e7a31b5d42
Create Date: 2026-11-09
"""

from collections.abc import Sequence
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "e2f6a8b4c901"
down_revision: str | Sequence[str] | None = "c9e7a31b5d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OWNER_ROLE_ID = uuid.UUID("10000000-0000-0000-0000-000000000001")
PERMISSION_IDS = {
    "services.view": uuid.UUID("86000000-0000-0000-0000-000000000001"),
    "services.create": uuid.UUID("86000000-0000-0000-0000-000000000002"),
    "services.update": uuid.UUID("86000000-0000-0000-0000-000000000003"),
    "services.delete": uuid.UUID("86000000-0000-0000-0000-000000000004"),
}


def upgrade() -> None:
    op.create_table(
        "t_service",
        sa.Column(
            "oid",
            sa.Integer(),
            sa.Identity(always=False),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_name", sa.String(length=150), nullable=False),
        sa.Column("service_short_name", sa.String(length=50), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="active",
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "row_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "row_version >= 1",
            name="ck_t_service_row_version_positive",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_t_service_status",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["t_user.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["t_user.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["t_tenant.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["t_user.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("oid"),
    )
    op.create_index(
        "ix_t_service_tenant_created",
        "t_service",
        ["tenant_id", "created_at", "oid"],
        unique=False,
    )
    op.create_index(
        "ix_t_service_tenant_status",
        "t_service",
        ["tenant_id", "status", "deleted_at"],
        unique=False,
    )
    op.create_index(
        "uq_t_service_active_tenant_name_ci",
        "t_service",
        ["tenant_id", sa.text("lower(service_name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_t_service_active_tenant_short_name_ci",
        "t_service",
        ["tenant_id", sa.text("lower(service_short_name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )

    permission_table = sa.table(
        "t_permission",
        sa.column("id", sa.Uuid()),
        sa.column("key", sa.String()),
        sa.column("description", sa.String()),
    )
    role_permission_table = sa.table(
        "t_role_permission",
        sa.column("role_id", sa.Uuid()),
        sa.column("permission_id", sa.Uuid()),
    )
    op.bulk_insert(
        permission_table,
        [
            {
                "id": permission_id,
                "key": key,
                "description": key.replace(".", " ").title(),
            }
            for key, permission_id in PERMISSION_IDS.items()
        ],
    )
    op.bulk_insert(
        role_permission_table,
        [
            {"role_id": OWNER_ROLE_ID, "permission_id": permission_id}
            for permission_id in PERMISSION_IDS.values()
        ],
    )


def downgrade() -> None:
    role_permission_table = sa.table(
        "t_role_permission",
        sa.column("permission_id", sa.Uuid()),
    )
    permission_table = sa.table(
        "t_permission",
        sa.column("id", sa.Uuid()),
    )
    op.execute(
        role_permission_table.delete().where(
            role_permission_table.c.permission_id.in_(PERMISSION_IDS.values())
        )
    )
    op.execute(
        permission_table.delete().where(
            permission_table.c.id.in_(PERMISSION_IDS.values())
        )
    )
    op.drop_index(
        "uq_t_service_active_tenant_short_name_ci",
        table_name="t_service",
    )
    op.drop_index(
        "uq_t_service_active_tenant_name_ci",
        table_name="t_service",
    )
    op.drop_index("ix_t_service_tenant_status", table_name="t_service")
    op.drop_index("ix_t_service_tenant_created", table_name="t_service")
    op.drop_table("t_service")
