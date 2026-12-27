import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env")

APPROVAL_API_PORT = int(os.getenv("APPROVAL_API_PORT", "8001"))