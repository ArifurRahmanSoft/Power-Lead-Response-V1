import base64
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.core.config import Settings, settings

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_REQUIRED_SCOPES = frozenset({GMAIL_READONLY_SCOPE, GMAIL_SEND_SCOPE})

_OAUTH_ERROR_CLASSIFICATIONS: dict[str, tuple[str, str]] = {
    "invalid_client": ("gmail_oauth_client_authentication_failed", "oauth_client_authentication_failed"),
    "invalid_grant": ("gmail_grant_invalid", "grant_invalid"),
    "redirect_uri_mismatch": ("gmail_oauth_redirect_uri_mismatch", "redirect_uri_mismatch"),
    "invalid_scope": ("gmail_oauth_scope_invalid", "scope_invalid"),
    "unauthorized_client": ("gmail_oauth_client_unauthorized", "oauth_client_unauthorized"),
    "access_denied": ("gmail_oauth_access_denied", "authorization_denied"),
}
_GMAIL_REASON_CLASSIFICATIONS: dict[str, tuple[str, str]] = {
    "accessNotConfigured": ("gmail_api_disabled", "gmail_api_disabled"),
    "serviceDisabled": ("gmail_api_disabled", "gmail_api_disabled"),
    "apiNotActivated": ("gmail_api_disabled", "gmail_api_disabled"),
    "insufficientPermissions": ("gmail_permission_insufficient", "permission_insufficient"),
    "forbidden": ("gmail_permission_insufficient", "permission_insufficient"),
    "authError": ("gmail_grant_invalid", "grant_invalid"),
    "invalidCredentials": ("gmail_grant_invalid", "grant_invalid"),
    "rateLimitExceeded": ("gmail_provider_quota", "quota_limited"),
    "userRateLimitExceeded": ("gmail_provider_quota", "quota_limited"),
    "quotaExceeded": ("gmail_provider_quota", "quota_limited"),
    "dailyLimitExceeded": ("gmail_provider_quota", "quota_limited"),
    "backendError": ("gmail_provider_temporary_failure", "provider_temporary_failure"),
    "internalError": ("gmail_provider_temporary_failure", "provider_temporary_failure"),
}
GMAIL_ALLOWLISTED_PROVIDER_REASON_CODES = frozenset(
    {
        *_OAUTH_ERROR_CLASSIFICATIONS,
        *_GMAIL_REASON_CLASSIFICATIONS,
        "PERMISSION_DENIED",
        "UNAUTHENTICATED",
        "RESOURCE_EXHAUSTED",
        "INTERNAL",
        "UNAVAILABLE",
    }
)
GMAIL_ALLOWLISTED_CLASSIFICATIONS = frozenset(
    {
        "oauth_client_authentication_failed",
        "grant_invalid",
        "redirect_uri_mismatch",
        "scope_invalid",
        "oauth_client_unauthorized",
        "authorization_denied",
        "gmail_api_disabled",
        "permission_insufficient",
        "quota_limited",
        "provider_temporary_failure",
        "provider_rejected",
    }
)


class GmailProviderError(Exception):
    code = "gmail_provider_error"
    safe_message = "Google Gmail is temporarily unavailable"
    http_status: int | None = None
    retryable = False
    uncertain = False
    provider_reason_code: str | None = None
    classification: str | None = None

    def __init__(
        self,
        *,
        code: str | None = None,
        safe_message: str | None = None,
        http_status: int | None = None,
        retryable: bool | None = None,
        uncertain: bool | None = None,
        provider_reason_code: str | None = None,
        classification: str | None = None,
    ) -> None:
        super().__init__(safe_message or self.safe_message)
        if code is not None:
            self.code = code
        if safe_message is not None:
            self.safe_message = safe_message
        self.http_status = self.__class__.http_status if http_status is None else http_status
        if retryable is not None:
            self.retryable = retryable
        if uncertain is not None:
            self.uncertain = uncertain
        self.provider_reason_code = provider_reason_code
        self.classification = classification


class GmailOAuthNotConfiguredError(GmailProviderError):
    code = "gmail_oauth_not_configured"
    safe_message = "Google Gmail OAuth is not configured"


class GmailAuthorizationRevokedError(GmailProviderError):
    code = "gmail_reconnect_required"
    safe_message = "Google authorization must be reconnected"
    http_status = 401


class GmailHistoryExpiredError(GmailProviderError):
    code = "gmail_history_cursor_expired"
    safe_message = "Gmail history cursor expired"
    http_status = 404


class GmailMessageNotFoundError(GmailProviderError):
    code = "gmail_message_no_longer_available"
    safe_message = "A Gmail message is no longer available"
    http_status = 404


class GmailQuotaError(GmailProviderError):
    code = "gmail_provider_quota"
    safe_message = "Google Gmail quota is temporarily unavailable"
    retryable = True


