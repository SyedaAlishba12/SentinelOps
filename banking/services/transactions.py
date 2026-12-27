
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from banking.database import utc_now
from banking.models import Account, Transaction, TransactionStatus, User
from banking.services.config import get_setting_for_session


class TransferError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _replay(
    existing: Transaction,
    sender_id,
    receiver_id,
    amount: Decimal,
) -> tuple[Transaction, bool]:
    """Same key + same transfer = return original. Different transfer = conflict."""
    if (
        existing.sender_account_id == sender_id
        and existing.receiver_account_id == receiver_id
        and existing.amount == amount
    ):
        return existing, False

    raise TransferError(
        409,
        "Idempotency key was already used for a different transfer",
    )


def create_transfer(
    db: Session,
    user: User,
    idempotency_key: str,
    sender_account_id: uuid.UUID,
    receiver_account_number: str,
    amount: Decimal,
) -> tuple[Transaction, bool]:
    """Validate and save a PENDING transfer. Returns (transaction, created)."""

    sender = db.get(Account, sender_account_id)

    if sender is None or sender.user_id != user.id or sender.is_test:
        raise TransferError(404, "Sender account not found")

    receiver = (
        db.query(Account)
        .filter(
            Account.account_number == receiver_account_number,
            Account.is_test.is_(False),
        )
        .first()
    )

    if receiver is None:
        raise TransferError(404, "Receiver account not found")

    if receiver.id == sender.id:
        raise TransferError(400, "Sender and receiver must be different accounts")

    sender_id, receiver_id = sender.id, receiver.id

    existing = (
        db.query(Transaction)
        .filter_by(idempotency_key=idempotency_key)
        .first()
    )

    if existing is not None:
        return _replay(existing, sender_id, receiver_id, amount)

    # Apply the active versioned transfer limit.
    maximum = Decimal(
        str(get_setting_for_session("transfer_max_amount", db))
    )

    if amount > maximum:
        raise TransferError(
            400,
            f"Transfer amount exceeds the maximum allowed amount of {maximum}",
        )

    if sender.balance < amount:
        raise TransferError(400, "Insufficient funds")

    txn = Transaction(
        idempotency_key=idempotency_key,
        sender_account_id=sender_id,
        receiver_account_id=receiver_id,
        amount=amount,
    )

    db.add(txn)

    try:
        db.commit()

    except IntegrityError:
        # Two identical requests arrived together; the database allows only one.
        db.rollback()

        existing = (
            db.query(Transaction)
            .filter_by(idempotency_key=idempotency_key)
            .first()
        )

        if existing is None:
            raise

        return _replay(existing, sender_id, receiver_id, amount)

    return txn, True


def process_transfer(
    db: Session,
    transaction_id: uuid.UUID,
) -> Transaction | None:
    """
    Move money for a PENDING transfer.

    Safe to call more than once: an already processed transfer is never
    processed again. Unexpected errors roll back all changes.
    """
    try:
        txn = db.execute(
            select(Transaction)
            .where(Transaction.id == transaction_id)
            .with_for_update()
        ).scalar_one_or_none()

        if txn is None:
            db.rollback()
            return None

        if txn.status != TransactionStatus.PENDING.value:
            db.rollback()
            return txn

        # Lock both accounts in a fixed order.
        rows = db.execute(
            select(Account)
            .where(
                Account.id.in_([
                    txn.sender_account_id,
                    txn.receiver_account_id,
                ])
            )
            .order_by(Account.id)
            .with_for_update()
        ).scalars()

        accounts = {account.id: account for account in rows}

        sender = accounts[txn.sender_account_id]
        receiver = accounts[txn.receiver_account_id]

        if sender.balance < txn.amount:
            txn.status = TransactionStatus.FAILED.value
            txn.failure_reason = "Insufficient funds"

        else:
            sender.balance -= txn.amount
            receiver.balance += txn.amount
            txn.status = TransactionStatus.SUCCESSFUL.value

        txn.processed_at = utc_now()

        # Balances and transaction status are committed together.
        db.commit()

        return txn

    except Exception:
        db.rollback()
        raise


def mark_transfer_failed(
    db: Session,
    transaction_id: uuid.UUID,
    reason: str,
) -> Transaction | None:
    """Mark a still-PENDING transfer as FAILED. No money moves."""
    try:
        txn = db.execute(
            select(Transaction)
            .where(Transaction.id == transaction_id)
            .with_for_update()
        ).scalar_one_or_none()

        if txn is None or txn.status != TransactionStatus.PENDING.value:
            db.rollback()
            return txn

        txn.status = TransactionStatus.FAILED.value
        txn.failure_reason = reason
        txn.processed_at = utc_now()

        db.commit()

        return txn

    except Exception:
        db.rollback()
        raise
