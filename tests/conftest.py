from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from banking.database import Base, get_db
from banking.main import app
from banking.models import Account, User
from banking.services.security import hash_password
from banking.services import runtime_settings


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as db:
        for username, name, number, balance in [
            ("ali", "Ali Khan", "1001", "500.00"),
            ("sara", "Sara Ahmed", "2001", "300.00"),
        ]:
            user = User(username=username, full_name=name, password_hash=hash_password("demo1234"))
            db.add(user)
            db.flush()
            db.add(Account(user_id=user.id, account_number=number, balance=Decimal(balance)))
        db.commit()
    return Session


@pytest.fixture
def api(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    runtime_settings.configure_session_factory(session_factory)
    yield TestClient(app)
    app.dependency_overrides.clear()
    runtime_settings.configure_session_factory(None)


@pytest.fixture
def headers_for(api):
    def _headers(username: str) -> dict:
        r = api.post("/login", json={"username": username, "password": "demo1234"})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _headers