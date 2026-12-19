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


def get(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def host_port(name: str, default: int) -> int:
    return int(os.environ.get(name, default))
