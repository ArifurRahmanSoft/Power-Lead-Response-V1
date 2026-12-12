import base64
import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from urllib.parse import parse_qs, urlsplit
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey, RoleKey
from app.main import app
from app.models.gmail_receiver import (
    GmailOAuthOperation,
    GmailReceiverAccount,
    GmailReplyOperation,
    ReceivedMailMessage,
)
from app.models.authorization_audit import AuthorizationAudit
from app.models.lead import Lead
from app.models.membership import MembershipPermission, TenantMembership
from app.models.role import Permission, Role
from app.models.user import User
from app.providers.gmail import (
    GMAIL_REQUIRED_SCOPES,
    GmailAuthorizationRevokedError,
    GmailHistoryExpiredError,
    GmailHistoryPage,
    GmailMessageNotFoundError,
    GmailProfile,
    GmailProvider,
    GmailProviderError,
    GmailReplyResult,
    GmailReplyUnknownError,
    GmailToken,
    _classify_google_error,
    get_gmail_provider,
)
from app.services.gmail_receiver_service import synchronize_receiver_account
from app.utils.credential_encryption import decrypt_credential, encrypt_credential
from app.utils.password import hash_password
from tests.test_sender_accounts import PASSWORD, login, make_workspace_user, owner_setup


def _encoded(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _message(
    message_id: str,
    thread_id: str,
    *,
    sender: str = "Person One <person@example.com>",
    labels: list[str] | None = None,
    html: str | None = None,
    attachment: bool = False,
) -> dict[str, object]:
    body = html or "Hello from Gmail"
    parts: list[dict[str, object]] = [
        {
            "mimeType": "text/html" if html else "text/plain",
            "filename": "",
            "headers": [],
            "body": {"data": _encoded(body), "size": len(body)},
        }
    ]
    if attachment:
        parts.append(
            {
                "mimeType": "text/plain",
                "filename": "safe-note.txt",
                "headers": [{"name": "Content-Disposition", "value": "attachment"}],
                "body": {"attachmentId": "attachment-1", "size": 12},
            }
        )
    return {
        "id": message_id,
        "threadId": thread_id,
        "labelIds": labels or ["INBOX", "UNREAD"],
        "internalDate": "1765000000000",
        "snippet": "Hello from Gmail",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "To", "value": "receiver@example.com"},
                {"name": "Subject", "value": "Fixture subject"},
                {"name": "Message-ID", "value": f"<{message_id}@example.com>"},
                {"name": "References", "value": "<root@example.com>"},
            ],
            "body": {},
            "parts": parts,
        },
    }


class MockGmailProvider:
    configured = True
    redirect_uri = "https://api.example.test/api/integrations/google/gmail/oauth/callback"

    def __init__(self) -> None:
        self.email = "receiver@example.com"
        self.refresh_token: str | None = "fixture-refresh-token"
        self.scopes = tuple(sorted(GMAIL_REQUIRED_SCOPES))
        self.messages: dict[str, dict[str, object]] = {}
        self.message_errors: dict[str, Exception] = {}
        self.get_message_calls: list[str] = []
        self.pages: list[tuple[tuple[str, ...], str | None] | Exception] = [((), None)]
        self.history_pages: list[GmailHistoryPage | Exception] = []
        self.attachment = b"fixture data"
        self.reply_calls: list[dict[str, object]] = []
        self.unknown_reply = False
        self.exchange_error: GmailProviderError | None = None
        self.profile_error: GmailProviderError | None = None
        self.refresh_error: GmailProviderError | None = None

    def configuration_diagnostic(self) -> dict[str, bool]:
        return {
            "GOOGLE_CLIENT_ID": True,
            "GOOGLE_CLIENT_SECRET": True,
            "GOOGLE_OAUTH_REDIRECT_URI": True,
            "redirect_uri_format_valid": True,
        }

    def authorization_url(self, *, state: str, login_hint: str | None = None) -> str:
        hint = f"&login_hint={login_hint}" if login_hint else ""
        return f"https://accounts.example.test/auth?state={state}{hint}"

    async def exchange_code(self, code: str, *, redirect_uri: str) -> GmailToken:
        assert code == "fixture-code"
        assert redirect_uri == self.redirect_uri
        if self.exchange_error is not None:
            raise self.exchange_error
        return GmailToken(
            access_token="fixture-access-token",
            refresh_token=self.refresh_token,
            expires_in=3600,
            granted_scopes=self.scopes,
        )

    async def refresh_access_token(self, refresh_token: str) -> GmailToken:
        assert refresh_token == "fixture-refresh-token"
        if self.refresh_error is not None:
            raise self.refresh_error
        return GmailToken("refreshed-access", None, 3600, self.scopes)

    async def get_profile(self, access_token: str) -> GmailProfile:
        assert access_token in {"fixture-access-token", "refreshed-access"}
        if self.profile_error is not None:
            raise self.profile_error
        return GmailProfile(email_address=self.email, history_id="history-final")

    async def list_messages(self, access_token: str, **kwargs):
        del access_token, kwargs
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    async def list_history(self, access_token: str, **kwargs):
        del access_token, kwargs
        page = self.history_pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    async def get_message(self, access_token: str, message_id: str):
        del access_token
        self.get_message_calls.append(message_id)
        if message_id in self.message_errors:
            raise self.message_errors[message_id]
        return self.messages[message_id]

    async def get_attachment(self, access_token: str, message_id: str, attachment_id: str):
        del access_token
        assert message_id in self.messages
        assert attachment_id == "attachment-1"
        return self.attachment

    async def send_reply(self, access_token: str, **kwargs):
        del access_token
        self.reply_calls.append(kwargs)
        if self.unknown_reply:
            raise GmailReplyUnknownError
        return GmailReplyResult(message_id="sent-provider-1", thread_id=kwargs["provider_thread_id"])


