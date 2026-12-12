import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.rate_limit import RateLimitExceededError
from app.core.security import WorkspaceContext, require_permission
from app.models.gmail_receiver import (
    GmailOAuthOperation,
    GmailReceiverAccount,
    GmailReplyOperation,
    ReceivedMailMessage,
    ReceivedMailThread,
    ReceivedMailThreadRead,
)
from app.models.authorization_audit import AuthorizationAudit
from app.providers.gmail import (
    GmailAuthorizationRevokedError,
    GmailOAuthNotConfiguredError,
    GmailProvider,
    GmailProviderError,
    get_gmail_provider,
)
from app.repositories.gmail_receiver_repository import list_message_attachments
from app.schemas.gmail_receiver import (
    GmailConnectRequest,
    GmailDisconnectRequest,
    GmailOAuthCallbackResponse,
    GmailOAuthOperationData,
    GmailOAuthOperationResponse,
    GmailProviderDiagnosticData,
    GmailOAuthStartData,
    GmailOAuthStartResponse,
    GmailReceiverAccountData,
    GmailReceiverAccountPageData,
    GmailReceiverAccountPageResponse,
    GmailReceiverAccountResponse,
    GmailReplyOperationData,
    GmailReplyOperationResponse,
    GmailReplyRecoveryData,
    GmailReplyRecoveryResponse,
    GmailReplyRequest,
    GmailSyncData,
    GmailSyncFailureData,
    GmailSyncFailureDiagnosticData,
    GmailSyncFailureResponse,
    GmailSyncResponse,
    MailParticipant,
    ReceivedMailAttachmentData,
    ReceivedMailMessageData,
    ReceivedMailReadData,
    ReceivedMailReadResponse,
    ReceivedMailThreadData,
    ReceivedMailThreadDetailData,
    ReceivedMailThreadDetailResponse,
    ReceivedMailThreadPageData,
    ReceivedMailThreadPageResponse,
)
from app.services.gmail_receiver_service import (
    GmailAttachmentTooLargeError,
    GmailAttachmentUnavailableError,
    GmailConcurrencyError,
    GmailIdempotencyConflictError,
    GmailMailboxOwnershipConflictError,
    GmailOAuthStateError,
    GmailPartialGrantError,
    GmailReceiverAccessDeniedError,
    GmailReceiverNotFoundError,
    GmailRefreshTokenMissingError,
    GmailReplyNotAllowedError,
    GmailSyncAlreadyRunningError,
    account_content_allowed,
    begin_gmail_oauth,
    complete_gmail_oauth,
    disconnect_receiver_account,
    download_received_attachment,
    mark_received_thread_read,
    oauth_operation_for_context,
    pages,
    received_thread_detail,
    received_threads,
    receiver_account_for_context,
    receiver_accounts,
    recover_reply_by_key,
    reply_operation_for_context,
    send_gmail_reply,
    synchronize_receiver_account,
)
from app.utils.credential_encryption import (
    CredentialDecryptionError,
    CredentialEncryptionNotConfiguredError,
)

account_router = APIRouter()
inbox_router = APIRouter()
oauth_callback_router = APIRouter()


