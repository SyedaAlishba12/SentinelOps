import os
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from banking.database import get_db
from banking.models import User
from banking.services.security import verify_password
from banking.fault_hooks.bad_release import release_expects_tenant_claim

# Dev default only. A real value comes from the JWT_SECRET environment variable.
SECRET_KEY = os.getenv("JWT_SECRET", "dev-only-secret-change-me-use-env-var")
ALGORITHM = "HS256"
TOKEN_MINUTES = 60

bearer = HTTPBearer(auto_error=False)


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.query(User).filter_by(username=username).first()
    if user and verify_password(password, user.password_hash):
        return user
    return None


def create_token(user: User) -> str:
    payload = {
        "sub": str(user.id),
        "exp": datetime.now(timezone.utc) + timedelta(minutes=TOKEN_MINUTES),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    unauthorized = HTTPException(status_code=401, detail="Invalid or missing token")
    if creds is None:
        raise unauthorized
    try:
        payload = jwt.decode(creds.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise unauthorized
    if release_expects_tenant_claim():
        tenant_id = payload["tenant_id"]
    user = db.get(User, user_id)
    if user is None:
        raise unauthorized
    return user