@contextmanager
def override_provider(provider: MockGmailProvider) -> Generator[None, None, None]:
    app.dependency_overrides[get_gmail_provider] = lambda: provider
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_gmail_provider, None)


def _connect(
    client: TestClient,
    database_session: Session,
    headers: dict[str, str],
    provider: MockGmailProvider,
    *,
    display_label: str = "Support Inbox",
) -> GmailReceiverAccount:
    started = client.post(
        "/api/mail/receiver-accounts/connect/initiate",
        headers=headers,
        json={"display_label": display_label},
    )
    assert started.status_code == 200, started.text
    start_data = started.json()["data"]
    state = parse_qs(urlsplit(start_data["authorization_url"]).query)["state"][0]
    completed = client.get(
        "/api/integrations/google/gmail/oauth/callback",
        params={"state": state, "code": "fixture-code"},
    )
    assert completed.status_code == 200, completed.text
    database_session.expire_all()
    account = database_session.scalar(select(GmailReceiverAccount))
    assert account is not None
    return account


def test_oauth_connect_encrypts_credentials_and_rejects_replay(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        started = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=headers,
            json={"display_label": "Private Support"},
        )
        state = parse_qs(urlsplit(started.json()["data"]["authorization_url"]).query)["state"][0]
        completed = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )
        replay = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )

    assert completed.status_code == 200
    assert replay.status_code == 400
    account = database_session.scalar(select(GmailReceiverAccount))
    assert account is not None
    assert account.verified_email == "receiver@example.com"
    assert decrypt_credential(account.access_token_ciphertext) == "fixture-access-token"
    assert decrypt_credential(account.refresh_token_ciphertext) == "fixture-refresh-token"
    response = client.get(f"/api/mail/receiver-accounts/{account.id}", headers=headers)
    assert "token" not in response.text.lower()


@pytest.mark.parametrize(
    ("http_status", "payload", "oauth", "expected"),
    [
        (401, {"error": "invalid_client", "error_description": "must not be retained"}, True, ("invalid_client", "gmail_oauth_client_authentication_failed", "oauth_client_authentication_failed")),
        (400, {"error": "invalid_grant", "error_description": "must not be retained"}, True, ("invalid_grant", "gmail_grant_invalid", "grant_invalid")),
        (403, {"error": {"errors": [{"reason": "accessNotConfigured"}], "message": "must not be retained"}}, False, ("accessNotConfigured", "gmail_api_disabled", "gmail_api_disabled")),
        (403, {"error": {"errors": [{"reason": "insufficientPermissions"}], "message": "must not be retained"}}, False, ("insufficientPermissions", "gmail_permission_insufficient", "permission_insufficient")),
        (403, {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "must not be retained"}}, False, ("quotaExceeded", "gmail_provider_quota", "quota_limited")),
        (503, {"error": {"errors": [{"reason": "backendError"}], "message": "must not be retained"}}, False, ("backendError", "gmail_provider_temporary_failure", "provider_temporary_failure")),
        (403, {"error": {"status": "PERMISSION_DENIED", "message": "must not be retained"}}, False, ("PERMISSION_DENIED", None, "provider_rejected")),
        (400, {"error": "unrecognized_provider_detail", "error_description": "must not be retained"}, True, (None, None, None)),
    ],
)
def test_google_error_classification_is_allowlisted(
    http_status: int,
    payload: dict[str, object],
    oauth: bool,
    expected: tuple[str | None, str | None, str | None],
) -> None:
    assert _classify_google_error(http_status, payload, oauth=oauth) == expected