def _service_error(exception: Exception) -> None:
    def detail(code: str, message: str) -> dict[str, str]:
        return {"code": code, "message": message}

    if isinstance(exception, GmailReceiverNotFoundError):
        raise HTTPException(status_code=404, detail=detail("gmail_receiver_not_found", "Gmail receiver resource not found")) from exception
    if isinstance(exception, GmailReceiverAccessDeniedError):
        raise HTTPException(status_code=403, detail=detail("gmail_account_access_denied", "Gmail receiver account access denied")) from exception
    if isinstance(exception, GmailOAuthNotConfiguredError):
        raise HTTPException(status_code=503, detail=detail(exception.code, exception.safe_message)) from exception
    if isinstance(exception, GmailOAuthStateError):
        raise HTTPException(status_code=400, detail={"code": exception.code, "message": exception.safe_message}) from exception
    if isinstance(exception, GmailMailboxOwnershipConflictError):
        raise HTTPException(
            status_code=409,
            detail=detail("gmail_mailbox_ownership_conflict", "This Gmail mailbox is already connected; use its reconnect action or contact its workspace administrator"),
        ) from exception
    if isinstance(exception, GmailPartialGrantError):
        raise HTTPException(status_code=400, detail=detail("gmail_required_scopes_missing", "Google did not grant all required Gmail permissions")) from exception
    if isinstance(exception, GmailRefreshTokenMissingError):
        raise HTTPException(status_code=400, detail=detail("gmail_refresh_token_missing", "Google did not provide offline access; reconnect and approve access")) from exception
    if isinstance(exception, GmailSyncAlreadyRunningError):
        raise HTTPException(status_code=409, detail=detail("gmail_sync_already_running", "Gmail synchronization is already running")) from exception
    if isinstance(exception, RateLimitExceededError):
        raise HTTPException(status_code=429, detail=detail("gmail_sync_rate_limited", "Too many manual Gmail sync requests; try again later")) from exception
    if isinstance(exception, GmailAttachmentTooLargeError):
        raise HTTPException(status_code=413, detail=detail("gmail_attachment_too_large", "Gmail attachment exceeds the configured download limit")) from exception
    if isinstance(exception, GmailAttachmentUnavailableError):
        raise HTTPException(status_code=404, detail=detail("gmail_attachment_unavailable", "Gmail attachment is unavailable")) from exception
    if isinstance(exception, GmailReplyNotAllowedError):
        raise HTTPException(status_code=409, detail=detail("gmail_reply_not_allowed", str(exception))) from exception
    if isinstance(exception, GmailIdempotencyConflictError):
        raise HTTPException(status_code=409, detail=detail("gmail_idempotency_conflict", "Idempotency key was already used for a different Gmail reply")) from exception
    if isinstance(exception, GmailConcurrencyError):
        raise HTTPException(status_code=409, detail=detail("gmail_receiver_concurrency_conflict", "Gmail receiver account changed; refresh and try again")) from exception
    if isinstance(exception, GmailAuthorizationRevokedError):
        raise HTTPException(status_code=409, detail=detail(exception.code, exception.safe_message)) from exception
    if isinstance(exception, (CredentialEncryptionNotConfiguredError, CredentialDecryptionError)):
        raise HTTPException(status_code=503, detail=detail("credential_encryption_unavailable", "Secure credential encryption is unavailable")) from exception
    if isinstance(exception, GmailProviderError):
        raise HTTPException(
            status_code=503 if exception.retryable else 502,
            detail={"code": exception.code, "message": exception.safe_message},
        ) from exception
    raise exception


