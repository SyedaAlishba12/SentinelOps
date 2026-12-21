import os
from collections.abc import Generator
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Local default is a SQLite file for quick testing (*.db is git-ignored).
# For PostgreSQL set DATABASE_URL, for example:
# postgresql+psycopg://user:password@localhost:5432/banking
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./banking_dev.db")

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_tables() -> None:
    import banking.models  # noqa: F401  (registers the models)

    Base.metadata.create_all(bind=engine)