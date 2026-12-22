import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, aliased

from banking.models import Account, Transaction, User
from banking.schemas.transaction import TransactionHistoryItem
from banking.services.query_timing import query_scope


def _base_query(user: User):
    """Own, non-test transfers, with sender and receiver account numbers."""
    sender = aliased(Account)
    receiver = aliased(Account)
    return (
        select(
            Transaction,
            sender.account_number,
            receiver.account_number,
            sender.user_id,
        )
        .join(sender, Transaction.sender_account_id == sender.id)
        .join(receiver, Transaction.receiver_account_id == receiver.id)
        .where(
            Transaction.is_test.is_(False),
            or_(sender.user_id == user.id, receiver.user_id == user.id),
        )
    )


def _to_item(row, user: User) -> TransactionHistoryItem:
    txn, sender_number, receiver_number, sender_user_id = row
    return TransactionHistoryItem(
        id=txn.id,
        direction="sent" if sender_user_id == user.id else "received",
        sender_account_number=sender_number,
        receiver_account_number=receiver_number,
        amount=txn.amount,
        status=txn.status,
        failure_reason=txn.failure_reason,
        created_at=txn.created_at,
        processed_at=txn.processed_at,
    )


def list_history(
    db: Session,
    user: User,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[TransactionHistoryItem]:
    query = _base_query(user)

    if status is not None:
        query = query.where(Transaction.status == status)

    query = query.order_by(
        Transaction.created_at.desc(),
        Transaction.id.desc()
    )

    with query_scope("transaction_history"):
        rows = db.execute(query.limit(limit).offset(offset)).all()

    return [_to_item(row, user) for row in rows]


def get_history_item(
    db: Session, user: User, transaction_id: uuid.UUID
) -> TransactionHistoryItem | None:
    row = db.execute(_base_query(user).where(Transaction.id == transaction_id)).first()
    return _to_item(row, user) if row else None