def test_provider_only_converts_messages_get_404_to_recoverable_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = GmailProvider()
    requested_urls: list[str] = []

    async def missing_request(method: str, url: str, **kwargs):
        del method, kwargs
        requested_urls.append(url)
        raise GmailProviderError(
            code="gmail_provider_rejected",
            safe_message="Google Gmail rejected the request",
            http_status=404,
            classification="provider_rejected",
        )

    monkeypatch.setattr(provider, "_request", missing_request)
    with pytest.raises(GmailMessageNotFoundError):
        asyncio.run(provider.get_message("fixture-access-token", "gmail-message-id"))
    assert requested_urls == [f"{provider.api_base}/messages/gmail-message-id"]

    with pytest.raises(GmailProviderError) as profile_error:
        asyncio.run(provider.get_profile("fixture-access-token"))
    assert not isinstance(profile_error.value, GmailMessageNotFoundError)


def test_oauth_operation_reports_safe_exchange_and_profile_diagnostics(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.exchange_error = GmailProviderError(
        code="gmail_oauth_client_authentication_failed",
        safe_message="Google rejected the OAuth client authentication",
        http_status=401,
        provider_reason_code="invalid_client",
        classification="oauth_client_authentication_failed",
    )
    with override_provider(provider):
        started = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=headers,
            json={},
        ).json()["data"]
        pending_operation = client.get(
            f"/api/mail/receiver-accounts/connect/operations/{started['operation_id']}",
            headers=headers,
        )
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        failed = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )
        operation = client.get(
            f"/api/mail/receiver-accounts/connect/operations/{started['operation_id']}",
            headers=headers,
        )

        provider.exchange_error = None
        provider.profile_error = GmailProviderError(
            code="gmail_permission_insufficient",
            safe_message="Google did not grant sufficient Gmail permission",
            http_status=403,
            provider_reason_code="insufficientPermissions",
            classification="permission_insufficient",
        )
        profile_started = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=headers,
            json={},
        ).json()["data"]
        profile_state = parse_qs(urlsplit(profile_started["authorization_url"]).query)["state"][0]
        profile_failed = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": profile_state, "code": "fixture-code"},
        )
        profile_operation = client.get(
            f"/api/mail/receiver-accounts/connect/operations/{profile_started['operation_id']}",
            headers=headers,
        )

    assert pending_operation.status_code == 200
    assert "diagnostic" in pending_operation.json()["data"]
    assert pending_operation.json()["data"]["diagnostic"] is None
    assert failed.status_code == 502
    assert failed.json()["detail"] == {
        "code": "gmail_oauth_client_authentication_failed",
        "message": "Google rejected the OAuth client authentication",
    }
    exchange_diagnostic = operation.json()["data"]["diagnostic"]
    assert exchange_diagnostic == {
        "stage": "authorization_code_exchange",
        "provider_http_status": 401,
        "provider_reason_code": "invalid_client",
        "classification": "oauth_client_authentication_failed",
        "gmail_readonly_scope_granted": None,
        "gmail_send_scope_granted": None,
    }
    assert profile_failed.status_code == 502
    profile_diagnostic = profile_operation.json()["data"]["diagnostic"]
    assert profile_diagnostic["stage"] == "mailbox_profile_lookup"
    assert profile_diagnostic["provider_http_status"] == 403
    assert profile_diagnostic["provider_reason_code"] == "insufficientPermissions"
    assert profile_diagnostic["classification"] == "permission_insufficient"
    assert profile_diagnostic["gmail_readonly_scope_granted"] is True
    assert profile_diagnostic["gmail_send_scope_granted"] is True
    assert "must not be retained" not in operation.text
    assert "must not be retained" not in profile_operation.text
    database_session.expire_all()
    stored_exchange = database_session.get(
        GmailOAuthOperation,
        uuid.UUID(started["operation_id"]),
    )
    assert stored_exchange is not None
    assert stored_exchange.failure_stage == "authorization_code_exchange"
    assert stored_exchange.provider_http_status == 401
    assert stored_exchange.provider_reason_code == "invalid_client"
    assert stored_exchange.provider_classification == "oauth_client_authentication_failed"
    assert stored_exchange.gmail_readonly_scope_granted is None
    assert stored_exchange.gmail_send_scope_granted is None

    stored_profile = database_session.get(
        GmailOAuthOperation,
        uuid.UUID(profile_started["operation_id"]),
    )
    assert stored_profile is not None
    assert stored_profile.failure_stage == "mailbox_profile_lookup"
    assert stored_profile.provider_http_status == 403
    assert stored_profile.provider_reason_code == "insufficientPermissions"
    assert stored_profile.provider_classification == "permission_insufficient"
    assert stored_profile.gmail_readonly_scope_granted is True
    assert stored_profile.gmail_send_scope_granted is True


