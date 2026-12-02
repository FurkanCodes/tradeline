"""Postgres access: a connection pool and idempotent schema setup.

Plain SQL through psycopg 3, always parameterized. Each system ships its own
``schema.sql``; ``apply_schemas`` runs them all (they use IF NOT EXISTS).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from tradeline.core.settings import get_settings

SYSTEMS = ("core", "catalog", "rfq", "storeops", "leads")

_pool: ConnectionPool | None = None


def init_pool(url: str | None = None) -> ConnectionPool:
    global _pool
    if _pool is not None:
        _pool.close()
    _pool = ConnectionPool(
        url or get_settings().database_url,
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row, "autocommit": False},
        open=True,
    )
    return _pool


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """A pooled connection inside a transaction (commit on success, rollback on error)."""
    pool = _pool or init_pool()
    with pool.connection() as conn:
        yield conn


def apply_schemas() -> None:
    with connect() as conn:
        for system in SYSTEMS:
            try:
                sql = resources.files(f"tradeline.{system}").joinpath("schema.sql").read_text("utf-8")
            except FileNotFoundError:
                continue
            conn.execute(sql)
