from contextlib import asynccontextmanager

from fastapi import FastAPI

from banking.database import create_tables
from banking.routes import accounts, auth, transactions, transfers
from banking.services.config import initialize_config
from banking.middleware.concurrency import ConcurrencyLimitMiddleware
from banking.services.runtime_settings import get_cached_setting


@asynccontextmanager
async def lifespan(app: FastAPI):
    create_tables()
    initialize_config()
    yield


app = FastAPI(title="SentinelOps Banking API", lifespan=lifespan)
app.add_middleware(
    ConcurrencyLimitMiddleware,
    get_limit=lambda: get_cached_setting("request_concurrency_limit"),
)
app.include_router(auth.router)
app.include_router(accounts.router)
app.include_router(transfers.router)
app.include_router(transactions.router)


@app.get("/health")
def health():
    return {"status": "ok"}