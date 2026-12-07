import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.gmail_receiver import (
    GmailOAuthOperation,
    GmailReceiverAccount,
    GmailReplyOperation,
    ReceivedMailAttachment,
    ReceivedMailMessage,
    ReceivedMailThread,
    ReceivedMailThreadRead,
)


@dataclass(frozen=True)
class ReceiverAccountPage:
    items: list[GmailReceiverAccount]
    total: int


@dataclass(frozen=True)
class ThreadListRow:
    thread: ReceivedMailThread
    message_count: int
    crm_unread: bool


@dataclass(frozen=True)
class ThreadPage:
    items: list[ThreadListRow]
    total: int


def list_receiver_accounts(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    offset: int,
    limit: int,
    include_disconnected: bool,
) -> ReceiverAccountPage:
    condition = GmailReceiverAccount.tenant_id == tenant_id
    if not include_disconnected:
        condition = condition & GmailReceiverAccount.is_active.is_(True)
    total = session.scalar(select(func.count(GmailReceiverAccount.id)).where(condition)) or 0
    items = list(
        session.scalars(
            select(GmailReceiverAccount)
            .where(condition)
            .order_by(GmailReceiverAccount.display_label, GmailReceiverAccount.id)
            .offset(offset)
            .limit(limit)
        ).all()
    )
    return ReceiverAccountPage(items=items, total=total)


def get_receiver_account(
    session: Session,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> GmailReceiverAccount | None:
    statement = select(GmailReceiverAccount).where(
        GmailReceiverAccount.id == account_id,
        GmailReceiverAccount.tenant_id == tenant_id,
    )
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def get_receiver_by_verified_email(
    session: Session,
    verified_email: str,
    *,
    for_update: bool = False,
) -> GmailReceiverAccount | None:
    statement = select(GmailReceiverAccount).where(
        GmailReceiverAccount.provider == "gmail",
        GmailReceiverAccount.verified_email == verified_email,
    )
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def get_oauth_operation(
    session: Session,
    operation_id: uuid.UUID,
    *,
    tenant_id: uuid.UUID | None = None,
    for_update: bool = False,
) -> GmailOAuthOperation | None:
    statement = select(GmailOAuthOperation).where(GmailOAuthOperation.id == operation_id)
    if tenant_id is not None:
        statement = statement.where(GmailOAuthOperation.tenant_id == tenant_id)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def get_oauth_operation_by_state_hash(
    session: Session,
    state_hash: str,
    *,
    for_update: bool = False,
) -> GmailOAuthOperation | None:
    statement = select(GmailOAuthOperation).where(GmailOAuthOperation.state_hash == state_hash)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def list_threads(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    user_id: uuid.UUID,
    offset: int,
    limit: int,
    search: str | None,
) -> ThreadPage:
    condition = (
        (ReceivedMailThread.tenant_id == tenant_id)
        & (ReceivedMailThread.receiver_account_id == account_id)
    )
    if search:
        pattern = f"%{search}%"
        condition = condition & or_(
            ReceivedMailThread.subject.ilike(pattern),
            ReceivedMailThread.snippet.ilike(pattern),
        )
    total = session.scalar(select(func.count(ReceivedMailThread.id)).where(condition)) or 0
    message_counts = (
        select(
            ReceivedMailMessage.thread_id.label("thread_id"),
            func.count(ReceivedMailMessage.id).label("message_count"),
        )
        .group_by(ReceivedMailMessage.thread_id)
        .subquery()
    )
    rows = session.execute(
        select(
            ReceivedMailThread,
            func.coalesce(message_counts.c.message_count, 0),
            ReceivedMailThreadRead.id,
        )
        .outerjoin(message_counts, message_counts.c.thread_id == ReceivedMailThread.id)
        .outerjoin(
            ReceivedMailThreadRead,
            (ReceivedMailThreadRead.thread_id == ReceivedMailThread.id)
            & (ReceivedMailThreadRead.user_id == user_id),
        )
        .where(condition)
        .order_by(ReceivedMailThread.last_message_at.desc(), ReceivedMailThread.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return ThreadPage(
        items=[
            ThreadListRow(thread=row[0], message_count=int(row[1]), crm_unread=row[2] is None)
            for row in rows
        ],
        total=total,
    )


def get_thread(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    thread_id: uuid.UUID,
) -> ReceivedMailThread | None:
    return session.scalar(
        select(ReceivedMailThread).where(
            ReceivedMailThread.id == thread_id,
            ReceivedMailThread.tenant_id == tenant_id,
            ReceivedMailThread.receiver_account_id == account_id,
        )
    )


def list_thread_messages(session: Session, thread_id: uuid.UUID) -> list[ReceivedMailMessage]:
    return list(
        session.scalars(
            select(ReceivedMailMessage)
            .where(ReceivedMailMessage.thread_id == thread_id)
            .order_by(ReceivedMailMessage.message_at, ReceivedMailMessage.id)
        ).all()
    )


def list_message_attachments(session: Session, message_id: uuid.UUID) -> list[ReceivedMailAttachment]:
    return list(
        session.scalars(
            select(ReceivedMailAttachment)
            .where(ReceivedMailAttachment.message_id == message_id)
            .order_by(ReceivedMailAttachment.filename, ReceivedMailAttachment.id)
        ).all()
    )


def get_attachment(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
) -> tuple[ReceivedMailMessage, ReceivedMailAttachment] | None:
    row = session.execute(
        select(ReceivedMailMessage, ReceivedMailAttachment)
        .join(ReceivedMailAttachment, ReceivedMailAttachment.message_id == ReceivedMailMessage.id)
        .where(
            ReceivedMailMessage.id == message_id,
            ReceivedMailMessage.tenant_id == tenant_id,
            ReceivedMailMessage.receiver_account_id == account_id,
            ReceivedMailAttachment.id == attachment_id,
            ReceivedMailAttachment.tenant_id == tenant_id,
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


def mark_thread_read(
    session: Session,
    *,
    thread_id: uuid.UUID,
    user_id: uuid.UUID,
    read_at: datetime,
) -> ReceivedMailThreadRead:
    record = session.scalar(
        select(ReceivedMailThreadRead).where(
            ReceivedMailThreadRead.thread_id == thread_id,
            ReceivedMailThreadRead.user_id == user_id,
        )
    )
    if record is None:
        record = ReceivedMailThreadRead(thread_id=thread_id, user_id=user_id, read_at=read_at)
        session.add(record)
    else:
        record.read_at = read_at
    session.flush()
    return record


def get_reply_operation_by_key(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    idempotency_key: str,
    for_update: bool = False,
) -> GmailReplyOperation | None:
    statement = select(GmailReplyOperation).where(
        GmailReplyOperation.tenant_id == tenant_id,
        GmailReplyOperation.idempotency_key == idempotency_key,
    )
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def get_reply_operation(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    operation_id: uuid.UUID,
) -> GmailReplyOperation | None:
    return session.scalar(
        select(GmailReplyOperation).where(
            GmailReplyOperation.id == operation_id,
            GmailReplyOperation.tenant_id == tenant_id,
        )
    )