def _account_data(account: GmailReceiverAccount, context: WorkspaceContext) -> GmailReceiverAccountData:
    content_access = account_content_allowed(context, account)
    return GmailReceiverAccountData(
        id=account.id,
        provider=account.provider,
        verified_email=account.verified_email,
        display_label=account.display_label,
        connection_state=account.connection_state,
        initial_sync_state=account.initial_sync_state,
        granted_scopes=list(account.granted_scopes),
        last_successful_sync_at=account.last_successful_sync_at,
        last_sync_error_code=account.last_sync_error_code,
        is_active=account.is_active,
        can_manage=PermissionKey.MAIL_RECEIVERS_MANAGE.value in context.permissions,
        can_view_inbox=content_access and PermissionKey.MAIL_INBOX_VIEW.value in context.permissions,
        can_reply=content_access and PermissionKey.MAIL_INBOX_REPLY.value in context.permissions,
        can_sync=content_access and PermissionKey.MAIL_INBOX_SYNC.value in context.permissions,
        row_version=account.row_version,
        created_by_user_id=account.created_by_user_id,
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


def _oauth_operation_diagnostic(
    operation: GmailOAuthOperation,
) -> GmailProviderDiagnosticData | None:
    if operation.failure_stage is None:
        return None
    return GmailProviderDiagnosticData(
        stage=operation.failure_stage,
        provider_http_status=operation.provider_http_status,
        provider_reason_code=operation.provider_reason_code,
        classification=operation.provider_classification,
        gmail_readonly_scope_granted=operation.gmail_readonly_scope_granted,
        gmail_send_scope_granted=operation.gmail_send_scope_granted,
    )


def _reply_operation_diagnostic(
    session: Session,
    operation: GmailReplyOperation,
) -> GmailProviderDiagnosticData | None:
    audits = session.scalars(
        select(AuthorizationAudit)
        .where(
            AuthorizationAudit.tenant_id == operation.tenant_id,
            AuthorizationAudit.action == "gmail.receiver.reply.failed",
        )
        .order_by(AuthorizationAudit.created_at.desc(), AuthorizationAudit.id.desc())
        .limit(100)
    ).all()
    details = next(
        (
            item.details
            for item in audits
            if isinstance(item.details, dict)
            and item.details.get("operation_id") == str(operation.id)
        ),
        None,
    )
    if details is None or not details.get("stage"):
        return None
    status_value = details.get("provider_http_status")
    return GmailProviderDiagnosticData(
        stage=str(details["stage"]),
        provider_http_status=status_value if isinstance(status_value, int) else None,
        provider_reason_code=(
            str(details["provider_reason_code"])
            if details.get("provider_reason_code")
            else None
        ),
        classification=(
            str(details["classification"])
            if details.get("classification")
            else None
        ),
        gmail_readonly_scope_granted=(
            details.get("gmail_readonly_scope_granted")
            if isinstance(details.get("gmail_readonly_scope_granted"), bool)
            else None
        ),
        gmail_send_scope_granted=(
            details.get("gmail_send_scope_granted")
            if isinstance(details.get("gmail_send_scope_granted"), bool)
            else None
        ),
    )


def _operation_data(operation: GmailOAuthOperation) -> GmailOAuthOperationData:
    return GmailOAuthOperationData(
        id=operation.id,
        status=operation.status,
        safe_error_code=operation.safe_error_code,
        receiver_account_id=operation.resulting_account_id or operation.reconnect_account_id,
        expires_at=operation.expires_at,
        completed_at=operation.completed_at,
        diagnostic=_oauth_operation_diagnostic(operation),
    )


def _sync_failure_data(account: GmailReceiverAccount) -> GmailSyncFailureData:
    diagnostic = None
    if (
        account.last_sync_failure_stage
        and account.last_sync_failure_trigger
        and account.last_sync_failure_code
        and account.last_sync_failed_at
    ):
        diagnostic = GmailSyncFailureDiagnosticData(
            stage=account.last_sync_failure_stage,
            trigger=account.last_sync_failure_trigger,
            safe_error_code=account.last_sync_failure_code,
            provider_http_status=account.last_sync_provider_http_status,
            provider_reason_code=account.last_sync_provider_reason_code,
            classification=account.last_sync_provider_classification,
            failed_at=account.last_sync_failed_at,
        )
    return GmailSyncFailureData(
        receiver_account_id=account.id,
        diagnostic=diagnostic,
    )


def _reply_data(
    session: Session,
    operation: GmailReplyOperation,
    *,
    replayed: bool = False,
) -> GmailReplyOperationData:
    return GmailReplyOperationData(
        id=operation.id,
        receiver_account_id=operation.receiver_account_id,
        thread_id=operation.thread_id,
        status=operation.status,
        safe_error_code=operation.safe_error_code,
        provider_message_id=operation.provider_message_id,
        sent_at=operation.sent_at,
        created_at=operation.created_at,
        replayed=replayed,
        diagnostic=(
            _reply_operation_diagnostic(session, operation)
            if operation.status in {"failed", "unknown"}
            else None
        ),
    )


def _thread_data(
    session: Session,
    thread: ReceivedMailThread,
    *,
    user_id: uuid.UUID,
    message_count: int | None = None,
    crm_unread: bool | None = None,
) -> ReceivedMailThreadData:
    if message_count is None:
        message_count = session.scalar(select(func.count(ReceivedMailMessage.id)).where(ReceivedMailMessage.thread_id == thread.id)) or 0
    if crm_unread is None:
        crm_unread = session.scalar(
            select(ReceivedMailThreadRead.id).where(
                ReceivedMailThreadRead.thread_id == thread.id,
                ReceivedMailThreadRead.user_id == user_id,
            )
        ) is None
    return ReceivedMailThreadData(
        id=thread.id,
        receiver_account_id=thread.receiver_account_id,
        subject=thread.subject,
        snippet=thread.snippet,
        participants=[MailParticipant(**item) for item in thread.participants],
        last_message_at=thread.last_message_at,
        provider_unread=thread.provider_unread,
        crm_unread=crm_unread,
        message_count=message_count,
    )


def _message_data(session: Session, message: ReceivedMailMessage) -> ReceivedMailMessageData:
    sender = (
        MailParticipant(name=message.sender_name, email=message.sender_email)
        if message.sender_email
        else None
    )
    return ReceivedMailMessageData(
        id=message.id,
        provider_message_id=message.provider_message_id,
        direction=message.direction,
        sender=sender,
        recipients=[MailParticipant(**item) for item in message.recipients],
        subject=message.subject,
        snippet=message.snippet,
        body_text=message.body_text,
        body_html_sanitized=message.body_html_sanitized,
        provider_labels=list(message.provider_labels),
        provider_unread=message.provider_unread,
        provider_available=message.provider_available,
        message_at=message.message_at,
        attachments=[
            ReceivedMailAttachmentData(
                id=item.id,
                filename=item.filename,
                content_type=item.content_type,
                size_bytes=item.size_bytes,
            )
            for item in list_message_attachments(session, message.id)
        ],
    )


@account_router.get("/connect/readiness")
def gmail_connect_readiness(
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_MANAGE))],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> dict[str, object]:
    del context
    diagnostic = provider.configuration_diagnostic()
    missing = sorted(name for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_REDIRECT_URI") if not diagnostic[name])
    invalid = [] if diagnostic["redirect_uri_format_valid"] or "GOOGLE_OAUTH_REDIRECT_URI" in missing else ["GOOGLE_OAUTH_REDIRECT_URI"]
    return {"success": True, "data": {"settings_present": diagnostic, "missing_settings": missing, "invalid_settings": invalid, "oauth_ready": provider.configured}}


@account_router.post("/connect/initiate", response_model=GmailOAuthStartResponse)
def initiate_gmail_connect(
    payload: GmailConnectRequest,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_MANAGE))],
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> GmailOAuthStartResponse:
    try:
        result = begin_gmail_oauth(session, context, provider, payload)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailOAuthStartResponse(data=GmailOAuthStartData(operation_id=result.operation.id, authorization_url=result.authorization_url, expires_at=result.operation.expires_at))


