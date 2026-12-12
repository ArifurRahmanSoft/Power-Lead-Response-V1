import argparse
import asyncio
import uuid

from sqlalchemy import select

from app.core.database import SessionLocal
from app.models.gmail_receiver import GmailReceiverAccount
from app.providers.gmail import get_gmail_provider
from app.services.gmail_receiver_service import synchronize_receiver_account


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one bounded Gmail receiver synchronization pass",
    )
    parser.add_argument(
        "--account-id",
        type=uuid.UUID,
        help="Synchronize one receiver account; omit to process all connected accounts",
    )
    return parser


async def run(account_id: uuid.UUID | None) -> int:
    with SessionLocal() as session:
        statement = select(GmailReceiverAccount.id).where(
            GmailReceiverAccount.is_active.is_(True),
            GmailReceiverAccount.connection_state == "connected",
        )
        if account_id is not None:
            statement = statement.where(GmailReceiverAccount.id == account_id)
        account_ids = list(session.scalars(statement.order_by(GmailReceiverAccount.id)).all())
    failures = 0
    provider = get_gmail_provider()
    for current_id in account_ids:
        with SessionLocal() as session:
            try:
                result = await synchronize_receiver_account(
                    session,
                    None,
                    current_id,
                    provider,
                    manual=False,
                )
                print(
                    f"account={current_id} mode={result.sync_mode} "
                    f"imported={result.imported_messages} updated={result.updated_messages} "
                    f"removed={result.removed_messages} missing={result.missing_messages} "
                    f"capped={str(result.capped).lower()}"
                )
            except Exception as exception:
                failures += 1
                code = getattr(exception, "code", exception.__class__.__name__)
                print(f"account={current_id} status=failed code={code}")
    return 1 if failures else 0


def main() -> int:
    args = build_parser().parse_args()
    return asyncio.run(run(args.account_id))


if __name__ == "__main__":
    raise SystemExit(main())
