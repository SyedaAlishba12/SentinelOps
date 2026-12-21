import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends

from banking.database import create_tables, get_db
from banking.routes import accounts, auth, transactions, transfers
from banking.services.config import initialize_config
from banking.middleware.concurrency import ConcurrencyLimitMiddleware
from banking.services.runtime_settings import get_cached_setting
from banking.logging_setup import setup_logging
from banking.version import get_revision

from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from banking.fault_hooks.memory_leak import MemoryLeaker
from banking.services.query_timing import query_scope

logger = logging.getLogger("banking-api")
leaker = MemoryLeaker()


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    create_tables()
    initialize_config()
    logger.info("Banking API started (revision %s)", get_revision())
    leaker.start()
    try:
        yield
    finally:
        leaker.stop()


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
        return {"status": "ok", "revision": get_revision()}

@app.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    """Checks that the API can really reach its database."""
    try:
        with query_scope("readiness_check"):
            db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}