@account_router.get("/connect/operations/{operation_id}", response_model=GmailOAuthOperationResponse)
def gmail_connect_operation(
    operation_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_VIEW))],
    session: Annotated[Session, Depends(get_db)],
) -> GmailOAuthOperationResponse:
    try:
        operation = oauth_operation_for_context(session, context, operation_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailOAuthOperationResponse(data=_operation_data(operation))


@account_router.get("", response_model=GmailReceiverAccountPageResponse)
def list_gmail_receivers(
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_VIEW))],
    session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    include_disconnected: bool = True,
) -> GmailReceiverAccountPageResponse:
    result = receiver_accounts(session, context, page=page, size=size, include_disconnected=include_disconnected)
    return GmailReceiverAccountPageResponse(data=GmailReceiverAccountPageData(items=[_account_data(item, context) for item in result.items], page=page, size=size, total=result.total, pages=pages(result.total, size)))


@account_router.get(
    "/{account_id}/sync-diagnostic",
    response_model=GmailSyncFailureResponse,
)
def get_gmail_sync_diagnostic(
    account_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.MAIL_RECEIVERS_MANAGE)),
    ],
    session: Annotated[Session, Depends(get_db)],
) -> GmailSyncFailureResponse:
    try:
        account = receiver_account_for_context(session, context, account_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailSyncFailureResponse(data=_sync_failure_data(account))


@account_router.get("/{account_id}", response_model=GmailReceiverAccountResponse)
def get_gmail_receiver(
    account_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_VIEW))],
    session: Annotated[Session, Depends(get_db)],
) -> GmailReceiverAccountResponse:
    try:
        account = receiver_account_for_context(session, context, account_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailReceiverAccountResponse(data=_account_data(account, context))


@account_router.post("/{account_id}/reconnect/initiate", response_model=GmailOAuthStartResponse)
def reconnect_gmail_receiver(
    account_id: uuid.UUID,
    payload: GmailConnectRequest,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_MANAGE))],
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> GmailOAuthStartResponse:
    try:
        result = begin_gmail_oauth(session, context, provider, payload, reconnect_account_id=account_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailOAuthStartResponse(data=GmailOAuthStartData(operation_id=result.operation.id, authorization_url=result.authorization_url, expires_at=result.operation.expires_at))


@account_router.post("/{account_id}/disconnect", response_model=GmailReceiverAccountResponse)
def disconnect_gmail_receiver(
    account_id: uuid.UUID,
    payload: GmailDisconnectRequest,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_RECEIVERS_MANAGE))],
    session: Annotated[Session, Depends(get_db)],
) -> GmailReceiverAccountResponse:
    try:
        account = disconnect_receiver_account(session, context, account_id, row_version=payload.row_version)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailReceiverAccountResponse(message="Gmail receiver disconnected; synchronized history was preserved", data=_account_data(account, context))


