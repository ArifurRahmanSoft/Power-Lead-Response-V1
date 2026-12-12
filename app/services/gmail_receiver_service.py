import base64
import hashlib
import json
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, make_msgid
from math import ceil
from pathlib import PurePath
from typing import Any

import bleach
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import PermissionKey
from app.core.rate_limit import gmail_manual_sync_rate_limiter
from app.core.security import WorkspaceContext
from app.models.gmail_receiver import (
    GmailOAuthOperation,
    GmailReceiverAccount,
    GmailReplyOperation,
    ReceivedMailAttachment,
    ReceivedMailMessage,
    ReceivedMailThread,
)
from app.models.membership import TenantMembership
from app.providers.gmail import (
    GMAIL_ALLOWLISTED_CLASSIFICATIONS,
    GMAIL_ALLOWLISTED_PROVIDER_REASON_CODES,
    GMAIL_READONLY_SCOPE,
    GMAIL_REQUIRED_SCOPES,
    GMAIL_SEND_SCOPE,
    GmailAuthorizationRevokedError,
    GmailHistoryExpiredError,
    GmailMessageNotFoundError,
    GmailOAuthNotConfiguredError,
    GmailProvider,
    GmailProviderError,
    GmailReplyUnknownError,
)
from app.repositories.gmail_receiver_repository import (
    ReceiverAccountPage,
    ThreadPage,
    get_attachment,
    get_oauth_operation,
    get_oauth_operation_by_state_hash,
    get_receiver_account,
    get_receiver_by_verified_email,
    get_reply_operation,
    get_reply_operation_by_key,
    get_thread,
    list_message_attachments,
    list_receiver_accounts,
    list_thread_messages,
    list_threads,
    mark_thread_read,
)
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.gmail_receiver import GmailConnectRequest
from app.utils.credential_encryption import (
    CredentialDecryptionError,
    CredentialEncryptionNotConfiguredError,
    decrypt_credential,
    encrypt_credential,
)


logger = logging.getLogger(__name__)


class GmailReceiverNotFoundError(Exception):
    pass


class GmailReceiverAccessDeniedError(Exception):
    pass


class GmailOAuthStateError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class GmailMailboxOwnershipConflictError(Exception):
    pass


class GmailPartialGrantError(Exception):
    pass


class GmailRefreshTokenMissingError(Exception):
    pass


class GmailSyncAlreadyRunningError(Exception):
    pass


class GmailAttachmentUnavailableError(Exception):
    pass


class GmailAttachmentTooLargeError(Exception):
    pass


class GmailReplyNotAllowedError(Exception):
    pass


class GmailIdempotencyConflictError(Exception):
    pass


class GmailConcurrencyError(Exception):
    pass


@dataclass(frozen=True)
class OAuthStart:
    operation: GmailOAuthOperation
    authorization_url: str


@dataclass(frozen=True)
class OAuthCompletion:
    operation: GmailOAuthOperation
    success: bool
    message: str


@dataclass(frozen=True)
class SyncResult:
    account: GmailReceiverAccount
    sync_mode: str
    imported_messages: int
    updated_messages: int
    removed_messages: int
    missing_messages: int
    capped: bool


@dataclass(frozen=True)
class ThreadDetail:
    thread: ReceivedMailThread
    messages: list[ReceivedMailMessage]


@dataclass(frozen=True)
class AttachmentDownload:
    data: bytes
    filename: str
    content_type: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _sync_provider_stage(sync_mode: str, operation: str) -> str:
    prefix = f"{sync_mode}_sync" if sync_mode in {"initial", "incremental"} else sync_mode
    return f"{prefix}.{operation}"


def _state_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _safe_label(value: str | None, email: str) -> str:
    normalized = " ".join((value or "").split())
    return (normalized or email)[:120]


def _provider_failure_details(
    exception: Exception,
    *,
    stage: str,
    operation_id: uuid.UUID | None = None,
    account: GmailReceiverAccount | None = None,
) -> dict[str, Any]:
    granted = set(account.granted_scopes) if account is not None else set()
    safe_error_code = str(getattr(exception, "code", "gmail_provider_failure"))[:80]
    classification: str | None = None
    if isinstance(exception, GmailPartialGrantError):
        safe_error_code = "gmail_required_scopes_missing"
        classification = "permission_insufficient"
    elif isinstance(exception, (CredentialDecryptionError, CredentialEncryptionNotConfiguredError)):
        safe_error_code = "connected_credential_unavailable"
    details: dict[str, Any] = {
        "stage": stage,
        "reason_code": safe_error_code,
        "provider_http_status": None,
        "provider_reason_code": None,
        "classification": classification,
        "gmail_readonly_scope_granted": (
            GMAIL_READONLY_SCOPE in granted if account is not None else None
        ),
        "gmail_send_scope_granted": (
            GMAIL_SEND_SCOPE in granted if account is not None else None
        ),
    }
    if operation_id is not None:
        details["operation_id"] = str(operation_id)
    if account is not None:
        details["account_id"] = str(account.id)
    if isinstance(exception, GmailProviderError):
        details["provider_http_status"] = exception.http_status
        details["provider_reason_code"] = (
            exception.provider_reason_code
            if exception.provider_reason_code in GMAIL_ALLOWLISTED_PROVIDER_REASON_CODES
            else None
        )
        details["classification"] = (
            exception.classification
            if exception.classification in GMAIL_ALLOWLISTED_CLASSIFICATIONS
            else None
        )
    return details


def account_content_allowed(context: WorkspaceContext, account: GmailReceiverAccount) -> bool:
    return (
        account.tenant_id == context.tenant.id
        and (
            account.created_by_user_id == context.user.id
            or PermissionKey.MAIL_RECEIVERS_MANAGE.value in context.permissions
        )
    )


