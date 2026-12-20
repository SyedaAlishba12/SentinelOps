import os

DEFAULT_REVISION = "1.0.0"


def get_revision() -> str:
    """The release this container was built from (set by the image's APP_REVISION)."""
    return os.getenv("APP_REVISION", DEFAULT_REVISION)