@account_router.post("/{account_id}/sync", response_model=GmailSyncResponse)
async def manual_gmail_sync(
    account_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_SYNC))],
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> GmailSyncResponse:
    try:
        result = await synchronize_receiver_account(session, context, account_id, provider, manual=True)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailSyncResponse(data=GmailSyncData(receiver_account_id=result.account.id, sync_mode=result.sync_mode, imported_messages=result.imported_messages, updated_messages=result.updated_messages, removed_messages=result.removed_messages, missing_messages=result.missing_messages, capped=result.capped, initial_sync_state=result.account.initial_sync_state, last_successful_sync_at=result.account.last_successful_sync_at))


@oauth_callback_router.get("/api/integrations/google/gmail/oauth/callback", response_model=GmailOAuthCallbackResponse)
async def gmail_oauth_callback(
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> GmailOAuthCallbackResponse:
    values = request.scope.get("state", {}).get("gmail_oauth_query", {})
    state_value = str(values.get("state") or request.query_params.get("state") or "")
    code = values.get("code") or request.query_params.get("code")
    provider_error = request.query_params.get("error")
    try:
        result = await complete_gmail_oauth(session, provider, state=state_value, code=code, provider_error=provider_error)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailOAuthCallbackResponse(success=result.success, message=result.message, operation_id=result.operation.id, status=result.operation.status)


@inbox_router.get("/accounts/{account_id}/threads", response_model=ReceivedMailThreadPageResponse)
def list_received_threads(
    account_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_VIEW))],
    session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=200)] = None,
) -> ReceivedMailThreadPageResponse:
    try:
        result = received_threads(session, context, account_id, page=page, size=size, search=search)
    except Exception as exception:
        _service_error(exception)
        raise
    return ReceivedMailThreadPageResponse(data=ReceivedMailThreadPageData(items=[_thread_data(session, row.thread, user_id=context.user.id, message_count=row.message_count, crm_unread=row.crm_unread) for row in result.items], page=page, size=size, total=result.total, pages=pages(result.total, size)))


