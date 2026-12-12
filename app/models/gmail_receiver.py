import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GmailReceiverAccount(Base):
    __tablename__ = "t_gmail_receiver_account"
    __table_args__ = (
        UniqueConstraint("provider", "verified_email", name="uq_t_gmail_receiver_provider_email"),
        Index("ix_t_gmail_receiver_tenant", "tenant_id", "is_active"),
        CheckConstraint("provider = 'gmail'", name="ck_t_gmail_receiver_provider"),
        CheckConstraint(
            "connection_state IN ('connected','reconnect_required','disconnected','error')",
            name="ck_t_gmail_receiver_connection_state",
        ),
        CheckConstraint(
            "initial_sync_state IN ('pending','in_progress','complete','failed','disconnected')",
            name="ck_t_gmail_receiver_initial_sync_state",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False, default="gmail", server_default="gmail")
    verified_email: Mapped[str] = mapped_column(String(255), nullable=False)
    display_label: Mapped[str] = mapped_column(String(120), nullable=False)
    access_token_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    granted_scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    connection_state: Mapped[str] = mapped_column(String(30), nullable=False, default="connected", server_default="connected")
    initial_sync_state: Mapped[str] = mapped_column(String(30), nullable=False, default="pending", server_default="pending")
    history_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_page_token: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    last_successful_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_sync_failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_sync_failure_stage: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_sync_failure_trigger: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_sync_provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sync_provider_reason_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_sync_provider_classification: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_sync_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    sync_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class GmailOAuthOperation(Base):
    __tablename__ = "t_gmail_oauth_operation"
    __table_args__ = (
        Index("ix_t_gmail_oauth_tenant", "tenant_id", "created_at"),
        Index("ix_t_gmail_oauth_expiry", "expires_at"),
        CheckConstraint(
            "status IN ('pending','processing','completed','denied','failed','expired')",
            name="ck_t_gmail_oauth_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False)
    reconnect_account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_gmail_receiver_account.id", ondelete="CASCADE"), nullable=True)
    resulting_account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_gmail_receiver_account.id", ondelete="SET NULL"), nullable=True)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    redirect_uri: Mapped[str] = mapped_column(String(2048), nullable=False)
    display_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    requested_scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    safe_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    failure_stage: Mapped[str | None] = mapped_column(String(50), nullable=True)
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_reason_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider_classification: Mapped[str | None] = mapped_column(String(80), nullable=True)
    gmail_readonly_scope_granted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    gmail_send_scope_granted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ReceivedMailThread(Base):
    __tablename__ = "t_received_mail_thread"
    __table_args__ = (
        UniqueConstraint("receiver_account_id", "provider_thread_id", name="uq_t_received_mail_thread_provider"),
        Index("ix_t_received_mail_thread_list", "tenant_id", "receiver_account_id", "last_message_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    receiver_account_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_gmail_receiver_account.id", ondelete="RESTRICT"), nullable=False)
    provider_thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(998), nullable=False, default="", server_default="")
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    participants: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_unread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ReceivedMailThreadRead(Base):
    __tablename__ = "t_received_mail_thread_read"
    __table_args__ = (UniqueConstraint("thread_id", "user_id", name="uq_t_received_mail_thread_read_user"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_received_mail_thread.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="CASCADE"), nullable=False)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ReceivedMailMessage(Base):
    __tablename__ = "t_received_mail_message"
    __table_args__ = (
        UniqueConstraint("receiver_account_id", "provider_message_id", name="uq_t_received_mail_message_provider"),
        Index("ix_t_received_mail_message_thread", "thread_id", "message_at"),
        CheckConstraint("direction IN ('inbound','outbound')", name="ck_t_received_mail_message_direction"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    receiver_account_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_gmail_receiver_account.id", ondelete="RESTRICT"), nullable=False)
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_received_mail_thread.id", ondelete="CASCADE"), nullable=False)
    provider_message_id: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    rfc_message_id: Mapped[str | None] = mapped_column(String(998), nullable=True)
    references_header: Mapped[str | None] = mapped_column(Text, nullable=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(998), nullable=True)
    sender_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sender_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recipients: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    subject: Mapped[str] = mapped_column(String(998), nullable=False, default="", server_default="")
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_html_sanitized: Mapped[str | None] = mapped_column(Text, nullable=True)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_labels: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    provider_unread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    provider_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    provider_removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ReceivedMailAttachment(Base):
    __tablename__ = "t_received_mail_attachment"
    __table_args__ = (UniqueConstraint("message_id", "provider_attachment_id", name="uq_t_received_mail_attachment_provider"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_received_mail_message.id", ondelete="CASCADE"), nullable=False)
    provider_attachment_id: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_disposition: Mapped[str | None] = mapped_column(String(30), nullable=True)


class GmailReplyOperation(Base):
    __tablename__ = "t_gmail_reply_operation"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_t_gmail_reply_tenant_idempotency"),
        Index("ix_t_gmail_reply_account_created", "receiver_account_id", "created_at"),
        CheckConstraint(
            "status IN ('sending','sent','failed','unknown')",
            name="ck_t_gmail_reply_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_tenant.id", ondelete="CASCADE"), nullable=False)
    receiver_account_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_gmail_receiver_account.id", ondelete="RESTRICT"), nullable=False)
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_received_mail_thread.id", ondelete="RESTRICT"), nullable=False)
    source_message_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_received_mail_message.id", ondelete="RESTRICT"), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    rfc_message_id: Mapped[str] = mapped_column(String(998), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="sending", server_default="sending")
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_thread_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    safe_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider_attempt_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
