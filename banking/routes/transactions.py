import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from banking.database import get_db
from banking.models import User
from banking.schemas.transaction import TransactionHistoryItem
from banking.services.auth import get_current_user
from banking.services.history import get_history_item, list_history

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.get("", response_model=list[TransactionHistoryItem])
def transaction_history(
    status: Literal["pending", "successful", "failed"] | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return list_history(db, user, status, limit, offset)


@router.get("/{transaction_id}", response_model=TransactionHistoryItem)
def transaction_detail(
    transaction_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = get_history_item(db, user, transaction_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return item