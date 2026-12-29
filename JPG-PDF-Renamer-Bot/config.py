"""Environment configuration for JPG → PDF + File Renamer Telegram bot."""
from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            "Set it in your local .env file or Railway Variables."
        )
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


API_ID = int(_required("API_ID"))
API_HASH = _required("API_HASH")
BOT_TOKEN = _required("BOT_TOKEN")
ADMIN_IDS = frozenset(
    int(part.strip())
    for part in os.getenv("ADMIN_IDS", "").replace(";", ",").split(",")
    if part.strip()
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).expanduser().resolve()
JOBS_DIR = Path(os.getenv("JOBS_DIR", str(DATA_DIR / "jobs"))).expanduser().resolve()
TEMP_DIR = Path(os.getenv("TEMP_DIR", str(DATA_DIR / "temp"))).expanduser().resolve()
STATE_PATH = Path(os.getenv("STATE_PATH", str(DATA_DIR / "state.json"))).expanduser().resolve()

# Hard size ceiling: inputs and outputs must never exceed 1.9 GB (1,945 MiB).
# Environment variables may lower these limits but can never raise them.
HARD_MAX_SIZE_MB = 1945


def _bounded_size(name: str, default: int) -> int:
    return min(_positive_int(name, default), HARD_MAX_SIZE_MB)


MAX_FILE_SIZE_MB = _bounded_size("MAX_FILE_SIZE_MB", HARD_MAX_SIZE_MB)
MAX_OUTPUT_SIZE_MB = _bounded_size("MAX_OUTPUT_SIZE_MB", HARD_MAX_SIZE_MB)
MAX_IMAGES_PER_PDF = _positive_int("MAX_IMAGES_PER_PDF", 2000)
# Heavy PDF/merge jobs running at the same time; extra jobs wait in a FIFO queue.
MAX_CONCURRENT_JOBS = _positive_int("MAX_CONCURRENT_JOBS", 2)
MAX_PDFS_PER_MERGE = _positive_int("MAX_PDFS_PER_MERGE", 100)
PROGRESS_UPDATE_EVERY = _positive_int("PROGRESS_UPDATE_EVERY", 10)
JOB_RETENTION_DAYS = _positive_int("JOB_RETENTION_DAYS", 7)
RENAME_RETENTION_HOURS = _positive_int("RENAME_RETENTION_HOURS", 24)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_OUTPUT_SIZE_BYTES = MAX_OUTPUT_SIZE_MB * 1024 * 1024


def ensure_directories() -> None:
    """Create runtime directories; Railway volumes are mounted at runtime."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