def test_generic_profile_rejection_persists_stage_without_inventing_reason(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.profile_error = GmailProviderError(
        code="gmail_provider_rejected",
        safe_message="Google Gmail rejected the request",
        http_status=403,
        provider_reason_code="unrecognized_provider_detail",
        classification="provider_rejected",
    )
    with override_provider(provider):
        started = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=headers,
            json={},
        ).json()["data"]
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        callback = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )
        status_response = client.get(
            f"/api/mail/receiver-accounts/connect/operations/{started['operation_id']}",
            headers=headers,
        )

    assert callback.status_code == 502
    assert callback.json()["detail"] == {
        "code": "gmail_provider_rejected",
        "message": "Google Gmail rejected the request",
    }
    assert status_response.status_code == 200
    assert status_response.json()["data"]["diagnostic"] == {
        "stage": "mailbox_profile_lookup",
        "provider_http_status": 403,
        "provider_reason_code": None,
        "classification": "provider_rejected",
        "gmail_readonly_scope_granted": True,
        "gmail_send_scope_granted": True,
    }


def test_partial_grant_and_cross_workspace_mailbox_conflict_are_safe(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, _, _, first_headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        _connect(client, database_session, first_headers, provider)
        _, second_owner = make_workspace_user(database_session, roles[RoleKey.OWNER], "gmail-other")
        second_headers = login(client, second_owner)
        started = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=second_headers,
            json={},
        ).json()["data"]
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        conflict = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )

        provider.email = "partial@example.com"
        provider.scopes = (next(iter(GMAIL_REQUIRED_SCOPES)),)
        partial_start = client.post(
            "/api/mail/receiver-accounts/connect/initiate",
            headers=second_headers,
            json={},
        ).json()["data"]
        partial_state = parse_qs(urlsplit(partial_start["authorization_url"]).query)["state"][0]
        partial = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": partial_state, "code": "fixture-code"},
        )
        partial_operation = client.get(
            f"/api/mail/receiver-accounts/connect/operations/{partial_start['operation_id']}",
            headers=second_headers,
        )

    assert conflict.status_code == 409
    assert partial.status_code == 400
    assert partial_operation.json()["data"]["diagnostic"]["stage"] == "scope_validation"
    assert partial_operation.json()["data"]["diagnostic"]["classification"] == "permission_insufficient"
    assert {
        partial_operation.json()["data"]["diagnostic"]["gmail_readonly_scope_granted"],
        partial_operation.json()["data"]["diagnostic"]["gmail_send_scope_granted"],
    } == {False, True}
    assert database_session.scalar(select(func.count(GmailReceiverAccount.id))) == 1


def test_initial_sync_paginates_deduplicates_sanitizes_and_creates_no_lead(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), 'next'), (('message-1', 'message-2'), None)]
    provider.messages = {
        "message-1": _message(
            "message-1",
            "thread-1",
            html='<p>Hello</p><script>alert(1)</script><img src="https://tracker.invalid/pixel">',
            attachment=True,
        ),
        "message-2": _message("message-2", "thread-1", sender="Person Two <two@example.com>"),
    }
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        synced = client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        threads = client.get(
            f"/api/messages/receive-mail/accounts/{account.id}/threads",
            headers=headers,
        )
        thread_id = threads.json()["data"]["items"][0]["id"]
        detail = client.get(
            f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread_id}",
            headers=headers,
        )

    assert synced.status_code == 200, synced.text
    assert synced.json()["data"]["imported_messages"] == 2
    assert threads.json()["data"]["total"] == 1
    assert detail.json()["data"]["thread"]["message_count"] == 2
    sanitized = next(
        item["body_html_sanitized"]
        for item in detail.json()["data"]["messages"]
        if item["body_html_sanitized"] is not None
    )
    assert "script" not in sanitized
    assert "img" not in sanitized
    assert database_session.scalar(select(func.count(Lead.id))) == 0


