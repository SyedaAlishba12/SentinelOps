import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TransferRequest(BaseModel):
    sender_account_id: uuid.UUID
    receiver_account_number: str = Field(min_length=1, max_length=20)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sender_account_id: uuid.UUID
    receiver_account_id: uuid.UUID
    amount: Decimal
    status: str
    failure_reason: str | None
    created_at: datetime
    processed_at: datetime | None

class TransactionHistoryItem(BaseModel):
    id: uuid.UUID
    direction: Literal["sent", "received"]
    sender_account_number: str
    receiver_account_number: str
    amount: Decimal
    status: str
    failure_reason: str | None
    created_at: datetime
    processed_at: datetime | None