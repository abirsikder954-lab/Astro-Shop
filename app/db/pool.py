from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterable, Sequence

import asyncpg

from app.core.config import Settings
from app.core.perf import add_perf_value

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database pool is not connected")
        return self._pool

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(
            dsn=self.settings.database_dsn,
            min_size=self.settings.db_min_pool_size,
            max_size=self.settings.db_max_pool_size,
            command_timeout=self.settings.db_command_timeout,
            statement_cache_size=256,
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        start = time.perf_counter()
        try:
            return list(await self.pool.fetch(query, *args))
        finally:
            self._log_query_time("fetch", query, start)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        start = time.perf_counter()
        try:
            return await self.pool.fetchrow(query, *args)
        finally:
            self._log_query_time("fetchrow", query, start)

    async def fetchval(self, query: str, *args: Any) -> Any:
        start = time.perf_counter()
        try:
            return await self.pool.fetchval(query, *args)
        finally:
            self._log_query_time("fetchval", query, start)

    async def execute(self, query: str, *args: Any) -> str:
        start = time.perf_counter()
        try:
            return await self.pool.execute(query, *args)
        finally:
            self._log_query_time("execute", query, start)

    async def executemany(self, query: str, args: Iterable[Sequence[Any]]) -> None:
        start = time.perf_counter()
        try:
            await self.pool.executemany(query, args)
        finally:
            self._log_query_time("executemany", query, start)

    @staticmethod
    def _log_query_time(operation: str, query: str, start: float) -> None:
        elapsed_ms = (time.perf_counter() - start) * 1000
        compact = " ".join(query.split())[:180]
        if elapsed_ms >= 250:
            logger.warning("DB_QUERY_SLOW op=%s ms=%.1f sql=%s", operation, elapsed_ms, compact)
        else:
            logger.debug("DB_QUERY_TIME op=%s ms=%.1f sql=%s", operation, elapsed_ms, compact)
        add_perf_value("db_ms", elapsed_ms)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[asyncpg.Connection]:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn
