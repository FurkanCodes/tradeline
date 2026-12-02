"""Runtime configuration, read once from the environment.

Secrets left unset are generated once and kept in the data directory (see ``secrets.py``).
The Anthropic key and model can also be set in the web console (see ``credentials.py``)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from tradeline.core.secrets import local_secret


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    model: str
    jwt_secret: str
    confirm_secret: str
    max_upload_bytes: int
    review_confidence: float
    demo_data: bool


@lru_cache
def get_settings() -> Settings:
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "postgresql://tradeline:tradeline@localhost:5432/tradeline"),
        redis_url=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
        model=os.environ.get("TRADELINE_MODEL", "claude-opus-5-5"),
        jwt_secret=local_secret("jwt_secret"),
        confirm_secret=local_secret("confirm_secret"),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
        review_confidence=float(os.environ.get("REVIEW_CONFIDENCE", "0.8")),
        demo_data=os.environ.get("TRADELINE_DEMO_DATA", "0") == "1",
    )
