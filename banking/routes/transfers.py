from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from banking.database import get_db
from banking.models import User
from banking.schemas.transaction import TransactionOut, TransferRequest
from banking.services.auth import get_current_user
from banking.services.transactions import TransferError, create_transfer

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.post("", response_model=TransactionOut, status_code=201)
def make_transfer(
    body: TransferRequest,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        txn, created = create_transfer(
            db, user, idempotency_key,
            body.sender_account_id, body.receiver_account_number, body.amount,
        )
    except TransferError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    if not created:
        response.status_code = 200  # repeated request: same transfer returned
    return txn