def test_expired_history_cursor_uses_bounded_resync_without_duplicates(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), None)]
    provider.messages = {"message-1": _message("message-1", "thread-1")}
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        first = client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        provider.history_pages = [GmailHistoryExpiredError()]
        provider.pages = [(('message-1',), None)]
        second = client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        diagnostic = client.get(
            f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
            headers=headers,
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["data"]["sync_mode"] == "bounded_resync"
    assert second.json()["data"]["updated_messages"] == 1
    assert diagnostic.json()["data"]["diagnostic"] is None
    assert database_session.scalar(select(func.count(ReceivedMailMessage.id))) == 1


def test_deleted_event_on_later_history_page_is_not_fetched_or_destroyed(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('gmail-message-1',), None)]
    provider.messages = {
        "gmail-message-1": _message("gmail-message-1", "gmail-thread-1")
    }
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        assert client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        ).status_code == 200
        provider.get_message_calls.clear()
        provider.history_pages = [
            GmailHistoryPage(
                ("gmail-message-1",),
                (),
                "history-next-page",
                "history-page-1",
            ),
            GmailHistoryPage(
                (),
                ("gmail-message-1",),
                None,
                "history-page-2",
            ),
        ]
        synced = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )

    assert synced.status_code == 200
    assert synced.json()["data"]["removed_messages"] == 1
    assert synced.json()["data"]["missing_messages"] == 0
    assert provider.get_message_calls == []
    database_session.expire_all()
    stored = database_session.scalar(
        select(ReceivedMailMessage).where(
            ReceivedMailMessage.provider_message_id == "gmail-message-1"
        )
    )
    assert stored is not None
    assert stored.provider_available is False
    assert stored.body_text == "Hello from Gmail"
    assert database_session.get(GmailReceiverAccount, account.id).history_id == "history-page-2"


def test_message_disappearing_during_fetch_is_recoverable_and_counted(
    client: TestClient,
    database_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    caplog.set_level(logging.WARNING, logger="app.services.gmail_receiver_service")
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        assert client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        ).status_code == 200
        provider.history_pages = [
            GmailHistoryPage(
                ("gmail-valid-id", "gmail-missing-id"),
                (),
                None,
                "history-mixed",
            )
        ]
        provider.messages["gmail-valid-id"] = _message(
            "gmail-valid-id",
            "gmail-thread-id",
        )
        provider.message_errors["gmail-missing-id"] = GmailMessageNotFoundError()
        provider.get_message_calls.clear()
        synced = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )

    assert synced.status_code == 200
    assert synced.json()["data"]["imported_messages"] == 1
    assert synced.json()["data"]["missing_messages"] == 1
    assert set(provider.get_message_calls) == {"gmail-valid-id", "gmail-missing-id"}
    assert "gmail-thread-id" not in provider.get_message_calls
    database_session.expire_all()
    stored_account = database_session.get(GmailReceiverAccount, account.id)
    assert stored_account is not None
    assert stored_account.history_id == "history-mixed"
    assert stored_account.last_sync_error_code is None
    assert database_session.scalar(
        select(func.count(ReceivedMailMessage.id)).where(
            ReceivedMailMessage.provider_message_id == "gmail-valid-id"
        )
    ) == 1
    warning = database_session.scalar(
        select(AuthorizationAudit)
        .where(AuthorizationAudit.action == "gmail.receiver.sync.warning")
        .order_by(AuthorizationAudit.created_at.desc())
    )
    assert warning is not None
    assert warning.details["warning_code"] == "gmail_messages_no_longer_available"
    assert warning.details["missing_message_count"] == 1
    log_record = next(
        item
        for item in caplog.records
        if item.message.startswith("gmail_receiver_sync_warning ")
    )
    assert "gmail-valid-id" not in log_record.message
    assert "gmail-missing-id" not in log_record.message


def test_incremental_checkpoint_paginates_and_active_lease_blocks_overlap(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), None)]
    provider.messages = {
        "message-1": _message("message-1", "thread-1"),
        "message-2": _message("message-2", "thread-2"),
        "message-3": _message("message-3", "thread-3"),
    }
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        provider.history_pages = [
            GmailHistoryPage(("message-2",), (), "next-history", "history-2"),
            GmailHistoryPage(("message-3",), (), None, "history-3"),
        ]
        incremental = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )
        database_session.expire_all()
        locked = database_session.get(GmailReceiverAccount, account.id)
        assert locked is not None
        locked.sync_lease_token = uuid.uuid4()
        locked.sync_lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
        database_session.commit()
        overlap = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )

    assert incremental.status_code == 200
    assert incremental.json()["data"]["sync_mode"] == "incremental"
    database_session.expire_all()
    assert database_session.get(GmailReceiverAccount, account.id).history_id == "history-3"
    assert database_session.scalar(select(func.count(ReceivedMailMessage.id))) == 3
    assert overlap.status_code == 409


