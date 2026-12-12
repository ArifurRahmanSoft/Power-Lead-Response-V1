import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class GmailConnectRequest(BaseModel):
    display_label: str | None = Field(default=None, max_length=120)
    login_hint: EmailStr | None = None

    @field_validator("display_label")
    @classmethod
    def normalize_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        return normalized or None


class GmailReceiverAccountData(BaseModel):
    id: uuid.UUID
    provider: str
    verified_email: str
    display_label: str
    connection_state: str
    initial_sync_state: str
    granted_scopes: list[str]
    last_successful_sync_at: datetime | None
    last_sync_error_code: str | None
    is_active: bool
    is_private_to_connector: bool = True
    can_manage: bool
    can_view_inbox: bool
    can_reply: bool
    can_sync: bool
    row_version: int
    created_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class GmailReceiverAccountPageData(BaseModel):
    items: list[GmailReceiverAccountData]
    page: int
    size: int
    total: int
    pages: int


class GmailReceiverAccountPageResponse(BaseModel):
    success: bool = True
    message: str = "Gmail receiver accounts retrieved"
    data: GmailReceiverAccountPageData


class GmailReceiverAccountResponse(BaseModel):
    success: bool = True
    message: str = "Gmail receiver account retrieved"
    data: GmailReceiverAccountData


class GmailOAuthStartData(BaseModel):
    operation_id: uuid.UUID
    authorization_url: str
    expires_at: datetime


class GmailOAuthStartResponse(BaseModel):
    success: bool = True
    message: str = "Google authorization started"
    data: GmailOAuthStartData


class GmailProviderDiagnosticData(BaseModel):
    stage: str | None = None
    provider_http_status: int | None = None
    provider_reason_code: str | None = None
    classification: str | None = None
    gmail_readonly_scope_granted: bool | None = None
    gmail_send_scope_granted: bool | None = None


class GmailOAuthOperationData(BaseModel):
    id: uuid.UUID
    status: str
    safe_error_code: str | None
    receiver_account_id: uuid.UUID | None
    expires_at: datetime
    completed_at: datetime | None
    diagnostic: GmailProviderDiagnosticData | None = None


class GmailOAuthOperationResponse(BaseModel):
    success: bool = True
    message: str = "Google authorization status retrieved"
    data: GmailOAuthOperationData


class GmailOAuthCallbackResponse(BaseModel):
    success: bool
    message: str
    operation_id: uuid.UUID | None = None
    status: str


class GmailDisconnectRequest(BaseModel):
    row_version: int = Field(ge=1)


class GmailSyncData(BaseModel):
    receiver_account_id: uuid.UUID
    sync_mode: str
    imported_messages: int
    updated_messages: int
    removed_messages: int
    missing_messages: int
    capped: bool
    initial_sync_state: str
    last_successful_sync_at: datetime


class GmailSyncResponse(BaseModel):
    success: bool = True
    message: str = "Gmail synchronization completed"
    data: GmailSyncData


class GmailSyncFailureDiagnosticData(BaseModel):
    stage: str
    trigger: str
    safe_error_code: str
    provider_http_status: int | None = None
    provider_reason_code: str | None = None
    classification: str | None = None
    failed_at: datetime


class GmailSyncFailureData(BaseModel):
    receiver_account_id: uuid.UUID
    diagnostic: GmailSyncFailureDiagnosticData | None = None


class GmailSyncFailureResponse(BaseModel):
    success: bool = True
    message: str = "Gmail synchronization diagnostic retrieved"
    data: GmailSyncFailureData


class MailParticipant(BaseModel):
    name: str | None = None
    email: str


class ReceivedMailThreadData(BaseModel):
    id: uuid.UUID
    receiver_account_id: uuid.UUID
    subject: str
    snippet: str
    participants: list[MailParticipant]
    last_message_at: datetime
    provider_unread: bool
    crm_unread: bool
    message_count: int


class ReceivedMailThreadPageData(BaseModel):
    items: list[ReceivedMailThreadData]
    page: int
    size: int
    total: int
    pages: int


class ReceivedMailThreadPageResponse(BaseModel):
    success: bool = True
    message: str = "Received mail threads retrieved"
    data: ReceivedMailThreadPageData


class ReceivedMailAttachmentData(BaseModel):
    id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int


class ReceivedMailMessageData(BaseModel):
    id: uuid.UUID
    provider_message_id: str
    direction: str
    sender: MailParticipant | None
    recipients: list[MailParticipant]
    subject: str
    snippet: str
    body_text: str | None
    body_html_sanitized: str | None
    provider_labels: list[str]
    provider_unread: bool
    provider_available: bool
    message_at: datetime
    attachments: list[ReceivedMailAttachmentData]


class ReceivedMailThreadDetailData(BaseModel):
    thread: ReceivedMailThreadData
    messages: list[ReceivedMailMessageData]


class ReceivedMailThreadDetailResponse(BaseModel):
    success: bool = True
    message: str = "Received mail thread retrieved"
    data: ReceivedMailThreadDetailData


class ReceivedMailReadData(BaseModel):
    thread_id: uuid.UUID
    crm_unread: bool = False
    read_at: datetime


class ReceivedMailReadResponse(BaseModel):
    success: bool = True
    message: str = "Conversation marked read in CRM"
    data: ReceivedMailReadData


class GmailReplyRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    body_text: str = Field(min_length=1, max_length=100_000)

    @field_validator("body_text")
    @classmethod
    def validate_body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body_text is required")
        if "\x00" in value:
            raise ValueError("body_text contains unsupported characters")
        return value


class GmailReplyOperationData(BaseModel):
    id: uuid.UUID
    receiver_account_id: uuid.UUID
    thread_id: uuid.UUID
    status: str
    safe_error_code: str | None
    provider_message_id: str | None
    sent_at: datetime | None
    created_at: datetime
    replayed: bool = False
    diagnostic: GmailProviderDiagnosticData | None = None


class GmailReplyOperationResponse(BaseModel):
    success: bool = True
    message: str = "Gmail reply operation retrieved"
    data: GmailReplyOperationData


class GmailReplyRecoveryData(BaseModel):
    found: bool
    in_progress: bool
    operation: GmailReplyOperationData | None


class GmailReplyRecoveryResponse(BaseModel):
    success: bool = True
    message: str = "Gmail reply operation state retrieved"
    data: GmailReplyRecoveryData
