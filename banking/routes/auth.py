from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from banking.database import get_db
from banking.models import User
from banking.schemas.auth import LoginRequest, TokenResponse, UserOut
from banking.services.auth import authenticate, create_token, get_current_user

router = APIRouter(tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = authenticate(db, body.username, body.password)
    if user is None:
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    return TokenResponse(access_token=create_token(user))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user