def test_initial_sync_failure_persists_manager_only_diagnostic(
    client: TestClient,
    database_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    roles, tenant, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [
        GmailProviderError(
            code="gmail_provider_quota",
            safe_message="Google Gmail quota is temporarily unavailable",
            http_status=429,
            retryable=True,
            provider_reason_code="quotaExceeded",
            classification="quota_limited",
        )
    ]
    caplog.set_level(logging.WARNING, logger="app.services.gmail_receiver_service")
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        failed = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )
        diagnostic = client.get(
            f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
            headers=headers,
        )

    _, readonly = make_workspace_user(
        database_session,
        roles[RoleKey.READONLY],
        "gmail-sync-reader",
        tenant=tenant,
    )
    denied = client.get(
        f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
        headers=login(client, readonly),
    )
    _, other_owner = make_workspace_user(
        database_session,
        roles[RoleKey.OWNER],
        "gmail-sync-other-tenant",
    )
    isolated = client.get(
        f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
        headers=login(client, other_owner),
    )

    assert failed.status_code == 503
    assert diagnostic.status_code == 200
    assert diagnostic.json()["data"]["diagnostic"] == {
        "stage": "initial_sync.message_list",
        "trigger": "manual",
        "safe_error_code": "gmail_provider_quota",
        "provider_http_status": 429,
        "provider_reason_code": "quotaExceeded",
        "classification": "quota_limited",
        "failed_at": diagnostic.json()["data"]["diagnostic"]["failed_at"],
    }
    assert denied.status_code == 403
    assert isolated.status_code == 404
    assert "diagnostic" not in client.get(
        f"/api/mail/receiver-accounts/{account.id}",
        headers=headers,
    ).json()["data"]
    database_session.expire_all()
    stored = database_session.get(GmailReceiverAccount, account.id)
    assert stored is not None
    assert stored.last_sync_failure_stage == "initial_sync.message_list"
    assert stored.last_sync_failure_trigger == "manual"
    assert stored.last_sync_provider_http_status == 429
    assert stored.last_sync_provider_reason_code == "quotaExceeded"
    assert stored.last_sync_provider_classification == "quota_limited"
    record = next(
        item
        for item in caplog.records
        if item.message.startswith("gmail_receiver_sync_failed ")
    )
    log_data = json.loads(record.message.split(" ", 1)[1])
    assert log_data["stage"] == "initial_sync.message_list"
    assert log_data["provider_reason_code"] == "quotaExceeded"
    assert "fixture-refresh-token" not in record.message
    assert "receiver@example.com" not in record.message


def test_incremental_sync_failure_records_specific_provider_operation(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        assert client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        ).status_code == 200
        provider.messages["gmail-unprocessed-id"] = _message(
            "gmail-unprocessed-id",
            "gmail-unprocessed-thread",
        )
        provider.get_message_calls.clear()
        provider.history_pages = [
            GmailHistoryPage(
                ("gmail-unprocessed-id",),
                (),
                "next-history-page",
                "history-not-committed",
            ),
            GmailProviderError(
                code="gmail_permission_insufficient",
                safe_message="Google did not grant sufficient Gmail permission",
                http_status=403,
                provider_reason_code="insufficientPermissions",
                classification="permission_insufficient",
            )
        ]
        failed = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )
        diagnostic = client.get(
            f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
            headers=headers,
        )

    assert failed.status_code == 502
    assert diagnostic.json()["data"]["diagnostic"]["stage"] == "incremental_sync.history_list"
    assert diagnostic.json()["data"]["diagnostic"]["provider_http_status"] == 403
    assert diagnostic.json()["data"]["diagnostic"]["provider_reason_code"] == "insufficientPermissions"
    assert diagnostic.json()["data"]["diagnostic"]["classification"] == "permission_insufficient"
    assert provider.get_message_calls == []
    database_session.expire_all()
    assert database_session.get(GmailReceiverAccount, account.id).history_id == "history-final"