def require_account_content_access(context: WorkspaceContext, account: GmailReceiverAccount) -> None:
    if not account_content_allowed(context, account):
        raise GmailReceiverAccessDeniedError


def receiver_account_for_context(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    *,
    content_access: bool = False,
    for_update: bool = False,
) -> GmailReceiverAccount:
    account = get_receiver_account(
        session,
        context.tenant.id,
        account_id,
        for_update=for_update,
    )
    if account is None:
        raise GmailReceiverNotFoundError
    if content_access:
        require_account_content_access(context, account)
    return account


def receiver_accounts(
    session: Session,
    context: WorkspaceContext,
    *,
    page: int,
    size: int,
    include_disconnected: bool,
) -> ReceiverAccountPage:
    return list_receiver_accounts(
        session,
        context.tenant.id,
        offset=(page - 1) * size,
        limit=size,
        include_disconnected=include_disconnected,
    )


def begin_gmail_oauth(
    session: Session,
    context: WorkspaceContext,
    provider: GmailProvider,
    payload: GmailConnectRequest,
    *,
    reconnect_account_id: uuid.UUID | None = None,
) -> OAuthStart:
    if not provider.configured:
        raise GmailOAuthNotConfiguredError
    if reconnect_account_id is not None:
        receiver_account_for_context(
            session,
            context,
            reconnect_account_id,
            for_update=True,
        )
    state = secrets.token_urlsafe(32)
    expires_at = _now() + timedelta(minutes=settings.gmail_oauth_state_expire_minutes)
    operation = GmailOAuthOperation(
        tenant_id=context.tenant.id,
        requested_by_user_id=context.user.id,
        reconnect_account_id=reconnect_account_id,
        state_hash=_state_hash(state),
        redirect_uri=provider.redirect_uri,
        display_label=payload.display_label,
        requested_scopes=sorted(GMAIL_REQUIRED_SCOPES),
        expires_at=expires_at,
    )
    session.add(operation)
    add_authorization_audit(
        session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="gmail.receiver.oauth.started",
        target_membership_id=context.membership.id,
        details={"reconnect": reconnect_account_id is not None},
    )
    session.commit()
    session.refresh(operation)
    return OAuthStart(
        operation=operation,
        authorization_url=provider.authorization_url(
            state=state,
            login_hint=str(payload.login_hint) if payload.login_hint else None,
        ),
    )


def oauth_operation_for_context(
    session: Session,
    context: WorkspaceContext,
    operation_id: uuid.UUID,
) -> GmailOAuthOperation:
    operation = get_oauth_operation(session, operation_id, tenant_id=context.tenant.id)
    if operation is None:
        raise GmailReceiverNotFoundError
    if (
        operation.requested_by_user_id != context.user.id
        and PermissionKey.MAIL_RECEIVERS_MANAGE.value not in context.permissions
    ):
        raise GmailReceiverAccessDeniedError
    return operation


def _oauth_failure(
    session: Session,
    operation: GmailOAuthOperation,
    *,
    status: str = "failed",
    code: str,
    stage: str,
    provider_http_status: int | None = None,
    provider_reason_code: str | None = None,
    classification: str | None = None,
    readonly_scope_granted: bool | None = None,
    send_scope_granted: bool | None = None,
) -> None:
    safe_provider_reason_code = (
        provider_reason_code
        if provider_reason_code in GMAIL_ALLOWLISTED_PROVIDER_REASON_CODES
        else None
    )
    safe_classification = (
        classification
        if classification in GMAIL_ALLOWLISTED_CLASSIFICATIONS
        else None
    )
    operation.status = status
    operation.safe_error_code = code
    operation.failure_stage = stage
    operation.provider_http_status = provider_http_status
    operation.provider_reason_code = safe_provider_reason_code
    operation.provider_classification = safe_classification
    operation.gmail_readonly_scope_granted = readonly_scope_granted
    operation.gmail_send_scope_granted = send_scope_granted
    add_authorization_audit(
        session,
        tenant_id=operation.tenant_id,
        actor_user_id=operation.requested_by_user_id,
        action="gmail.receiver.oauth.failed",
        target_membership_id=None,
        details={
            "operation_id": str(operation.id),
            "reason_code": code,
            "stage": stage,
            "provider_http_status": provider_http_status,
            "provider_reason_code": safe_provider_reason_code,
            "classification": safe_classification,
            "gmail_readonly_scope_granted": readonly_scope_granted,
            "gmail_send_scope_granted": send_scope_granted,
        },
    )
    session.commit()


