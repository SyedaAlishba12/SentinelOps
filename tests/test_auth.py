import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from banking.database import Base, get_db
from banking.main import app
from banking.models import User
from banking.services.security import hash_password


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(User(username="ali", full_name="Ali Khan", password_hash=hash_password("demo1234")))
        db.commit()

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def login(client, password="demo1234"):
    return client.post("/login", json={"username": "ali", "password": password})


def test_login_success(client):
    r = login(client)
    assert r.status_code == 200
    assert r.json()["access_token"]


def test_login_wrong_password(client):
    assert login(client, "wrong").status_code == 401


def test_me_with_token(client):
    token = login(client).json()["access_token"]
    r = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["username"] == "ali"


def test_me_without_token(client):
    assert client.get("/me").status_code == 401