from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from banking.database import Base
from banking.models import Account, Transaction, User


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def make_accounts(db):
    user = User(username="ali", full_name="Ali Khan", password_hash="x")
    db.add(user)
    db.flush()
    a = Account(user_id=user.id, account_number="1001", balance=Decimal("500.00"))
    b = Account(user_id=user.id, account_number="1002", balance=Decimal("100.00"))
    db.add_all([a, b])
    db.commit()
    return a, b


def test_transaction_defaults(db):
    a, b = make_accounts(db)
    t = Transaction(idempotency_key="k1", sender_account_id=a.id,
                    receiver_account_id=b.id, amount=Decimal("50.00"))
    db.add(t)
    db.commit()
    assert t.status == "pending"
    assert t.is_test is False


def test_duplicate_idempotency_key_rejected(db):
    a, b = make_accounts(db)
    for _ in range(2):
        db.add(Transaction(idempotency_key="same", sender_account_id=a.id,
                           receiver_account_id=b.id, amount=Decimal("10.00")))
    with pytest.raises(IntegrityError):
        db.commit()


def test_negative_balance_rejected(db):
    a, _ = make_accounts(db)
    a.balance = Decimal("-1.00")
    with pytest.raises(IntegrityError):
        db.commit()