class GmailTemporaryError(GmailProviderError):
    code = "gmail_provider_temporary_failure"
    safe_message = "Google Gmail is temporarily unavailable"
    retryable = True


class GmailReplyUnknownError(GmailProviderError):
    code = "gmail_reply_unknown"
    safe_message = "The Gmail reply outcome is uncertain"
    uncertain = True


@dataclass(frozen=True)
class GmailToken:
    access_token: str
    refresh_token: str | None
    expires_in: int | None
    granted_scopes: tuple[str, ...]


@dataclass(frozen=True)
class GmailProfile:
    email_address: str
    history_id: str


@dataclass(frozen=True)
class GmailHistoryPage:
    message_ids: tuple[str, ...]
    deleted_message_ids: tuple[str, ...]
    next_page_token: str | None
    history_id: str


@dataclass(frozen=True)
class GmailReplyResult:
    message_id: str
    thread_id: str


class GmailProvider:
    authorization_endpoint = "https://accounts.google.com/o/oauth2/v2/auth"
    token_endpoint = "https://oauth2.googleapis.com/token"
    api_base = "https://gmail.googleapis.com/gmail/v1/users/me"

    def __init__(self, config: Settings = settings) -> None:
        self.client_id = (config.google_client_id or "").strip()
        secret = config.google_client_secret
        self.client_secret = secret.get_secret_value().strip() if secret else ""
        self.redirect_uri = (config.google_oauth_redirect_uri or "").strip()
        self.timeout_seconds = config.gmail_request_timeout_seconds

    @property
    def configured(self) -> bool:
        if not (self.client_id and self.client_secret and self.redirect_uri):
            return False
        parsed = urlsplit(self.redirect_uri)
        return bool(
            parsed.scheme in {"https", "http"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
            and (parsed.scheme == "https" or parsed.hostname in {"localhost", "127.0.0.1"})
        )

    def configuration_diagnostic(self) -> dict[str, bool]:
        parsed = urlsplit(self.redirect_uri)
        return {
            "GOOGLE_CLIENT_ID": bool(self.client_id),
            "GOOGLE_CLIENT_SECRET": bool(self.client_secret),
            "GOOGLE_OAUTH_REDIRECT_URI": bool(self.redirect_uri),
            "redirect_uri_format_valid": bool(
                parsed.scheme in {"https", "http"}
                and parsed.hostname
                and not parsed.username
                and not parsed.password
                and not parsed.fragment
                and (parsed.scheme == "https" or parsed.hostname in {"localhost", "127.0.0.1"})
            ),
        }

    def authorization_url(self, *, state: str, login_hint: str | None = None) -> str:
        if not self.configured:
            raise GmailOAuthNotConfiguredError
        parameters = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(sorted(GMAIL_REQUIRED_SCOPES)),
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
        }
        if login_hint:
            parameters["login_hint"] = login_hint
        return f"{self.authorization_endpoint}?{urlencode(parameters)}"

    async def exchange_code(self, code: str, *, redirect_uri: str) -> GmailToken:
        if not self.configured:
            raise GmailOAuthNotConfiguredError
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        response = await self._request("POST", self.token_endpoint, data=data, oauth=True)
        payload = self._json(response)
        return self._token(payload)

    async def refresh_access_token(self, refresh_token: str) -> GmailToken:
        response = await self._request(
            "POST",
            self.token_endpoint,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            oauth=True,
        )
        return self._token(self._json(response))

    async def get_profile(self, access_token: str) -> GmailProfile:
        response = await self._request("GET", f"{self.api_base}/profile", token=access_token)
        payload = self._json(response)
        email = str(payload.get("emailAddress") or "").strip().lower()
        history_id = str(payload.get("historyId") or "").strip()
        if not email or not history_id:
            raise GmailProviderError(
                code="gmail_profile_invalid",
                safe_message="Google did not return a valid Gmail mailbox identity",
            )
        return GmailProfile(email_address=email, history_id=history_id)

    async def list_messages(
        self,
        access_token: str,
        *,
        query: str,
        max_results: int,
        page_token: str | None = None,
    ) -> tuple[tuple[str, ...], str | None]:
        params: dict[str, Any] = {"q": query, "maxResults": max_results}
        if page_token:
            params["pageToken"] = page_token
        response = await self._request("GET", f"{self.api_base}/messages", token=access_token, params=params)
        payload = self._json(response)
        message_ids = tuple(
            str(item.get("id"))
            for item in payload.get("messages", [])
            if isinstance(item, dict) and item.get("id")
        )
        return message_ids, payload.get("nextPageToken")

    async def list_history(
        self,
        access_token: str,
        *,
        start_history_id: str,
        max_results: int,
        page_token: str | None = None,
    ) -> GmailHistoryPage:
        params: list[tuple[str, Any]] = [
            ("startHistoryId", start_history_id),
            ("maxResults", max_results),
            ("historyTypes", "messageAdded"),
            ("historyTypes", "labelAdded"),
            ("historyTypes", "labelRemoved"),
            ("historyTypes", "messageDeleted"),
        ]
        if page_token:
            params.append(("pageToken", page_token))
        try:
            response = await self._request("GET", f"{self.api_base}/history", token=access_token, params=params)
        except GmailProviderError as exception:
            if exception.http_status == 404:
                raise GmailHistoryExpiredError from exception
            raise
        payload = self._json(response)
        added: set[str] = set()
        deleted: set[str] = set()
        for history in payload.get("history", []):
            if not isinstance(history, dict):
                continue
            for key in ("messagesAdded", "labelsAdded", "labelsRemoved"):
                for event in history.get(key, []):
                    message = event.get("message", {}) if isinstance(event, dict) else {}
                    if message.get("id"):
                        added.add(str(message["id"]))
            for event in history.get("messagesDeleted", []):
                message = event.get("message", {}) if isinstance(event, dict) else {}
                if message.get("id"):
                    deleted.add(str(message["id"]))
        return GmailHistoryPage(
            message_ids=tuple(sorted(added - deleted)),
            deleted_message_ids=tuple(sorted(deleted)),
            next_page_token=payload.get("nextPageToken"),
            history_id=str(payload.get("historyId") or start_history_id),
        )

    async def get_message(self, access_token: str, message_id: str) -> dict[str, Any]:
        try:
            response = await self._request(
                "GET",
                f"{self.api_base}/messages/{message_id}",
                token=access_token,
                params={"format": "full"},
            )
        except GmailProviderError as exception:
            if exception.http_status == 404:
                raise GmailMessageNotFoundError(
                    provider_reason_code=exception.provider_reason_code,
                    classification=exception.classification,
                ) from exception
            raise
        return self._json(response)

    async def get_attachment(self, access_token: str, message_id: str, attachment_id: str) -> bytes:
        response = await self._request(
            "GET",
            f"{self.api_base}/messages/{message_id}/attachments/{attachment_id}",
            token=access_token,
        )
        encoded = str(self._json(response).get("data") or "")
        try:
            return _decode_base64url(encoded)
        except ValueError as exception:
            raise GmailProviderError(
                code="gmail_attachment_invalid",
                safe_message="Gmail returned invalid attachment content",
            ) from exception

    async def send_reply(
        self,
        access_token: str,
        *,
        mailbox_email: str,
        recipient_email: str,
        recipient_name: str | None,
        subject: str,
        body_text: str,
        provider_thread_id: str,
        in_reply_to: str,
        references: str,
        rfc_message_id: str,
    ) -> GmailReplyResult:
        header_values = (
            mailbox_email,
            recipient_email,
            recipient_name or "",
            subject,
            in_reply_to,
            references,
            rfc_message_id,
        )
        if any("\r" in value or "\n" in value for value in header_values):
            raise GmailProviderError(
                code="gmail_reply_header_invalid",
                safe_message="The Gmail reply contains an unsafe mail header",
            )
        message = EmailMessage()
        try:
            message["From"] = mailbox_email
            message["To"] = formataddr((recipient_name or "", recipient_email))
            message["Subject"] = subject
            message["In-Reply-To"] = in_reply_to
            message["References"] = references
            message["Message-ID"] = rfc_message_id
            message.set_content(body_text)
        except (TypeError, ValueError) as exception:
            raise GmailProviderError(
                code="gmail_reply_header_invalid",
                safe_message="The Gmail reply contains an unsafe mail header",
            ) from exception
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
        try:
            response = await self._request(
                "POST",
                f"{self.api_base}/messages/send",
                token=access_token,
                json={"raw": raw, "threadId": provider_thread_id},
                sending=True,
            )
        except GmailProviderError as exception:
            if exception.uncertain:
                raise
            raise
        payload = self._json(response)
        message_id = str(payload.get("id") or "")
        thread_id = str(payload.get("threadId") or "")
        if not message_id or not thread_id:
            raise GmailReplyUnknownError
        return GmailReplyResult(message_id=message_id, thread_id=thread_id)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        oauth: bool = False,
        sending: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.request(method, url, headers=headers, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError) as exception:
            if sending:
                raise GmailReplyUnknownError from exception
            raise GmailTemporaryError from exception
        if response.status_code < 400:
            return response
        provider_reason_code, mapped_code, classification = _classify_google_error(
            response.status_code,
            _safe_error_payload(response),
            oauth=oauth,
        )
        if mapped_code == "gmail_oauth_client_authentication_failed":
            raise GmailProviderError(
                code=mapped_code,
                safe_message="Google rejected the OAuth client authentication",
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification,
            )
        if mapped_code == "gmail_grant_invalid":
            raise GmailAuthorizationRevokedError(
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification,
            )
        if mapped_code == "gmail_api_disabled":
            raise GmailProviderError(
                code=mapped_code,
                safe_message="The Gmail API is not enabled for the configured Google project",
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification,
            )
        if mapped_code == "gmail_permission_insufficient":
            raise GmailProviderError(
                code=mapped_code,
                safe_message="Google did not grant sufficient Gmail permission",
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification,
            )
        if mapped_code == "gmail_provider_quota" or response.status_code == 429:
            raise GmailQuotaError(
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification or "quota_limited",
            )
        if response.status_code == 401:
            raise GmailAuthorizationRevokedError(
                http_status=401,
                provider_reason_code=provider_reason_code,
                classification=classification or "grant_invalid",
            )
        if response.status_code >= 500:
            if sending:
                raise GmailReplyUnknownError(
                    http_status=response.status_code,
                    provider_reason_code=provider_reason_code,
                    classification=classification or "provider_temporary_failure",
                )
            raise GmailTemporaryError(
                http_status=response.status_code,
                provider_reason_code=provider_reason_code,
                classification=classification or "provider_temporary_failure",
            )
        code = mapped_code or ("gmail_oauth_rejected" if oauth else "gmail_provider_rejected")
        message = "Google authorization was rejected" if oauth else "Google Gmail rejected the request"
        raise GmailProviderError(
            code=code,
            safe_message=message,
            http_status=response.status_code,
            provider_reason_code=provider_reason_code,
            classification=classification or "provider_rejected",
        )

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            value = response.json()
        except ValueError as exception:
            raise GmailProviderError(
                code="gmail_provider_invalid_response",
                safe_message="Google Gmail returned an invalid response",
            ) from exception
        if not isinstance(value, dict):
            raise GmailProviderError(
                code="gmail_provider_invalid_response",
                safe_message="Google Gmail returned an invalid response",
            )
        return value

    @staticmethod
    def _token(payload: dict[str, Any]) -> GmailToken:
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise GmailProviderError(
                code="gmail_oauth_token_missing",
                safe_message="Google did not return an access token",
            )
        scopes = tuple(sorted(set(str(payload.get("scope") or "").split())))
        expires = payload.get("expires_in")
        return GmailToken(
            access_token=access_token,
            refresh_token=(str(payload.get("refresh_token")).strip() if payload.get("refresh_token") else None),
            expires_in=int(expires) if expires is not None else None,
            granted_scopes=scopes,
        )


