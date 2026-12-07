"""add Gmail receiver accounts and received-mail inbox

Revision ID: 4ef9a1b2c568
Revises: 3de8f0a2b457
Create Date: 2026-12-06
"""

from collections.abc import Sequence
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "4ef9a1b2c568"
down_revision: str | None = "3de8f0a2b457"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PERMISSIONS = (
    (uuid.UUID("88000000-0000-0000-0000-000000000001"), "mail.receivers.view", "View Gmail receiver account configuration"),
    (uuid.UUID("88000000-0000-0000-0000-000000000002"), "mail.receivers.manage", "Manage Gmail receiver account connections"),
    (uuid.UUID("88000000-0000-0000-0000-000000000003"), "mail.inbox.view", "View authorized received Gmail content"),
    (uuid.UUID("88000000-0000-0000-0000-000000000004"), "mail.inbox.reply", "Reply from an authorized Gmail receiver account"),
    (uuid.UUID("88000000-0000-0000-0000-000000000005"), "mail.inbox.sync", "Run an authorized Gmail receiver synchronization"),
)


def upgrade() -> None:
    op.create_table(
        "t_gmail_receiver_account",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=20), server_default="gmail", nullable=False),
        sa.Column("verified_email", sa.String(length=255), nullable=False),
        sa.Column("display_label", sa.String(length=120), nullable=False),
        sa.Column("access_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("refresh_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("granted_scopes", sa.JSON(), nullable=False),
        sa.Column("connection_state", sa.String(length=30), server_default="connected", nullable=False),
        sa.Column("initial_sync_state", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("history_id", sa.String(length=64), nullable=True),
        sa.Column("sync_page_token", sa.String(length=2048), nullable=True),
        sa.Column("last_successful_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_error_code", sa.String(length=80), nullable=True),
        sa.Column("sync_lease_token", sa.Uuid(), nullable=True),
        sa.Column("sync_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider = 'gmail'", name="ck_t_gmail_receiver_provider"),
        sa.CheckConstraint("connection_state IN ('connected','reconnect_required','disconnected','error')", name="ck_t_gmail_receiver_connection_state"),
        sa.CheckConstraint("initial_sync_state IN ('pending','in_progress','complete','failed','disconnected')", name="ck_t_gmail_receiver_initial_sync_state"),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["t_user.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "verified_email", name="uq_t_gmail_receiver_provider_email"),
    )
    op.create_index("ix_t_gmail_receiver_tenant", "t_gmail_receiver_account", ["tenant_id", "is_active"])

    op.create_table(
        "t_gmail_oauth_operation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("reconnect_account_id", sa.Uuid(), nullable=True),
        sa.Column("resulting_account_id", sa.Uuid(), nullable=True),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("redirect_uri", sa.String(length=2048), nullable=False),
        sa.Column("display_label", sa.String(length=120), nullable=True),
        sa.Column("requested_scopes", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("safe_error_code", sa.String(length=80), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('pending','processing','completed','denied','failed','expired')", name="ck_t_gmail_oauth_status"),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reconnect_account_id"], ["t_gmail_receiver_account.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resulting_account_id"], ["t_gmail_receiver_account.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash"),
    )
    op.create_index("ix_t_gmail_oauth_tenant", "t_gmail_oauth_operation", ["tenant_id", "created_at"])
    op.create_index("ix_t_gmail_oauth_expiry", "t_gmail_oauth_operation", ["expires_at"])

    op.create_table(
        "t_received_mail_thread",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("receiver_account_id", sa.Uuid(), nullable=False),
        sa.Column("provider_thread_id", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=998), server_default="", nullable=False),
        sa.Column("snippet", sa.Text(), server_default="", nullable=False),
        sa.Column("participants", sa.JSON(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_unread", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["receiver_account_id"], ["t_gmail_receiver_account.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("receiver_account_id", "provider_thread_id", name="uq_t_received_mail_thread_provider"),
    )
    op.create_index("ix_t_received_mail_thread_list", "t_received_mail_thread", ["tenant_id", "receiver_account_id", "last_message_at"])

    op.create_table(
        "t_received_mail_thread_read",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["thread_id"], ["t_received_mail_thread.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["t_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id", "user_id", name="uq_t_received_mail_thread_read_user"),
    )

    op.create_table(
        "t_received_mail_message",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("receiver_account_id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("provider_message_id", sa.String(length=255), nullable=False),
        sa.Column("provider_thread_id", sa.String(length=255), nullable=False),
        sa.Column("rfc_message_id", sa.String(length=998), nullable=True),
        sa.Column("references_header", sa.Text(), nullable=True),
        sa.Column("in_reply_to", sa.String(length=998), nullable=True),
        sa.Column("sender_name", sa.String(length=255), nullable=True),
        sa.Column("sender_email", sa.String(length=255), nullable=True),
        sa.Column("recipients", sa.JSON(), nullable=False),
        sa.Column("subject", sa.String(length=998), server_default="", nullable=False),
        sa.Column("snippet", sa.Text(), server_default="", nullable=False),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("body_html_sanitized", sa.Text(), nullable=True),
        sa.Column("direction", sa.String(length=20), nullable=False),
        sa.Column("provider_labels", sa.JSON(), nullable=False),
        sa.Column("provider_unread", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("provider_available", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("provider_removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("direction IN ('inbound','outbound')", name="ck_t_received_mail_message_direction"),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["receiver_account_id"], ["t_gmail_receiver_account.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["thread_id"], ["t_received_mail_thread.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("receiver_account_id", "provider_message_id", name="uq_t_received_mail_message_provider"),
    )
    op.create_index("ix_t_received_mail_message_thread", "t_received_mail_message", ["thread_id", "message_at"])

    op.create_table(
        "t_received_mail_attachment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("provider_attachment_id", sa.String(length=255), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("content_disposition", sa.String(length=30), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["t_received_mail_message.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", "provider_attachment_id", name="uq_t_received_mail_attachment_provider"),
    )

    op.create_table(
        "t_gmail_reply_operation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("receiver_account_id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("source_message_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("rfc_message_id", sa.String(length=998), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="sending", nullable=False),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("provider_thread_id", sa.String(length=255), nullable=True),
        sa.Column("safe_error_code", sa.String(length=80), nullable=True),
        sa.Column("provider_attempt_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('sending','sent','failed','unknown')", name="ck_t_gmail_reply_status"),
        sa.ForeignKeyConstraint(["tenant_id"], ["t_tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["receiver_account_id"], ["t_gmail_receiver_account.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["thread_id"], ["t_received_mail_thread.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_message_id"], ["t_received_mail_message.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["t_user.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_t_gmail_reply_tenant_idempotency"),
    )
    op.create_index("ix_t_gmail_reply_account_created", "t_gmail_reply_operation", ["receiver_account_id", "created_at"])

    connection = op.get_bind()
    permission = sa.table("t_permission", sa.column("id", sa.Uuid()), sa.column("key", sa.String()), sa.column("description", sa.String()))
    role = sa.table("t_role", sa.column("id", sa.Uuid()), sa.column("key", sa.String()))
    role_permission = sa.table("t_role_permission", sa.column("role_id", sa.Uuid()), sa.column("permission_id", sa.Uuid()))
    owner_role_id = connection.execute(sa.select(role.c.id).where(role.c.key == "owner")).scalar_one_or_none()
    for permission_id, key, description in PERMISSIONS:
        existing = connection.execute(sa.select(permission.c.id).where(permission.c.key == key)).scalar_one_or_none()
        actual_id = existing or permission_id
        if existing is None:
            connection.execute(permission.insert().values(id=actual_id, key=key, description=description))
        if owner_role_id is not None:
            granted = connection.execute(
                sa.select(role_permission.c.role_id).where(
                    role_permission.c.role_id == owner_role_id,
                    role_permission.c.permission_id == actual_id,
                )
            ).scalar_one_or_none()
            if granted is None:
                connection.execute(role_permission.insert().values(role_id=owner_role_id, permission_id=actual_id))


def downgrade() -> None:
    connection = op.get_bind()
    keys = [key for _, key, _ in PERMISSIONS]
    permission_ids = connection.execute(
        sa.text("SELECT id FROM t_permission WHERE key IN :keys").bindparams(sa.bindparam("keys", expanding=True)),
        {"keys": keys},
    ).scalars().all()
    if permission_ids:
        connection.execute(
            sa.text("DELETE FROM t_role_permission WHERE permission_id IN :ids").bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": permission_ids},
        )
        connection.execute(
            sa.text("DELETE FROM t_permission WHERE id IN :ids").bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": permission_ids},
        )
    op.drop_index("ix_t_gmail_reply_account_created", table_name="t_gmail_reply_operation")
    op.drop_table("t_gmail_reply_operation")
    op.drop_table("t_received_mail_attachment")
    op.drop_index("ix_t_received_mail_message_thread", table_name="t_received_mail_message")
    op.drop_table("t_received_mail_message")
    op.drop_table("t_received_mail_thread_read")
    op.drop_index("ix_t_received_mail_thread_list", table_name="t_received_mail_thread")
    op.drop_table("t_received_mail_thread")
    op.drop_index("ix_t_gmail_oauth_expiry", table_name="t_gmail_oauth_operation")
    op.drop_index("ix_t_gmail_oauth_tenant", table_name="t_gmail_oauth_operation")
    op.drop_table("t_gmail_oauth_operation")
    op.drop_index("ix_t_gmail_receiver_tenant", table_name="t_gmail_receiver_account")
    op.drop_table("t_gmail_receiver_account")
