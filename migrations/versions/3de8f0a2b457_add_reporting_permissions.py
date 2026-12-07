"""add clinic reporting permissions

Revision ID: 3de8f0a2b457
Revises: 2cd7e9f1a346
Create Date: 2026-12-02
"""

from collections.abc import Sequence
import uuid

import sqlalchemy as sa
from alembic import op


revision: str = "3de8f0a2b457"
down_revision: str | None = "2cd7e9f1a346"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PERMISSIONS = (
    (
        uuid.UUID("87000000-0000-0000-0000-000000000001"),
        "reports.view",
        "View clinic reports",
    ),
    (
        uuid.UUID("87000000-0000-0000-0000-000000000002"),
        "reports.export",
        "Export clinic reports",
    ),
)


def upgrade() -> None:
    connection = op.get_bind()
    permission = sa.table(
        "t_permission",
        sa.column("id", sa.Uuid()),
        sa.column("key", sa.String()),
        sa.column("description", sa.String()),
    )
    for permission_id, key, description in PERMISSIONS:
        existing = connection.execute(
            sa.select(permission.c.id).where(permission.c.key == key)
        ).scalar_one_or_none()
        if existing is None:
            connection.execute(
                permission.insert().values(
                    id=permission_id, key=key, description=description
                )
            )


def downgrade() -> None:
    connection = op.get_bind()
    permission_ids = connection.execute(
        sa.text("SELECT id FROM t_permission WHERE key IN ('reports.view', 'reports.export')")
    ).scalars().all()
    if permission_ids:
        connection.execute(
            sa.text("DELETE FROM t_role_permission WHERE permission_id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": permission_ids},
        )
    connection.execute(
        sa.text("DELETE FROM t_permission WHERE key IN ('reports.view', 'reports.export')")
    )
