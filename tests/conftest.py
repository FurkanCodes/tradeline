"""Test fixtures: a real Postgres (embedded via pgserver, or TEST_DATABASE_URL in CI),
an in-memory Redis, and an authenticated API client. No test calls Claude."""

from __future__ import annotations

import os

import fakeredis
import pytest
from fastapi.testclient import TestClient

from tradeline.core.auth import issue_token
from tradeline.core.db import apply_schemas, connect, init_pool


@pytest.fixture(scope="session")
def database_url(tmp_path_factory) -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    import pgserver

    server = pgserver.get_server(str(tmp_path_factory.mktemp("pg")), cleanup_mode="stop")
    return server.get_uri()


@pytest.fixture(scope="session")
def _schema(database_url: str) -> None:
    init_pool(database_url)
    apply_schemas()


@pytest.fixture
def db(_schema, database_url: str):
    """A database with every table emptied before the test."""
    init_pool(database_url)
    with connect() as conn:
        tables = [r["tablename"] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
        if tables:
            conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def fake_redis():
    return fakeredis.FakeRedis()


@pytest.fixture
def api(db, fake_redis, database_url):
    from tradeline.api.main import create_app

    with TestClient(create_app(redis_client=fake_redis, database_url=database_url)) as client:
        yield client


def bearer(*scopes: str, subject: str = "tester") -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_token(subject, list(scopes))}"}
