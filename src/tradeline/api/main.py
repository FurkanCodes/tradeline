"""The HTTP API: one FastAPI app serving every system's routes."""

from __future__ import annotations

import importlib
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI

from tradeline.core.db import apply_schemas, connect, init_pool
from tradeline.core.queue import Queue
from tradeline.core.settings import get_settings

ROUTED_SYSTEMS = ("catalog", "rfq", "leads")
QUEUED_SYSTEMS = ("catalog", "rfq", "leads")


def build_queues(client: redis.Redis) -> dict[str, Queue]:
    queues = {}
    for system in QUEUED_SYSTEMS:
        jobs = importlib.import_module(f"tradeline.{system}.jobs")
        queues[jobs.STREAM] = Queue(client, jobs.STREAM)
    return queues


def create_app(*, redis_client: redis.Redis | None = None, database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_pool(database_url)
        apply_schemas()
        client = redis_client or redis.Redis.from_url(get_settings().redis_url)
        app.state.redis = client
        app.state.queues = build_queues(client)
        yield

    app = FastAPI(title="Tradeline", version="0.1.0", lifespan=lifespan,
                  description="Claude-powered systems for B2B eCommerce operations.")
    for system in ROUTED_SYSTEMS:
        app.include_router(importlib.import_module(f"tradeline.{system}.routes").router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        with connect() as conn:
            conn.execute("SELECT 1")
        app.state.redis.ping()
        return {"ok": True}

    return app
