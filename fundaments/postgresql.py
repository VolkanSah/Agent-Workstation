"""PostgreSQL connection and explicit transaction boundary.

No environment access, no DSN logging, no implicit reconnect or query retry.
The caller decides whether an operation can be retried at a higher level.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import ssl
from typing import Any, AsyncIterator
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit

import asyncpg

logger = logging.getLogger(__name__)


class DatabaseUnavailable(RuntimeError):
    pass


def _validated_dsn(dsn: str) -> str:
    """Remove libpq-only knobs; require a hostname and valid URL scheme."""
    try:
        url = urlsplit(dsn)
        if url.scheme not in {"postgres", "postgresql"} or not url.hostname:
            raise ValueError("invalid PostgreSQL URL")
        # SSL is enforced with an explicit verifying context, not sslmode=require.
        query = [(k, v) for k, v in parse_qsl(url.query, keep_blank_values=True)
                 if k not in {"sslmode", "connect_timeout", "keepalives_idle", "options"}]
        return urlunsplit(url._replace(query=urlencode(query)))
    except ValueError as exc:
        raise DatabaseUnavailable("invalid database configuration") from None


class Database:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str, *, timeout: float = 20.0) -> Database:
        if not dsn or dsn == "0":
            raise DatabaseUnavailable("database configuration required")
        clean = _validated_dsn(dsn)
        try:
            pool = await asyncpg.create_pool(
                dsn=clean, ssl=ssl.create_default_context(), min_size=1,
                max_size=5, timeout=timeout, command_timeout=30,
                max_inactive_connection_lifetime=240,
            )
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            logger.info("database ready")
            return cls(pool)
        except Exception as exc:
            logger.error("database unavailable: %s", type(exc).__name__)
            raise DatabaseUnavailable("database unavailable") from None

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[asyncpg.Connection]:
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def fetchrow(self, query: str, *params: Any) -> asyncpg.Record | None:
        async with self._pool.acquire() as conn:
            return await conn.fetchrow(query, *params)

    async def fetch(self, query: str, *params: Any) -> list[asyncpg.Record]:
        async with self._pool.acquire() as conn:
            return await conn.fetch(query, *params)

    async def execute(self, query: str, *params: Any) -> str:
        async with self._pool.acquire() as conn:
            return await conn.execute(query, *params)
