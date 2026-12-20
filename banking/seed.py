from decimal import Decimal

from banking.database import SessionLocal, create_tables
from banking.models import Account, User
from banking.services.security import hash_password
from banking.services.config import initialize_config

DEMO_PASSWORD = "demo1234"  # fake demo users only

# (username, full name, [(account number, balance)], is_test)
SEED = [
    ("ali", "Ali Khan", [("1001", "50000.00")], False),
    ("sara", "Sara Ahmed", [("2001", "30000.00")], False),
    # Separate accounts used only by the worker health check
    ("healthcheck", "Health Check", [("9001", "1000000.00"), ("9002", "0.00")], True),
]


def seed() -> None:
    create_tables()
    initialize_config()
    with SessionLocal() as db:
        for username, full_name, accounts, is_test in SEED:
            if db.query(User).filter_by(username=username).first():
                continue  # already there, so running twice is safe
            user = User(username=username, full_name=full_name,
                        password_hash=hash_password(DEMO_PASSWORD))
            db.add(user)
            db.flush()
            for number, balance in accounts:
                db.add(Account(user_id=user.id, account_number=number,
                               balance=Decimal(balance), is_test=is_test))
        db.commit()
        print("Users:", db.query(User).count(), "| Accounts:", db.query(Account).count())


if __name__ == "__main__":
    seed()