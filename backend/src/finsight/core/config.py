"""Runtime configuration from environment variables (and an optional repo-root .env)."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DATABASE_URL = "postgresql+psycopg://finsight:finsight_local_dev@127.0.0.1:5433/finsight"


def _load_dotenv(path: Path = REPO_ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def test_database_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL")


def data_root() -> Path:
    return Path(os.environ.get("FINSIGHT_DATA_ROOT", REPO_ROOT / "data"))
