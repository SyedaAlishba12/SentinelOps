"""Loads the repo-root .env (if python-dotenv is installed) and reads settings.

Settings are read at call time (not import time) so tests can change them.
"""
from __future__ import annotations

import os

try:  # optional dependency
    from dotenv import load_dotenv

    load_dotenv()  # does not override variables that are already set
except ImportError:  # pragma: no cover
    pass


# Member 2's configuration-versioning module (confirmed on develop: set_config, inspect_configuration,
# restore_config_version). Used by the Executor (restore) and by the Monitor's inspect_configuration.
CONFIG_MODULE = "banking.services.config"


def get(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def host_port(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def ensure_host_database_url() -> str | None:
    """Host-side code (Monitor, Executor) that imports Member 2's banking modules needs
    DATABASE_URL pointing at the PUBLISHED Postgres port on this machine, not the container
    hostname. Sets it only if not already set; returns the value (or None if .env is incomplete)."""
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    user, password, db = (os.environ.get(k) for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"))
    if not (user and password and db):
        return None
    url = f"postgresql://{user}:{password}@127.0.0.1:{host_port('POSTGRES_HOST_PORT', 5432)}/{db}"
    os.environ["DATABASE_URL"] = url
    return url