async def complete_gmail_oauth(
    session: Session,
    provider: GmailProvider,
    *,
    state: str,
    code: str | None,
    provider_error: str | None,
) -> OAuthCompletion:
    if not state or len(state) > 512:
        raise GmailOAuthStateError("invalid_oauth_state", "Invalid Google OAuth state")
    operation = get_oauth_operation_by_state_hash(session, _state_hash(state), for_update=True)
    if operation is None:
        raise GmailOAuthStateError("invalid_oauth_state", "Invalid Google OAuth state")
    now = _now()
    if operation.used_at is not None or operation.status != "pending":
        raise GmailOAuthStateError("oauth_state_used", "Google OAuth state was already used")
    if _aware(operation.expires_at) <= now:
        operation.status = "expired"
        operation.safe_error_code = "oauth_state_expired"
        session.commit()
        raise GmailOAuthStateError("oauth_state_expired", "Google OAuth state has expired")
    membership = session.scalar(
        select(TenantMembership.id).where(
            TenantMembership.tenant_id == operation.tenant_id,
            TenantMembership.user_id == operation.requested_by_user_id,
            TenantMembership.is_active.is_(True),
            TenantMembership.revoked_at.is_(None),
        )
    )
    if membership is None:
        _oauth_failure(
            session,
            operation,
            code="oauth_membership_inactive",
            stage="state_validation",
        )
        raise GmailOAuthStateError("oauth_membership_inactive", "Workspace membership is no longer active")
    if operation.redirect_uri != provider.redirect_uri:
        _oauth_failure(
            session,
            operation,
            code="oauth_configuration_changed",
            stage="configuration_validation",
        )
        raise GmailOAuthStateError("oauth_configuration_changed", "Google OAuth configuration changed; start again")
    operation.used_at = now
    operation.status = "processing"
    session.commit()

    if provider_error:
        _oauth_failure(
            session,
            operation,
            status="denied",
            code="oauth_consent_denied",
            stage="authorization",
            classification="authorization_denied",
        )
        return OAuthCompletion(operation=operation, success=False, message="Google authorization was not completed")
    if code is None or not code.strip() or len(code) > 4096:
        _oauth_failure(
            session,
            operation,
            code="oauth_code_missing",
            stage="callback_validation",
        )
        raise GmailOAuthStateError("oauth_code_missing", "Google OAuth authorization code is missing")

    failure_stage = "authorization_code_exchange"
    readonly_scope_granted: bool | None = None
    send_scope_granted: bool | None = None
    try:
        token = await provider.exchange_code(code.strip(), redirect_uri=operation.redirect_uri)
        granted_scopes = set(token.granted_scopes)
        readonly_scope_granted = GMAIL_READONLY_SCOPE in granted_scopes
        send_scope_granted = GMAIL_SEND_SCOPE in granted_scopes
        failure_stage = "scope_validation"
        missing = GMAIL_REQUIRED_SCOPES - set(token.granted_scopes)
        if missing:
            raise GmailPartialGrantError
        failure_stage = "mailbox_profile_lookup"
        profile = await provider.get_profile(token.access_token)
        failure_stage = "mailbox_identity_validation"
        existing = get_receiver_by_verified_email(session, profile.email_address, for_update=True)
        reconnect = (
            session.get(GmailReceiverAccount, operation.reconnect_account_id)
            if operation.reconnect_account_id
            else None
        )
        if reconnect is not None and reconnect.tenant_id != operation.tenant_id:
            raise GmailMailboxOwnershipConflictError
        if reconnect is not None and reconnect.verified_email != profile.email_address:
            raise GmailMailboxOwnershipConflictError
        if existing is not None and existing.tenant_id != operation.tenant_id:
            raise GmailMailboxOwnershipConflictError
        if existing is not None and reconnect is None:
            raise GmailMailboxOwnershipConflictError
        if existing is not None and reconnect is not None and existing.id != reconnect.id:
            raise GmailMailboxOwnershipConflictError

        failure_stage = "credential_persistence"
        refresh_token = token.refresh_token
        if refresh_token is None and reconnect is not None:
            refresh_ciphertext = reconnect.refresh_token_ciphertext
        elif refresh_token is None:
            raise GmailRefreshTokenMissingError
        else:
            refresh_ciphertext = encrypt_credential(refresh_token)
        access_ciphertext = encrypt_credential(token.access_token)
        expires_at = now + timedelta(seconds=token.expires_in or 3600)
        if reconnect is None:
            account = GmailReceiverAccount(
                tenant_id=operation.tenant_id,
                provider="gmail",
                verified_email=profile.email_address,
                display_label=_safe_label(operation.display_label, profile.email_address),
                access_token_ciphertext=access_ciphertext,
                refresh_token_ciphertext=refresh_ciphertext,
                token_expires_at=expires_at,
                granted_scopes=list(token.granted_scopes),
                connection_state="connected",
                initial_sync_state="pending",
                history_id=None,
                created_by_user_id=operation.requested_by_user_id,
                updated_by_user_id=operation.requested_by_user_id,
            )
            session.add(account)
            session.flush()
        else:
            account = reconnect
            account.access_token_ciphertext = access_ciphertext
            account.refresh_token_ciphertext = refresh_ciphertext
            account.token_expires_at = expires_at
            account.granted_scopes = list(token.granted_scopes)
            account.connection_state = "connected"
            account.is_active = True
            account.last_sync_error_code = None
            account.updated_by_user_id = operation.requested_by_user_id
            account.row_version += 1
        operation.resulting_account_id = account.id
        operation.status = "completed"
        operation.completed_at = now
        operation.safe_error_code = None
        operation.failure_stage = None
        operation.provider_http_status = None
        operation.provider_reason_code = None
        operation.provider_classification = None
        operation.gmail_readonly_scope_granted = None
        operation.gmail_send_scope_granted = None
        add_authorization_audit(
            session,
            tenant_id=operation.tenant_id,
            actor_user_id=operation.requested_by_user_id,
            action="gmail.receiver.oauth.completed",
            target_membership_id=None,
            details={"account_id": str(account.id), "reconnect": reconnect is not None},
        )
        session.commit()
        session.refresh(operation)
        return OAuthCompletion(operation=operation, success=True, message="Gmail receiver connected")
    except GmailPartialGrantError:
        _oauth_failure(
            session,
            operation,
            code="gmail_required_scopes_missing",
            stage="scope_validation",
            classification="permission_insufficient",
            readonly_scope_granted=readonly_scope_granted,
            send_scope_granted=send_scope_granted,
        )
        raise
    except GmailRefreshTokenMissingError:
        _oauth_failure(
            session,
            operation,
            code="gmail_refresh_token_missing",
            stage="credential_persistence",
            readonly_scope_granted=readonly_scope_granted,
            send_scope_granted=send_scope_granted,
        )
        raise
    except GmailMailboxOwnershipConflictError:
        _oauth_failure(
            session,
            operation,
            code="gmail_mailbox_ownership_conflict",
            stage="mailbox_identity_validation",
            readonly_scope_granted=readonly_scope_granted,
            send_scope_granted=send_scope_granted,
        )
        raise
    except (CredentialEncryptionNotConfiguredError, CredentialDecryptionError):
        _oauth_failure(
            session,
            operation,
            code="credential_encryption_not_configured",
            stage="credential_persistence",
            readonly_scope_granted=readonly_scope_granted,
            send_scope_granted=send_scope_granted,
        )
        raise
    except GmailProviderError as exception:
        _oauth_failure(
            session,
            operation,
            code=exception.code,
            stage=failure_stage,
            provider_http_status=exception.http_status,
            provider_reason_code=exception.provider_reason_code,
            classification=exception.classification,
            readonly_scope_granted=readonly_scope_granted,
            send_scope_granted=send_scope_granted,
        )
        raise
    except IntegrityError as exception:
        session.rollback()
        operation = get_oauth_operation(session, operation.id, for_update=True)
        if operation is not None:
            _oauth_failure(
                session,
                operation,
                code="gmail_mailbox_ownership_conflict",
                stage="credential_persistence",
                readonly_scope_granted=readonly_scope_granted,
                send_scope_granted=send_scope_granted,
            )
        raise GmailMailboxOwnershipConflictError from exception


