import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from banking.database import get_db
from banking.models import User
from banking.schemas.account import AccountOut
from banking.services.accounts import get_owned_account, list_user_accounts
from banking.services.auth import get_current_user

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.get("", response_model=list[AccountOut])
def my_accounts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return list_user_accounts(db, user)


@router.get("/{account_id}", response_model=AccountOut)
def account_detail(
    account_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    account = get_owned_account(db, user, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return account