def _decode_base64url(value: str) -> bytes:
    if not value:
        return b""
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except (ValueError, TypeError) as exception:
        raise ValueError("invalid base64url") from exception


def _safe_error_payload(response: httpx.Response) -> dict[str, Any]:
    try:
        value = response.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _classify_google_error(
    http_status: int,
    payload: dict[str, Any],
    *,
    oauth: bool,
) -> tuple[str | None, str | None, str | None]:
    """Return allowlisted provider metadata without retaining descriptions or response bodies."""
    if oauth:
        value = payload.get("error")
        reason = value if isinstance(value, str) and value in _OAUTH_ERROR_CLASSIFICATIONS else None
        if reason is None:
            return None, None, None
        code, classification = _OAUTH_ERROR_CLASSIFICATIONS[reason]
        return reason, code, classification

    error = payload.get("error")
    if not isinstance(error, dict):
        return None, None, None
    reasons: list[str] = []
    items = error.get("errors")
    if isinstance(items, list):
        reasons.extend(
            str(item.get("reason"))
            for item in items
            if isinstance(item, dict) and item.get("reason")
        )
    status = error.get("status")
    for reason in reasons:
        if reason in _GMAIL_REASON_CLASSIFICATIONS:
            code, classification = _GMAIL_REASON_CLASSIFICATIONS[reason]
            return reason, code, classification
    if isinstance(status, str):
        status_classifications: dict[str, tuple[str | None, str]] = {
            "PERMISSION_DENIED": (None, "provider_rejected"),
            "UNAUTHENTICATED": ("gmail_grant_invalid", "grant_invalid"),
            "RESOURCE_EXHAUSTED": ("gmail_provider_quota", "quota_limited"),
            "INTERNAL": ("gmail_provider_temporary_failure", "provider_temporary_failure"),
            "UNAVAILABLE": ("gmail_provider_temporary_failure", "provider_temporary_failure"),
        }
        if status in status_classifications:
            code, classification = status_classifications[status]
            return status, code, classification
    if http_status == 401:
        return None, "gmail_grant_invalid", "grant_invalid"
    return None, None, None


gmail_provider = GmailProvider()


def get_gmail_provider() -> GmailProvider:
    return gmail_provider