def disconnect_receiver_account(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    *,
    row_version: int,
) -> GmailReceiverAccount:
    account = receiver_account_for_context(session, context, account_id, for_update=True)
    if account.row_version != row_version:
        raise GmailConcurrencyError
    account.is_active = False
    account.connection_state = "disconnected"
    account.initial_sync_state = "disconnected"
    account.sync_lease_token = None
    account.sync_lease_expires_at = None
    account.updated_by_user_id = context.user.id
    account.row_version += 1
    add_authorization_audit(
        session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="gmail.receiver.disconnected",
        target_membership_id=context.membership.id,
        details={"account_id": str(account.id), "history_preserved": True},
    )
    session.commit()
    session.refresh(account)
    return account


async def _access_token(session: Session, account: GmailReceiverAccount, provider: GmailProvider) -> str:
    try:
        access = decrypt_credential(account.access_token_ciphertext)
    except (CredentialDecryptionError, CredentialEncryptionNotConfiguredError):
        account.connection_state = "error"
        account.last_sync_error_code = "connected_credential_unavailable"
        session.commit()
        raise
    expires_at = _aware(account.token_expires_at) if account.token_expires_at else None
    if expires_at is not None and expires_at > _now() + timedelta(seconds=60):
        return access
    try:
        refresh = decrypt_credential(account.refresh_token_ciphertext)
        token = await provider.refresh_access_token(refresh)
        granted = set(token.granted_scopes) if token.granted_scopes else set(account.granted_scopes)
        if GMAIL_REQUIRED_SCOPES - granted:
            raise GmailPartialGrantError
        account.access_token_ciphertext = encrypt_credential(token.access_token)
        account.token_expires_at = _now() + timedelta(seconds=token.expires_in or 3600)
        account.granted_scopes = sorted(granted)
        account.connection_state = "connected"
        session.commit()
        return token.access_token
    except GmailAuthorizationRevokedError:
        account.connection_state = "reconnect_required"
        account.last_sync_error_code = "gmail_reconnect_required"
        session.commit()
        raise


def _acquire_sync_lease(session: Session, account: GmailReceiverAccount) -> uuid.UUID:
    now = _now()
    if (
        account.sync_lease_token is not None
        and account.sync_lease_expires_at is not None
        and _aware(account.sync_lease_expires_at) > now
    ):
        raise GmailSyncAlreadyRunningError
    lease = uuid.uuid4()
    account.sync_lease_token = lease
    account.sync_lease_expires_at = now + timedelta(seconds=settings.gmail_sync_lease_seconds)
    if account.initial_sync_state == "pending":
        account.initial_sync_state = "in_progress"
    session.commit()
    return lease


def _decode_part(value: str, limit: int) -> str:
    try:
        padding = "=" * (-len(value) % 4)
        data = base64.urlsafe_b64decode(value + padding)
    except (ValueError, TypeError):
        return ""
    return data[:limit].decode("utf-8", errors="replace")


_HTML_CLEANER = bleach.Cleaner(
    tags={"p", "br", "b", "strong", "i", "em", "u", "ul", "ol", "li", "blockquote", "a", "pre", "code"},
    attributes={"a": ["href", "title"]},
    protocols={"http", "https", "mailto"},
    strip=True,
    strip_comments=True,
)


def _headers(payload: dict[str, Any]) -> dict[str, str]:
    return {
        str(item.get("name") or "").casefold(): str(item.get("value") or "")
        for item in payload.get("headers", [])
        if isinstance(item, dict) and item.get("name")
    }


