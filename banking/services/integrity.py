from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from banking.database import SessionLocal, utc_now
from banking.models import Account, Transaction

STUCK_PENDING_SECONDS = 120


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def take_integrity_snapshot(session_factory=None) -> dict:
    """
    Record every demo account's balance and every settled demo transfer.

    Take it while no transfers are being processed (before an experiment starts).
    Health-check accounts and transfers are excluded.
    """
    with (session_factory or SessionLocal)() as db:
        balances = {
            a.account_number: str(a.balance)
            for a in db.query(Account).filter(Account.is_test.is_(False))
        }
        settled = [
            str(i)
            for i in db.execute(
                select(Transaction.id).where(
                    Transaction.is_test.is_(False), Transaction.status == "successful"
                )
            ).scalars()
        ]
    return {"taken_at": utc_now().isoformat(), "balances": balances, "settled_ids": settled}


def check_banking_integrity(
    snapshot: dict | None = None,
    stuck_after_seconds: int = STUCK_PENDING_SECONDS,
    session_factory=None,
) -> dict:
    """
    Check demo banking data. Health-check accounts and transfers are ignored.

    Checks: no negative balances, consistent transfer statuses and, if a snapshot is
    given, that every balance equals the snapshot plus the transfers settled since
    (so no money was lost, created or taken twice). Run it when transfers are idle.
    """
    if snapshot is not None and not (
        isinstance(snapshot, dict)
        and isinstance(snapshot.get("balances"), dict)
        and isinstance(snapshot.get("settled_ids"), list)
    ):
        return _error("INVALID_SNAPSHOT", "Snapshot was not created by take_integrity_snapshot")

    problems: list[str] = []
    with (session_factory or SessionLocal)() as db:
        accounts = db.query(Account).filter(Account.is_test.is_(False)).all()
        transfers = db.query(Transaction).filter(Transaction.is_test.is_(False)).all()
        number_of = {a.id: a.account_number for a in accounts}

    for a in accounts:
        if a.balance < 0:
            problems.append(f"Account {a.account_number} has a negative balance")

    now = utc_now()
    stuck = 0
    pending = 0
    for t in transfers:
        if t.status == "pending":
            pending += 1
            if t.processed_at is not None:
                problems.append(f"Pending transfer {t.id} has a processed time")
            if now - _utc(t.created_at) > timedelta(seconds=stuck_after_seconds):
                stuck += 1
        elif t.processed_at is None:
            problems.append(f"Settled transfer {t.id} has no processed time")
        if t.status == "successful" and t.failure_reason is not None:
            problems.append(f"Successful transfer {t.id} has a failure reason")
        if t.status == "failed" and not t.failure_reason:
            problems.append(f"Failed transfer {t.id} has no failure reason")

    if snapshot is not None:
        already = set(snapshot["settled_ids"])
        change: dict[str, Decimal] = {}
        for t in transfers:
            if t.status == "successful" and str(t.id) not in already:
                for account_id, sign in ((t.sender_account_id, -1), (t.receiver_account_id, 1)):
                    number = number_of.get(account_id)
                    if number is not None:
                        change[number] = change.get(number, Decimal("0")) + sign * t.amount
        for a in accounts:
            if a.account_number in snapshot["balances"]:
                expected = Decimal(snapshot["balances"][a.account_number]) + change.get(
                    a.account_number, Decimal("0")
                )
                if a.balance != expected:
                    problems.append(
                        f"Account {a.account_number} balance is {a.balance}, expected {expected}"
                    )

    return {
        "ok": True,
        "passed": not problems,
        "checked_accounts": len(accounts),
        "checked_transfers": len(transfers),
        "pending_count": pending,
        "stuck_pending_count": stuck,
        "snapshot_used": snapshot is not None,
        "problems": problems,
    }