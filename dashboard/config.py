import os


def mode() -> str:
    """'sample' uses built-in sample data. 'live' talks to the real approval service."""
    return os.getenv("DASHBOARD_MODE", "sample").strip().lower()


def approval_api_url() -> str:
    return os.getenv("APPROVAL_API_URL", "http://127.0.0.1:8001").rstrip("/")


def default_approver() -> str:
    return os.getenv("DASHBOARD_APPROVER", "admin")