import uuid

from sqlalchemy.orm import Session

from banking.models import Account, User
from banking.services.query_timing import query_scope


def list_user_accounts(db: Session, user: User) -> list[Account]:
    with query_scope("account_lookup"):
        return (
            db.query(Account)
            .filter(Account.user_id == user.id, Account.is_test.is_(False))
            .order_by(Account.account_number)
            .all()
        )


def get_owned_account(db: Session, user: User, account_id: uuid.UUID) -> Account | None:
    """Return the account only if it belongs to this user."""
    account = db.get(Account, account_id)
    if account is None or account.user_id != user.id or account.is_test:
        return None
    return account