def test_scheduled_sync_refresh_failure_is_persisted_without_credentials(
    client: TestClient,
    database_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
    database_session.expire_all()
    stored = database_session.get(GmailReceiverAccount, account.id)
    assert stored is not None
    stored.token_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    database_session.commit()
    provider.refresh_error = GmailAuthorizationRevokedError(
        http_status=400,
        provider_reason_code="invalid_grant",
        classification="grant_invalid",
    )
    caplog.set_level(logging.WARNING, logger="app.services.gmail_receiver_service")

    with pytest.raises(GmailAuthorizationRevokedError):
        asyncio.run(
            synchronize_receiver_account(
                database_session,
                None,
                account.id,
                provider,
                manual=False,
            )
        )

    diagnostic = client.get(
        f"/api/mail/receiver-accounts/{account.id}/sync-diagnostic",
        headers=headers,
    )
    assert diagnostic.status_code == 200
    assert diagnostic.json()["data"]["diagnostic"]["stage"] == "token_refresh"
    assert diagnostic.json()["data"]["diagnostic"]["trigger"] == "scheduled"
    assert diagnostic.json()["data"]["diagnostic"]["safe_error_code"] == "gmail_reconnect_required"
    assert diagnostic.json()["data"]["diagnostic"]["provider_http_status"] == 400
    assert diagnostic.json()["data"]["diagnostic"]["provider_reason_code"] == "invalid_grant"
    assert diagnostic.json()["data"]["diagnostic"]["classification"] == "grant_invalid"
    database_session.expire_all()
    stored = database_session.get(GmailReceiverAccount, account.id)
    assert stored is not None
    assert stored.connection_state == "reconnect_required"
    record = next(
        item
        for item in caplog.records
        if item.message.startswith("gmail_receiver_sync_failed ")
    )
    assert "fixture-refresh-token" not in record.message
    assert "fixture-access-token" not in record.message


def test_account_content_private_to_connector_and_tenant_isolated(
    client: TestClient,
    database_session: Session,
) -> None:
    roles, tenant, owner, owner_headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        account = _connect(client, database_session, owner_headers, provider)

    inbox_permission = database_session.scalar(
        select(Permission).where(Permission.key == PermissionKey.MAIL_INBOX_VIEW.value)
    )
    member_role = Role(key="mail_reader", name="Mail Reader", tenant_id=tenant.id, is_system=False)
    reader = User(
        name="Reader",
        email="reader@example.com",
        login_id="reader.user",
        password_hash=hash_password(PASSWORD),
    )
    database_session.add_all([member_role, reader])
    database_session.flush()
    membership = TenantMembership(tenant_id=tenant.id, user_id=reader.id, role_id=member_role.id)
    database_session.add(membership)
    database_session.flush()
    database_session.add(MembershipPermission(membership_id=membership.id, permission_id=inbox_permission.id, granted_by_user_id=owner.id))
    database_session.commit()
    reader_headers = login(client, reader)
    denied = client.get(
        f"/api/messages/receive-mail/accounts/{account.id}/threads",
        headers=reader_headers,
    )

    _, other_owner = make_workspace_user(database_session, roles[RoleKey.OWNER], "gmail-isolated")
    other_headers = login(client, other_owner)
    isolated = client.get(f"/api/mail/receiver-accounts/{account.id}", headers=other_headers)
    assert denied.status_code == 403
    assert isolated.status_code == 404


def test_attachment_download_is_authorized_and_safe(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), None)]
    provider.messages = {"message-1": _message("message-1", "thread-1", attachment=True)}
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        thread = client.get(f"/api/messages/receive-mail/accounts/{account.id}/threads", headers=headers).json()["data"]["items"][0]
        message = client.get(f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread['id']}", headers=headers).json()["data"]["messages"][0]
        attachment = message["attachments"][0]
        downloaded = client.get(
            f"/api/messages/receive-mail/accounts/{account.id}/messages/{message['id']}/attachments/{attachment['id']}",
            headers=headers,
        )
    assert downloaded.status_code == 200
    assert downloaded.content == b"fixture data"
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in downloaded.headers["content-disposition"]


