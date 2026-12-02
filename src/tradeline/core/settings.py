"""Runtime configuration, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    model: str
    jwt_secret: str
    confirm_secret: str
    max_upload_bytes: int
    review_confidence: float


@lru_cache
def get_settings() -> Settings:
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "postgresql://tradeline:tradeline@localhost:5432/tradeline"),
        redis_url=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
        model=os.environ.get("TRADELINE_MODEL", "claude-opus-5-5"),
        jwt_secret=os.environ.get("JWT_SECRET", "dev-only-secret-change-me-in-production-0001"),
        confirm_secret=os.environ.get("CONFIRM_SECRET", "dev-only-confirm-secret-change-me-in-production"),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
        review_confidence=float(os.environ.get("REVIEW_CONFIDENCE", "0.8")),
    )