@inbox_router.get("/accounts/{account_id}/threads/{thread_id}", response_model=ReceivedMailThreadDetailResponse)
def get_received_thread(
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_VIEW))],
    session: Annotated[Session, Depends(get_db)],
) -> ReceivedMailThreadDetailResponse:
    try:
        detail = received_thread_detail(session, context, account_id, thread_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return ReceivedMailThreadDetailResponse(data=ReceivedMailThreadDetailData(thread=_thread_data(session, detail.thread, user_id=context.user.id, message_count=len(detail.messages)), messages=[_message_data(session, item) for item in detail.messages]))


@inbox_router.post("/accounts/{account_id}/threads/{thread_id}/read", response_model=ReceivedMailReadResponse)
def read_received_thread(
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_VIEW))],
    session: Annotated[Session, Depends(get_db)],
) -> ReceivedMailReadResponse:
    try:
        read_at = mark_received_thread_read(session, context, account_id, thread_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return ReceivedMailReadResponse(data=ReceivedMailReadData(thread_id=thread_id, read_at=read_at))


@inbox_router.get("/accounts/{account_id}/messages/{message_id}/attachments/{attachment_id}")
async def get_received_attachment(
    account_id: uuid.UUID,
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_VIEW))],
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> Response:
    try:
        result = await download_received_attachment(session, context, account_id, message_id, attachment_id, provider)
    except Exception as exception:
        _service_error(exception)
        raise
    encoded_name = quote(result.filename, safe="")
    return Response(content=result.data, media_type=result.content_type, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@inbox_router.post("/accounts/{account_id}/threads/{thread_id}/reply", response_model=GmailReplyOperationResponse)
async def reply_received_thread(
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
    payload: GmailReplyRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120, pattern=r"^[A-Za-z0-9._:-]+$")],
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_REPLY))],
    session: Annotated[Session, Depends(get_db)],
    provider: Annotated[GmailProvider, Depends(get_gmail_provider)],
) -> GmailReplyOperationResponse:
    try:
        operation, replayed = await send_gmail_reply(session, context, account_id, thread_id, body_text=payload.body_text, idempotency_key=idempotency_key, provider=provider)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailReplyOperationResponse(message="Gmail reply operation processed", data=_reply_data(session, operation, replayed=replayed))


@inbox_router.get("/reply-operations/recover", response_model=GmailReplyRecoveryResponse)
def recover_gmail_reply(
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120, pattern=r"^[A-Za-z0-9._:-]+$")],
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_REPLY))],
    session: Annotated[Session, Depends(get_db)],
) -> GmailReplyRecoveryResponse:
    try:
        operation = recover_reply_by_key(session, context, idempotency_key)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailReplyRecoveryResponse(data=GmailReplyRecoveryData(found=operation is not None, in_progress=operation is not None and operation.status == "sending", operation=_reply_data(session, operation) if operation else None))


@inbox_router.get("/reply-operations/{operation_id}", response_model=GmailReplyOperationResponse)
def get_gmail_reply_operation(
    operation_id: uuid.UUID,
    context: Annotated[WorkspaceContext, Depends(require_permission(PermissionKey.MAIL_INBOX_REPLY))],
    session: Annotated[Session, Depends(get_db)],
) -> GmailReplyOperationResponse:
    try:
        operation = reply_operation_for_context(session, context, operation_id)
    except Exception as exception:
        _service_error(exception)
        raise
    return GmailReplyOperationResponse(data=_reply_data(session, operation))