def test_reply_is_threaded_idempotent_and_unknown_is_recoverable(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), None)]
    provider.messages = {"message-1": _message("message-1", "thread-1")}
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        thread_id = client.get(f"/api/messages/receive-mail/accounts/{account.id}/threads", headers=headers).json()["data"]["items"][0]["id"]
        first = client.post(
            f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread_id}/reply",
            headers={**headers, "Idempotency-Key": "gmail-reply-0001"},
            json={"body_text": "Thanks for your message."},
        )
        duplicate = client.post(
            f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread_id}/reply",
            headers={**headers, "Idempotency-Key": "gmail-reply-0001"},
            json={"body_text": "Thanks for your message."},
        )
        conflict = client.post(
            f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread_id}/reply",
            headers={**headers, "Idempotency-Key": "gmail-reply-0001"},
            json={"body_text": "Different content"},
        )
        provider.unknown_reply = True
        unknown = client.post(
            f"/api/messages/receive-mail/accounts/{account.id}/threads/{thread_id}/reply",
            headers={**headers, "Idempotency-Key": "gmail-reply-0002"},
            json={"body_text": "A second reply"},
        )
        recovered = client.get(
            "/api/messages/receive-mail/reply-operations/recover",
            headers={**headers, "Idempotency-Key": "gmail-reply-0002"},
        )
        database_session.expire_all()
        unknown_operation = database_session.scalar(
            select(GmailReplyOperation).where(
                GmailReplyOperation.idempotency_key == "gmail-reply-0002"
            )
        )
        reconciled_payload = _message(
            "sent-provider-later",
            "thread-1",
            sender="receiver@example.com",
            labels=["SENT"],
        )
        reconciled_payload["payload"]["headers"] = [
            item
            for item in reconciled_payload["payload"]["headers"]
            if item["name"] != "Message-ID"
        ] + [{"name": "Message-ID", "value": unknown_operation.rfc_message_id}]
        provider.messages["sent-provider-later"] = reconciled_payload
        provider.history_pages = [
            GmailHistoryPage(
                ("sent-provider-later",),
                (),
                None,
                "history-after-reply",
            )
        ]
        reconciled_sync = client.post(
            f"/api/mail/receiver-accounts/{account.id}/sync",
            headers=headers,
        )
        reconciled = client.get(
            "/api/messages/receive-mail/reply-operations/recover",
            headers={**headers, "Idempotency-Key": "gmail-reply-0002"},
        )

    assert first.status_code == 200
    assert first.json()["data"]["status"] == "sent"
    assert duplicate.json()["data"]["replayed"] is True
    assert conflict.status_code == 409
    assert len(provider.reply_calls) == 2
    assert provider.reply_calls[0]["provider_thread_id"] == "thread-1"
    assert provider.reply_calls[0]["in_reply_to"] == "<message-1@example.com>"
    assert unknown.json()["data"]["status"] == "unknown"
    assert recovered.json()["data"]["operation"]["status"] == "unknown"
    assert recovered.json()["data"]["operation"]["diagnostic"]["stage"] == "reply"
    assert reconciled_sync.status_code == 200
    assert reconciled.json()["data"]["operation"]["status"] == "sent"
    assert reconciled.json()["data"]["operation"]["diagnostic"] is None


def test_disconnect_preserves_history_and_reconnect_preserves_refresh_token(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    provider.pages = [(('message-1',), None)]
    provider.messages = {"message-1": _message("message-1", "thread-1")}
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        client.post(f"/api/mail/receiver-accounts/{account.id}/sync", headers=headers)
        original_refresh = account.refresh_token_ciphertext
        disconnected = client.post(
            f"/api/mail/receiver-accounts/{account.id}/disconnect",
            headers=headers,
            json={"row_version": account.row_version},
        )
        provider.refresh_token = None
        started = client.post(
            f"/api/mail/receiver-accounts/{account.id}/reconnect/initiate",
            headers=headers,
            json={},
        ).json()["data"]
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        reconnected = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )

    assert disconnected.status_code == 200
    assert reconnected.status_code == 200
    database_session.expire_all()
    refreshed = database_session.get(GmailReceiverAccount, account.id)
    assert refreshed.refresh_token_ciphertext == original_refresh
    assert database_session.scalar(select(func.count(ReceivedMailMessage.id))) == 1


def test_reconnect_rejects_different_mailbox_identity_without_overwrite(
    client: TestClient,
    database_session: Session,
) -> None:
    _, _, _, headers = owner_setup(client, database_session)
    provider = MockGmailProvider()
    with override_provider(provider):
        account = _connect(client, database_session, headers, provider)
        before_access = account.access_token_ciphertext
        started = client.post(
            f"/api/mail/receiver-accounts/{account.id}/reconnect/initiate",
            headers=headers,
            json={},
        ).json()["data"]
        provider.email = "different-mailbox@example.com"
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        response = client.get(
            "/api/integrations/google/gmail/oauth/callback",
            params={"state": state, "code": "fixture-code"},
        )

    assert response.status_code == 409
    database_session.expire_all()
    preserved = database_session.get(GmailReceiverAccount, account.id)
    assert preserved.verified_email == "receiver@example.com"
    assert preserved.access_token_ciphertext == before_access