def _addresses(*values: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for name, email in getaddresses(values):
        normalized = email.strip().lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append({"name": " ".join(name.split()) or "", "email": normalized})
    return result


def _message_content(payload: dict[str, Any]) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []
    remaining = settings.gmail_body_max_bytes

    def visit(part: dict[str, Any]) -> None:
        nonlocal remaining
        mime = str(part.get("mimeType") or "application/octet-stream").lower()
        filename = PurePath(str(part.get("filename") or "")).name[:255]
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        attachment_id = str(body.get("attachmentId") or "")
        size = int(body.get("size") or 0)
        if filename and attachment_id:
            headers = _headers(part)
            attachments.append(
                {
                    "provider_attachment_id": attachment_id,
                    "filename": filename,
                    "content_type": mime[:255],
                    "size_bytes": max(0, size),
                    "content_disposition": (headers.get("content-disposition") or "attachment").split(";", 1)[0][:30],
                }
            )
        data = str(body.get("data") or "")
        if data and remaining > 0 and mime in {"text/plain", "text/html"}:
            decoded = _decode_part(data, remaining)
            remaining -= len(decoded.encode("utf-8", errors="ignore"))
            (html_parts if mime == "text/html" else text_parts).append(decoded)
        for child in part.get("parts", []):
            if isinstance(child, dict):
                visit(child)

    visit(payload)
    body_text = "\n".join(text_parts).strip() or None
    body_html = _HTML_CLEANER.clean("\n".join(html_parts)).strip() or None
    return body_text, body_html, attachments


def _message_time(payload: dict[str, Any]) -> datetime:
    try:
        return datetime.fromtimestamp(int(payload.get("internalDate")) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return _now()


def _upsert_message(
    session: Session,
    account: GmailReceiverAccount,
    payload: dict[str, Any],
) -> tuple[ReceivedMailMessage, bool]:
    provider_message_id = str(payload.get("id") or "")
    provider_thread_id = str(payload.get("threadId") or "")
    if not provider_message_id or not provider_thread_id:
        raise GmailProviderError(code="gmail_message_invalid", safe_message="Gmail returned an invalid message")
    part = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    headers = _headers(part)
    sender = _addresses(headers.get("from", ""))
    recipients = _addresses(headers.get("to", ""), headers.get("cc", ""))
    body_text, body_html, attachment_values = _message_content(part)
    labels = [str(value) for value in payload.get("labelIds", [])]
    message_at = _message_time(payload)
    subject = headers.get("subject", "")[:998]
    snippet = str(payload.get("snippet") or "")[:4000]
    thread = session.scalar(
        select(ReceivedMailThread).where(
            ReceivedMailThread.receiver_account_id == account.id,
            ReceivedMailThread.provider_thread_id == provider_thread_id,
        )
    )
    if thread is None:
        thread = ReceivedMailThread(
            tenant_id=account.tenant_id,
            receiver_account_id=account.id,
            provider_thread_id=provider_thread_id,
            subject=subject,
            snippet=snippet,
            participants=(sender + recipients)[:30],
            last_message_at=message_at,
            provider_unread="UNREAD" in labels,
        )
        session.add(thread)
        session.flush()
    existing = session.scalar(
        select(ReceivedMailMessage).where(
            ReceivedMailMessage.receiver_account_id == account.id,
            ReceivedMailMessage.provider_message_id == provider_message_id,
        )
    )
    created = existing is None
    message = existing or ReceivedMailMessage(
        tenant_id=account.tenant_id,
        receiver_account_id=account.id,
        thread_id=thread.id,
        provider_message_id=provider_message_id,
        provider_thread_id=provider_thread_id,
        direction="outbound" if "SENT" in labels else "inbound",
        message_at=message_at,
    )
    if existing is None:
        session.add(message)
    message.thread_id = thread.id
    message.rfc_message_id = headers.get("message-id") or None
    message.references_header = headers.get("references") or None
    message.in_reply_to = headers.get("in-reply-to") or None
    message.sender_name = sender[0]["name"][:255] if sender else None
    message.sender_email = sender[0]["email"][:255] if sender else None
    message.recipients = recipients
    message.subject = subject
    message.snippet = snippet
    message.body_text = body_text
    message.body_html_sanitized = body_html
    message.direction = "outbound" if "SENT" in labels else "inbound"
    message.provider_labels = labels
    message.provider_unread = "UNREAD" in labels
    message.provider_available = True
    message.provider_removed_at = None
    message.message_at = message_at
    message.synced_at = _now()
    session.flush()
    existing_attachments = {
        item.provider_attachment_id: item
        for item in list_message_attachments(session, message.id)
    }
    for value in attachment_values:
        attachment = existing_attachments.get(value["provider_attachment_id"])
        if attachment is None:
            attachment = ReceivedMailAttachment(
                tenant_id=account.tenant_id,
                message_id=message.id,
                **value,
            )
            session.add(attachment)
        else:
            for key, item_value in value.items():
                setattr(attachment, key, item_value)
    if message_at >= _aware(thread.last_message_at):
        thread.last_message_at = message_at
        thread.subject = subject
        thread.snippet = snippet
        thread.participants = (sender + recipients)[:30]
    thread.provider_unread = bool(
        session.scalar(
            select(func.count(ReceivedMailMessage.id)).where(
                ReceivedMailMessage.thread_id == thread.id,
                ReceivedMailMessage.provider_unread.is_(True),
            )
        )
    )
    if message.rfc_message_id:
        reply = session.scalar(
            select(GmailReplyOperation).where(
                GmailReplyOperation.receiver_account_id == account.id,
                GmailReplyOperation.rfc_message_id == message.rfc_message_id,
                GmailReplyOperation.status.in_(("sending", "unknown")),
            )
        )
        if reply is not None:
            reply.status = "sent"
            reply.provider_message_id = message.provider_message_id
            reply.provider_thread_id = message.provider_thread_id
            reply.safe_error_code = None
            reply.sent_at = message.message_at
    return message, created


async def synchronize_receiver_account(
    session: Session,
    context: WorkspaceContext | None,
    account_id: uuid.UUID,
    provider: GmailProvider,
    *,
    manual: bool,
) -> SyncResult:
    if context is not None:
        account = receiver_account_for_context(session, context, account_id, content_access=True, for_update=True)
        if manual:
            await gmail_manual_sync_rate_limiter.enforce(
                f"gmail-sync:{context.tenant.id}:{context.user.id}:{account.id}",
                limit=settings.gmail_manual_sync_rate_limit_requests,
                window_seconds=settings.gmail_manual_sync_rate_limit_window_seconds,
            )
    else:
        account = session.scalar(select(GmailReceiverAccount).where(GmailReceiverAccount.id == account_id).with_for_update())
        if account is None:
            raise GmailReceiverNotFoundError
    if not account.is_active or account.connection_state != "connected":
        raise GmailReplyNotAllowedError("Gmail receiver account is not connected")
    lease = _acquire_sync_lease(session, account)
    sync_mode = "initial" if not account.history_id else "incremental"
    imported = updated = removed = 0
    capped = False
    failure_stage = "token_refresh"
    try:
        access_token = await _access_token(session, account, provider)
        message_ids: list[str] = []
        deleted_ids: set[str] = set()
        missing_ids: set[str] = set()
        checkpoint: str | None = account.history_id
        continuation_token: str | None = None
        if account.history_id:
            page_token: str | None = account.sync_page_token
            try:
                while True:
                    failure_stage = "incremental_sync.history_list"
                    history = await provider.list_history(
                        access_token,
                        start_history_id=account.history_id,
                        max_results=settings.gmail_sync_page_size,
                        page_token=page_token,
                    )
                    message_ids.extend(history.message_ids)
                    deleted_ids.update(history.deleted_message_ids)
                    checkpoint = history.history_id
                    page_token = history.next_page_token
                    if not page_token or len(message_ids) >= settings.gmail_initial_sync_message_cap:
                        capped = bool(page_token)
                        continuation_token = page_token
                        break
            except GmailHistoryExpiredError:
                sync_mode = "bounded_resync"
                message_ids = []
                checkpoint = None
                continuation_token = None
                account.sync_page_token = None
        if not account.history_id or sync_mode == "bounded_resync":
            page_token = None
            while len(message_ids) < settings.gmail_initial_sync_message_cap:
                failure_stage = _sync_provider_stage(sync_mode, "message_list")
                ids, page_token = await provider.list_messages(
                    access_token,
                    query=f"in:inbox newer_than:{settings.gmail_initial_sync_days}d",
                    max_results=min(settings.gmail_sync_page_size, settings.gmail_initial_sync_message_cap - len(message_ids)),
                    page_token=page_token,
                )
                message_ids.extend(ids)
                if not page_token:
                    break
            capped = bool(page_token)
        unique_message_ids = [
            message_id
            for message_id in dict.fromkeys(message_ids)
            if message_id not in deleted_ids
        ]
        if sync_mode in {"initial", "bounded_resync"}:
            unique_message_ids = unique_message_ids[: settings.gmail_initial_sync_message_cap]
        for message_id in unique_message_ids:
            failure_stage = _sync_provider_stage(sync_mode, "message_get")
            try:
                payload = await provider.get_message(access_token, message_id)
            except GmailMessageNotFoundError:
                missing_ids.add(message_id)
                continue
            failure_stage = _sync_provider_stage(sync_mode, "message_persist")
            _, created = _upsert_message(session, account, payload)
            imported += int(created)
            updated += int(not created)
        unavailable_ids = deleted_ids | missing_ids
        if unavailable_ids:
            records = session.scalars(
                select(ReceivedMailMessage).where(
                    ReceivedMailMessage.receiver_account_id == account.id,
                    ReceivedMailMessage.provider_message_id.in_(unavailable_ids),
                )
            ).all()
            for message in records:
                if message.provider_available:
                    message.provider_available = False
                    message.provider_removed_at = _now()
                    removed += 1
        failure_stage = _sync_provider_stage(sync_mode, "profile_lookup")
        profile = await provider.get_profile(access_token)
        if sync_mode == "incremental" and continuation_token:
            account.sync_page_token = continuation_token
        else:
            account.history_id = checkpoint or profile.history_id
            account.sync_page_token = None
        account.last_successful_sync_at = _now()
        account.last_sync_error_code = None
        account.initial_sync_state = "complete"
        account.sync_lease_token = None
        account.sync_lease_expires_at = None
        if missing_ids:
            add_authorization_audit(
                session,
                tenant_id=account.tenant_id,
                actor_user_id=(
                    context.user.id
                    if context is not None
                    else account.updated_by_user_id or account.created_by_user_id
                ),
                action="gmail.receiver.sync.warning",
                target_membership_id=(context.membership.id if context is not None else None),
                details={
                    "account_id": str(account.id),
                    "trigger": "manual" if manual else "scheduled",
                    "sync_mode": sync_mode,
                    "warning_code": "gmail_messages_no_longer_available",
                    "missing_message_count": len(missing_ids),
                },
            )
        session.commit()
        if missing_ids:
            logger.warning(
                "gmail_receiver_sync_warning %s",
                json.dumps(
                    {
                        "event": "gmail_receiver_sync_warning",
                        "tenant_id": str(account.tenant_id),
                        "account_id": str(account.id),
                        "trigger": "manual" if manual else "scheduled",
                        "sync_mode": sync_mode,
                        "warning_code": "gmail_messages_no_longer_available",
                        "missing_message_count": len(missing_ids),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
        session.refresh(account)
        return SyncResult(
            account=account,
            sync_mode=sync_mode,
            imported_messages=imported,
            updated_messages=updated,
            removed_messages=removed,
            missing_messages=len(missing_ids),
            capped=capped,
        )
    except Exception as exception:
        session.rollback()
        locked = session.scalar(
            select(GmailReceiverAccount).where(GmailReceiverAccount.id == account_id).with_for_update()
        )
        if locked is not None and locked.sync_lease_token == lease:
            failure_details = _provider_failure_details(
                exception,
                stage=failure_stage,
                account=locked,
            )
            failed_at = _now()
            locked.sync_lease_token = None
            locked.sync_lease_expires_at = None
            locked.last_sync_error_code = str(failure_details["reason_code"])
            locked.last_sync_failure_code = str(failure_details["reason_code"])
            locked.last_sync_failure_stage = str(failure_details["stage"])
            locked.last_sync_failure_trigger = "manual" if manual else "scheduled"
            locked.last_sync_provider_http_status = failure_details["provider_http_status"]
            locked.last_sync_provider_reason_code = failure_details["provider_reason_code"]
            locked.last_sync_provider_classification = failure_details["classification"]
            locked.last_sync_failed_at = failed_at
            if locked.initial_sync_state == "in_progress":
                locked.initial_sync_state = "failed"
            if isinstance(exception, GmailAuthorizationRevokedError):
                locked.connection_state = "reconnect_required"
            add_authorization_audit(
                session,
                tenant_id=locked.tenant_id,
                actor_user_id=(
                    context.user.id
                    if context is not None
                    else locked.updated_by_user_id or locked.created_by_user_id
                ),
                action="gmail.receiver.sync.failed",
                target_membership_id=(context.membership.id if context is not None else None),
                details={
                    **failure_details,
                    "trigger": locked.last_sync_failure_trigger,
                    "failed_at": failed_at.isoformat(),
                },
            )
            logger.warning(
                "gmail_receiver_sync_failed %s",
                json.dumps(
                    {
                        "event": "gmail_receiver_sync_failed",
                        "tenant_id": str(locked.tenant_id),
                        "account_id": str(locked.id),
                        "trigger": locked.last_sync_failure_trigger,
                        "stage": locked.last_sync_failure_stage,
                        "safe_error_code": locked.last_sync_failure_code,
                        "provider_http_status": locked.last_sync_provider_http_status,
                        "provider_reason_code": locked.last_sync_provider_reason_code,
                        "classification": locked.last_sync_provider_classification,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
            session.commit()
        raise


def received_threads(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    *,
    page: int,
    size: int,
    search: str | None,
) -> ThreadPage:
    receiver_account_for_context(session, context, account_id, content_access=True)
    return list_threads(
        session,
        tenant_id=context.tenant.id,
        account_id=account_id,
        user_id=context.user.id,
        offset=(page - 1) * size,
        limit=size,
        search=(search or "").strip()[:200] or None,
    )


def received_thread_detail(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
) -> ThreadDetail:
    receiver_account_for_context(session, context, account_id, content_access=True)
    thread = get_thread(
        session,
        tenant_id=context.tenant.id,
        account_id=account_id,
        thread_id=thread_id,
    )
    if thread is None:
        raise GmailReceiverNotFoundError
    return ThreadDetail(thread=thread, messages=list_thread_messages(session, thread.id))


def mark_received_thread_read(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
) -> datetime:
    detail = received_thread_detail(session, context, account_id, thread_id)
    read_at = _now()
    mark_thread_read(session, thread_id=detail.thread.id, user_id=context.user.id, read_at=read_at)
    session.commit()
    return read_at


async def download_received_attachment(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
    provider: GmailProvider,
) -> AttachmentDownload:
    account = receiver_account_for_context(session, context, account_id, content_access=True)
    record = get_attachment(
        session,
        tenant_id=context.tenant.id,
        account_id=account_id,
        message_id=message_id,
        attachment_id=attachment_id,
    )
    if record is None:
        raise GmailAttachmentUnavailableError
    message, attachment = record
    if attachment.size_bytes > settings.gmail_attachment_max_bytes:
        raise GmailAttachmentTooLargeError
    access_token = await _access_token(session, account, provider)
    data = await provider.get_attachment(
        access_token,
        message.provider_message_id,
        attachment.provider_attachment_id,
    )
    if len(data) > settings.gmail_attachment_max_bytes:
        raise GmailAttachmentTooLargeError
    return AttachmentDownload(
        data=data,
        filename=PurePath(attachment.filename).name or "attachment",
        content_type=attachment.content_type or "application/octet-stream",
    )


def _reply_hash(account_id: uuid.UUID, thread_id: uuid.UUID, body_text: str) -> str:
    return hashlib.sha256(
        json.dumps(
            {"account_id": str(account_id), "thread_id": str(thread_id), "body_text": body_text},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


async def send_gmail_reply(
    session: Session,
    context: WorkspaceContext,
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
    *,
    body_text: str,
    idempotency_key: str,
    provider: GmailProvider,
) -> tuple[GmailReplyOperation, bool]:
    account = receiver_account_for_context(session, context, account_id, content_access=True)
    if not account.is_active or account.connection_state != "connected":
        raise GmailReplyNotAllowedError("Gmail receiver account is not connected")
    thread = get_thread(
        session,
        tenant_id=context.tenant.id,
        account_id=account_id,
        thread_id=thread_id,
    )
    if thread is None:
        raise GmailReceiverNotFoundError
    request_hash = _reply_hash(account.id, thread.id, body_text)
    existing = get_reply_operation_by_key(
        session,
        tenant_id=context.tenant.id,
        idempotency_key=idempotency_key,
        for_update=True,
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise GmailIdempotencyConflictError
        return existing, True
    source = session.scalar(
        select(ReceivedMailMessage)
        .where(
            ReceivedMailMessage.thread_id == thread.id,
            ReceivedMailMessage.direction == "inbound",
            ReceivedMailMessage.provider_available.is_(True),
        )
        .order_by(ReceivedMailMessage.message_at.desc(), ReceivedMailMessage.id.desc())
        .limit(1)
    )
    if source is None or not source.sender_email or not source.rfc_message_id:
        raise GmailReplyNotAllowedError("The thread has no replyable inbound message")
    domain = account.verified_email.rsplit("@", 1)[-1]
    rfc_message_id = make_msgid(domain=domain)
    operation = GmailReplyOperation(
        tenant_id=context.tenant.id,
        receiver_account_id=account.id,
        thread_id=thread.id,
        source_message_id=source.id,
        requested_by_user_id=context.user.id,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        body_text=body_text,
        rfc_message_id=rfc_message_id,
        status="sending",
        provider_attempt_started_at=_now(),
    )
    session.add(operation)
    add_authorization_audit(
        session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="gmail.receiver.reply.started",
        target_membership_id=context.membership.id,
        details={"account_id": str(account.id), "thread_id": str(thread.id)},
    )
    try:
        session.commit()
    except IntegrityError as exception:
        session.rollback()
        existing = get_reply_operation_by_key(
            session,
            tenant_id=context.tenant.id,
            idempotency_key=idempotency_key,
        )
        if existing is not None and existing.request_hash == request_hash:
            return existing, True
        raise GmailIdempotencyConflictError from exception
    try:
        access_token = await _access_token(session, account, provider)
    except Exception as exception:
        operation.status = "failed"
        operation.safe_error_code = getattr(exception, "code", "gmail_credential_unavailable")
        operation.failed_at = _now()
        add_authorization_audit(
            session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="gmail.receiver.reply.failed",
            target_membership_id=context.membership.id,
            details=_provider_failure_details(
                exception,
                stage="token_refresh",
                operation_id=operation.id,
                account=account,
            ),
        )
        session.commit()
        raise
    references = " ".join(
        value for value in [source.references_header, source.rfc_message_id] if value
    )[-4000:]
    try:
        result = await provider.send_reply(
            access_token,
            mailbox_email=account.verified_email,
            recipient_email=source.sender_email,
            recipient_name=source.sender_name,
            subject=source.subject,
            body_text=body_text,
            provider_thread_id=thread.provider_thread_id,
            in_reply_to=source.rfc_message_id,
            references=references,
            rfc_message_id=rfc_message_id,
        )
        accepted_at = _now()
        operation.status = "sent"
        operation.provider_message_id = result.message_id
        operation.provider_thread_id = result.thread_id
        operation.sent_at = accepted_at
        operation.safe_error_code = None
        try:
            _upsert_message(
                session,
                account,
                {
                "id": result.message_id,
                "threadId": result.thread_id,
                "labelIds": ["SENT"],
                "internalDate": str(int(accepted_at.timestamp() * 1000)),
                "snippet": body_text[:200],
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [
                        {"name": "From", "value": account.verified_email},
                        {"name": "To", "value": source.sender_email},
                        {"name": "Subject", "value": source.subject},
                        {"name": "Message-ID", "value": rfc_message_id},
                        {"name": "In-Reply-To", "value": source.rfc_message_id},
                        {"name": "References", "value": references},
                    ],
                    "body": {"data": base64.urlsafe_b64encode(body_text.encode()).decode().rstrip("=")},
                },
                },
            )
            session.commit()
        except Exception:
            session.rollback()
            persisted = get_reply_operation(
                session,
                tenant_id=context.tenant.id,
                operation_id=operation.id,
            )
            if persisted is None:
                raise
            persisted.status = "sent"
            persisted.provider_message_id = result.message_id
            persisted.provider_thread_id = result.thread_id
            persisted.sent_at = accepted_at
            persisted.safe_error_code = "gmail_reply_sync_pending"
            session.commit()
            operation = persisted
    except GmailReplyUnknownError as exception:
        operation.status = "unknown"
        operation.safe_error_code = exception.code
        add_authorization_audit(
            session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="gmail.receiver.reply.failed",
            target_membership_id=context.membership.id,
            details=_provider_failure_details(
                exception,
                stage="reply",
                operation_id=operation.id,
                account=account,
            ),
        )
    except GmailProviderError as exception:
        operation.status = "failed"
        operation.safe_error_code = exception.code
        operation.failed_at = _now()
        add_authorization_audit(
            session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="gmail.receiver.reply.failed",
            target_membership_id=context.membership.id,
            details=_provider_failure_details(
                exception,
                stage="reply",
                operation_id=operation.id,
                account=account,
            ),
        )
    if operation.status != "sent" or operation.safe_error_code != "gmail_reply_sync_pending":
        session.commit()
    session.refresh(operation)
    return operation, False


def reply_operation_for_context(
    session: Session,
    context: WorkspaceContext,
    operation_id: uuid.UUID,
) -> GmailReplyOperation:
    operation = get_reply_operation(session, tenant_id=context.tenant.id, operation_id=operation_id)
    if operation is None:
        raise GmailReceiverNotFoundError
    account = receiver_account_for_context(
        session,
        context,
        operation.receiver_account_id,
        content_access=True,
    )
    del account
    return operation


def recover_reply_by_key(
    session: Session,
    context: WorkspaceContext,
    idempotency_key: str,
) -> GmailReplyOperation | None:
    operation = get_reply_operation_by_key(
        session,
        tenant_id=context.tenant.id,
        idempotency_key=idempotency_key,
    )
    if operation is None:
        return None
    receiver_account_for_context(
        session,
        context,
        operation.receiver_account_id,
        content_access=True,
    )
    return operation


def pages(total: int, size: int) -> int:
    return ceil(total / size) if total else 0
